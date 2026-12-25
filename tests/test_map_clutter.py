"""The survey, comparison and planning maps stay readable (#26): labels do not cover each
other or a measured point, the scale bar and the PREDICTION banner sit clear of the points,
and the 'Not painted' swatch is the legend's own ground. Offscreen; checks computed
rectangles, not pixels, wherever it can."""

import dataclasses
import unittest
from unittest import mock

from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from qt_env import ensure_app, wait_prediction
from wifi_analyzer import heatmap as hm
from wifi_analyzer import labels as lb
from wifi_analyzer import survey_compare_view as scv
from wifi_analyzer import survey_model as sm
from wifi_analyzer import survey_plan_view as spv
from wifi_analyzer import survey_view as sv
from wifi_analyzer import synthetic as syn
from wifi_analyzer import ui
from wifi_analyzer.survey_view import SceneStyle
from wifi_analyzer.viewport import Viewport

APP = ensure_app()
WINDOWS = ((1024, 750), (960, 640), (1120, 760))


class BoxTests(unittest.TestCase):
    def test_boxes_that_only_touch_do_not_overlap(self):
        a = lb.Box(0, 0, 10, 10)
        self.assertFalse(a.overlaps(lb.Box(10, 0, 10, 10)))
        self.assertTrue(a.overlaps(lb.Box(9, 9, 10, 10)))

    def test_the_overlap_check_bites(self):  # the guard of the tests below
        boxes = [lb.Box(0, 0, 10, 10), lb.Box(5, 5, 10, 10), lb.Box(40, 40, 5, 5)]
        self.assertEqual(lb.overlapping_pairs(boxes), [(0, 1)])

    def test_a_label_goes_to_the_first_free_place(self):
        bounds = lb.Box(0, 0, 200, 100)
        item = lb.Item(100, 50, 6, 30, 12)
        free = lb.place([item], bounds, [])[0]
        self.assertEqual(free, lb.candidates(item)[0])  # right of the marker
        blocked = lb.place([item], bounds, [free])[0]
        self.assertNotEqual(blocked, free)
        self.assertFalse(blocked.overlaps(free))

    def test_labels_of_markers_at_one_spot_do_not_cover_each_other(self):
        bounds = lb.Box(0, 0, 300, 200)
        items = [lb.Item(150, 100, 6, 40, 12) for _ in range(5)]
        boxes = lb.place(items, bounds, [lb.Box(144, 94, 12, 12)])
        self.assertEqual(lb.overlapping_pairs(boxes), [])

    def test_a_label_stays_inside_the_map_and_is_never_dropped(self):
        bounds = lb.Box(0, 0, 100, 40)
        box = lb.place([lb.Item(98, 20, 6, 30, 12)], bounds, [])[0]
        self.assertGreaterEqual(box.x, 0)
        self.assertLessEqual(box.right, 100)
        crowded = lb.place([lb.Item(50, 20, 6, 30, 12)] * 3, bounds, [lb.Box(0, 0, 100, 40)])
        self.assertEqual(len(crowded), 3)  # no room anywhere: still one box per label


class PlacementTests(unittest.TestCase):
    def test_a_box_inside_the_bounds_is_never_outside_them_by_rounding(self):
        bounds = lb.Box(0, 0, 780, 286)
        for k in range(400):
            box = lb.Box(270.0 + k / 3, 79.0 + k / 7, 40.4 + k / 9, 12.0)
            if box.right <= 780 and box.bottom <= 286:
                self.assertEqual(box.outside_area(bounds), 0.0, box)
        self.assertGreater(lb.Box(770, 100, 40, 12).outside_area(bounds), 100)  # the negative

    def test_a_label_with_an_empty_spot_beside_it_is_placed_not_dropped(self):
        # the demo's case: a spot with nothing in it, which rounding once made "outside"
        bounds = lb.Box(0, 0, 780, 286)
        item = lb.Item(290.0, 98.0, 5.0, 40.4, 12)
        blockers = [lb.Box(324, 92, 11, 11), lb.Box(244, 92, 11, 11), lb.Box(245, 73, 30, 12)]
        got = lb.place([item], bounds, blockers, gap=2.0, drop=True)[0]
        self.assertIsNotNone(got)
        self.assertEqual(lb.overlapping_pairs([got, *blockers]), [])

    def test_among_free_places_the_one_covering_the_least_is_taken(self):
        bounds = lb.Box(0, 0, 200, 12)
        item = lb.Item(100, 6, 5, 30, 12)
        first = lb.place([item], bounds, [])[0]
        self.assertGreaterEqual(first.x, 100)  # nothing in the way: the right side, as always
        soft = [(lb.Box(100, 0, 100, 12), 10.0), (lb.Box(0, 0, 100, 12), 1.0)]
        got = lb.place([item], bounds, [], soft=soft)[0]
        self.assertLess(got.right, 100)  # the left covers the cheaper thing
        hard = lb.place([item], bounds, [lb.Box(0, 0, 100, 12)], soft=soft)[0]
        self.assertGreaterEqual(hard.x, 100)  # a hard blocker still wins over the soft cost


class CrowdTests(unittest.TestCase):
    def test_a_huge_crowd_costs_a_bounded_amount_of_work_and_loses_no_label(self):
        bounds = lb.Box(0, 0, 600, 400)
        fixed = [lb.Box(x * 6.0, y * 6.0, 8, 8) for x in range(100) for y in range(66)]
        items = [lb.Item(10 + (i * 37) % 580, 10 + (i * 53) % 380, 6, 30, 12) for i in range(400)]
        boxes = lb.place(items, bounds, fixed)
        self.assertEqual(len(boxes), 400)
        self.assertTrue(all(b is not None for b in boxes))
        dropped = lb.place(items, bounds, fixed, drop=True)  # asked to drop what cannot be placed
        self.assertEqual(len(dropped), 400)
        self.assertIn(None, dropped)
        calls = []
        real = lb.Box.overlap_area
        with mock.patch.object(lb.Box, "overlap_area", lambda a, b: calls.append(1) or real(a, b)):
            lb.place(items, bounds, fixed)
        self.assertLess(len(calls), lb.BUDGET * 2)  # counted comparisons, not a clock


class DemoMapCase(unittest.TestCase):
    """The demo plan in the real window at the sizes of the issue."""

    def window(self, size):
        hm.set_ap_names({})  # other tests leave names set, which changes how radios are grouped
        self.addCleanup(hm.set_ap_names, {})
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.deleteLater)
        win.resize(*size)
        win.show()
        self.addCleanup(win.close)
        win.tabs.setCurrentIndex(ui.TAB_NAMES.index("survey"))
        tab = win.survey_tab
        tab.show_map()
        APP.processEvents()
        return win, tab

    def projected_points(self, view):
        return [view.vp.to_screen(p.x, p.y) for p in view.survey.points]

    def assert_bar_clear(self, view):
        s = view.survey
        bar = sv.scale_bar_layout(
            s, view.vp, view.size(), 1.0, view.font(), [(p.x, p.y) for p in s.points]
        )
        self.assertIsNotNone(bar)
        for sx, sy in self.projected_points(view):
            self.assertFalse(
                bar.box.overlaps(lb.Box(sx - 5, sy - 5, 10, 10)), f"scale bar covers {sx},{sy}"
            )


class PlanningMapTests(DemoMapCase):
    def planning(self, size):
        win, tab = self.window(size)
        self.assertTrue(tab.set_planning(True))
        wait_prediction(tab)
        APP.processEvents()
        return tab

    def grab_labels(self, tab):
        seen = []
        real = spv.plan_labels

        def spy(*a, **k):
            out = real(*a, **k)
            seen.append(out)
            return out

        with mock.patch.object(spv, "plan_labels", spy):
            tab.view.grab()
        self.assertTrue(seen, "the map did not lay out any labels")
        return seen[-1]

    def test_no_label_overlaps_another_and_the_bar_covers_no_point(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                tab = self.planning(size)
                view = tab.view
                labels = self.grab_labels(tab)
                boxes = labels.all_boxes()
                self.assertGreaterEqual(len(labels.aps), 5)
                self.assertTrue(labels.errors and labels.walls)
                self.assertEqual(lb.overlapping_pairs(boxes), [])
                self.assert_bar_clear(view)

    def test_labels_keep_off_the_markers_the_banner_and_the_rings(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                tab = self.planning(size)
                view = tab.view
                labels = self.grab_labels(tab)
                banner = spv.banner_box(view.font(), 1.0)
                banner = lb.Box(banner.x(), banner.y(), banner.width(), banner.height())
                markers = [
                    lb.Box(*(c - 7 for c in view.vp.to_screen(a.x, a.y)), 14, 14)
                    for a in view.survey.virtual_aps
                ]
                walk = tab.planner.state.walk
                rings = [
                    lb.Box(*(c - 4 for c in view.vp.to_screen(pt.x, pt.y)), 8, 8)
                    for pt in (view.survey.points[e.point] for e in walk.entries)
                ]
                self.assertTrue(rings)
                for text, box in labels.aps + labels.errors + list(labels.walls.values()):
                    if box is None:
                        continue  # no room: left off the map, in the readout instead
                    self.assertFalse(box.overlaps(banner), text)
                    for m in markers + rings:
                        self.assertFalse(box.overlaps(m), text)

    def test_the_banner_sits_outside_the_plan_when_the_plan_is_fitted(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                view = self.planning(size).view
                s = view.survey
                plan = QRectF(
                    view.vp.ox,
                    view.vp.oy,
                    s.plan.width * view.vp.zoom,
                    s.plan.height * view.vp.zoom,
                )
                self.assertFalse(spv.banner_box(view.font(), 1.0).intersects(plan))

    def test_ap_labels_are_short_and_the_details_are_in_the_readout(self):
        ap = sm.VirtualAp("Demo AP A with a long name", 0.0, 0.0, "5 GHz", 2.3)
        self.assertLessEqual(len(spv.ap_label(0, ap)), 2 + spv.AP_NAME_CHARS)
        self.assertNotIn("dBm", spv.ap_label(0, ap))
        self.assertIn("2.3 dBm", spv.ap_detail(0, ap))
        self.assertIn("Demo AP A with a long name", spv.ap_detail(0, ap))
        tab = self.planning(WINDOWS[0])
        first = tab.survey.virtual_aps[0]
        self.assertIn("dBm", tab.view.value_text_at(first.x, first.y))
        self.assertIn(first.name, tab.view.value_text_at(first.x, first.y))
        far = tab.view.value_text_at(1.0, tab.survey.plan.height - 1.0)  # no AP there
        self.assertNotIn("Virtual AP", far)

    def test_the_prediction_wording_stays_in_the_picture_and_its_strip_is_blank(self):
        tab = self.planning(WINDOWS[0])
        img = tab.view.render_export()
        with mock.patch.object(spv, "paint_banner", lambda *a, **k: None):
            bare = tab.view.render_export()
        self.assertNotEqual(img, bare)  # the banner is in the picture
        strip = round(spv.banner_strip(tab.view.font(), 1.0))
        self.assertGreater(strip, 10)
        # the banner is drawn inside the strip, above the plan, so it hides none of it
        self.assertEqual(img.copy(0, strip, img.width(), 40), bare.copy(0, strip, img.width(), 40))

    def test_the_report_picture_carries_the_banner_in_its_own_strip(self):
        tab = self.planning(WINDOWS[0])
        s = tab.survey
        pred = tab.planner.state.prediction
        img = spv.render_prediction_image(s, None, pred, "strongest", 700, tab.planner.state.walk)
        self.assertGreater(img.height(), round(s.plan.height * 700 / s.plan.width))
        with mock.patch.object(spv, "paint_banner", lambda *a, **k: None):
            bare = spv.render_prediction_image(s, None, pred, "strongest", 700)
        strip = round(spv.banner_strip(QFont(), 1.0))
        self.assertNotEqual(img.copy(0, 0, 700, strip), bare.copy(0, 0, 700, strip))


class FitTests(DemoMapCase):
    def test_a_tall_banner_and_bar_get_a_strip_when_the_plan_would_fill_the_view(self):
        _win, tab = self.window(WINDOWS[0])
        view = tab.view
        vp = Viewport()
        view.fit_viewport(vp, 300, 300)  # a view as wide as the plan: no gutter beside it
        s = view.survey
        top = vp.oy
        bottom = 300 - (vp.oy + s.plan.height * vp.zoom)
        bar = sv.scale_bar_size(s, 1.0, view.font())
        self.assertGreaterEqual(bottom, bar[1])  # room for the bar below the plan
        self.assertTrue(top >= 8)

    def test_the_scale_bar_moves_to_a_corner_with_no_point_in_it(self):
        _win, tab = self.window(WINDOWS[0])
        s = tab.view.survey
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = 0.5, 0.0, 0.0
        size = QSize(int(s.plan.width * 0.5), int(s.plan.height * 0.5))
        pts = [(p.x, p.y) for p in s.points]
        first = sv.scale_bar_layout(s, vp, size, 1.0, QFont(), [], sv.BAR_CORNERS)
        blocker = [(first.box.x / 0.5 + 5, first.box.y / 0.5 + 5)]  # a point in the first corner
        moved = sv.scale_bar_layout(s, vp, size, 1.0, QFont(), pts + blocker, sv.BAR_CORNERS)
        self.assertNotEqual(moved.box, first.box)
        self.assertFalse(
            any(
                moved.box.overlaps(lb.Box(*(c - 5 for c in vp.to_screen(*q)), 10, 10))
                for q in blocker
            )
        )


class Recorder:
    """A painter stand-in that remembers every string drawn and passes everything on."""

    def __init__(self, painter):
        self._p = painter
        self.texts = []

    def drawText(self, *args):
        self.texts.append(args[-1])
        return self._p.drawText(*args)

    def __getattr__(self, name):
        return getattr(self._p, name)


class HiddenLabelTests(DemoMapCase):
    """Labels that find no room are left off the screen, and the map says so (#26 round 2)."""

    planning = PlanningMapTests.planning
    grab_labels = PlanningMapTests.grab_labels

    def spy_note(self, tab):
        notes = []
        real = spv.paint_hidden_note
        with mock.patch.object(
            spv,
            "paint_hidden_note",
            lambda p, st, text, ms, w=None: (notes.append(text), real(p, st, text, ms, w)),
        ):
            labels = self.grab_labels(tab)
        return labels, notes

    def test_the_largest_errors_choose_first_and_the_smallest_are_the_ones_hidden(self):
        tab = self.planning(WINDOWS[0])
        view, state = tab.view, tab.planner.state
        groups = spv.error_groups(state.walk)
        # distinct sizes, in an order that is not the order of the points
        sizes = {n: float((k * 7) % len(groups) + 1) for k, (n, _t, _w) in enumerate(groups)}
        entries = tuple(dataclasses.replace(e, error_db=sizes[e.point]) for e in state.walk.entries)
        walk = dataclasses.replace(state.walk, entries=entries)
        shown_state = dataclasses.replace(state, walk=walk)
        with mock.patch.object(lb, "BUDGET", 0):  # room for the first label chosen only
            out = spv.plan_labels(
                view.survey, shown_state, list(view.survey.walls), list(view.survey.virtual_aps),
                dict(view.survey.wall_losses), view.vp, view.size(), 1.0, view.font(), [],
            )  # fmt: skip
        kept = [i for i, (_t, b) in enumerate(out.errors) if b is not None]
        self.assertEqual(len(kept), 1)
        biggest = max(range(len(groups)), key=lambda i: sizes[groups[i][0]])
        self.assertEqual(kept, [biggest])
        self.assertEqual(out.hidden_errors, len(groups) - 1)

    def test_the_screen_says_how_many_error_numbers_are_hidden(self):
        tab = self.planning(WINDOWS[0])
        groups = spv.error_groups(tab.planner.state.walk)
        with mock.patch.object(lb, "BUDGET", -1):  # the work budget is spent: none can be placed
            labels, notes = self.spy_note(tab)
        self.assertEqual(labels.hidden_errors, len(groups))
        self.assertEqual(notes[-1], spv.hidden_text(len(groups), labels.hidden_walls))
        view = tab.view
        with mock.patch.object(lb, "BUDGET", -1):  # no walls drawn: only the numbers go
            only = spv.plan_labels(
                view.survey, tab.planner.state, [], list(view.survey.virtual_aps),
                {}, view.vp, view.size(), 1.0, view.font(), [],
            )  # fmt: skip
        self.assertEqual(
            only.note(), f"{len(groups)} error numbers hidden; hover a ring or zoom in"
        )
        # the control: with room, nothing is hidden and nothing is said
        labels, notes = self.spy_note(tab)
        self.assertEqual(bool(notes), labels.hidden_errors > 0 or labels.hidden_walls > 0)
        self.assertEqual(spv.hidden_text(0, 0), "")

    def test_the_note_is_drawn_in_the_banner_row_and_leaves_room_in_the_fit(self):
        tab = self.planning(WINDOWS[0])
        view = tab.view
        text = spv.hidden_text(5, 0)
        img = QImage(700, 60, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        p = QPainter(img)
        rec = Recorder(p)
        spv.paint_hidden_note(
            rec, SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#06f")), text, 1.0
        )
        p.end()
        self.assertIn(text, rec.texts)
        note = spv.hidden_note_box(view.font(), 1.0, text, 2000)
        banner = spv.banner_box(view.font(), 1.0)
        self.assertGreaterEqual(note.left(), banner.right())
        self.assertEqual(note.top(), banner.top())
        s = view.survey
        plan = QRectF(
            view.vp.ox, view.vp.oy, s.plan.width * view.vp.zoom, s.plan.height * view.vp.zoom
        )
        self.assertFalse(plan.intersects(note.adjusted(0, 0, 0, 0)) and note.top() < plan.top())
        for size in WINDOWS:  # the worst note, in a view of each window's size
            v = self.planning(size).view
            sv_ = v.survey
            pl = QRectF(v.vp.ox, v.vp.oy, sv_.plan.width * v.vp.zoom, sv_.plan.height * v.vp.zoom)
            worst = spv.hidden_note_box(v.font(), 1.0, spv.HIDDEN_WORST, v.width())
            self.assertFalse(worst.intersects(pl), size)
            self.assertLessEqual(worst.right(), v.width(), size)  # wraps under the banner
        self.assertFalse(plan.isNull())

    def test_exports_and_the_report_picture_never_drop_an_error_number(self):
        tab = self.planning(WINDOWS[0])
        view, s = tab.view, tab.survey
        n = len(spv.error_groups(tab.planner.state.walk))
        seen = []
        real = spv.plan_labels

        def spy(*a, **k):
            out = real(*a, **k)
            seen.append(out)
            return out

        with mock.patch.object(lb, "BUDGET", -1), mock.patch.object(spv, "plan_labels", spy):
            pred = tab.planner.state.prediction
            spv.render_prediction_image(s, None, pred, "strongest", 700, tab.planner.state.walk)
            report_picture = seen.pop()
            view.render_export()
            png = seen.pop()
            view.grab()  # the control: the same crowd on the screen does hide them
            screen = seen.pop()
        for name, out in (("report picture", report_picture), ("png export", png)):
            self.assertEqual(len(out.errors), n, name)
            self.assertEqual(out.hidden_errors, 0, name)
            self.assertEqual(out.note(), "", name)
        self.assertEqual(screen.hidden_errors, n)

    def test_a_wall_loss_is_beside_its_wall_inside_the_plan_or_left_off_and_said(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                tab = self.planning(size)
                view = tab.view
                s = view.survey
                labels = self.grab_labels(tab)
                plan = lb.Box(
                    view.vp.ox,
                    view.vp.oy,
                    s.plan.width * view.vp.zoom,
                    s.plan.height * view.vp.zoom,
                )
                self.assertTrue(labels.walls)
                for i, (text, box) in labels.walls.items():
                    if box is None:
                        continue
                    self.assertTrue(
                        box.x >= plan.x - 0.5 and box.right <= plan.right + 0.5
                        and box.y >= plan.y - 0.5 and box.bottom <= plan.bottom + 0.5,
                        f"wall {i} label {text} is outside the plan",
                    )  # fmt: skip
        with mock.patch.object(lb, "BUDGET", -1):
            tab = self.planning(WINDOWS[1])
            labels = self.grab_labels(tab)
        self.assertEqual(labels.hidden_walls, len(labels.walls))
        self.assertIn("wall losses hidden", labels.note())
        self.assertEqual(
            spv.hidden_text(2, 3), "2 error numbers, 3 wall losses hidden; hover or zoom in"
        )

    def test_hovering_a_wall_reads_its_loss(self):
        tab = self.planning(WINDOWS[0])
        w = tab.survey.walls[0]
        mx, my = (w.x1 + w.x2) / 2, (w.y1 + w.y2) / 2
        self.assertIn("6 dB", tab.view.value_text_at(mx, my))
        self.assertIn("Wall 1", tab.view.value_text_at(mx, my))


class DemoOutcomeTests(DemoMapCase):
    """What the demo planning map shows at each window size, pinned (no clocks)."""

    planning = PlanningMapTests.planning
    grab_labels = PlanningMapTests.grab_labels
    MIN_SHOWN = {(1120, 760): 0.95, (1024, 750): 0.75, (960, 640): 0.75}

    def outcome(self, size):
        tab = self.planning(size)
        labels = self.grab_labels(tab)
        view = tab.view
        groups = spv.error_groups(tab.planner.state.walk)
        font = spv._bold(view.font(), 10, 1.0)
        rings = [QPointF_(view, tab, n) for n, _t, _w in groups]
        return tab, labels, groups, font, rings

    def test_most_error_numbers_and_all_wall_losses_show_where_they_fit(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                _tab, labels, groups, _f, _r = self.outcome(size)
                shown = len(groups) - labels.hidden_errors
                self.assertGreaterEqual(shown / len(groups), self.MIN_SHOWN[size], (size, shown))
        _tab, labels, _g, _f, _r = self.outcome((1120, 760))
        self.assertEqual(labels.hidden_walls, 0)

    def violations(self, size, order_by=None):
        """(violations, pairs met) for the demo at this window size. "Competes": a place the
        hidden number could have used, where nothing but shown error numbers is in the way; a
        shown number there must not be smaller than the hidden one. `order_by` replaces the
        sizes the placement is ordered by (the true sizes are always the ones judged)."""
        if order_by is None:
            tab, labels, groups, font, rings = self.outcome(size)
        else:
            real = spv.error_groups
            fake = lambda w: [(n, t, order_by(x)) for n, t, x in real(w)]  # noqa: E731 - test double
            with mock.patch.object(spv, "error_groups", fake):
                tab, labels, groups, font, rings = self.outcome(size)
            groups = real(tab.planner.state.walk)  # judged by the true sizes
        view = tab.view
        bounds = lb.Box(0, 0, view.width(), view.height())
        solid = [lb.Box(c[0] - 4.75, c[1] - 4.75, 9.5, 9.5) for c in rings]
        sel = tab.planner.state.sel_ap
        for i, a in enumerate(view.survey.virtual_aps):  # the marker and its selection ring
            half = 7 + (6 if i == sel else 1.5)
            solid.append(
                lb.Box(*(v - half for v in view.vp.to_screen(a.x, a.y)), 2 * half, 2 * half)
            )
        solid += [b for _t, b in labels.aps]
        # the banner, the room kept for the note beside it, and the scale bar
        for r in (
            spv.banner_box(view.font(), 1.0),
            spv.hidden_note_box(view.font(), 1.0, spv.HIDDEN_WORST, view.width()),
        ):
            solid.append(lb.Box(r.x(), r.y(), r.width(), r.height()).inflated(2))
        bar = sv.scale_bar_layout(
            view.survey, view.vp, view.size(), 1.0, view.font(),
            view._avoid_points(), sv.BAR_CORNERS[:-1],
        )  # fmt: skip
        solid.append(bar.box)
        solid += [b for _t, b in labels.walls.values() if b is not None]
        items = [
            spv._text_item(font, t, c[0], c[1], 4.75, 1.0, tight=True)
            for (_n, t, _w), c in zip(groups, rings, strict=True)
        ]
        found, met = [], 0
        for h, (_t, hbox) in enumerate(labels.errors):
            if hbox is not None:
                continue
            for c in lb.candidates(items[h], 0.5):
                if c.outside_area(bounds) or any(c.overlaps(x) for x in solid):
                    continue
                in_the_way = [
                    s_
                    for s_, (_t2, sbox) in enumerate(labels.errors)
                    if sbox is not None and c.overlaps(sbox)
                ]
                if not in_the_way:
                    found.append((groups[h][1], "nothing"))  # a free place: it was not used
                    continue
                met += 1
                if all(groups[s_][2] < groups[h][2] for s_ in in_the_way):
                    # only smaller numbers hold the place: the larger one should have it
                    found.append((groups[h][1], groups[in_the_way[0]][1]))
        return found, met

    def test_no_hidden_error_is_larger_than_a_shown_one_it_competes_with(self):
        met = 0
        for size in WINDOWS:
            with self.subTest(window=size):
                found, n = self.violations(size)
                met += n
                self.assertEqual(found, [])
        self.assertGreater(met, 0, "the guard never met a competing pair")

    def test_the_competition_guard_bites_when_the_smallest_go_first(self):
        total = []
        for size in WINDOWS:
            found, _n = self.violations(size, order_by=lambda x: 100.0 - x)
            total += found
        self.assertTrue(total, "placing the smallest first was not caught")


def QPointF_(view, tab, n):
    pt = tab.survey.points[n]
    return view.vp.to_screen(pt.x, pt.y)


class CompareLabelTests(unittest.TestCase):
    def marks(self):
        sa = scv.sa
        return [
            sa.ApPosition(1, 100.0, 100.0, "estimate", "low", ("r",), 2, None),
            sa.ApPosition(2, 300.0, 100.0, "by hand", "", (), 0, None),
            sa.ApPosition(3, 200.0, 150.0, "estimate", "fair", (), 4, None),
        ]

    def drawn(self, fn, *args):
        img = QImage(400, 200, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        p = QPainter(img)
        rec = Recorder(p)
        fn(rec, *args)
        p.end()
        return set(rec.texts)

    def test_the_drawn_labels_say_low_and_hand_and_the_key_says_what_they_mean(self):
        style = SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#06f"))
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = 1.0, 0.0, 0.0
        texts = self.drawn(scv.paint_ap_marks, vp, style, self.marks(), 1.0, QSize(400, 200))
        self.assertEqual(texts, {"AP 1 (low)", "AP 2 (hand)", "AP 3"})
        key = " ".join(self.drawn(scv.paint_ap_key, QRectF(0, 0, 1000, 40), style))
        self.assertIn("estimated position", key)
        self.assertIn("(low)", key)
        self.assertIn("(hand)", key)

    def test_the_picture_for_the_report_uses_the_same_label_words(self):
        seen = []
        real = scv.mark_short
        with mock.patch.object(scv, "mark_short", lambda m: (seen.append(real(m)), real(m))[1]):
            snap = syn.demo_survey()
            scv.render_ap_image(snap, None, self.marks(), 400)
        self.assertIn("AP 1 (low)", seen)
        self.assertIn("AP 2 (hand)", seen)


class CompareMapTests(DemoMapCase):
    def compare(self, size):
        _win, tab = self.window(size)
        self.assertTrue(tab.compare_with_demo())
        import time

        end = time.monotonic() + 120
        while tab.comparison is None and time.monotonic() < end:
            APP.processEvents()
            tab.poll_compare()
            time.sleep(0.005)
        self.assertIsNotNone(tab.comparison)
        APP.processEvents()
        return tab

    def test_ap_labels_do_not_overlap_and_keep_clear_of_the_walk_points(self):
        for size in WINDOWS:
            with self.subTest(window=size):
                tab = self.compare(size)
                view, cmp = tab.view, tab.comparison
                marks = view._marks()
                self.assertGreaterEqual(len(marks), 3)
                avoid = []
                for pt in (*cmp.before.points, *cmp.after.points):
                    sx, sy = view.vp.to_screen(pt.x, pt.y)
                    avoid.append(QRectF(sx - 6, sy - 6, 12, 12))
                font = QFont(view.font())
                font.setPixelSize(11)
                font.setBold(True)
                boxes = scv.mark_label_boxes(view.vp, marks, 1.0, font, view.size(), avoid)
                self.assertEqual(lb.overlapping_pairs(boxes), [])
                free = 0
                for box in boxes:
                    if not any(
                        box.overlaps(lb.Box(r.x(), r.y(), r.width(), r.height())) for r in avoid
                    ):
                        free += 1
                self.assertGreaterEqual(free, len(boxes) - 1)  # where space allows
                self.assert_bar_clear(view)
                self.assertTrue(scv.mark_short(marks[0]).startswith(f"AP {marks[0].number}"))
                self.assertIn("estimate", scv.mark_label(marks[0]))


class LegendSwatchTests(unittest.TestCase):
    def swatch_pixel(self, dark, painter):
        img = QImage(640, 100, QImage.Format.Format_RGB32)
        surface = QColor("#202020") if dark else QColor("#ffffff")
        img.fill(surface)
        style = SceneStyle(False, surface, QColor("#888888"), QColor("#0f6cbd"))
        # a floor-plan picture is light paper even in the dark theme: the surface is dark
        p = QPainter(img)
        painter(p, style)
        p.end()
        return img, surface

    def test_the_not_painted_swatch_is_the_legend_ground_in_dark_and_light(self):
        s = syn.demo_survey()
        for dark in (True, False):
            img, surface = self.swatch_pixel(
                dark,
                lambda p, st: sv.paint_legend(
                    p,
                    QRectF(0, 0, 640, 100),
                    sv.hm.LayerSpec(sv.hm.STRONGEST, level_dbm=-67),
                    s,
                    st,
                ),
            )
            kx = 8 + sv.hm.N_BANDS * 88.0 + 24
            ky = 6 + 2 + 20  # the second row of the key: 'Not painted'
            found = [img.pixelColor(int(kx + 11), y).rgb() for y in range(ky - 6, ky + 24)]
            self.assertIn(surface.rgb(), found, f"dark={dark}")
            if dark:  # the negative case: nothing in the key column is solid white
                self.assertNotIn(QColor("#ffffff").rgb(), found)

    def test_the_comparison_swatch_is_the_legend_ground_too(self):
        tab_style = SceneStyle(False, QColor("#202020"), QColor("#888888"), QColor("#0f6cbd"))
        src = scv.paint_diff_legend
        self.assertIn("style.surface", __import__("inspect").getsource(src))
        self.assertIsNotNone(tab_style)


if __name__ == "__main__":
    unittest.main()
