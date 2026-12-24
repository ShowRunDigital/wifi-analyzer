"""Heatmap engine: layers, interpolation radius, not-heard values, speed. No Qt."""

import math
import random
import time
import unittest
from unittest import mock

from wifi_analyzer import heatmap as hm
from wifi_analyzer.survey_model import NOT_HEARD_DBM, Point, Reading

PX_PER_M = 40.0


def rd(bssid, rssi, ssid="Corp", channel=36, band="5 GHz"):
    return Reading(bssid=bssid, ssid=ssid, rssi_dbm=rssi, channel=channel, band=band)


def pt(x_m, y_m, *readings):
    return Point(x=x_m * PX_PER_M, y=y_m * PX_PER_M, time=1.0, readings=tuple(readings))


A = "02:00:00:00:0a:01"
B = "02:00:00:00:0b:01"
C = "02:00:00:00:0c:01"


class InterpolationTests(unittest.TestCase):
    def test_midpoint_of_minus_40_and_minus_80_is_minus_60(self):
        samples = [(0.0, 0.0, -40.0), (400.0, 0.0, -80.0)]  # 10 m apart at 40 px/m
        got = hm.idw(200.0, 0.0, samples, radius_px=8 * PX_PER_M)
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got[0], -60.0, places=9)
        self.assertAlmostEqual(got[1], 200.0)  # distance to the nearest sample, px

    def test_value_at_a_sample_is_the_measured_value(self):
        samples = [(0.0, 0.0, -40.0), (400.0, 0.0, -80.0)]
        self.assertEqual(hm.idw(0.0, 0.0, samples, 320.0)[0], -40.0)

    def test_nothing_beyond_the_radius(self):
        samples = [(0.0, 0.0, -40.0)]
        self.assertIsNotNone(hm.idw(319.0, 0.0, samples, 320.0))
        self.assertIsNone(hm.idw(321.0, 0.0, samples, 320.0))
        self.assertIsNone(hm.idw(0.0, 0.0, [], 320.0))

    def test_a_far_sample_is_ignored_not_averaged_in(self):
        samples = [(0.0, 0.0, -40.0), (1000.0, 0.0, -90.0)]
        self.assertEqual(hm.idw(100.0, 0.0, samples, 320.0)[0], -40.0)


class GridTests(unittest.TestCase):
    def grid(self, points, spec=None, radius_m=8.0, w=1600, h=1000, **kw):
        spec = spec or hm.LayerSpec(hm.STRONGEST)
        return hm.compute_grid(w, h, PX_PER_M, points, spec, radius_m, **kw)

    def test_cell_farther_than_radius_from_every_point_is_unpainted(self):
        g = self.grid([pt(5, 5, rd(A, -50))])
        far = g.value_at(30 * PX_PER_M, 20 * PX_PER_M)
        near = g.value_at(5 * PX_PER_M, 5 * PX_PER_M)
        self.assertIsNone(far)
        self.assertAlmostEqual(near, -50.0)

    def test_grid_matches_brute_force_idw_everywhere(self):
        rng = random.Random(7)
        points = [
            pt(rng.uniform(0, 38), rng.uniform(0, 24), rd(A, rng.randint(-85, -35)))
            for _ in range(25)
        ]
        g = self.grid(points)
        samples = [(p.x, p.y, float(max(r.rssi_dbm for r in p.readings))) for p in points]
        painted = 0
        pinned = {
            (int(p.y // g.cell_px), int(p.x // g.cell_px))
            for p in points
            if sum(
                1
                for q in points
                if (int(q.y // g.cell_px), int(q.x // g.cell_px))
                == (int(p.y // g.cell_px), int(p.x // g.cell_px))
            )
            == 1
        }  # a cell holding exactly one measured point shows that point's own value
        for r in range(g.rows):
            for c in range(g.cols):
                if (r, c) in pinned:
                    continue
                cx, cy = (c + 0.5) * g.cell_px, (r + 0.5) * g.cell_px
                want = hm.idw(cx, cy, samples, 8 * PX_PER_M)
                got = g.values[r * g.cols + c]
                if want is None:
                    self.assertIsNone(got, (c, r))
                else:
                    painted += 1
                    self.assertIsNotNone(got, (c, r))
                    self.assertAlmostEqual(got, want[0], places=6)
        self.assertGreater(painted, 100)

    def test_ap_heard_at_one_point_only_is_not_heard_at_the_other(self):
        p1 = pt(5, 5, rd(A, -45), rd(B, -60))
        p2 = pt(30, 5, rd(B, -55))
        spec = hm.LayerSpec(hm.AP, key=A)
        self.assertTrue(hm.heard(spec, p1))
        self.assertFalse(hm.heard(spec, p2))
        self.assertEqual(hm.point_value(spec, p2), NOT_HEARD_DBM)
        g = self.grid([p1, p2], spec)
        self.assertEqual(g.value_at(p2.x, p2.y), NOT_HEARD_DBM)  # a real value, not a hole
        self.assertAlmostEqual(g.value_at(p1.x, p1.y), -45.0)
        self.assertEqual(hm.format_value(spec, NOT_HEARD_DBM), "not heard")

    def test_default_cell_count_is_bounded(self):
        g = self.grid([pt(5, 5, rd(A, -50))], w=8000, h=6000)
        self.assertLessEqual(g.cols * g.rows, hm.MAX_CELLS)
        self.assertGreaterEqual(g.cols * g.cell_px, 8000)

    def test_300_points_redraw_in_about_a_second(self):
        rng = random.Random(3)
        points = []
        for _ in range(300):
            readings = [
                rd(f"02:00:00:00:{i:02x}:01", rng.randint(-90, -40), channel=36 + 4 * (i % 6))
                for i in range(25)
            ]
            points.append(pt(rng.uniform(0, 58), rng.uniform(0, 38), *readings))
        for spec in (hm.LayerSpec(hm.STRONGEST), hm.LayerSpec(hm.OVERLAP)):
            t0 = time.perf_counter()
            g = hm.compute_grid(2400, 1600, PX_PER_M, points, spec, 8.0)
            took = time.perf_counter() - t0
            self.assertTrue(any(v is not None for v in g.values))
            self.assertLess(took, 2.5, f"{spec.kind}: {took:.2f} s")


def lin(c):
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def unlin(c):
    c = max(0.0, min(1.0, c))
    return 255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)


def lab(rgb):
    r, g, b = (lin(x) for x in rgb)
    xyz = (
        (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047,
        0.2126 * r + 0.7152 * g + 0.0722 * b,
        (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883,
    )
    f = [t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in xyz]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


# Machado et al. 2009, severity 1.0, applied in linear RGB
CVD = {
    "normal": None,
    "protan": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deutan": (
        (0.367322, 0.860646, -0.277968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
    "tritan": (
        (1.255528, -0.076749, -0.178779),
        (-0.078411, 0.930809, 0.147602),
        (0.004733, 0.691367, 0.303900),
    ),
}


def seen(rgb, kind):
    m = CVD[kind]
    if m is None:
        return rgb
    lr = [lin(x) for x in rgb]
    return tuple(unlin(sum(m[i][j] * lr[j] for j in range(3))) for i in range(3))


def delta_e(a, b, kind="normal"):
    return math.dist(lab(seen(a, kind)), lab(seen(b, kind)))


def min_separation(bands, paper):
    """Smallest CIELAB difference between any two bands, and between paper and the weakest."""
    worst = math.inf
    for kind in CVD:
        for i, a in enumerate(bands):
            worst = min(worst, delta_e(paper, a, kind) if i == 0 else math.inf)
            for b in bands[i + 1 :]:
                worst = min(worst, delta_e(a, b, kind))
    return worst


class ColourScaleTests(unittest.TestCase):
    MIN_DE = 13.0

    def shown(self, dark):
        return [hm.band_rgb(i, dark) for i in range(hm.N_BANDS)]

    def test_bands_are_distinguishable_on_white_and_dark_paper_also_for_colour_blind(self):
        for dark, paper in ((False, hm.PAPER_LIGHT), (True, hm.PAPER_DARK)):
            rgb = tuple(int(paper[i : i + 2], 16) for i in (1, 3, 5))
            self.assertGreaterEqual(min_separation(self.shown(dark), rgb), self.MIN_DE, dark)

    def test_weak_strong_and_pass_level_probes_fall_in_three_different_bands(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        bands = [hm.band_index(spec, v) for v in (-80.0, -67.0, -55.0)]
        self.assertEqual(len(set(bands)), 3)
        self.assertEqual(hm.band_index(spec, -67.0), 2)  # the pass level starts a band
        self.assertEqual(hm.band_index(spec, -67.01), 1)  # and the band below it is failing
        for dark in (False, True):
            rgb = self.shown(dark)
            for i, j in ((0, 1), (1, 2), (2, 3)):
                for kind in CVD:
                    self.assertGreaterEqual(delta_e(rgb[i], rgb[j], kind), self.MIN_DE)

    def test_failing_bands_are_exactly_those_below_the_level(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-60)
        for v in (-100.0, -75.0, -60.5, -60.0, -40.0):
            self.assertEqual(hm.band_failing(spec, hm.band_index(spec, v)), hm.failing(spec, v), v)

    def test_the_checker_bites_on_a_bad_palette(self):
        bad = [(100, 150, 240), (101, 151, 240), (30, 70, 140), (14, 61, 126)]
        self.assertLess(min_separation(bad, (255, 255, 255)), self.MIN_DE)
        pale = [(250, 252, 255), *self.shown(False)[1:]]
        self.assertLess(min_separation(pale, (255, 255, 255)), self.MIN_DE)

    def test_labels_have_one_entry_per_band_and_follow_the_level(self):
        a = hm.band_labels(hm.LayerSpec(hm.STRONGEST, level_dbm=-67))
        b = hm.band_labels(hm.LayerSpec(hm.STRONGEST, level_dbm=-60))
        self.assertEqual((len(a), len(b)), (hm.N_BANDS, hm.N_BANDS))
        self.assertNotEqual(a, b)
        self.assertEqual(len(hm.band_labels(hm.LayerSpec(hm.OVERLAP))), hm.N_BANDS)


class ApGroupingTests(unittest.TestCase):
    X = ("02:11:22:33:44:50", "02:11:22:33:44:51", "02:11:22:33:44:5f")  # one radio, 3 SSIDs
    Y = "02:aa:bb:cc:dd:10"  # a neighbour on the same channel
    Z = "02:aa:bb:cc:ee:10"  # another AP on a different channel

    def point(self):
        return pt(
            1,
            1,
            rd(self.X[0], -50, "Corp", 36),
            rd(self.X[1], -50, "Guest", 36),
            rd(self.X[2], -51, "IoT", 36),
            rd(self.Y, -60, "Next", 36),
            rd(self.Z, -65, "Other", 40),
        )

    def value(self, kind, level=-70):
        return hm.point_value(hm.LayerSpec(kind, level_dbm=level), self.point())

    def test_several_ssids_on_one_radio_count_as_one_ap_in_all_three_layers(self):
        self.assertEqual(self.value(hm.SECOND), -60)  # the neighbour, not X's second SSID
        self.assertEqual(self.value(hm.AP_COUNT), 3)  # X, Y, Z: not five BSSIDs
        self.assertEqual(self.value(hm.OVERLAP), 1)  # only Y shares X's channel

    def test_the_grouping_is_one_function_and_an_override_wins(self):
        self.assertEqual(hm.ap_key(rd(self.X[0], -50)), hm.ap_key(rd(self.X[2], -50)))
        self.assertNotEqual(hm.ap_key(rd(self.X[0], -50)), hm.ap_key(rd(self.Y, -50)))
        names = {self.Y: "lobby", self.X[0]: "lobby", self.X[1]: "lobby", self.X[2]: "lobby"}
        with mock.patch.dict(hm.AP_NAME_OVERRIDES, names):
            self.assertEqual(self.value(hm.AP_COUNT), 2)  # lobby, Z
            self.assertEqual(self.value(hm.OVERLAP), 0)
        self.assertEqual(self.value(hm.AP_COUNT), 3)  # restored

    def test_same_prefix_on_another_channel_or_band_is_a_different_ap(self):
        a = rd(self.X[0], -50, channel=36, band="5 GHz")
        self.assertNotEqual(hm.ap_key(a), hm.ap_key(rd(self.X[1], -50, channel=40, band="5 GHz")))
        self.assertNotEqual(hm.ap_key(a), hm.ap_key(rd(self.X[1], -50, channel=36, band="6 GHz")))
        self.assertNotEqual(hm.ap_key(a), hm.ap_key(rd("02:11:22:33:45:50", -50)))

    def test_last_digit_boundaries(self):
        def k(bssid, channel=36):
            return hm.ap_key(rd(bssid, -50, channel=channel))

        base = "02:11:22:33:44:"
        # 00..0f differ only in the last hex digit: one AP. 0f and 10 differ in the 2nd digit too.
        self.assertEqual({k(base + f"0{d:x}") for d in range(16)}, {k(base + "00")})
        self.assertNotEqual(k(base + "0f"), k(base + "10"))
        self.assertEqual(k(base + "10"), k(base + "1f"))
        self.assertNotEqual(k(base + "1f"), k(base + "20"))

    def test_two_separate_radios_that_differ_only_in_the_last_digit_do_merge(self):
        # Documented limitation: the heuristic cannot tell a second AP from a second SSID.
        a, b = rd("02:11:22:33:44:a0", -50, "Lobby"), rd("02:11:22:33:44:a1", -52, "Hall")
        self.assertEqual(hm.ap_key(a), hm.ap_key(b))
        self.assertEqual(
            hm.point_value(hm.LayerSpec(hm.AP_COUNT, level_dbm=-70), pt(1, 1, a, b)), 1
        )

    def test_an_unknown_channel_never_merges_radios(self):
        a = rd("02:11:22:33:44:a0", -50, channel=None, band="unknown")
        b = rd("02:11:22:33:44:a1", -52, channel=None, band="unknown")
        self.assertNotEqual(hm.ap_key(a), hm.ap_key(b))
        self.assertEqual(hm.ap_key(a), hm.ap_key(rd("02:11:22:33:44:a0", -60, channel=None)))
        p = pt(1, 1, a, b)
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.AP_COUNT, level_dbm=-70), p), 2)
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.OVERLAP, level_dbm=-70), p), 0)

    def test_the_bssid_and_ssid_layers_still_see_single_bssids(self):
        p = self.point()
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.AP, self.X[2]), p), -51)
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.NETWORK, "Guest"), p), -50)

    def test_one_bssid_heard_twice_counts_once_at_its_strongest(self):
        for first, second in ((-70, -48), (-48, -70)):  # whichever order they arrive in
            p = pt(1, 1, rd(A, first), rd(A, second), rd(B, -60))
            self.assertEqual(hm.point_value(hm.LayerSpec(hm.STRONGEST), p), -48)
            self.assertEqual(hm.point_value(hm.LayerSpec(hm.SECOND), p), -60)
            self.assertEqual(hm.point_value(hm.LayerSpec(hm.AP, A), p), -48)
            self.assertEqual(hm.point_value(hm.LayerSpec(hm.AP_COUNT, level_dbm=-100), p), 2)


class ExactnessTests(unittest.TestCase):
    """The map must not change because of how many points there are."""

    def lattice(self, n, spacing_px, avoid=None, margin=30.0):
        side = math.ceil(math.sqrt(n))
        out = []
        for i in range(side):
            for j in range(side):
                x, y = margin + spacing_px * i, margin + spacing_px * j
                if avoid and math.dist((x, y), avoid) < 40:
                    continue
                out.append((x, y))
        return out[:n]

    def test_a_dead_spot_among_650_strong_points_still_fails(self):
        centre = (800.0, 500.0)
        strong = [
            Point(x, y, 1.0, (rd(A, -45),))
            for x, y in self.lattice(650, 61.0, avoid=centre, margin=20.0)
        ]
        self.assertEqual(len(strong), 650)
        near = [
            Point(centre[0] + dx, centre[1] + dy, 1.0, readings)
            for dx, dy, readings in (
                (-6.0, 0.0, ()),  # heard nothing: a real dead spot
                (6.0, 0.0, ()),
                (0.0, 6.0, ()),
                (0.0, -6.0, (rd(A, -45),)),
            )
        ]
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        g = hm.compute_grid(1600, 1000, PX_PER_M, [*strong, *near], spec, 8.0)
        value = g.value_at(*centre)
        self.assertLess(value, -70.0)  # averaging the nearby points away gave about -57
        self.assertTrue(hm.failing(spec, value))
        # and it is the same answer as with only the nearby points: count does not matter
        alone = hm.compute_grid(1600, 1000, PX_PER_M, near, spec, 8.0).value_at(*centre)
        self.assertLess(abs(value - alone), 8.0)

    def test_each_measured_point_reads_its_own_value_at_any_point_count(self):
        rng = random.Random(9)
        for n in (5, 60, 700, 1200):
            side = math.ceil(math.sqrt(n))
            points = [
                Point(30.0 + 200.0 * i, 30.0 + 200.0 * j, 1.0, (rd(A, rng.randint(-95, -35)),))
                for i in range(side)
                for j in range(side)
            ][:n]
            w = int(30 + 200 * side)
            g = hm.compute_grid(w, w, PX_PER_M, points, hm.LayerSpec(hm.STRONGEST), 8.0)
            for p in points:
                self.assertEqual(g.value_at(p.x, p.y), float(p.readings[0].rssi_dbm), (n, p.x, p.y))

    def test_the_same_points_give_the_same_value_whatever_else_is_on_the_plan(self):
        spec = hm.LayerSpec(hm.STRONGEST)
        mine = [pt(10, 10, rd(A, -50)), pt(12, 10, rd(A, -90))]
        far = [pt(30 + i, 30, rd(A, -40)) for i in range(40)]  # beyond the radius of mine
        a = hm.compute_grid(1600, 1600, PX_PER_M, mine, spec, 8.0)
        b = hm.compute_grid(1600, 1600, PX_PER_M, mine + far, spec, 8.0)
        for x, y in ((400, 400), (440, 410), (500, 400), (360, 380)):
            self.assertEqual(a.value_at(x, y), b.value_at(x, y))

    def test_work_estimate_separates_ordinary_from_huge_surveys(self):
        ordinary = hm.estimate_work(2400, 1600, 300, 8.0 * PX_PER_M)
        huge = hm.estimate_work(1200, 800, 5000, 8.0 * PX_PER_M)
        self.assertLess(ordinary, hm.SYNC_WORK)
        self.assertGreater(huge, hm.SYNC_WORK)

    def test_a_computation_can_be_cancelled(self):
        points = [pt(i % 40, i // 40, rd(A, -50)) for i in range(400)]
        calls = []

        def cancel():
            calls.append(1)
            return len(calls) > 3

        with self.assertRaises(hm.Cancelled):
            hm.compute_grid(
                1600, 1000, PX_PER_M, points, hm.LayerSpec(hm.STRONGEST), 8.0, cancel=cancel
            )


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.p = pt(
            1,
            1,
            rd(A, -50, "Corp", 36),
            rd(B, -62, "Corp", 36),
            rd(C, -75, "Guest", 36),
            rd("02:00:00:00:0d:01", -58, "Other", 6, "2.4 GHz"),
        )

    def value(self, kind, key="", level=-67):
        return hm.point_value(hm.LayerSpec(kind, key, level), self.p)

    def test_strongest_second_network(self):
        self.assertEqual(self.value(hm.STRONGEST), -50)
        self.assertEqual(self.value(hm.SECOND), -58)
        self.assertEqual(self.value(hm.NETWORK, "Corp"), -50)
        self.assertEqual(self.value(hm.NETWORK, "Guest"), -75)
        self.assertEqual(self.value(hm.NETWORK, "Nope"), NOT_HEARD_DBM)

    def test_count_at_or_above_level(self):
        self.assertEqual(self.value(hm.AP_COUNT, level=-62), 3)  # -62 counts: at or above
        self.assertEqual(self.value(hm.AP_COUNT, level=-59), 2)
        self.assertEqual(self.value(hm.AP_COUNT, level=-100), 4)

    def test_overlap_counts_other_aps_on_the_strongest_aps_channel_and_band(self):
        # strongest is A on 5 GHz channel 36; B (-62) and C (-75) share it; the 2.4 GHz AP does not
        self.assertEqual(self.value(hm.OVERLAP, level=-80), 2)
        self.assertEqual(self.value(hm.OVERLAP, level=-70), 1)
        self.assertEqual(self.value(hm.OVERLAP, level=-55), 0)

    def test_same_channel_number_in_another_band_is_not_overlap(self):
        p = pt(1, 1, rd(A, -50, channel=1, band="2.4 GHz"), rd(B, -52, channel=1, band="6 GHz"))
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.OVERLAP, level_dbm=-80), p), 0)

    def test_empty_point_is_a_real_not_heard_value(self):
        empty = pt(1, 1)
        for kind in (hm.STRONGEST, hm.SECOND):
            self.assertEqual(hm.point_value(hm.LayerSpec(kind), empty), NOT_HEARD_DBM)
        for kind in (hm.AP_COUNT, hm.OVERLAP):
            self.assertEqual(hm.point_value(hm.LayerSpec(kind), empty), 0)

    def test_failing_is_below_the_level_and_only_for_signal_layers(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        self.assertTrue(hm.failing(spec, -68.0))
        self.assertFalse(hm.failing(spec, -67.0))
        self.assertTrue(hm.failing(spec, NOT_HEARD_DBM))
        self.assertFalse(hm.failing(hm.LayerSpec(hm.AP_COUNT), 0.0))

    def test_choices_list_networks_and_aps_seen(self):
        points = [self.p, pt(2, 2, rd(A, -60, "Corp", 36), rd("02:00:00:00:0e:01", -70, "Zed", 1))]
        self.assertEqual(hm.networks(points), ["Corp", "Guest", "Other", "Zed"])
        bssids = [b for b, _s, _c in hm.access_points(points)]
        self.assertEqual(len(bssids), len(set(bssids)))
        self.assertIn(A, bssids)

    def test_legend_has_units(self):
        self.assertEqual(hm.legend(hm.LayerSpec(hm.STRONGEST))[2], "dBm")
        self.assertEqual(hm.legend(hm.LayerSpec(hm.AP_COUNT))[2], "APs")
        self.assertEqual(hm.legend(hm.LayerSpec(hm.OVERLAP))[2], "APs")
        self.assertTrue(math.isfinite(hm.legend(hm.LayerSpec(hm.AP))[0]))


if __name__ == "__main__":
    unittest.main()
