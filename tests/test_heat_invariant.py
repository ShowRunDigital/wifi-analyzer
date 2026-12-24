"""A measured point is never shown better than it measured (#15, finding 14).

The invariant, for every measured point and every layer: the grid value at the point (which
is the hover readout), its colour band, the failing-area hatch, the rendered heat pixels in
the point's cell and the ring drawn at the point are never better than the point's own value.
"Better" is defined here, independently of the code under test: a higher dBm is better, more
APs at or above the level is better, and less co-channel overlap is better.

The property tests draw random plans, scales, radii, levels and point clusters from fixed
seeds, so a failure is reproducible from the seed printed in the message.
"""

import math
import random
import unittest

from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QImage, QPainter

from qt_env import ensure_app
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_model as sm
from wifi_analyzer import survey_view as sv
from wifi_analyzer.viewport import Viewport

APP = ensure_app()

BSSIDS = [f"02:00:00:00:{i:02x}:0{j}" for i in range(4) for j in (1, 2)]
SSIDS = ("Corp", "Guest")
SPECS = (
    lambda lv: hm.LayerSpec(hm.STRONGEST, level_dbm=lv),
    lambda lv: hm.LayerSpec(hm.NETWORK, key="Corp", level_dbm=lv),
    lambda lv: hm.LayerSpec(hm.AP, key=BSSIDS[0], level_dbm=lv),
    lambda lv: hm.LayerSpec(hm.SECOND, level_dbm=lv),
    lambda lv: hm.LayerSpec(hm.AP_COUNT, level_dbm=lv),
    lambda lv: hm.LayerSpec(hm.OVERLAP, level_dbm=lv),
)


def higher_is_better(kind):
    return kind != hm.OVERLAP  # more overlap is worse; for every other layer more is better


def not_better(kind, shown, own):
    return shown <= own if higher_is_better(kind) else shown >= own


def rd(bssid, rssi, channel=36, band="5 GHz", ssid="Corp"):
    return sm.Reading(bssid=bssid, ssid=ssid, rssi_dbm=rssi, channel=channel, band=band)


def random_readings(rng):
    n = rng.choice((0, 0, 1, 2, 3, 4))
    return tuple(
        rd(
            rng.choice(BSSIDS),
            rng.randint(-95, -30),
            channel=rng.choice((36, 36, 40)),
            ssid=rng.choice(SSIDS),
        )
        for _ in range(n)
    )


def random_survey(rng):
    """A plan of random size and scale with clustered points (so cells hold several)."""
    w = rng.randint(200, 8192)
    h = rng.randint(200, min(8192, sm.MAX_PLAN_PIXELS // w))
    ppm = rng.uniform(4.0, 60.0)
    radius = rng.choice((sm.MIN_RADIUS_M, rng.uniform(1.0, 4.0), rng.uniform(1.0, 10.0)))
    points = []
    for _ in range(rng.randint(1, 8)):
        cx, cy = rng.uniform(0, w), rng.uniform(0, h)
        for _ in range(rng.randint(1, 6)):
            spread = rng.choice((0.0, 1.0, 4.0, 30.0))
            x = min(max(cx + rng.uniform(-spread, spread), 0.0), float(w))
            y = min(max(cy + rng.uniform(-spread, spread), 0.0), float(h))
            points.append(sm.Point(x, y, 1.0, random_readings(rng)))
    edges = ((0.0, 0.0), (float(w), float(h)), (float(w), rng.uniform(0, h)), (0.0, float(h)))
    for x, y in rng.sample(edges, rng.randint(0, 2)):  # the plan's edges are valid positions
        points.append(sm.Point(x, y, 1.0, random_readings(rng)))
    level = rng.randint(-85, -50)
    return sm.Survey(sm.Plan(w, h, None), sm.Scale(ppm), points, level, radius)


def nearest_band(color, colours):
    """The band whose colour is nearest, and how far it is (RGB units)."""
    best = min(
        range(len(colours)),
        key=lambda i: sum((a - b) ** 2 for a, b in zip(color, colours[i], strict=True)),
    )
    dist = math.dist(color, colours[best])
    return best, dist


class GridValueInvariantTests(unittest.TestCase):
    """The value and band at each point, on every layer (the hover readout reads the same)."""

    def check(self, survey, spec, tag):
        g = hm.compute_grid(
            survey.plan.width,
            survey.plan.height,
            survey.scale.px_per_m,
            survey.points,
            spec,
            survey.radius_m,
        )
        for p in survey.points:
            own = hm.point_value(spec, p)
            shown = g.value_at(p.x, p.y)
            where = f"{tag} {spec.kind} level={spec.level_dbm} at ({p.x:.1f},{p.y:.1f})"
            self.assertIsNotNone(shown, f"{where}: a measured point reads as unmeasured")
            self.assertTrue(not_better(spec.kind, shown, own), f"{where}: {shown} vs {own}")
            ob, sb = hm.band_index(spec, own), hm.band_index(spec, shown)
            self.assertTrue(not_better(spec.kind, sb, ob), f"{where}: band {sb} vs {ob}")
            if hm.failing(spec, own):
                self.assertTrue(hm.failing(spec, shown), where)
                self.assertTrue(hm.band_failing(spec, sb), where)
        return len(survey.points)

    def test_property_random_plans_and_points_every_layer(self):
        checked = 0
        for seed in range(60):
            rng = random.Random(1500 + seed)
            survey = random_survey(rng)
            for make in SPECS:
                checked += self.check(survey, make(survey.level_dbm), f"seed={1500 + seed}")
        self.assertGreater(checked, 1000)  # the property really ran over many points

    def test_repro_large_plan_dead_point_next_to_a_strong_one(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        strong = sm.Point(1000.0, 1000.0, 1.0, (rd(BSSIDS[0], -45),))
        dead = sm.Point(1030.0, 1000.0, 1.0, ())
        g = hm.compute_grid(8000, 3000, 10.0, [strong, dead], spec, 8.0)
        self.assertEqual(g.cell_px, 45)
        shown = g.value_at(dead.x, dead.y)
        self.assertEqual(shown, sm.NOT_HEARD_DBM)
        self.assertTrue(hm.failing(spec, shown))
        self.assertEqual(hm.format_value(spec, shown), "not heard")

    def test_repro_two_points_a_tenth_of_a_metre_apart(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        strong = sm.Point(600.0, 400.0, 1.0, (rd(BSSIDS[0], -45),))
        dead = sm.Point(604.0, 400.0, 1.0, ())  # 0.1 m at 40 px/m
        for order in ([strong, dead], [dead, strong]):
            g = hm.compute_grid(1600, 1000, 40.0, order, spec, 8.0)
            self.assertEqual(g.value_at(dead.x, dead.y), sm.NOT_HEARD_DBM)

    def test_count_and_overlap_layers_show_the_worse_direction(self):
        lots = sm.Point(
            600.0, 400.0, 1.0, (rd(BSSIDS[0], -40), rd(BSSIDS[2], -45), rd(BSSIDS[4], -50))
        )
        few = sm.Point(603.0, 400.0, 1.0, (rd(BSSIDS[0], -40),))
        for kind, want in ((hm.AP_COUNT, 1.0), (hm.OVERLAP, 2.0)):
            g = hm.compute_grid(1600, 1000, 40.0, [lots, few], hm.LayerSpec(kind), 8.0)
            self.assertEqual(g.value_at(lots.x, lots.y), want, kind)
            self.assertEqual(g.value_at(few.x, few.y), want, kind)

    def test_a_point_on_the_far_edge_of_the_plan_is_read_there(self):
        # 900 x 1200 has cells of 10 px, so x = 900 is exactly on the grid's outer edge
        spec = hm.LayerSpec(hm.STRONGEST)
        dead = sm.Point(900.0, 1200.0, 1.0, ())
        g = hm.compute_grid(900, 1200, 40.0, [dead], spec, 8.0)
        self.assertEqual(g.cols * g.cell_px, 900)
        self.assertEqual(g.value_at(900.0, 1200.0), sm.NOT_HEARD_DBM)
        self.assertIsNone(g.value_at(900.5, 600.0))  # beyond the plan: no cell
        self.assertIsNone(g.value_at(-0.5, 600.0))

    def test_a_point_outside_the_grid_never_lands_in_another_cell(self):
        spec = hm.LayerSpec(hm.STRONGEST)
        g0 = hm.compute_grid(100, 100, 40.0, [], spec, 8.0)
        self.assertEqual((g0.cell_px, g0.cols), (1, 100))
        last_of_row = sm.Point(99.2, 5.2, 1.0, (rd(BSSIDS[0], -45),))  # cell (99, 5)
        outside = sm.Point(-1.0, 6.5, 1.0, ())  # index 6 * 100 - 1 would be cell (99, 5)
        g = hm.compute_grid(100, 100, 40.0, [last_of_row, outside], spec, 8.0)
        self.assertEqual(g.value_at(last_of_row.x, last_of_row.y), -45.0)

    def test_the_checker_bites(self):
        """Negative case: a grid that blends a cell's points is caught by check()."""
        real = hm.compute_grid

        def blended(*args, **kw):
            g = real(*args, **kw)
            return hm.HeatGrid(
                g.cols,
                g.rows,
                g.cell_px,
                [None if v is None else v + 30.0 for v in g.values],  # 30 dB too good
                g.nearest_px,
                g.radius_px,
            )

        survey = random_survey(random.Random(1500))
        from unittest import mock

        with mock.patch.object(hm, "compute_grid", blended), self.assertRaises(AssertionError):
            self.check(survey, hm.LayerSpec(hm.STRONGEST, level_dbm=survey.level_dbm), "neg")


class TruthfulTextTests(unittest.TestCase):
    def test_the_legend_rule_names_the_worse_direction_of_each_layer(self):
        self.assertIn("weakest", hm.cell_rule(hm.LayerSpec(hm.STRONGEST)))
        self.assertIn("weakest", hm.cell_rule(hm.LayerSpec(hm.SECOND)))
        self.assertIn("fewest APs", hm.cell_rule(hm.LayerSpec(hm.AP_COUNT)))
        self.assertIn("most overlap", hm.cell_rule(hm.LayerSpec(hm.OVERLAP)))

    def test_the_readout_says_when_a_cell_shows_the_worst_of_several_points(self):
        strong = sm.Point(600.0, 400.0, 1.0, (rd(BSSIDS[0], -45),))
        dead = sm.Point(604.0, 400.0, 1.0, ())
        alone = sm.Point(900.0, 400.0, 1.0, (rd(BSSIDS[0], -50),))
        survey = sm.Survey(sm.Plan(1600, 1000, None), sm.Scale(40.0), [strong, dead, alone])
        view = sv.SurveyView(survey)
        self.addCleanup(view.deleteLater)
        view.refresh()
        self.assertEqual(
            view.value_text_at(strong.x, strong.y),
            "not heard (the worst of 2 measured points in this cell)",
        )
        self.assertEqual(view.value_text_at(alone.x, alone.y), "-50 dBm")


class RenderedPixelInvariantTests(unittest.TestCase):
    """The heat pixels in each point's cell, on screen-like and export viewports."""

    SIZE = QSize(360, 260)

    def layers(self, survey, spec, vp, size, dark):
        g = hm.compute_grid(
            survey.plan.width,
            survey.plan.height,
            survey.scale.px_per_m,
            survey.points,
            spec,
            survey.radius_m,
        )
        heat = sv.heat_images(g, spec, dark)
        plan = QRectF(0, 0, survey.plan.width, survey.plan.height)
        colour, fail = sv.heat_layers(vp, plan, g, heat, sv.coverage_mask(survey), size)
        return g, colour, fail

    def pixel_in_cell(self, g, survey, vp, size, p):
        """The screen pixel nearest the point whose centre is well inside the point's cell,
        the plan and the radius, or None when the cell has no such pixel at this zoom."""
        idx = g.index_at(p.x, p.y)
        sx, sy = vp.to_screen(p.x, p.y)
        margin = 0.3 / vp.zoom  # plan px; keeps clear of rounding at a cell border
        best = None
        for py in range(math.floor(sy) - 3, math.floor(sy) + 4):
            for px in range(math.floor(sx) - 3, math.floor(sx) + 4):
                if not (0 <= px < size.width() and 0 <= py < size.height()):
                    continue
                x, y = vp.to_plan(px + 0.5, py + 0.5)
                c0, r0 = (idx % g.cols) * g.cell_px, (idx // g.cols) * g.cell_px
                inside = (
                    c0 + margin <= x <= c0 + g.cell_px - margin
                    and r0 + margin <= y <= r0 + g.cell_px - margin
                    and margin <= x <= survey.plan.width - margin
                    and margin <= y <= survey.plan.height - margin
                    and math.dist((x, y), (p.x, p.y)) < g.radius_px * 0.6
                )
                d = math.dist((px + 0.5, py + 0.5), (sx, sy))
                if inside and (best is None or d < best[0]):
                    best = (d, px, py)
        return None if best is None else best[1:]

    def check(self, survey, spec, vp, size, dark, tag):
        g, colour, fail = self.layers(survey, spec, vp, size, dark)
        fills = [sv.band_fill(i, dark) for i in range(hm.N_BANDS)]
        fills = [(c.red(), c.green(), c.blue()) for c in fills]
        seen = unseen = 0
        for p in survey.points:
            where = f"{tag} {spec.kind} at ({p.x:.1f},{p.y:.1f}) zoom={vp.zoom:.3f}"
            sx, sy = vp.to_screen(p.x, p.y)
            if not (3 <= sx < size.width() - 3 and 3 <= sy < size.height() - 3):
                continue  # off this view: nothing is shown for it here
            spot = self.pixel_in_cell(g, survey, vp, size, p)
            if spot is None:  # the cell has no pixel well inside it at this zoom
                unseen += 1
                continue
            seen += 1
            c = colour.pixelColor(*spot)
            self.assertGreater(c.alpha(), 100, f"{where}: not painted at {spot}")
            band, dist = nearest_band((c.red(), c.green(), c.blue()), fills)
            self.assertLess(dist, 12, f"{where}: {c.name()} is no band colour (blended?)")
            own = hm.band_index(spec, hm.point_value(spec, p))
            self.assertTrue(not_better(spec.kind, band, own), f"{where}: band {band} vs {own}")
            if hm.failing(spec, hm.point_value(spec, p)):
                self.assertIsNotNone(fail, where)
                self.assertGreater(fail.pixelColor(*spot).alpha(), 128, f"{where}: no hatch")
        return seen, unseen

    def test_property_rendered_heat_pixels_every_layer(self):
        seen = unseen = 0
        for seed in range(24):
            rng = random.Random(2600 + seed)
            survey = random_survey(rng)
            g0 = hm.compute_grid(
                survey.plan.width, survey.plan.height, 1.0, [], hm.LayerSpec(hm.STRONGEST), 1.0
            )
            radius_px = survey.radius_m * survey.scale.px_per_m
            # a screen view centred on one point, zoomed so a cell spans at least 3 pixels
            zoom = max(3.0 / g0.cell_px, 5.0 / radius_px) * rng.uniform(1.0, 6.0)
            focus = rng.choice(survey.points)
            screen = Viewport()
            screen.zoom = min(zoom, Viewport.MAX_ZOOM)
            screen.ox = self.SIZE.width() / 2 - focus.x * screen.zoom
            screen.oy = self.SIZE.height() / 2 - focus.y * screen.zoom
            # and the export's whole-plan view (render_export uses the same zoom rule)
            f = min(1.0, 2400 / max(survey.plan.width, survey.plan.height))
            export = Viewport()
            export.zoom = f
            esize = QSize(
                max(round(survey.plan.width * f), 1), max(round(survey.plan.height * f), 1)
            )
            dark = bool(seed % 2)
            for make in SPECS:
                spec = make(survey.level_dbm)
                a, b = self.check(survey, spec, screen, self.SIZE, dark, f"seed={2600 + seed}")
                seen, unseen = seen + a, unseen + b
                if seed % 4 == 0:  # the export view is big; a quarter of the seeds is enough
                    a, b = self.check(survey, spec, export, esize, False, f"export {seed}")
                    seen, unseen = seen + a, unseen + b
        self.assertGreater(seen, 400)  # the property ran over many rendered points
        self.assertGreater(seen, 3 * unseen)

    def test_a_failing_cell_is_never_blended_with_a_passing_neighbour(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        dead = sm.Point(605.0, 405.0, 1.0, ())
        strong = sm.Point(617.0, 405.0, 1.0, (rd(BSSIDS[0], -35),))  # the next cell (12 px)
        survey = sm.Survey(sm.Plan(1600, 1000, None), sm.Scale(40.0), [dead, strong], -67, 8.0)
        vp = Viewport()
        vp.zoom = 20.0  # one cell is 240 screen pixels
        vp.ox, vp.oy = 180 - 600 * vp.zoom, 130 - 400 * vp.zoom
        g, colour, fail = self.layers(survey, spec, vp, self.SIZE, False)
        dead_cell = g.index_at(dead.x, dead.y)
        self.assertNotEqual(dead_cell, g.index_at(strong.x, strong.y))
        want = sv.band_fill(0, False)
        checked = 0
        for py in range(0, self.SIZE.height(), 3):
            for px in range(0, self.SIZE.width(), 3):
                x, y = vp.to_plan(px + 0.5, py + 0.5)
                if g.index_at(x, y) != dead_cell or math.dist((x, y), (dead.x, dead.y)) > 200:
                    continue
                c = colour.pixelColor(px, py)
                if c.alpha() < 200:
                    continue
                checked += 1
                self.assertLess(
                    math.dist(
                        (c.red(), c.green(), c.blue()), (want.red(), want.green(), want.blue())
                    ),
                    6,
                    f"pixel {px},{py} in the dead cell is {c.name()}, not band 0",
                )
                self.assertGreater(fail.pixelColor(px, py).alpha(), 200, (px, py))
        self.assertGreater(checked, 500)


class RingInvariantTests(unittest.TestCase):
    """The ring drawn at a point carries that point's band; a nearby better ring never
    covers it."""

    def paint(self, survey, spec, vp, size):
        g = hm.compute_grid(
            survey.plan.width, survey.plan.height, survey.scale.px_per_m,
            survey.points, spec, survey.radius_m,
        )  # fmt: skip
        values = [hm.point_value(spec, p) for p in survey.points]
        img = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        style = sv.SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
        img.fill(style.paper)
        p = QPainter(img)
        sv.paint_scene(
            p, vp, survey, None, sv.heat_images(g, spec, False), g, spec, values, style, size
        )
        p.end()
        return img

    def ring_band(self, img, spec, p, vp):
        """The band of the ring fill at the point: 0..3, or -1 for a hollow (paper) ring."""
        sx, sy = vp.to_screen(p.x, p.y)
        c = img.pixelColor(math.floor(sx), math.floor(sy))
        rgb = (c.red(), c.green(), c.blue())
        shown = [hm.band_rgb(i, False) for i in range(hm.N_BANDS)] + [(255, 255, 255)]
        band, dist = nearest_band(rgb, shown)
        return (None if dist > 10 else (-1 if band == hm.N_BANDS else band)), c.name()

    def test_property_the_ring_at_each_point_is_not_better(self):
        seen = 0
        for seed in range(30):
            rng = random.Random(3700 + seed)
            survey = random_survey(rng)
            vp = Viewport()
            size = QSize(480, 360)
            vp.fit(survey.plan.width, survey.plan.height, size.width(), size.height())
            for make in SPECS:
                spec = make(survey.level_dbm)
                img = self.paint(survey, spec, vp, size)
                for p in survey.points:
                    band, name = self.ring_band(img, spec, p, vp)
                    if band is None:
                        continue  # a ring outline crosses the centre: no band is claimed
                    seen += 1
                    own = hm.point_value(spec, p)
                    hollow = hm.LAYERS[spec.kind].signal and own <= sm.NOT_HEARD_DBM
                    own_band = -1 if hollow else hm.band_index(spec, own)
                    if band == -1:
                        shown_better = False  # hollow: not heard, the worst there is
                    elif own_band == -1:
                        shown_better = True
                    else:
                        shown_better = not not_better(spec.kind, band, own_band)
                    self.assertFalse(
                        shown_better, f"seed={3700 + seed} {spec.kind}: ring {band} ({name}) "
                        f"over a point of band {own_band} at ({p.x:.1f},{p.y:.1f})",
                    )  # fmt: skip
        self.assertGreater(seen, 500)

    def test_a_strong_ring_never_covers_a_dead_point_next_to_it(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        dead = sm.Point(600.0, 400.0, 1.0, ())
        strong = sm.Point(603.0, 400.0, 1.0, (rd(BSSIDS[0], -35),))  # drawn after the dead one
        survey = sm.Survey(sm.Plan(1600, 1000, None), sm.Scale(40.0), [dead, strong], -67, 8.0)
        vp = Viewport()
        vp.zoom = 1.0
        img = self.paint(survey, spec, vp, QSize(1600, 1000))
        self.assertEqual(self.ring_band(img, spec, dead, vp)[0], -1)


if __name__ == "__main__":
    unittest.main()
