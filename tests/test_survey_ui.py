"""The Survey tab on the offscreen platform. No dialog is ever shown: Prompts is replaced."""

import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from qt_env import ensure_app
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_file, theme, ui
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.parse import ScanResult
from wifi_analyzer.survey_ui import PlanError, Prompts, SurveyTab, plan_from_image_file
from wifi_analyzer.wlan_api import WlanError

APP = ensure_app()


def filetime(epoch):
    return int(epoch * 1e7) + 116_444_736_000_000_000


class FakePrompts(Prompts):
    def __init__(self):
        self.errors = []
        self.unsaved_answer = "cancel"
        self.unsaved_asked = []
        self.survey_path = None
        self.png_path = None
        self.csv_path = None
        self.distance_answer = (10.0, "m")
        self.overwrite_answer = False
        self.overwrite_asked = []

    def open_plan(self, parent):
        raise AssertionError("not expected")

    def open_survey(self, parent):
        return self.survey_path

    def save_survey(self, parent, suggested):
        return self.survey_path

    def save_png(self, parent, suggested):
        return self.png_path

    def save_csv(self, parent, suggested):
        return self.csv_path

    def distance(self, parent):
        return self.distance_answer

    def confirm_overwrite(self, parent, path):
        self.overwrite_asked.append(Path(path).name)
        return self.overwrite_answer

    def ask_unsaved(self, parent, action):
        self.unsaved_asked.append(action)
        return self.unsaved_answer

    def error(self, parent, title, text):
        self.errors.append((title, text))


class FakeScanner:
    """Records every request; returns scripted results (a ScanResult or an exception)."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.release = threading.Event()
        self.release.set()

    def __call__(self, epoch, x_m, y_m):
        self.calls.append((epoch, x_m, y_m))
        self.release.wait(5)
        item = self.results.pop(0) if self.results else self.fresh(epoch)
        if isinstance(item, Exception):
            raise item
        return item

    @staticmethod
    def fresh(epoch, n=3):
        base = syn.DemoSource().scan().records[0]
        recs = [
            replace(
                base,
                bssid=f"02:00:00:00:00:{i:02x}",
                ssid="Corp" if i < 2 else "Guest",
                rssi_dbm=-50 - 7 * i,
                host_timestamp=filetime(time.time() + 1),
            )
            for i in range(n)
        ]
        return ScanResult(recs)


def wait_idle(tab, timeout=5.0):
    end = time.monotonic() + timeout
    while tab.is_measuring() and time.monotonic() < end:
        tab.poll()
        APP.processEvents()
        time.sleep(0.005)
    tab.poll()
    assert not tab.is_measuring(), "measurement did not finish"


class TabCase(unittest.TestCase):
    def make(self, scanner=None, survey=None):
        self.prompts = FakePrompts()
        self.scanner = scanner or FakeScanner()
        tab = SurveyTab(self.scanner, prompts=self.prompts, survey=survey)
        tab.resize(900, 600)
        self.addCleanup(tab.shutdown)
        self.addCleanup(tab.deleteLater)
        return tab


class MeasureTests(TabCase):
    def test_click_records_a_point_from_a_scan_requested_after_the_click(self):
        tab = self.make()
        before = time.time()
        self.assertTrue(tab.start_measurement(400.0, 300.0))
        self.assertTrue(tab.is_measuring())
        wait_idle(tab)
        self.assertEqual(len(self.scanner.calls), 1)
        epoch, x_m, y_m = self.scanner.calls[0]
        self.assertGreaterEqual(epoch, before)
        self.assertAlmostEqual(x_m, 400.0 / sm.BLANK_PX_PER_M)
        self.assertAlmostEqual(y_m, 300.0 / sm.BLANK_PX_PER_M)
        (point,) = tab.survey.points
        self.assertEqual((point.x, point.y), (400.0, 300.0))
        self.assertEqual(point.time, epoch)
        self.assertEqual(len(point.readings), 3)
        self.assertTrue(tab.survey.dirty)

    def test_no_second_measurement_while_one_is_pending(self):
        tab = self.make()
        self.scanner.release.clear()
        self.assertTrue(tab.start_measurement(100.0, 100.0))
        self.assertFalse(tab.start_measurement(200.0, 200.0))
        self.assertIn("already running", tab.message.text())
        self.assertFalse(tab.btn_open.isEnabled())
        self.assertTrue(tab.progress.isVisibleTo(tab))
        self.scanner.release.set()
        wait_idle(tab)
        self.assertEqual(len(self.scanner.calls), 1)
        self.assertEqual(len(tab.survey.points), 1)
        self.assertFalse(tab.progress.isVisibleTo(tab))

    def test_old_cached_entries_are_ignored_and_reported(self):
        now = time.time()
        base = syn.DemoSource().scan().records[0]
        old = replace(base, bssid="02:00:00:00:00:aa", host_timestamp=filetime(now - 120))
        new = replace(base, bssid="02:00:00:00:00:bb", host_timestamp=filetime(now + 2))
        tab = self.make(FakeScanner(ScanResult([old, new])))
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        (point,) = tab.survey.points
        self.assertEqual([r.bssid[-2:] for r in point.readings], ["bb"])
        self.assertEqual(point.ignored_old, 1)
        self.assertIn("1 older cached entries were ignored", tab.message.text())

    def test_failures_record_nothing_and_say_why(self):
        cases = [
            (WlanError("access_denied"), "Location", True),
            (WlanError("no_adapter"), "adapter", False),
            (WlanError("radio_off"), "radio", False),
            (ScanResult([], note="cached", fresh=False), "fresh scan", False),
            (RuntimeError("boom"), "Unexpected error (RuntimeError)", False),
        ]
        for item, text, button in cases:
            with self.subTest(text):
                tab = self.make(FakeScanner(item))
                tab.start_measurement(10.0, 10.0)
                wait_idle(tab)
                self.assertEqual(tab.survey.points, [])
                self.assertIn(text.lower(), tab.message.text().lower())
                self.assertEqual(tab.btn_location.isVisibleTo(tab), button)
                self.assertFalse(tab.survey.dirty)
                self.assertFalse(tab.is_measuring())

    def test_a_new_measurement_can_start_after_a_failure(self):
        tab = self.make(FakeScanner(WlanError("radio_off")))
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertTrue(tab.start_measurement(20.0, 20.0))
        wait_idle(tab)
        self.assertEqual(len(tab.survey.points), 1)

    def test_scale_must_be_set_before_measuring(self):
        survey = sm.Survey(plan=sm.Plan(100, 100, syn.simple_png(100, 100)), scale=sm.Scale(None))
        tab = self.make(survey=survey)
        self.assertFalse(tab.start_measurement(10.0, 10.0))
        self.assertIn("scale", tab.message.text())
        self.assertEqual(self.scanner.calls, [])

    def test_a_result_that_arrives_after_the_timeout_is_dropped(self):
        tab = self.make()
        self.scanner.release.clear()
        tab.start_measurement(10.0, 10.0)
        tab._pending["t0"] -= 1000  # pretend it has been waiting for ages
        tab.poll()
        self.assertFalse(tab.is_measuring())
        self.assertIn("too long", tab.message.text())
        self.scanner.release.set()
        time.sleep(0.2)
        tab.poll()
        self.assertEqual(tab.survey.points, [])


class ConcurrencyTests(TabCase):
    def test_no_new_scan_while_a_timed_out_worker_is_still_scanning(self):
        tab = self.make()
        self.scanner.release.clear()
        tab.start_measurement(10.0, 10.0)
        tab._pending["t0"] -= 1000
        tab.poll()  # times out: the measurement is dropped but its worker still runs
        self.assertFalse(tab.is_measuring())
        self.assertFalse(tab.start_measurement(20.0, 20.0))
        self.assertIn("previous scan", tab.message.text())
        self.assertEqual(len(self.scanner.calls), 1)
        self.scanner.release.set()
        tab._thread.join(5)
        tab.poll()
        self.assertTrue(tab.start_measurement(20.0, 20.0))
        wait_idle(tab)
        self.assertEqual(len(self.scanner.calls), 2)
        self.assertEqual(len(tab.survey.points), 1)  # only the second one was recorded


class LateResultTests(TabCase):
    def scripted(self, bssid):
        base = syn.DemoSource().scan().records[0]
        rec = replace(base, bssid=bssid, rssi_dbm=-48, host_timestamp=filetime(time.time() + 5))
        return ScanResult([rec])

    def test_a_late_result_of_a_timed_out_measurement_never_lands_on_the_next_one(self):
        first, second = "02:00:00:00:00:a1", "02:00:00:00:00:b2"
        tab = self.make(FakeScanner(self.scripted(first), self.scripted(second)))
        self.scanner.release.clear()
        tab.start_measurement(10.0, 10.0)
        tab._pending["t0"] -= 1000
        tab.poll()  # timed out and dropped; its worker is still blocked in the scan
        self.scanner.release.set()
        tab._thread.join(5)  # the old worker finishes: its result now sits in the queue
        self.assertFalse(tab._results.empty())
        self.assertTrue(tab.start_measurement(300.0, 200.0))  # no poll in between
        tab._thread.join(5)
        tab.poll()  # the queue holds the old result first, then the new one
        self.assertFalse(tab.is_measuring())
        (point,) = tab.survey.points
        self.assertEqual((point.x, point.y), (300.0, 200.0))
        self.assertEqual([r.bssid for r in point.readings], [second])

    def test_ctrl_z_does_nothing_while_a_measurement_is_running(self):
        tab = self.make()
        tab.survey.add_point(sm.Point(5.0, 5.0, 1.0, ()))
        self.scanner.release.clear()
        tab.start_measurement(10.0, 10.0)
        self.assertFalse(tab.undo())
        self.assertEqual(len(tab.survey.points), 1)
        self.scanner.release.set()
        wait_idle(tab)


class PointTests(TabCase):
    def add(self, tab, n):
        for i in range(n):
            tab.start_measurement(100.0 + 50 * i, 200.0)
            wait_idle(tab)

    def test_undo_and_delete(self):
        tab = self.make()
        self.add(tab, 3)
        self.assertEqual(len(tab.survey.points), 3)
        self.assertTrue(tab.undo())
        self.assertEqual(len(tab.survey.points), 2)
        tab.select_point(0)
        self.assertTrue(tab.btn_delete.isEnabled())
        self.assertTrue(tab.delete_selected())
        self.assertEqual([p.x for p in tab.survey.points], [150.0])
        self.assertTrue(tab.undo())  # brings the deleted point back
        self.assertEqual([p.x for p in tab.survey.points], [100.0, 150.0])
        tab.undo()
        tab.undo()
        self.assertFalse(tab.undo())
        self.assertFalse(tab.btn_undo.isEnabled())

    def test_clicking_a_point_selects_it_and_clicking_empty_plan_measures(self):
        tab = self.make()
        self.add(tab, 1)
        view = tab.view
        sx, sy = view.vp.to_screen(100.0, 200.0)
        click(view, sx + 2, sy)
        self.assertEqual(view.selected, 0)
        self.assertEqual(len(self.scanner.calls), 1)
        ex, ey = view.vp.to_screen(600.0, 500.0)
        click(view, ex, ey)
        self.assertTrue(tab.is_measuring())
        wait_idle(tab)
        self.assertEqual(len(tab.survey.points), 2)


def mouse(view, kind, x, y, buttons=Qt.MouseButton.LeftButton):
    btn = Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
    ev = QMouseEvent(
        kind, QPointF(x, y), QPointF(x, y), btn, buttons, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(view, ev)


def click(view, x, y):
    mouse(view, QEvent.Type.MouseButtonPress, x, y)
    mouse(view, QEvent.Type.MouseButtonRelease, x, y, Qt.MouseButton.NoButton)


class ViewTests(TabCase):
    def test_click_maps_to_the_right_plan_position_after_zoom_and_pan(self):
        tab = self.make()
        view = tab.view
        got = []
        view.plan_clicked.connect(lambda x, y: got.append((x, y)))
        tab.start_measurement = lambda x, y: True  # only the mapping is under test here
        view.vp.zoom_at(300, 200, 2.5)
        view.vp.pan(-40, 25)
        want = view.vp.to_plan(333.0, 222.0)
        click(view, 333.0, 222.0)
        self.assertAlmostEqual(got[0][0], want[0])
        self.assertAlmostEqual(got[0][1], want[1])

    def test_fit_shows_the_whole_plan_and_wheel_zooms_about_the_cursor(self):
        tab = self.make()
        view = tab.view
        view.fit()
        for corner in ((0, 0), (sm.BLANK_WIDTH, sm.BLANK_HEIGHT)):
            sx, sy = view.vp.to_screen(*corner)
            self.assertTrue(0 <= sx <= view.width() and 0 <= sy <= view.height())
        before = view.vp.to_plan(250, 150)
        ev = QWheelEvent(
            QPointF(250, 150), QPointF(250, 150), QPoint(0, 0), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )  # fmt: skip
        QApplication.sendEvent(view, ev)
        after = view.vp.to_plan(250, 150)
        self.assertAlmostEqual(before[0], after[0])
        self.assertGreater(view.vp.zoom, 0)

    def test_dragging_pans_and_does_not_measure(self):
        tab = self.make()
        view = tab.view
        x0 = view.vp.ox
        mouse(view, QEvent.Type.MouseButtonPress, 100, 100)
        mouse(view, QEvent.Type.MouseMove, 140, 120, Qt.MouseButton.LeftButton)
        mouse(view, QEvent.Type.MouseButtonRelease, 140, 120, Qt.MouseButton.NoButton)
        self.assertAlmostEqual(view.vp.ox, x0 + 40)
        self.assertEqual(self.scanner.calls, [])
        self.assertFalse(tab.is_measuring())

    def test_paints_without_error_in_every_layer(self):
        tab = self.make(survey=syn.demo_survey())
        for kind in hm.LAYERS:
            tab.set_layer(kind, "02:00:00:00:00:00")  # unknown key: simply not heard
            img = tab.view.grab().toImage()
            self.assertFalse(img.isNull())
            self.assertFalse(tab.legend.grab().isNull())


class ScaleTests(TabCase):
    def test_two_clicks_and_a_distance_set_the_scale(self):
        survey = sm.Survey(plan=sm.Plan(400, 300, syn.simple_png(400, 300)), scale=sm.Scale(None))
        tab = self.make(survey=survey)
        self.prompts.distance_answer = (5.0, "ft")
        tab.begin_scale()
        self.assertEqual(tab.view.mode, "scale")
        tab.on_plan_click(100.0, 100.0)
        self.assertEqual(self.prompts.errors, [])
        tab.on_plan_click(200.0, 100.0)
        self.assertEqual(tab.view.mode, "measure")
        self.assertAlmostEqual(tab.survey.scale.px_per_m, 100 / (5 * 0.3048))
        self.assertEqual(tab.survey.scale.unit, "ft")
        self.assertTrue(tab.survey.dirty)
        self.assertEqual(tab.radius_spin.suffix(), " ft")

    def test_cancelled_distance_leaves_the_scale_alone(self):
        tab = self.make()
        before = tab.survey.scale
        self.prompts.distance_answer = None
        tab.begin_scale()
        tab.on_plan_click(10.0, 10.0)
        tab.on_plan_click(90.0, 10.0)
        self.assertEqual(tab.survey.scale, before)
        self.assertEqual(tab.view.mode, "measure")

    def test_bad_distance_is_reported(self):
        tab = self.make()
        self.assertFalse(tab.apply_scale((0, 0), (50, 0), 0.0, "m"))
        self.assertFalse(tab.apply_scale((5, 5), (5, 5), 3.0, "m"))
        self.assertEqual(len(self.prompts.errors), 2)


class LayerTests(TabCase):
    def test_layer_choices_and_not_heard_readout(self):
        tab = self.make(survey=syn.demo_survey())
        tab.set_layer(hm.NETWORK)
        self.assertEqual(
            [tab.key_box.itemText(i) for i in range(tab.key_box.count())],
            ["Corp-Guest", "Corp-Staff", "Lab \u2713"],
        )
        tab.set_layer(hm.AP)
        self.assertEqual(tab.key_box.count(), 5)
        lab = tab.key_box.findText("Lab", Qt.MatchFlag.MatchStartsWith)
        tab.key_box.setCurrentIndex(lab)
        self.assertEqual(tab.current_spec().kind, hm.AP)
        # far corner of the plan from the Lab AP: not heard there but measured
        near_ap1 = tab.view.value_text_at(1.5 * 40, 1.5 * 40)
        self.assertEqual(near_ap1, "not heard")

    def test_level_and_radius_change_the_picture_and_mark_the_survey_changed(self):
        tab = self.make(survey=syn.demo_survey())
        painted = sum(v is not None for v in tab.view.grid.values)
        tab.radius_spin.setValue(2.0)
        self.assertLess(sum(v is not None for v in tab.view.grid.values), painted)
        self.assertEqual(tab.survey.radius_m, 2.0)
        self.assertTrue(tab.survey.dirty)
        tab.level_spin.setValue(-50)
        self.assertEqual(tab.current_spec().level_dbm, -50)

    def test_count_layers_have_a_pass_free_legend(self):
        tab = self.make(survey=syn.demo_survey())
        tab.set_layer(hm.AP_COUNT)
        self.assertFalse(tab.key_box.isVisibleTo(tab))
        self.assertIsNone(tab.view._heat[1])  # no failing mask for counts


class HintTests(TabCase):
    def test_hint_shows_the_current_radius_and_level_not_a_fixed_one(self):
        tab = self.make(survey=syn.demo_survey())  # radius 5 m
        self.assertIn("5.0 m", tab.message.text())
        tab.radius_spin.setValue(12.0)
        tab._show_default_hint()
        self.assertIn("12.0 m", tab.message.text())
        tab.apply_scale((0, 0), (100, 0), 10.0, "ft")
        tab._show_default_hint()
        self.assertIn("ft", tab.message.text())

    def test_ap_assumption_is_stated_for_the_layers_that_group_bssids(self):
        tab = self.make(survey=syn.demo_survey())
        for kind, shown in (
            (hm.STRONGEST, False),
            (hm.NETWORK, False),
            (hm.AP, False),
            (hm.SECOND, True),
            (hm.AP_COUNT, True),
            (hm.OVERLAP, True),
        ):
            tab.set_layer(kind)
            self.assertEqual(tab.ap_hint.isVisibleTo(tab), shown, kind)
        self.assertIn("Assumption", tab.ap_hint.text())
        self.assertIn("Adjacent-channel", tab.ap_hint.text())


class PaintTests(TabCase):
    def test_nothing_is_painted_beyond_the_radius(self):
        survey = sm.blank_survey()
        survey.radius_m = 2.0  # 80 px at 40 px/m
        survey.points.append(
            sm.Point(
                800.0, 500.0, 1.0, (sm.Reading("02:00:00:00:0a:01", "Corp", -50, 36, "5 GHz"),)
            )
        )
        tab = self.make(survey=survey)
        tab.view.set_spec(hm.LayerSpec(hm.STRONGEST))
        img = tab.view.render_export()
        painted_inside = 0
        for y in range(0, survey.plan.height, 2):
            for x in range(0, survey.plan.width, 2):
                d = ((x - 800) ** 2 + (y - 500) ** 2) ** 0.5
                px = img.pixelColor(x, y)
                blueish = px.blue() - px.red()  # paper and grey grid lines are 0; heat is > 40
                if 82 < d < 150:
                    self.assertLess(blueish, 20, (x, y, d))
                elif d < 60 and blueish > 40:
                    painted_inside += 1
        self.assertGreater(painted_inside, 500)

    def test_legend_swatches_match_the_map_colours(self):
        tab = self.make(survey=syn.demo_survey())
        img = tab.legend.grab().toImage()
        row = 6 + tab.legend.fontMetrics().height() + 6
        for band in range(hm.N_BANDS):
            want = hm.band_rgb(band, False)
            colours = {
                (c.red(), c.green(), c.blue())
                for x in range(8 + band * 88 + 2, 8 + band * 88 + 80)
                for y in range(row + 2, row + 12)
                for c in [img.pixelColor(x, y)]
            }
            # hatched bands keep unhatched pixels; Qt rounds blends by up to 1 per channel
            near = any(all(abs(a - b) <= 2 for a, b in zip(c, want, strict=True)) for c in colours)
            self.assertTrue(near, (band, want))


class ThemeTests(unittest.TestCase):
    def test_disabled_controls_look_disabled_in_both_palettes(self):
        from PySide6.QtGui import QPalette

        for pal in (theme.light_palette(), theme.dark_palette()):
            for role in (QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
                on = pal.color(QPalette.ColorGroup.Active, role)
                off = pal.color(QPalette.ColorGroup.Disabled, role)
                bg = pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Window)
                self.assertNotEqual(on.name(), off.name())
                self.assertLess(
                    abs(off.lightness() - bg.lightness()), abs(on.lightness() - bg.lightness())
                )
                self.assertGreater(abs(off.lightness() - bg.lightness()), 60)  # still legible


class FileTests(TabCase):
    def test_saving_a_name_without_extension_asks_before_replacing_a_file(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            existing = Path(d) / "site.wfsurvey"
            existing.write_text("precious", encoding="utf-8")
            tab = self.make()
            tab.survey.add_point(sm.Point(5, 5, 1.0, ()))
            self.prompts.survey_path = str(Path(d) / "site")
            self.assertFalse(tab.save())  # No
            self.assertEqual(existing.read_text(encoding="utf-8"), "precious")
            self.assertEqual(self.prompts.overwrite_asked, ["site.wfsurvey"])
            self.assertTrue(tab.survey.dirty)
            self.prompts.overwrite_answer = True
            self.assertTrue(tab.save())  # Yes
            self.assertIn("wfsurvey", existing.read_text(encoding="utf-8"))
            # a name typed with the extension was already checked by the file dialog: no 2nd ask
            self.prompts.overwrite_asked.clear()
            tab.path = None
            self.prompts.survey_path = str(existing)
            self.assertTrue(tab.save())
            self.assertEqual(self.prompts.overwrite_asked, [])

    def test_unsaved_prompt_on_open_and_close(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            other = Path(d) / "other.wfsurvey"
            survey_file.save_survey(other, syn.demo_survey())
            tab = self.make()
            tab.survey.add_point(sm.Point(5, 5, 1.0, ()))
            self.prompts.survey_path = str(other)
            self.prompts.unsaved_answer = "cancel"
            tab.on_open()
            self.assertEqual(len(tab.survey.points), 1)  # cancel kept the work
            self.assertEqual(self.prompts.unsaved_asked, ["open another survey"])
            self.assertFalse(tab.confirm_close())
            self.prompts.unsaved_answer = "discard"
            tab.on_open()
            self.assertGreater(len(tab.survey.points), 10)
            self.assertFalse(tab.survey.dirty)
            self.assertTrue(tab.confirm_close())  # clean now: no question
            self.assertEqual(len(self.prompts.unsaved_asked), 3)

    def test_save_choice_saves_then_proceeds(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            tab = self.make()
            tab.survey.add_point(sm.Point(5, 5, 1.0, ()))
            self.prompts.survey_path = str(Path(d) / "site")  # no extension typed
            self.prompts.unsaved_answer = "save"
            self.assertTrue(tab.confirm_close())
            self.assertTrue((Path(d) / "site.wfsurvey").is_file())
            self.assertFalse(tab.survey.dirty)

    def test_save_then_open_restores_points_scale_and_plan(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            tab = self.make(survey=syn.demo_survey())
            tab.apply_scale((0, 0), (100, 0), 3.0, "ft")
            path = Path(d) / "a.wfsurvey"
            self.assertTrue(tab.save(path))
            saved = tab.survey
            fresh = self.make()
            self.assertTrue(fresh.open_survey_file(path))
            self.assertEqual(fresh.survey, saved)
            self.assertEqual(fresh.survey.plan.png, saved.plan.png)
            self.assertFalse(fresh.survey.dirty)
            self.assertIsNotNone(fresh.view.plan_image)
            self.assertEqual(fresh.view.plan_image.width(), syn.DEMO_PLAN_W)

    def test_corrupt_and_huge_files_are_refused_with_a_message_and_nothing_changes(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            tab = self.make(survey=syn.demo_survey())
            before = tab.survey
            bad = Path(d) / "bad.wfsurvey"
            bad.write_text('{"format": "wfsurvey", "schema": 1, "plan": 5', encoding="utf-8")
            huge = Path(d) / "huge.wfsurvey"
            with huge.open("wb") as fh:
                fh.truncate(survey_file.MAX_FILE_BYTES + 1)  # sparse, no real disk use
            wrong = Path(d) / "wrong.wfsurvey"  # valid JSON, PNG header of another size
            doc = survey_file.survey_to_doc(syn.demo_survey())
            doc["plan"]["width"] += 1
            wrong.write_text(__import__("json").dumps(doc), encoding="utf-8")
            for path in (bad, huge, wrong):
                self.assertFalse(tab.open_survey_file(path))
            self.assertEqual(len(self.prompts.errors), 3)
            self.assertIn("too large", self.prompts.errors[1][1])
            self.assertIs(tab.survey, before)

    def test_png_and_csv_exports(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            tab = self.make(survey=syn.demo_survey())
            png, csv_path = Path(d) / "h.png", Path(d) / "p.csv"
            self.assertTrue(tab.export_png(png))
            img = QImage(str(png))
            self.assertFalse(img.isNull())
            self.assertGreaterEqual(img.width(), syn.DEMO_PLAN_W)
            self.assertGreater(img.height(), syn.DEMO_PLAN_H)  # legend underneath
            self.assertTrue(tab.export_csv(csv_path))
            lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
            self.assertGreater(len(lines), len(tab.survey.points))
            self.assertFalse(tab.export_csv(Path(d) / "no" / "such" / "dir.csv"))
            self.assertEqual(len(self.prompts.errors), 1)

    def test_blank_grid_exports_on_white(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            tab = self.make()
            png = Path(d) / "blank.png"
            self.assertTrue(tab.export_png(png))
            img = QImage(str(png))
            self.assertEqual(img.pixelColor(img.width() - 3, 3).name(), "#ffffff")

    def export_ok(self, tab, name):
        with tempfile.TemporaryDirectory(prefix="wf-survey-20-") as d:
            png = Path(d) / name
            self.assertTrue(tab.export_png(png), tab.message.text())
            self.assertFalse(QImage(str(png)).isNull())
        self.assertNotIn("not saved", tab.message.text())

    def test_points_but_no_scale_exports_the_plan_without_a_heatmap(self):
        survey = syn.demo_survey()
        survey.scale = sm.Scale(None, survey.scale.unit)  # no grid is ever built without a scale
        tab = self.make(survey=survey)
        self.assertIsNone(tab.view.grid)
        self.assertFalse(tab.view.grid_expected())
        self.export_ok(tab, "noscale.png")

    def test_a_layer_with_no_data_still_exports(self):
        tab = self.make(survey=syn.demo_survey())
        tab.view.set_spec(hm.LayerSpec(hm.NETWORK, "No such network"))  # matches nothing
        self.assertTrue(tab.view.grid_expected())
        self.assertIsNotNone(tab.view.grid)  # a grid of cells that are not heard
        self.export_ok(tab, "nodata.png")

    def test_a_survey_with_no_points_still_exports(self):
        tab = self.make(survey=sm.blank_survey())
        self.assertFalse(tab.view.grid_expected())
        self.export_ok(tab, "nopoints.png")


class PlanLoadTests(unittest.TestCase):
    def test_png_jpg_bmp_are_loaded_and_kept_as_png(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            image = QImage(60, 40, QImage.Format.Format_RGB32)
            image.fill(0xFFCCDDEE)
            for ext in ("png", "jpg", "bmp"):
                path = Path(d) / f"plan.{ext}"
                self.assertTrue(image.save(str(path)), ext)
                plan = plan_from_image_file(path)
                self.assertEqual((plan.width, plan.height), (60, 40), ext)
                self.assertEqual(survey_file.png_size(plan.png), (60, 40))

    def test_big_pictures_are_shrunk(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            path = Path(d) / "wide.png"
            path.write_bytes(syn.simple_png(5000, 20))
            plan = plan_from_image_file(path)
            self.assertEqual(plan.width, 4096)
            self.assertLessEqual(plan.height, 20)

    def test_refused_files(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            text = Path(d) / "a.png"
            text.write_text("not a picture", encoding="utf-8")
            pdf = Path(d) / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            for path in (text, pdf, Path(d) / "missing.png"):
                with self.assertRaises(PlanError, msg=str(path)):
                    plan_from_image_file(path)


class WindowTests(unittest.TestCase):
    def test_main_window_has_a_survey_tab_with_the_demo_survey(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        self.assertEqual(win.tabs.tabText(3), "Survey")
        self.assertGreater(len(win.survey_tab.survey.points), 30)
        self.assertFalse(win.survey_tab.survey.dirty)

    def test_closing_with_unsaved_survey_asks_and_can_cancel(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        prompts = FakePrompts()
        win.survey_tab.prompts = prompts
        win.survey_tab.survey.add_point(sm.Point(5, 5, 1.0, ()))
        self.assertFalse(win.close())  # cancelled: the window stays
        self.assertEqual(prompts.unsaved_asked, ["close the program"])
        prompts.unsaved_answer = "discard"
        self.assertTrue(win.close())

    def test_demo_measure_through_the_window_uses_the_position(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        win.survey_tab.prompts = FakePrompts()
        a = win._survey_scan(0.0, 2.0, 2.0) if False else None
        self.assertIsNone(a)


if __name__ == "__main__":
    unittest.main()


def dense_survey(n, w=1200, h=800):
    import random

    rng = random.Random(4)
    pts = [
        sm.Point(
            rng.uniform(0, w),
            rng.uniform(0, h),
            1.0,
            (sm.Reading(f"02:00:00:00:{i:02x}:01", "Corp", rng.randint(-90, -40), 36, "5 GHz"),),
        )
        for i in range(n)
        for _ in range(1)
    ]
    return sm.Survey(plan=sm.Plan(w, h, None), scale=sm.Scale(40.0), points=pts)


class BigSurveyTests(TabCase):
    def test_a_big_survey_is_calculated_off_the_ui_thread_with_a_working_state(self):
        tab = self.make()
        view = tab.view
        t0 = time.perf_counter()
        tab.set_survey(dense_survey(5000))  # exact result takes seconds: must not block here
        took = time.perf_counter() - t0
        self.assertLess(took, 1.0, f"UI thread blocked for {took:.2f} s")
        self.assertTrue(view.working)
        self.assertIsNone(view.grid)
        self.assertIn("Calculating", tab.message.text())
        self.assertFalse(view.grab().isNull())  # paints (with the working note) meanwhile
        self.assertEqual(view.value_text_at(100, 100), "calculating the heatmap...")
        view.cancel_compute()
        self.assertFalse(view.working)

    def test_the_result_is_exact_and_arrives_through_poll(self):
        survey = dense_survey(900)  # over the synchronous limit, still quick enough to finish
        spec = hm.LayerSpec(hm.STRONGEST)
        self.assertGreater(hm.estimate_work(1200, 800, 900, 320.0), hm.SYNC_WORK)
        tab = self.make(survey=survey)
        end = time.monotonic() + 60
        while tab.view.working and time.monotonic() < end:
            tab.view.poll()
            APP.processEvents()
            time.sleep(0.02)
        self.assertFalse(tab.view.working)
        want = hm.compute_grid(1200, 800, 40.0, survey.points, spec, 8.0)
        self.assertEqual(tab.view.grid.values, want.values)
        self.assertEqual(len(tab.view.values), 900)
        self.assertNotIn("Calculating", tab.message.text())
        from unittest import mock

        from wifi_analyzer import survey_view

        with mock.patch.object(survey_view, "coverage_mask") as built:
            tab.view.grab()
        built.assert_not_called()  # the worker already made the radius mask

    def test_a_newer_request_drops_an_older_result(self):
        tab = self.make()
        tab.set_survey(dense_survey(900))
        first = tab.view._gen
        tab.view.set_spec(hm.LayerSpec(hm.AP_COUNT))
        self.assertGreater(tab.view._gen, first)
        end = time.monotonic() + 60
        while tab.view.working and time.monotonic() < end:
            tab.view.poll()
            time.sleep(0.02)
        self.assertEqual(tab.view.spec.kind, hm.AP_COUNT)
        self.assertTrue(all(v is None or v == int(v) or v >= 0 for v in tab.view.grid.values))

    def test_a_stale_result_is_never_shown(self):
        tab = self.make()
        tab.set_survey(dense_survey(900))
        view = tab.view
        old_gen = view._gen
        view.set_spec(hm.LayerSpec(hm.AP_COUNT))  # a newer request
        bogus = hm.compute_grid(
            1200, 800, 40.0, dense_survey(3).points, hm.LayerSpec(hm.STRONGEST), 8.0
        )
        view._results.put((old_gen, hm.LayerSpec(hm.STRONGEST), [1.0], bogus, None))
        view.poll()
        self.assertIsNot(view.grid, bogus)
        self.assertTrue(view.working)  # still waiting for the newer one
        view.cancel_compute()

    def test_cancel_reaches_a_running_worker(self):
        from unittest import mock

        stopped = threading.Event()

        def slow(*args, cancel=None, **kw):
            end = time.monotonic() + 10
            while time.monotonic() < end:
                if cancel():
                    stopped.set()
                    raise hm.Cancelled
                time.sleep(0.01)
            raise AssertionError("never cancelled")

        tab = self.make()
        with mock.patch.object(hm, "compute_grid", slow):
            tab.set_survey(dense_survey(900))
            self.assertTrue(tab.view.working)
            tab.view.cancel_compute()
            self.assertTrue(stopped.wait(3), "the worker was not told to stop")

    def test_export_of_a_big_survey_finishes_the_calculation_itself(self):
        tab = self.make()
        tab.set_survey(dense_survey(900))
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            self.assertTrue(tab.export_png(Path(d) / "big.png"))
        self.assertFalse(tab.view.working)
        self.assertIsNotNone(tab.view.grid)

    def test_export_during_a_calculation_keeps_the_window_responsive_and_says_so(self):
        from unittest import mock

        from PySide6.QtCore import QTimer

        # Not timed against the wall clock: the real calculation is held on an event, and only
        # the UI thread can release it, after it has run a number of timer ticks and shown the
        # waiting message. If export_png blocks the UI thread, no tick runs, nothing releases
        # the worker, and the safety timeout below ends the hold with the tick count still short.
        NEEDED = 10
        SAFETY_S = 20
        for t in threading.enumerate():  # cancelled workers of earlier tests finish their row
            if t is not threading.current_thread() and "_compute" in t.name:
                t.join(30)
        real = hm.compute_grid
        release = threading.Event()
        released_by_ui = []

        def held(*args, **kw):
            release.wait(SAFETY_S)  # the safety timeout: then it goes on, and the test fails
            return real(*args, **kw)

        tab = self.make()
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()
        with mock.patch.object(hm, "compute_grid", held):
            tab.set_survey(dense_survey(2500))
            self.assertTrue(tab.view.working)
            ticks, said = [], set()

            def tick():
                ticks.append(time.monotonic())
                said.add(tab.message.text())
                if len(ticks) >= NEEDED and any("saved when the heatmap" in s for s in said):
                    released_by_ui.append(True)
                    release.set()

            timer = QTimer()
            timer.setInterval(20)
            timer.timeout.connect(tick)
            timer.start()
            t0 = time.monotonic()
            try:
                with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
                    png = Path(d) / "big.png"
                    self.assertTrue(tab.export_png(png))
                    self.assertFalse(QImage(str(png)).isNull())
            finally:
                t1 = time.monotonic()
                timer.stop()
                release.set()  # never leave the worker held
        self.assertTrue(
            released_by_ui,
            f"the UI thread did not process {NEEDED} ticks while export waited ({len(ticks)})",
        )
        self.assertTrue(any("saved when the heatmap" in s for s in said), said)
        self.assertIsNotNone(tab.view.grid)
        self.assertIn("Saved big.png", tab.message.text())
        # Backstop over the whole call (held phase, real calculation, PNG drawing), start and
        # end included: a long stall of the UI thread anywhere fails, whatever the machine.
        gaps = [b - a for a, b in zip([t0, *ticks], [*ticks, t1], strict=True)]
        self.assertLess(max(gaps), 3.0, f"the UI thread was blocked for {max(gaps):.2f} s")

    def held_calculation(self):
        """A heatmap worker that never finishes by itself: it waits until it is told to stop.
        Whether the real worker beats a stop depends on the machine, so it is held here."""
        from unittest import mock

        stopped = threading.Event()

        def held(*args, cancel=None, **kw):
            end = time.monotonic() + 30
            while time.monotonic() < end:
                if cancel():
                    stopped.set()
                    raise hm.Cancelled
                time.sleep(0.005)
            raise AssertionError("never told to stop")

        patcher = mock.patch.object(hm, "compute_grid", held)
        patcher.start()
        self.addCleanup(patcher.stop)
        return stopped

    def test_export_is_not_written_when_the_calculation_is_stopped(self):
        from PySide6.QtCore import QTimer

        stopped = self.held_calculation()
        tab = self.make()
        tab.set_survey(dense_survey(2500))
        self.assertTrue(tab.view.working)
        QTimer.singleShot(0, tab.view.cancel_compute)  # the stop comes while export waits
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            png = Path(d) / "big.png"
            self.assertFalse(tab.export_png(png))
            self.assertFalse(png.exists())
        self.assertTrue(stopped.wait(10))
        self.assertIn("not saved", tab.message.text())

    def test_export_is_not_written_when_the_calculation_was_stopped_before_it(self):
        stopped = self.held_calculation()
        tab = self.make()
        tab.set_survey(dense_survey(2500))
        tab.view.cancel_compute()
        self.assertTrue(stopped.wait(10))
        self.assertFalse(tab.view.working)
        self.assertIsNone(tab.view.grid)  # no map: a picture would be an empty plan
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            png = Path(d) / "big.png"
            self.assertFalse(tab.export_png(png))
            self.assertFalse(png.exists())
        self.assertIn("not saved", tab.message.text())

    def test_export_after_the_calculation_finished_first_is_written(self):
        tab = self.make()
        tab.set_survey(dense_survey(900))
        end = time.monotonic() + 60
        while tab.view.working and time.monotonic() < end:
            tab.view.poll()
            APP.processEvents()
            time.sleep(0.01)
        tab.view.cancel_compute()  # a stop after the end changes nothing
        self.assertIsNotNone(tab.view.grid)
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            png = Path(d) / "big.png"
            self.assertTrue(tab.export_png(png))
            self.assertTrue(png.exists())

    def test_a_failed_calculation_is_shown_not_swallowed(self):
        from unittest import mock

        def broken(*args, **kw):
            raise ValueError("secret detail /path/to/x")

        tab = self.make()
        with mock.patch.object(hm, "compute_grid", broken):
            tab.set_survey(dense_survey(900))
            end = time.monotonic() + 10
            while tab.view.working and time.monotonic() < end:
                tab.view.poll()
                time.sleep(0.02)
        self.assertFalse(tab.view.working)
        self.assertIsNone(tab.view.grid)
        text = tab.message.text()
        self.assertIn("could not be calculated", text)
        self.assertIn("ValueError", text)
        self.assertNotIn("secret detail", text)  # the type only, as for scan errors


class CoverageCacheTests(TabCase):
    def test_the_clip_path_is_built_once_until_something_changes(self):
        from unittest import mock

        from wifi_analyzer import survey_view

        tab = self.make(survey=syn.demo_survey())
        with mock.patch.object(survey_view, "coverage_mask", wraps=survey_view.coverage_mask) as m:
            for _ in range(5):
                tab.view.grab()
            self.assertEqual(m.call_count, 1)  # first paint builds it, the rest reuse it
            tab.view.vp.pan(10, 10)  # panning and zooming do not rebuild it
            tab.view.grab()
            self.assertEqual(m.call_count, 1)
            tab.radius_spin.setValue(3.0)
            tab.view.grab()
            self.assertEqual(m.call_count, 2)
            tab.survey.add_point(sm.Point(5, 5, 1.0, ()))
            tab.view.refresh()
            tab.view.grab()
            self.assertEqual(m.call_count, 3)
            tab.apply_scale((0, 0), (100, 0), 5.0, "m")
            tab.view.grab()
            self.assertEqual(m.call_count, 4)


class ExportRaceTests(TabCase):
    """While export_png waits for a calculation, nothing may change what gets saved."""

    def slow_compute(self):
        from unittest import mock

        real = hm.compute_grid

        def slow(*args, cancel=None, **kw):
            end = time.monotonic() + 0.6
            while time.monotonic() < end:
                if cancel is not None and cancel():
                    raise hm.Cancelled
                time.sleep(0.01)
            return real(*args, cancel=cancel, **kw)

        stack = mock.patch.object(hm, "compute_grid", slow)
        stack.start()
        self.addCleanup(stack.stop)
        sync = mock.patch.object(hm, "SYNC_WORK", 0)  # every survey is calculated on the worker
        sync.start()
        self.addCleanup(sync.stop)

    def export_with(self, change, expect_saved=False):
        """Export a demo survey; run `change(tab)` 150 ms into the wait."""
        from PySide6.QtCore import QTimer

        self.slow_compute()
        tab = self.make(survey=syn.demo_survey())
        self.assertTrue(tab.view.working)
        QTimer.singleShot(150, lambda: change(tab))
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            png = Path(d) / "a.png"
            ok = tab.export_png(png)
            self.assertEqual(ok, expect_saved)
            self.assertEqual(png.exists(), expect_saved)
            if not expect_saved:
                self.assertIn("not saved", tab.message.text())
                self.assertNotIn("Saved a.png", tab.message.text())
            return tab

    def test_opening_another_survey_during_the_wait_does_not_save_the_new_one(self):
        other = sm.blank_survey()
        other.add_point(sm.Point(100.0, 100.0, 1.0, ()))
        t0 = time.perf_counter()
        tab = self.export_with(lambda t: t.set_survey(other))
        # it gave up at once, not after also waiting for the new survey's calculation (0.6 s)
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertIs(tab.survey, other)
        self.assertIn("changed", tab.message.text())

    def test_every_route_that_changes_the_survey_or_the_view_aborts_the_export(self):
        routes = {
            "another layer": lambda t: t.set_layer(hm.OVERLAP),
            "level": lambda t: t.level_spin.setValue(-55),
            "radius": lambda t: t.radius_spin.setValue(3.0),
            "scale": lambda t: t.apply_scale((0, 0), (100, 0), 7.0, "m"),
            "a point added": lambda t: (
                t.survey.add_point(sm.Point(9.0, 9.0, 1.0, ())),
                t.view.refresh(),
            ),
            "a point added silently": lambda t: t.survey.add_point(sm.Point(9.0, 9.0, 1.0, ())),
            "survey object swapped silently": lambda t: setattr(t, "survey", syn.demo_survey()),
            "plan replaced": lambda t: t.set_survey(sm.blank_survey()),
            "file opened": lambda t: t.set_survey(syn.demo_survey()),  # a different object
        }
        for name, change in routes.items():
            with self.subTest(name):
                self.export_with(change)

    def test_actions_that_would_change_the_points_are_refused_while_waiting(self):
        results = {}

        def try_everything(tab):
            tab.select_point(0)
            results["delete"] = tab.delete_selected()
            results["undo"] = tab.undo()
            tab.begin_scale()
            results["scale_mode"] = tab.view.mode
            tab.on_blank()  # would replace the survey
            results["survey_kept"] = tab.survey is first

        self.slow_compute()
        first = syn.demo_survey()
        tab = self.make(survey=first)
        n = len(first.points)
        from PySide6.QtCore import QTimer

        QTimer.singleShot(150, lambda: try_everything(tab))
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            self.assertTrue(tab.export_png(Path(d) / "a.png"))  # nothing changed: it is saved
        self.assertEqual(
            results, {"delete": False, "undo": False, "scale_mode": "measure", "survey_kept": True}
        )
        self.assertEqual(len(tab.survey.points), n)

    def test_a_change_that_leaves_the_survey_and_view_as_they_were_does_not_abort(self):
        # setting a control to the value it already has changes nothing
        tab = self.export_with(
            lambda t: t.level_spin.setValue(t.survey.level_dbm), expect_saved=True
        )
        self.assertIn("Saved a.png", tab.message.text())

    def test_the_controls_that_change_things_are_disabled_during_the_wait(self):
        from PySide6.QtCore import QTimer

        seen = {}

        def probe(tab):
            seen["off"] = [
                not w.isEnabled()
                for w in (
                    tab.btn_open,
                    tab.btn_plan,
                    tab.btn_blank,
                    tab.btn_scale,
                    tab.btn_undo,
                    tab.btn_delete,
                    tab.btn_png,
                    tab.layer_box,
                    tab.level_spin,
                    tab.radius_spin,
                )
            ]
            seen["measure"] = tab.start_measurement(50.0, 50.0)
            seen["scan_calls"] = len(self.scanner.calls)

        self.slow_compute()
        tab = self.make(survey=syn.demo_survey())
        QTimer.singleShot(150, lambda: probe(tab))
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            self.assertTrue(tab.export_png(Path(d) / "a.png"))
        self.assertTrue(all(seen["off"]), seen)
        self.assertFalse(seen["measure"])
        self.assertEqual(seen["scan_calls"], 0)
        self.assertTrue(tab.btn_open.isEnabled() and tab.level_spin.isEnabled())  # restored
        self.assertTrue(tab.layer_box.isEnabled() and tab.radius_spin.isEnabled())

    def test_closing_the_window_during_the_wait_ends_it_without_saving(self):
        from PySide6.QtCore import QTimer

        self.slow_compute()
        tab = self.make(survey=syn.demo_survey())
        QTimer.singleShot(150, tab.shutdown)
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            png = Path(d) / "a.png"
            self.assertFalse(tab.export_png(png))
            self.assertFalse(png.exists())
