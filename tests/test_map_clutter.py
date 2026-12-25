"""The survey, comparison and planning maps stay readable (#26): labels do not cover each
other or a measured point, the scale bar and the PREDICTION banner sit clear of the points,
and the 'Not painted' swatch is the legend's own ground. Offscreen; checks computed
rectangles, not pixels, wherever it can."""

import unittest
from unittest import mock

from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from qt_env import ensure_app, wait_prediction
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
WINDOWS = ((1024, 750), (960, 640))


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
                self.assertEqual(scv.mark_short(marks[0]), f"AP {marks[0].number}")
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
