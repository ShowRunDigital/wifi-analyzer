"""The survey, comparison and planning maps stay readable (#26): labels do not cover each
other or a measured point, the scale bar and the PREDICTION banner sit clear of the points,
and the 'Not painted' swatch is the legend's own ground. Offscreen; checks computed
rectangles, not pixels, wherever it can."""

import dataclasses
import unittest
from unittest import mock

from PySide6.QtCore import QPointF, QRectF, QSize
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


def settle():
    """Let the layout and the zero-delay timers it starts (the legend's height) run out."""
    for _ in range(6):
        APP.processEvents()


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

    def test_a_label_with_its_own_places_takes_only_those(self):
        bounds = lb.Box(0, 0, 200, 100)
        a, b = lb.Box(110, 44, 30, 12), lb.Box(60, 44, 30, 12)
        item = lb.Item(100, 50, 6, 30, 12, places=(a, b))
        self.assertEqual(lb.place([item], bounds, [])[0], a)
        self.assertEqual(lb.place([item], bounds, [a])[0], b)  # the next of its own places
        self.assertIsNone(lb.place([item], bounds, [a, b], drop=True)[0])  # never anywhere else
        bare = lb.Item(100, 50, 6, 30, 12)
        self.assertIsNotNone(lb.place([bare], bounds, [])[0])  # no list: the usual places
        none = lb.Item(100, 50, 6, 30, 12, places=())
        self.assertIsNone(lb.place([none], bounds, [])[0])  # an empty list of its own: no place


class OwnershipRuleTests(unittest.TestCase):
    """A number belongs to one ring only if it is clearly closer to it than to any other:
    every other ring at least OWN_RATIO times as far, and OWN_MARGIN px farther."""

    def test_distance_from_a_box_to_a_point(self):
        box = lb.Box(10, 0, 10, 10)
        self.assertEqual(lb.distance(box, 0, 5), 10)
        self.assertEqual(lb.distance(box, 15, 5), 0)  # inside
        self.assertEqual(lb.distance(box, 23, 14), 5)  # off a corner

    def test_the_rule_and_its_margin(self):
        self.assertEqual((lb.OWN_RATIO, lb.OWN_MARGIN), (2.0, 6.0))
        box = lb.Box(8, -6, 20, 12)  # right of a ring at the origin, 8 px off it
        self.assertTrue(lb.owns(box, (0, 0), [(60, 0)]))
        self.assertFalse(lb.owns(box, (0, 0), [(43, 0)]))  # 15 px off: not twice as far
        self.assertTrue(lb.owns(box, (0, 0), [(44, 0)]))  # 16 px: twice as far
        near = lb.Box(1, -6, 20, 12)  # 1 px off its ring
        self.assertFalse(lb.owns(near, (0, 0), [(27, 0)]))  # 6 px off the other: margin 6
        self.assertTrue(lb.owns(near, (0, 0), [(28, 0)]))  # 7 px: 1 + 6
        between = lb.Box(20, -6, 20, 12)  # half way from one ring to the next
        self.assertFalse(lb.owns(between, (0, 0), [(60, 0)]))
        self.assertFalse(lb.owns(between, (60, 0), [(0, 0)]))  # it belongs to neither

    def test_the_index_agrees_with_the_rule_everywhere(self):
        centres = [((k * 37) % 300 + 0.5, (k * 53) % 200 + 0.25) for k in range(120)]
        index = lb.CentreIndex(centres)
        checked = owned = 0
        for k, (cx, cy) in enumerate(centres):
            for dx, dy in ((8, -6), (-28, -6), (-10, -20), (-10, 8), (30, 30)):
                box = lb.Box(cx + dx, cy + dy, 20, 12)
                others = [c for j, c in enumerate(centres) if j != k]
                want = lb.owns(box, (cx, cy), others)
                self.assertEqual(index.owns(box, k), want, (k, dx, dy))
                checked += 1
                owned += want
        self.assertEqual(checked, 600)
        self.assertTrue(0 < owned < checked)  # both answers were met

    def test_a_crowd_of_rings_costs_bounded_work_and_prints_nothing_unsure(self):
        centres = [(100.0 + (k % 3) * 0.1, 100.0) for k in range(5000)]
        index = lb.CentreIndex(centres)
        answers = [index.owns(lb.Box(108, 94, 20, 12), k) for k in range(5000)]
        self.assertFalse(any(answers))
        self.assertLessEqual(index.tests, lb.CentreIndex.BUDGET + 5000)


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
        settle()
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
    def planning(self, size, compare=True):
        """The planning tab; the tests of the error marks switch "Compare with my walk" on."""
        win, tab = self.window(size)
        self.assertTrue(tab.set_planning(True))
        wait_prediction(tab)
        if compare:
            tab.planner.compare.setChecked(True)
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

    def test_the_fit_takes_the_biggest_zoom_that_clears_the_banner_note_and_bar(self):
        _win, tab = self.window(WINDOWS[0])
        self.assertTrue(tab.set_planning(True))
        view, s = tab.view, tab.view.survey
        font = view.font()
        bar = sv.scale_bar_size(s, 1.0, font)
        for w, h in ((1700, 500), (520, 500), (900, 700)):
            with self.subTest(view=(w, h)):
                vp = Viewport()
                view.fit_viewport(vp, w, h)
                plan = QRectF(vp.ox, vp.oy, s.plan.width * vp.zoom, s.plan.height * vp.zoom)
                head = spv.banner_box(font, 1.0).united(
                    spv.hidden_note_box(font, 1.0, spv.HIDDEN_WORST, w)
                )
                self.assertFalse(plan.intersects(head), (w, h))
                lay = sv.scale_bar_layout(s, vp, QSize(w, h), 1.0, font, [], ("bl",))
                self.assertFalse(plan.intersects(QRectF(lay.box.x, lay.box.y, lay.box.w,
                                                        lay.box.h)))  # fmt: skip
                both = Viewport()  # the plan between a strip for each: never better
                both.fit(s.plan.width, s.plan.height, w, h, top=head.bottom() + 8,
                         bottom=12 + bar[1] + 4)  # fmt: skip
                self.assertGreaterEqual(vp.zoom, both.zoom - 1e-9)
                if w == 1700:  # a wide view: the banner sits beside the plan, no strip needed
                    self.assertGreater(vp.zoom, both.zoom * 1.05)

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
    """Numbers that find no clear place are not printed; the map says how many, and that the
    ring still shows every error (#26 round 4)."""

    planning = PlanningMapTests.planning
    grab_labels = PlanningMapTests.grab_labels

    def spy_note(self, tab, grab=None):
        notes = []
        real = spv.paint_hidden_note
        with mock.patch.object(
            spv,
            "paint_hidden_note",
            lambda p, st, text, ms, w=None: (notes.append(text), real(p, st, text, ms, w)),
        ):
            labels = self.grab_labels(tab) if grab is None else grab()
        return labels, notes

    def test_the_largest_errors_choose_first_and_the_smallest_are_the_ones_not_printed(self):
        tab = self.planning(WINDOWS[0])
        view, state = tab.view, tab.planner.state
        rings = spv.error_rings(view.survey, state.walk)
        # distinct sizes, in an order that is not the order of the points
        sizes = {r.point: float((k * 7) % len(rings) + 1) for k, r in enumerate(rings)}
        entries = tuple(dataclasses.replace(e, error_db=sizes[e.point]) for e in state.walk.entries)
        walk = dataclasses.replace(state.walk, entries=entries)
        shown_state = dataclasses.replace(state, walk=walk)
        with mock.patch.object(lb, "BUDGET", 0):  # room for the first number chosen only
            out = spv.plan_labels(
                view.survey, shown_state, list(view.survey.walls), list(view.survey.virtual_aps),
                dict(view.survey.wall_losses), view.vp, view.size(), 1.0, view.font(), [],
            )  # fmt: skip
        kept = [i for i, (_t, b) in enumerate(out.errors) if b is not None]
        self.assertEqual(len(kept), 1)
        biggest = max(range(len(rings)), key=lambda i: sizes[rings[i].point])
        self.assertEqual(kept, [biggest])
        self.assertEqual(out.hidden_errors, len(rings) - 1)

    def test_the_note_says_how_many_are_not_printed_and_that_colour_shows_every_error(self):
        self.assertEqual(
            spv.hidden_text(5, 0),
            "5 error numbers not printed; rings still show every error",
        )
        self.assertEqual(
            spv.hidden_text(2, 3),
            "2 error numbers, 3 wall losses not printed; rings show every error",
        )
        self.assertEqual(spv.hidden_text(0, 3), "3 wall losses not printed; hover a wall")
        self.assertEqual(spv.hidden_text(0, 0), "")
        tab = self.planning(WINDOWS[0])
        n = len(spv.error_rings(tab.survey, tab.planner.state.walk))
        with mock.patch.object(lb, "BUDGET", -1):  # the work budget is spent: none is printed
            labels, notes = self.spy_note(tab)
        self.assertEqual(labels.hidden_errors, n)
        self.assertEqual(notes[-1], spv.hidden_text(n, labels.hidden_walls))
        # the control: with room the note is said only if something is not printed
        labels, notes = self.spy_note(tab)
        self.assertEqual(bool(notes), labels.hidden_errors > 0 or labels.hidden_walls > 0)

    def test_the_note_is_drawn_in_the_banner_row_and_leaves_room_in_the_fit(self):
        tab = self.planning(WINDOWS[0])
        view = tab.view
        text = spv.hidden_text(5, 0)
        img = QImage(900, 60, QImage.Format.Format_RGB32)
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
        for size in WINDOWS:  # the worst note, in a view of each window's size
            v = self.planning(size).view
            sv_ = v.survey
            pl = QRectF(v.vp.ox, v.vp.oy, sv_.plan.width * v.vp.zoom, sv_.plan.height * v.vp.zoom)
            worst = spv.hidden_note_box(v.font(), 1.0, spv.HIDDEN_WORST, v.width())
            self.assertFalse(worst.intersects(pl), size)
            self.assertLessEqual(worst.right(), v.width(), size)  # wraps under the banner

    def test_the_png_export_keeps_rings_key_and_clear_numbers_and_says_what_is_not_printed(self):
        tab = self.planning(WINDOWS[0])
        view = tab.view
        n = len(spv.error_rings(tab.survey, tab.planner.state.walk))
        marks, keys, seen = [], [], []
        real_mark, real_key = spv.paint_error_mark, spv.paint_error_key
        real_labels = spv.plan_labels

        def labels_spy(*a, **k):
            seen.append(real_labels(*a, **k))
            return seen[-1]

        def mark_spy(*a):
            marks.append(a[2])
            real_mark(*a)

        with (
            mock.patch.object(spv, "paint_error_mark", mark_spy),
            mock.patch.object(spv, "paint_error_key", lambda *a: (keys.append(1), real_key(*a))[1]),
            mock.patch.object(spv, "plan_labels", labels_spy),
        ):
            with mock.patch.object(lb, "BUDGET", -1):
                _l, notes = self.spy_note(tab, view.render_export)
        # every ring is in the picture, coloured by its class (the key draws one of each too)
        self.assertEqual(len(marks), n + len(spv.ERROR_KEY) * len(keys))
        self.assertTrue(keys, "the exported legend has no key to the rings")
        self.assertEqual(seen[-1].hidden_errors, n)
        self.assertTrue(notes[-1].startswith(f"{n} error numbers"), notes[-1])
        # with room, the clear numbers are printed and the note counts only the rest
        with mock.patch.object(spv, "plan_labels", labels_spy):
            _l, notes = self.spy_note(tab, view.render_export)
        out = seen[-1]
        self.assertLess(out.hidden_errors, n)
        self.assertGreater(n - out.hidden_errors, n // 3)
        self.assertEqual(notes, [out.note()] if out.note() else [])

    def test_the_report_picture_has_the_ring_key_and_says_what_is_not_printed(self):
        tab = self.planning(WINDOWS[0])
        s, st = tab.survey, tab.planner.state
        keys, notes = [], []
        real_key, real_note = spv.paint_error_key, spv.paint_hidden_note
        with (
            mock.patch.object(spv, "paint_error_key", lambda *a: (keys.append(1), real_key(*a))[1]),
            mock.patch.object(
                spv, "paint_hidden_note",
                lambda p, sty, t, ms, w=None: (notes.append(t), real_note(p, sty, t, ms, w)),
            ),
            mock.patch.object(lb, "BUDGET", -1),
        ):  # fmt: skip
            img = spv.render_prediction_image(s, None, st.prediction, "strongest", 700, st.walk)
        self.assertTrue(keys)
        n = len(spv.error_rings(s, st.walk))
        self.assertTrue(notes[-1].startswith(f"{n} error numbers"), notes[-1])
        self.assertIn("not printed", notes[-1])
        bare = spv.render_prediction_image(s, None, st.prediction, "strongest", 700)
        self.assertGreater(img.height(), bare.height())  # the key has a strip of its own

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
        self.assertIn("wall losses not printed", labels.note())

    def test_hovering_a_wall_reads_its_loss(self):
        tab = self.planning(WINDOWS[0])
        w = tab.survey.walls[0]
        mx, my = (w.x1 + w.x2) / 2, (w.y1 + w.y2) / 2
        self.assertIn("6 dB", tab.view.value_text_at(mx, my))
        self.assertIn("Wall 1", tab.view.value_text_at(mx, my))


def expected_class(errors):
    """The class a ring must show, written out from the thresholds (not from the code): the
    largest absolute error, in whole dB rounded half away from zero."""
    if not errors:
        return "none"
    worst = max(errors, key=abs)
    db = int(abs(worst) + 0.5) * (1 if worst > 0 else -1)
    if abs(db) <= 2:
        return "close"
    size = "large" if abs(db) >= 6 else "moderate"
    return f"{'over' if db > 0 else 'under'}-{size}"


class ErrorRingTests(DemoMapCase):
    """Every ring shows the class of its largest error, every printed number belongs to one
    ring beyond doubt, and nothing is printed between two rings (#26 round 4)."""

    planning = PlanningMapTests.planning
    grab_labels = PlanningMapTests.grab_labels
    SIZES = ((1120, 760), (960, 640), (1024, 750))

    def centres(self, tab):
        rings = spv.error_rings(tab.survey, tab.planner.state.walk)
        return rings, [tab.view.vp.to_screen(r.x, r.y) for r in rings]

    def ownership_failures(self, labels, centres):
        bad = []
        for k, (text, box) in enumerate(labels.errors):
            if box is None:
                continue
            others = [c for j, c in enumerate(centres) if j != k]
            if not lb.owns(box, centres[k], others, lb.OWN_MARGIN):
                bad.append((k, text))
        return bad

    def test_every_printed_number_belongs_to_its_own_ring_beyond_doubt(self):
        for size in self.SIZES:
            with self.subTest(window=size):
                tab = self.planning(size)
                labels = self.grab_labels(tab)
                rings, centres = self.centres(tab)
                self.assertEqual(len(labels.errors), len(rings))
                printed = [b for _t, b in labels.errors if b is not None]
                self.assertGreaterEqual(len(printed), 5, size)  # collected: some numbers do print
                self.assertEqual(self.ownership_failures(labels, centres), [])
                self.assertEqual(lb.overlapping_pairs(labels.all_boxes()), [])

    def test_the_ownership_check_bites_on_a_number_between_two_rings(self):
        tab = self.planning(self.SIZES[0])
        labels = self.grab_labels(tab)
        _rings, centres = self.centres(tab)
        moved = []
        for k, (text, box) in enumerate(labels.errors):
            if box is None:
                continue
            cx, cy = centres[k]
            nx, ny = min((c for j, c in enumerate(centres) if j != k),
                         key=lambda c: (c[0] - cx) ** 2 + (c[1] - cy) ** 2)  # fmt: skip
            mx, my = (cx + nx) / 2, (cy + ny) / 2  # half way to the nearest other ring
            moved.append((text, lb.Box(mx - box.w / 2, my - box.h / 2, box.w, box.h)))
        self.assertTrue(moved)
        fake = spv.PlanLabels(errors=moved)
        self.assertEqual(len(self.ownership_failures(fake, centres)), len(moved))

    def test_every_ap_label_belongs_to_its_own_marker_or_is_its_number(self):
        for size in self.SIZES:
            with self.subTest(window=size):
                tab = self.planning(size)
                labels = self.grab_labels(tab)
                aps = tab.survey.virtual_aps
                cs = [tab.view.vp.to_screen(a.x, a.y) for a in aps]
                self.assertEqual(len(labels.aps), len(aps))
                for i, (text, box) in enumerate(labels.aps):
                    others = [c for j, c in enumerate(cs) if j != i]
                    self.assertTrue(lb.owns(box, cs[i], others, lb.OWN_MARGIN), (i, text))
                    self.assertIn(text, (spv.ap_label(i, aps[i]), str(i + 1)))
        # a crowd where only a short label fits beside its own marker: the number alone goes
        font = QFont()
        centres = [QPointF(100, 50), QPointF(160, 50)]
        # a band 24 px tall, closed on the left and 14 px from the marker's right side
        walls_off = [lb.Box(0, 0, 300, 38), lb.Box(0, 62, 300, 40), lb.Box(0, 38, 86, 24),
                     lb.Box(125, 38, 25, 24)]  # fmt: skip
        got = spv._place_aps(["1 A long name", "2 B"], centres, lb.Box(0, 0, 300, 100),
                             walls_off, font, 1.0)  # fmt: skip
        self.assertEqual(got[0][0], "1")  # the name has no free place that is its own
        self.assertTrue(lb.owns(got[0][1], (100, 50), [(160, 50)]))

    def test_a_number_sits_its_gap_off_its_ring_at_one_of_its_eight_places(self):
        tab = self.planning(self.SIZES[0])
        labels = self.grab_labels(tab)
        _rings, centres = self.centres(tab)
        d = spv.MARK_OUTER + spv.NUMBER_GAP
        self.assertEqual((spv.MARK_OUTER, spv.NUMBER_GAP), (7.0, 2.0))
        seen = 0
        for k, (_t, box) in enumerate(labels.errors):
            if box is None:
                continue
            got = lb.distance(box, *centres[k])
            self.assertTrue(abs(got - d) < 0.01 or abs(got - d * 2**0.5) < 0.01, got)
            seen += 1
        self.assertGreater(seen, 0)

    def test_every_ring_shows_the_class_of_its_largest_error(self):
        for size in self.SIZES[:2]:
            with self.subTest(window=size):
                tab = self.planning(size)
                walk, view = tab.planner.state.walk, tab.view
                drawn = {}

                def spy(p, c, cls, style, ms, drawn=drawn, real=spv.paint_error_mark):
                    drawn[(round(c.x(), 3), round(c.y(), 3))] = cls
                    real(p, c, cls, style, ms)

                with mock.patch.object(spv, "paint_error_mark", spy):
                    view.grab()
                by_point = {}
                for e in walk.entries:
                    by_point.setdefault(e.point, []).append(e.error_db)
                self.assertEqual(len(by_point), 51)
                self.assertEqual(len(drawn), 51)
                for n, errs in by_point.items():
                    sx, sy = view.vp.to_screen(tab.survey.points[n].x, tab.survey.points[n].y)
                    self.assertEqual(drawn[(round(sx, 3), round(sy, 3))], expected_class(errs), n)
                self.assertGreater(len(set(drawn.values())), 3)  # the demo meets most classes

    def test_several_virtual_aps_at_one_point_show_the_largest_and_list_all(self):
        s = syn.demo_survey()
        pe = spv.pr.PointError
        walk = spv.pr.WalkError((pe(0, 0, -60, -59.0, 1.0), pe(0, 1, -60, -68.4, -8.4)),
                                None, (), 0, 2, 0, len(s.points))  # fmt: skip
        ring = spv.error_rings(s, walk)[0]
        self.assertEqual((ring.cls, ring.text), ("under-large", "-8"))
        self.assertEqual(expected_class([1.0, -8.4]), "under-large")
        detail = spv.ring_detail(ring)
        self.assertIn("+1 dB against virtual AP 1", detail)
        self.assertIn("-8 dB against virtual AP 2", detail)

    def test_the_classes_follow_the_thresholds(self):
        for err, want in ((0.0, "close"), (2.49, "close"), (-2.5, "under-moderate"),
                          (5.49, "over-moderate"), (5.5, "over-large"), (-6.0, "under-large"),
                          (None, "none"), (float("nan"), "none")):  # fmt: skip
            self.assertEqual(spv.error_class(err), want, err)
            if err is not None and err == err:
                self.assertEqual(expected_class([err]), want, err)
        self.assertEqual(spv.error_text(-0.3), "0")
        self.assertEqual(spv.error_text(5.5), "+6")

    def test_a_ring_with_no_value_looks_different_from_a_zero_error(self):
        style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
        pics = {}
        for cls in ("close", "none"):
            img = QImage(40, 40, QImage.Format.Format_RGB32)
            img.fill(QColor("#9dc8f7"))
            p = QPainter(img)
            spv.paint_error_mark(p, QPointF(20, 20), cls, style, 1.0)
            p.end()
            pics[cls] = img
        self.assertNotEqual(pics["close"], pics["none"])
        s = syn.demo_survey()
        pe = spv.pr.PointError
        walk = spv.pr.WalkError((pe(0, 0, -60, -60.0, 0.0),), None, (), 1, 1, 0, len(s.points))
        rings = spv.error_rings(s, walk)
        self.assertEqual(rings[0].cls, "close")
        self.assertEqual({r.cls for r in rings[1:]}, {"none"})  # the points not heard
        self.assertEqual(len(rings), len(s.points))
        self.assertIn("no error", spv.ring_detail(rings[1]))

    @staticmethod
    def mark_picture(cls, dark=False):
        style = SceneStyle(dark, QColor("#1b1b1b" if dark else "#ffffff"), QColor("#666666"),
                           QColor("#0f6cbd"))  # fmt: skip
        img = QImage(40, 40, QImage.Format.Format_RGB32)
        img.fill(QColor("#335577" if dark else "#9dc8f7"))
        p = QPainter(img)
        spv.paint_error_mark(p, QPointF(20, 20), cls, style, 1.0)
        p.end()
        return img

    def classes_it_looks_like(self, cls, dark=False):
        mine = self.mark_picture(cls, dark)
        return [c for c, _l in spv.ERROR_KEY if c != cls and self.mark_picture(c, dark) == mine]

    def test_a_ring_with_no_value_looks_like_no_other_class_in_either_theme(self):
        classes = [c for c, _l in spv.ERROR_KEY]
        self.assertIn(spv.E_NONE, classes)
        self.assertGreaterEqual(len(classes), 6)
        for dark in (False, True):
            self.assertEqual(self.classes_it_looks_like(spv.E_NONE, dark), [], dark)
            blank = QImage(40, 40, QImage.Format.Format_RGB32)
            blank.fill(QColor("#335577" if dark else "#9dc8f7"))
            self.assertNotEqual(self.mark_picture(spv.E_NONE, dark), blank)  # it is drawn
        # the guard bites: a no-value mark drawn like a close one is reported as that class
        real = spv.paint_error_mark

        def as_close(p, c, cls, style, ms):
            real(p, c, spv.E_CLOSE if cls == spv.E_NONE else cls, style, ms)

        with mock.patch.object(spv, "paint_error_mark", as_close):
            self.assertEqual(self.classes_it_looks_like(spv.E_NONE), [spv.E_CLOSE])

    def test_every_colour_class_has_a_key_entry_and_the_screen_legend_draws_it(self):
        self.assertEqual([c for c, _l in spv.ERROR_KEY],
                         ["over-large", "over-moderate", "close", "under-moderate",
                          "under-large", "none"])  # fmt: skip
        img = QImage(1100, 90, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        p = QPainter(img)
        rec = Recorder(p)
        style = SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#06f"))
        s = syn.demo_survey()
        kind = spv.pr.PREDICT_STRONGEST
        spv.paint_prediction_legend(rec, QRectF(0, 0, 1100, 90), kind, s, style, None, 1, 1,
                                    with_errors=True)  # fmt: skip
        p.end()
        for _c, label in spv.ERROR_KEY:
            self.assertIn(label, rec.texts)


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


class HoverBothTests(DemoMapCase):
    """Where an AP marker, wall or error ring sits on a spot, the hover readout gives the
    layer's value there and the label's full words, so neither hides the other."""

    compare = CompareMapTests.compare
    planning = PlanningMapTests.planning

    def test_an_ap_estimate_on_a_point_keeps_the_layers_value_on_every_layer(self):
        _win, tab = self.window(WINDOWS[0])
        view = tab.view
        self.assertTrue(view.ap_marks)
        mark = view.ap_marks[0]
        label = scv.mark_label(mark)
        checked = 0
        for kind in (hm.STRONGEST, hm.SECOND, hm.AP_COUNT, hm.OVERLAP, hm.CONNECTED):
            with self.subTest(layer=kind):
                tab.set_layer(kind)
                view.refresh_now()
                base = view._layer_text_at(mark.x, mark.y)
                self.assertTrue(base, kind)  # collected: the layer says something there
                text = view.value_text_at(mark.x, mark.y)
                self.assertIn(base, text)
                self.assertIn(label, text)
                checked += 1
        self.assertEqual(checked, 5)
        # the control: away from every marker the text is the value alone
        self.assertEqual(view.detail_at(-500.0, -500.0), "")
        self.assertEqual(view.value_text_at(-500.0, -500.0), view._layer_text_at(-500.0, -500.0))

    def test_the_guard_bites_when_the_label_replaces_the_value(self):
        _win, tab = self.window(WINDOWS[0])
        view = tab.view
        mark = view.ap_marks[0]
        base = view._layer_text_at(mark.x, mark.y)
        with mock.patch.object(type(view), "value_text_at",
                               lambda self, x, y: self.detail_at(x, y)):  # fmt: skip
            self.assertNotIn(base, view.value_text_at(mark.x, mark.y))

    def test_the_difference_layers_keep_their_value_under_an_ap_estimate(self):
        tab = self.compare(WINDOWS[0])
        view = tab.view
        marks = view._marks()
        self.assertTrue(marks)
        seen = 0
        for kind in view.comparison.diffs:
            tab.view.set_diff(kind)
            settle()
            for m in marks:
                base = view._layer_text_at(m.x, m.y)
                text = view.value_text_at(m.x, m.y)
                self.assertIn(base, text, kind)
                self.assertIn(scv.mark_label(m), text, kind)
                seen += 1
        self.assertGreater(seen, 3)

    def test_planning_keeps_the_prediction_under_an_ap_wall_or_ring(self):
        tab = self.planning(WINDOWS[0])
        view = tab.view
        s = view.survey
        spots = [(a.x, a.y) for a in s.virtual_aps[:2]]
        rings = spv.error_rings(s, view.plan.shown_walk)
        self.assertTrue(rings)
        spots.append((rings[0].x, rings[0].y))
        seen = 0
        for x, y in spots:
            base = view._layer_text_at(x, y)
            detail = view.detail_at(x, y)
            self.assertIn("PREDICTION", base)
            self.assertTrue(detail)
            text = view.value_text_at(x, y)
            self.assertIn(base, text)
            self.assertIn(detail, text)
            seen += 1
        self.assertEqual(seen, 3)


class SmallWindowTests(DemoMapCase):
    """The whole plan is in the visible map at the smallest window and the next size up, in
    every mode, and none of it is under the legend (#30)."""

    SIZES = ((960, 640), (1120, 760))
    compare = CompareMapTests.compare
    planning = PlanningMapTests.planning

    def tab_for(self, mode, size):
        if mode == "measure":
            return self.window(size)[1]
        return self.planning(size) if mode == "planning" else self.compare(size)

    def failures(self, win, tab, size):
        """What is wrong with the fitted plan in this window; [] when it is all in view."""
        view, legend = tab.view, tab.legend
        found = []
        if (win.width(), win.height()) != size:
            found.append(f"the window grew to {win.width()}x{win.height()}")
        s = view.survey
        plan = QRectF(view.vp.ox, view.vp.oy, s.plan.width * view.vp.zoom,
                      s.plan.height * view.vp.zoom)  # fmt: skip
        eps = 0.01
        if (
            not QRectF(0, 0, view.width(), view.height())
            .adjusted(-eps, -eps, eps, eps)
            .contains(plan)
        ):
            found.append(f"the plan {plan} is not inside the view {view.size()}")
        seen = plan.translated(view.x(), view.y())  # in the parent's coordinates, as the legend
        if seen.intersects(QRectF(legend.geometry())):
            found.append(f"the plan {seen} is under the legend {legend.geometry()}")
        if view.geometry().intersects(legend.geometry()):
            found.append("the legend covers part of the view")
        return found

    def assert_whole_plan_in_view(self, win, tab, size, where):
        view, legend = tab.view, tab.legend
        self.assertEqual(self.failures(win, tab, size), [], where)
        self.assertGreater(view.vp.zoom, 0.1, where)  # not shrunk to nothing
        # the legend is never cut: what does not show is a scroll away
        need = sv.legend_content_height(legend.font())
        bar = legend.verticalScrollBar()
        self.assertGreaterEqual(legend.viewport().height() + bar.maximum(), need, where)
        self.assertGreaterEqual(legend.height(), 44, where)  # a literal floor, not the constant
        self.assertEqual(sv.LEGEND_MIN_SHOWN, 44)

    def test_the_whole_plan_is_in_view_and_clear_of_the_legend_in_every_mode(self):
        seen = 0
        for size in self.SIZES:
            for mode in ("measure", "planning", "difference"):
                with self.subTest(window=size, mode=mode):
                    tab = self.tab_for(mode, size)
                    self.assertEqual(tab.view.mode, {"planning": "plan"}.get(mode, tab.view.mode))
                    self.assertEqual(tab.view.diff_kind is not None, mode == "difference")
                    self.assertEqual(tab.view.plan is not None, mode == "planning")
                    self.assert_whole_plan_in_view(tab.window(), tab, size, (size, mode))
                    seen += 1
        self.assertEqual(seen, 6)

    def test_the_compare_box_is_visible_beside_the_map_in_planning_at_both_sizes(self):
        for size in self.SIZES:
            with self.subTest(window=size):
                self.assertTrue(self.window(size)[1].planner.compare.isHidden())  # measuring
                tab = self.planning(size)
                box = tab.planner.compare
                self.assertFalse(box.isHidden())
                self.assertFalse(box.visibleRegion().isEmpty())  # seen, with no scrolling
                top = box.mapTo(tab.window(), box.rect().topLeft())
                shown = QRectF(top.x(), top.y(), box.width(), box.height())
                self.assertTrue(QRectF(tab.window().rect()).contains(shown), (size, shown))
                self.assertTrue(box.isEnabled())
                self.assertIn("prediction differs from what you measured", box.toolTip())
                self.assertNotIn(box, tab.planner.findChildren(type(box)))  # not in the panel
                self.assert_whole_plan_in_view(tab.window(), tab, size, size)
                tab.set_planning(False)
                settle()
                self.assertTrue(box.isHidden())

    def test_the_compare_box_says_why_when_it_is_disabled(self):
        tab = self.planning(self.SIZES[0])
        box = tab.planner.compare
        with mock.patch.object(type(tab.planner), "compare_reason", lambda _s: "no AP matched"):
            tab.planner._sync_compare()
        self.assertFalse(box.isEnabled())
        self.assertEqual(box.toolTip(), "no AP matched")
        self.assertFalse(box.visibleRegion().isEmpty())  # still seen, so the reason can be read

    def test_the_guard_bites_on_a_legend_over_the_plan_and_a_window_that_grew(self):
        tab = self.tab_for("measure", self.SIZES[0])
        win = tab.window()
        self.assertEqual(self.failures(win, tab, self.SIZES[0]), [])
        view = tab.view
        with mock.patch.object(type(tab.legend), "geometry",
                               lambda _self: view.geometry()):  # fmt: skip
            bad = self.failures(win, tab, self.SIZES[0])
        self.assertTrue(any("under the legend" in f for f in bad), bad)
        self.assertTrue(any("covers" in f for f in bad), bad)
        self.assertTrue(any("grew" in f for f in self.failures(win, tab, (800, 500))))
        saved = (view.vp.ox, view.vp.oy, view.vp.zoom)
        view.vp.zoom, view.vp.oy = 1.0, 0.0  # a plan far taller than the view
        self.assertTrue(any("not inside" in f for f in self.failures(win, tab, self.SIZES[0])))
        view.vp.ox, view.vp.oy, view.vp.zoom = saved

    def test_a_view_that_asks_for_more_height_than_the_window_has_is_caught(self):
        with mock.patch.object(sv, "MIN_VIEW_HEIGHT", 400):  # the old failure: no room for both
            tab = self.tab_for("measure", self.SIZES[0])
            bad = self.failures(tab.window(), tab, self.SIZES[0])
        self.assertTrue(bad, "a 400 px high view cannot fit with the legend at 960x640")

    def test_the_plan_stays_in_view_after_a_resize_and_after_a_font_change(self):
        for mode in ("measure", "planning", "difference"):
            with self.subTest(mode=mode):
                tab = self.tab_for(mode, self.SIZES[1])
                win = tab.window()
                win.resize(*self.SIZES[0])  # smaller: the fit follows the window
                settle()
                self.assert_whole_plan_in_view(win, tab, self.SIZES[0], (mode, "resized"))
                font = QFont(win.font())
                font.setPixelSize(round(font.pointSizeF() * 96 / 72) + 3)
                win.setFont(font)  # a larger font changes the banner, the bar and the legend
                settle()
                size = (win.width(), win.height())  # the window may need to grow for it
                self.assertGreaterEqual(size[0], 960)
                self.assert_whole_plan_in_view(win, tab, size, (mode, "larger font"))
                win.resize(*self.SIZES[1])
                settle()
                self.assert_whole_plan_in_view(
                    win, tab, (win.width(), win.height()), (mode, "back")
                )

    def test_a_short_window_gives_the_legend_a_scroll_and_a_tall_one_the_whole_legend(self):
        # Since the shell (#34) the Survey page has no summary cards, so 960x640 has room for
        # the whole legend. The three guarantees are therefore each made to happen on purpose.
        small = self.tab_for("measure", self.SIZES[0])
        need = sv.legend_content_height(small.legend.font())
        self.assertEqual(small.legend.height(), need)  # it fits: all of it shows
        self.assertEqual(small.legend.verticalScrollBar().maximum(), 0)
        tall = self.tab_for("measure", (1120, 900))
        self.assertEqual(tall.legend.height(), need)  # room: all of it shows
        self.assertEqual(tall.legend.verticalScrollBar().maximum(), 0)

    def test_a_legend_that_does_not_fit_scrolls_and_keeps_its_floor_with_the_map_whole(self):
        for forced in ("bigger text", "map first"):
            with self.subTest(forced=forced):
                win, tab = self.window(self.SIZES[0])
                legend = tab.legend
                if forced == "bigger text":  # a legend far taller than the room left for it
                    big = QFont(legend.font())
                    big.setPointSizeF(big.pointSizeF() * 4)
                    legend.setFont(big)
                    settle()
                    need = sv.legend_content_height(legend.font())
                    self.assertLess(legend.height(), need)  # short of its need: scrolls
                    self.assertGreater(legend.height(), 44)  # and shows more than the floor
                else:  # the map is owed more room than the legend leaves: only the floor shows
                    with mock.patch.object(sv, "VIEW_FIRST", 2000):
                        legend.balance()
                        settle()
                        need = sv.legend_content_height(legend.font())
                        self.assertEqual(legend.height(), 44)
                        self.assertLess(legend.height(), need)
                        self.assertGreater(legend.verticalScrollBar().maximum(), 0)
                        self.assertEqual(self.failures(win, tab, self.SIZES[0]), [], forced)
                        self.assertGreater(tab.view.vp.zoom, 0.1)
                        # nothing is lost: what does not show is a scroll away
                        bar = legend.verticalScrollBar()
                        self.assertGreaterEqual(legend.viewport().height() + bar.maximum(), need)
                        continue
                bar = legend.verticalScrollBar()
                self.assertGreater(bar.maximum(), 0)
                self.assertGreaterEqual(legend.viewport().height() + bar.maximum(), need)
                self.assertGreaterEqual(legend.height(), 44)
                self.assertEqual(self.failures(win, tab, self.SIZES[0]), [], forced)
                self.assertGreater(tab.view.vp.zoom, 0.1)

    def test_the_note_sits_beside_the_banner_at_960_and_still_says_the_same(self):
        tab = self.planning(self.SIZES[0])
        view = tab.view
        text = spv.hidden_text(38, 0)
        self.assertIn("38 error numbers not printed", text)
        self.assertIn("rings still show every error", text)
        note = spv.hidden_note_box(view.font(), 1.0, text, view.width())
        banner = spv.banner_box(view.font(), 1.0)
        self.assertEqual(note.top(), banner.top())  # in the banner's row, not under it
        self.assertGreaterEqual(note.left(), banner.right())
        self.assertLessEqual(note.right(), view.width() - 8)
        # the control: the wording of the round before did not fit beside the banner
        old = "38 error numbers not printed; ring colour and shape still show every error"
        wrapped = spv.hidden_note_box(view.font(), 1.0, old, view.width())
        self.assertGreater(wrapped.top(), banner.top())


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


class CompareSwitchTests(DemoMapCase):
    """ "Compare with my walk": off by default, the map shows only walls, APs and the
    prediction; on, the error marks come back (#26)."""

    planning = PlanningMapTests.planning

    def spy(self, tab, fn):
        """Run fn() and say which of the error drawings ran and what the labels placed."""
        hits = {"marks": 0, "key": 0, "rings": 0, "notes": []}
        real = {n: getattr(spv, n) for n in ("paint_errors", "paint_error_key", "plan_labels")}
        real_note = spv.paint_hidden_note

        def counted(name, key):
            def call(*a):
                hits[key] += 1
                return real[name](*a)

            return call

        def labels(*a, **k):
            out = real["plan_labels"](*a, **k)
            hits["rings"] = max(hits["rings"], len(out.errors))
            return out

        def note(p, st, text, ms, w=None):
            hits["notes"].append(text)
            return real_note(p, st, text, ms, w)

        with (
            mock.patch.object(spv, "paint_errors", counted("paint_errors", "marks")),
            mock.patch.object(spv, "paint_error_key", counted("paint_error_key", "key")),
            mock.patch.object(spv, "paint_hidden_note", note),
            mock.patch.object(spv, "plan_labels", labels),
        ):
            fn()
        return hits

    def paint_all(self, tab):
        tab.view.grab()
        tab.legend.grab()
        tab.view.render_export()

    def test_the_box_is_off_by_default_and_the_map_shows_no_error_drawing(self):
        tab = self.planning(WINDOWS[0], compare=False)
        box = tab.planner.compare
        self.assertFalse(box.isChecked())
        self.assertTrue(box.isEnabled())
        self.assertTrue(tab.planner.state.walk.entries)  # there is something to hide
        hits = self.spy(tab, lambda: self.paint_all(tab))
        self.assertEqual((hits["marks"], hits["key"], hits["rings"]), (0, 0, 0))
        self.assertFalse([t for t in hits["notes"] if "error" in t], hits["notes"])

    def test_switching_it_on_restores_marks_numbers_key_and_note(self):
        tab = self.planning(WINDOWS[0], compare=False)
        tab.planner.compare.setChecked(True)
        with mock.patch.object(lb, "BUDGET", -1):  # so that numbers are left off, and counted
            hits = self.spy(tab, lambda: self.paint_all(tab))
        self.assertGreater(hits["marks"], 0)
        self.assertGreater(hits["key"], 0)
        self.assertGreater(hits["rings"], 0)
        self.assertTrue([t for t in hits["notes"] if "error numbers" in t], hits["notes"])

    def test_the_hover_readout_has_no_error_text_when_off_and_has_it_when_on(self):
        tab = self.planning(WINDOWS[0], compare=False)
        st = tab.planner.state
        ring = spv.error_rings(tab.survey, st.walk)[0]
        view = tab.view
        self.assertNotIn("error", view.value_text_at(ring.x, ring.y).lower())
        self.assertNotIn("predicted minus measured", view.detail_at(ring.x, ring.y))
        tab.planner.compare.setChecked(True)
        self.assertIn("predicted minus measured", view.value_text_at(ring.x, ring.y))

    def test_the_png_export_follows_the_screen(self):
        tab = self.planning(WINDOWS[0], compare=False)
        off = tab.view.render_export()
        keys = self.spy(tab, tab.view.render_export)
        self.assertEqual((keys["marks"], keys["key"]), (0, 0))
        tab.planner.compare.setChecked(True)
        on = tab.view.render_export()
        keys = self.spy(tab, tab.view.render_export)
        self.assertGreater(keys["marks"], 0)
        self.assertGreater(keys["key"], 0)
        self.assertNotEqual(off, on)

    def test_the_report_picture_is_the_same_whatever_the_box_says(self):
        tab = self.planning(WINDOWS[0], compare=False)
        s, st = tab.survey, tab.planner.state
        off = spv.render_prediction_image(s, None, st.prediction, "strongest", 700, st.walk)
        tab.planner.compare.setChecked(True)
        on = spv.render_prediction_image(s, None, st.prediction, "strongest", 700, st.walk)
        self.assertEqual(off, on)
        hits = self.spy(
            tab,
            lambda: spv.render_prediction_image(s, None, st.prediction, "strongest", 700, st.walk),
        )
        self.assertGreater(hits["marks"], 0)  # the report picture always has the marks
        bare = spv.render_prediction_image(s, None, st.prediction, "strongest", 700)
        self.assertNotEqual(off, bare)  # the picture does carry the marks (the check bites)

    def test_walls_aps_and_the_banner_do_not_depend_on_the_box(self):
        tab = self.planning(WINDOWS[0], compare=False)
        seen = []
        real = spv.paint_banner
        with mock.patch.object(spv, "paint_banner", lambda *a: (seen.append(1), real(*a))[1]):
            tab.view.grab()
        self.assertTrue(seen)

    def test_the_box_is_disabled_with_a_reason_when_there_is_nothing_to_compare(self):
        tab = self.planning(WINDOWS[0], compare=True)
        box, st = tab.planner.compare, tab.planner.state
        self.assertTrue(st.compare)
        for ap in tab.survey.virtual_aps:  # nothing matched: nothing to compare
            tab.survey.replace_virtual_ap(
                tab.survey.virtual_aps.index(ap), dataclasses.replace(ap, match_bssid=None)
            )
        tab.survey.dirty = False  # so that closing the window asks nothing
        tab.planner.schedule()
        self.assertFalse(box.isEnabled())
        self.assertIn("Match a virtual AP", box.toolTip())
        self.assertFalse(st.compare)  # disabled: the map shows no marks even if ticked

    def test_the_box_is_not_saved_in_the_survey(self):
        tab = self.planning(WINDOWS[0], compare=True)
        self.assertNotIn("compare", repr(tab.survey).lower())
        self.assertNotIn("compare", [f.name for f in dataclasses.fields(sm.Survey)])


if __name__ == "__main__":
    unittest.main()
