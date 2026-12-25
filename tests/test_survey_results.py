"""The Results page of the Survey tab, offscreen. No dialog is ever shown (Prompts is replaced)
and no test waits on the clock for anything but a safety limit."""

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QSpinBox

from qt_env import ensure_app, wait_prediction
from test_survey_ui import FakePrompts, FakeScanner
from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import report, survey_file, ui
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.survey_ui import SurveyTab

APP = ensure_app()
SAFETY_S = 60.0  # a limit so a bug fails the test instead of hanging it; never a speed need


class ResultPrompts(FakePrompts):
    def __init__(self):
        super().__init__()
        self.pdf_path = None
        self.names_path = None
        self.inventory_path = None

    def save_pdf(self, parent, suggested):
        return self.pdf_path

    def open_names(self, parent):
        return self.names_path

    def save_inventory_csv(self, parent, suggested):
        return self.inventory_path


def wait_results(tab, safety=SAFETY_S):
    """Poll until the page has finished calculating. Event-driven: no fixed sleep."""
    panel = tab.results
    if panel._debounce.isActive():  # what the timer would do after its delay
        panel._debounce.stop()
        panel.refresh()
    end = time.monotonic() + safety
    while time.monotonic() < end:
        panel.poll()
        APP.processEvents()
        if not panel.busy and panel._thread is not None and not panel._thread.is_alive():
            panel.poll()
            if not panel.busy:
                wait_prediction(tab)  # a report also waits for the planning prediction
                return
        time.sleep(0.002)
    raise AssertionError("the results did not finish")


class ResultsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wf-results-16-")
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(hm.set_ap_names, {})

    def make(self, survey=None):
        self.prompts = ResultPrompts()
        tab = SurveyTab(FakeScanner(), prompts=self.prompts, survey=survey or syn.demo_survey())
        tab.resize(900, 600)
        self.addCleanup(tab.shutdown)
        return tab


class ShowResultsTests(ResultsCase):
    def test_the_demo_survey_shows_a_result_findings_and_an_inventory(self):
        tab = self.make()
        self.assertFalse(tab.results_visible())
        tab.show_results()
        self.assertTrue(tab.results_visible())
        self.assertTrue(tab.results.busy)  # shown as working, not frozen
        self.assertTrue(tab.results.status.text().startswith("Calculating"))
        wait_results(tab)
        r = tab.results
        self.assertTrue(r.overall.text().startswith("FAIL"))
        self.assertEqual(r.checks.rowCount(), 3)
        self.assertIn("Weak coverage", r.findings.toPlainText())
        self.assertEqual(r.inventory.rowCount(), len(r.analysis.inventory))
        self.assertTrue(r.is_current())
        tab.show_map()
        self.assertFalse(tab.results_visible())

    def test_opening_an_old_schema_1_file_then_showing_results(self):
        doc = json.loads(survey_file.dumps(syn.demo_survey()))
        doc["schema"] = 1
        del doc["requirement"], doc["ap_names"], doc["ap_positions"]
        for key in ("walls", "virtual_aps", "wall_losses", "exponent_n", "sticky_gap_db"):
            del doc[key]  # schema 4 and 5
        for p in doc["points"]:
            p.pop("active", None)
        doc["level_dbm"] = -71
        path = self.dir / "old.wfsurvey"
        path.write_text(json.dumps(doc), encoding="utf-8")
        tab = self.make(sm.blank_survey())
        self.assertTrue(tab.open_survey_file(path))
        tab.show_results()
        wait_results(tab)
        self.assertEqual(tab.results.analysis.requirement.primary_dbm, -71)
        self.assertEqual(tab.results.profile_box.currentText(), "Custom")
        self.assertTrue(tab.results.checks.rowCount() == 3)

    def test_a_partly_judged_survey_is_not_shown_as_a_pass(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        s.points.append(
            sm.Point(
                200.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, None, "unknown"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        tab = self.make(s)
        tab.show_results()
        wait_results(tab)
        self.assertEqual(tab.results.overall.text(), "Not fully judged")
        self.assertEqual(tab.results.checks.item(2, 3).text(), "NOT JUDGED")  # nothing judged
        self.assertIn("Co-channel crowding not judged", tab.results.findings.toPlainText())

    def test_a_check_with_a_gap_never_reads_pass_on_screen(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        s.points.append(
            sm.Point(
                60.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, None, "unknown"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        s.points.append(
            sm.Point(
                740.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, 36, "5 GHz"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        tab = self.make(s)
        tab.show_results()
        wait_results(tab)
        checks = tab.results.checks
        self.assertEqual(tab.results.overall.text(), "Not fully judged")
        self.assertEqual(
            [checks.item(r, 3).text() for r in range(3)], ["PASS", "PASS", "NOT FULLY JUDGED"]
        )
        self.assertIsNone(tab.results.analysis.checks[2].passed)

    def test_the_mask_checkbox_says_what_it_covers(self):
        tab = self.make()
        self.assertIn("AP names", tab.results.mask_box.text())
        self.assertFalse(tab.results.mask_box.isChecked())

    def test_a_blank_survey_is_not_judged_and_says_why(self):
        tab = self.make(sm.blank_survey())
        tab.show_results()
        wait_results(tab)
        self.assertEqual(tab.results.overall.text(), "Not judged")
        self.assertIn("no measured points", tab.results.status.text())
        self.assertEqual(tab.results.checks.rowCount(), 0)

    def test_the_demo_window_shows_results_from_its_survey_tab(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        tab = win.survey_tab
        tab.show_results()
        wait_results(tab)
        self.assertTrue(tab.results.overall.text().startswith("FAIL"))

    def test_results_cannot_be_opened_while_a_measurement_runs(self):
        scanner = FakeScanner()
        scanner.release.clear()
        tab = self.make()
        tab.scan_fn = scanner
        self.addCleanup(scanner.release.set)
        self.assertTrue(tab.start_measurement(50.0, 50.0))
        tab.show_results()
        self.assertFalse(tab.results_visible())
        self.assertFalse(tab.btn_results.isEnabled())
        scanner.release.set()


class RequirementEditingTests(ResultsCase):
    def test_choosing_a_profile_sets_the_numbers_and_the_maps_pass_level(self):
        tab = self.make()
        r = tab.results
        tab.survey.mark_clean()
        r.profile_box.setCurrentIndex(r.profile_box.findData(sm.PROFILE_DATA))
        want = sm.PRESETS[sm.PROFILE_DATA]
        self.assertEqual(tab.survey.requirement, want)
        self.assertEqual(r.primary_spin.value(), want.primary_dbm)
        self.assertEqual(tab.survey.level_dbm, want.primary_dbm)
        self.assertEqual(tab.level_spin.value(), want.primary_dbm)
        self.assertTrue(tab.survey.dirty)

    def test_editing_a_number_makes_the_profile_custom_and_a_match_names_the_profile(self):
        tab = self.make()
        r = tab.results
        r.primary_spin.setValue(-61)
        self.assertEqual(r.profile_box.currentData(), sm.PROFILE_CUSTOM)
        self.assertEqual(tab.survey.requirement.primary_dbm, -61)
        self.assertEqual(tab.survey.requirement.profile, sm.PROFILE_CUSTOM)
        v = sm.PRESETS[sm.PROFILE_SCANNERS]
        r.primary_spin.setValue(v.primary_dbm)
        r.second_spin.setValue(v.second_dbm)
        r.max_spin.setValue(v.cochannel_max)
        r.co_spin.setValue(v.cochannel_dbm)
        self.assertEqual(r.profile_box.currentData(), sm.PROFILE_SCANNERS)
        self.assertEqual(tab.survey.requirement, v)

    def test_the_requirement_is_saved_with_the_survey_and_comes_back(self):
        tab = self.make()
        tab.results.second_spin.setValue(-66)
        path = self.dir / "s.wfsurvey"
        self.assertTrue(tab.save(path))
        again = self.make(sm.blank_survey())
        self.assertTrue(again.open_survey_file(path))
        self.assertEqual(again.results.second_spin.value(), -66)
        self.assertEqual(again.results.profile_box.currentData(), sm.PROFILE_CUSTOM)

    def test_an_edit_while_calculating_drops_the_old_result(self):
        release = threading.Event()
        real = an.analyse

        def slow(*args, **kwargs):
            release.wait(SAFETY_S)
            return real(*args, **kwargs)

        tab = self.make()
        self.addCleanup(release.set)
        with mock.patch.object(an, "analyse", slow):
            tab.show_results()
            first_thread = tab.results._thread
            tab.results.primary_spin.setValue(-60)  # stale at once
            self.assertFalse(tab.results.busy)
            tab.results.refresh()  # what the debounce timer does
            second_thread = tab.results._thread
            self.assertIsNot(first_thread, second_thread)
            release.set()
            wait_results(tab)
            first_thread.join(SAFETY_S)
        self.assertEqual(tab.results.analysis.requirement.primary_dbm, -60)
        self.assertTrue(tab.results.is_current())


class OnlyTheSurveyAskedFor(ResultsCase):
    def test_a_calculation_for_the_previous_survey_is_stopped_and_never_shown_or_saved(self):
        """The first survey's calculation finishes while the second one is still running;
        its result must be dropped, not shown or saved in the meantime."""
        events = {}
        real = an.analyse

        def slow(snap, *args, **kwargs):
            events[len(snap.points)].wait(SAFETY_S)
            return real(snap, *args, **kwargs)

        tab = self.make()
        other = sm.blank_survey()
        other.add_point(
            sm.Point(100.0, 100.0, 1.7e9, (sm.Reading("02:00:00:00:00:01", "Z", -50, 36, "5 GHz"),))
        )
        events[len(tab.survey.points)] = threading.Event()
        events[len(other.points)] = threading.Event()
        self.addCleanup(lambda: [e.set() for e in events.values()])
        with mock.patch.object(an, "analyse", slow):
            tab.show_results()
            first = tab.results._thread
            self.assertFalse(tab.results.export_pdf(self.dir / "early.pdf"))  # still busy
            tab.set_survey(other)  # another survey replaces it while the first is calculating
            events[len(syn.demo_survey().points)].set()  # the OLD calculation finishes first
            first.join(SAFETY_S)
            self.assertFalse(first.is_alive())
            tab.results.poll()
            self.assertIsNone(tab.results.analysis)  # its result was dropped
            self.assertTrue(tab.results.busy)  # the new survey's calculation is still running
            self.assertFalse(tab.results.export_pdf(self.dir / "early.pdf"))
            events[len(other.points)].set()
            wait_results(tab)
        a = tab.results.analysis
        self.assertEqual(len(a.snapshot.points), 1)
        self.assertEqual(a.token[0], id(other))
        self.assertFalse((self.dir / "early.pdf").exists())

    def test_a_finished_result_waiting_to_be_picked_up_is_dropped_when_the_survey_changes(self):
        events = {}
        real = an.analyse

        def slow(snap, *args, **kwargs):
            events[len(snap.points)].wait(SAFETY_S)
            return real(snap, *args, **kwargs)

        tab = self.make()
        other = sm.blank_survey()
        other.add_point(
            sm.Point(100.0, 100.0, 1.7e9, (sm.Reading("02:00:00:00:00:01", "Z", -50, 36, "5 GHz"),))
        )
        events[len(tab.survey.points)] = threading.Event()
        events[len(other.points)] = threading.Event()
        self.addCleanup(lambda: [e.set() for e in events.values()])
        with mock.patch.object(an, "analyse", slow):
            tab.show_results()
            first = tab.results._thread
            events[len(tab.survey.points)].set()  # it finishes completely ...
            first.join(SAFETY_S)
            self.assertFalse(first.is_alive())
            tab.set_survey(other)  # ... but the page has not picked the result up yet
            tab.results.poll()
            self.assertIsNone(tab.results.analysis)
            self.assertTrue(tab.results.busy)
            self.assertFalse(tab.results.export_pdf(self.dir / "early.pdf"))
            events[len(other.points)].set()
            wait_results(tab)
        self.assertEqual(len(tab.results.analysis.snapshot.points), 1)
        self.assertFalse((self.dir / "early.pdf").exists())

    def test_the_pdf_is_refused_when_the_survey_changed_since_the_result(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        path = self.dir / "a.pdf"
        self.assertTrue(tab.results.export_pdf(path))
        n = len(tab.results.analysis.snapshot.points)
        tab.survey.add_point(
            sm.Point(30.0, 30.0, 1.7e9, (sm.Reading("02:00:00:00:00:01", "Z", -50, 36, "5 GHz"),))
        )  # changed behind the page's back
        later = self.dir / "b.pdf"
        self.assertFalse(tab.results.export_pdf(later))
        self.assertFalse(later.exists())
        self.assertIn("not saved", tab.results.status.text())
        wait_results(tab)  # the refusal started a recalculation
        self.assertTrue(tab.results.export_pdf(later))
        self.assertEqual(len(tab.results.analysis.snapshot.points), n + 1)

    def test_each_kind_of_change_makes_the_result_stale(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        r = tab.results
        steps = {
            "requirement": lambda: tab.survey.set_requirement(
                replace(tab.survey.requirement, cochannel_max=7, profile=sm.PROFILE_CUSTOM)
            ),
            "radius": lambda: tab.survey.set_radius(5.5),
            "names": lambda: tab.survey.set_ap_names({"02:00:00:00:00:01": "n"}),
            "scale": lambda: tab.survey.set_scale(sm.Scale(33.0, "m")),
            "point": lambda: tab.survey.remove_point(0),
        }
        for why, step in steps.items():
            r.refresh()
            wait_results(tab)
            self.assertTrue(r.is_current(), why)
            step()
            self.assertFalse(r.is_current(), why)
            self.assertFalse(r.export_pdf(self.dir / f"{why}.pdf"), why)
            wait_results(tab)
        self.assertEqual([p.name for p in self.dir.iterdir()], [])

    def test_the_survey_tab_tells_the_page_when_points_scale_or_radius_change(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        tab.undo()  # nothing to undo: no change
        self.assertTrue(tab.results.is_current())
        tab.survey.remove_point(0)
        tab._after_points_changed()
        self.assertFalse(tab.results.is_current())
        self.assertIn("out of date", tab.results.status.text())
        self.assertTrue(tab.results._debounce.isActive())
        tab.results._debounce.stop()
        tab.results.refresh()
        wait_results(tab)
        tab.radius_spin.setValue(tab.radius_spin.value() + 1)
        self.assertFalse(tab.results.is_current())


class OutputTests(ResultsCase):
    def calculated(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        return tab

    def test_save_pdf_through_the_dialog_adds_the_suffix_and_asks_before_replacing(self):
        tab = self.calculated()
        self.prompts.pdf_path = str(self.dir / "report")
        (self.dir / "report.pdf").write_bytes(b"old")
        self.prompts.overwrite_answer = False
        tab.results.on_save_pdf()
        self.assertEqual(self.prompts.overwrite_asked, ["report.pdf"])
        self.assertEqual((self.dir / "report.pdf").read_bytes(), b"old")
        self.prompts.overwrite_answer = True
        tab.results.on_save_pdf()
        self.assertTrue((self.dir / "report.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertIn("Saved report.pdf", tab.results.status.text())
        self.assertEqual(self.prompts.errors, [])

    def test_cancelling_the_dialog_writes_nothing(self):
        tab = self.calculated()
        self.prompts.pdf_path = None
        tab.results.on_save_pdf()
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_the_mask_option_is_off_and_is_passed_on(self):
        tab = self.calculated()
        r = tab.results
        self.assertFalse(r.mask_box.isChecked())
        self.assertIn("real network", r.mask_box.parent().findChildren(type(r.status))[-1].text())
        seen = []
        with mock.patch.object(
            report,
            "write_pdf",
            side_effect=lambda path, a, options, **kw: seen.append(options) or 3,
        ):
            r.export_pdf(self.dir / "x.pdf")
            r.mask_box.setChecked(True)
            r.export_pdf(self.dir / "x.pdf")
        self.assertEqual([o.mask for o in seen], [False, True])

    def test_a_report_error_is_shown_not_raised(self):
        tab = self.calculated()
        with mock.patch.object(report, "write_pdf", side_effect=report.ReportError("disk full")):
            self.assertFalse(tab.results.export_pdf(self.dir / "x.pdf"))
        self.assertEqual(self.prompts.errors, [("Save report", "disk full")])

    def test_inventory_csv_through_the_dialog_and_when_it_cannot_be_written(self):
        tab = self.calculated()
        self.prompts.inventory_path = str(self.dir / "inv.csv")
        tab.results.on_export_inventory()
        text = (self.dir / "inv.csv").read_text(encoding="utf-8-sig")
        self.assertTrue(text.startswith("ap,name,bssids,ssids"))
        self.assertEqual(len(text.splitlines()) - 1, len(tab.results.analysis.inventory))
        self.assertFalse(tab.results.export_inventory(self.dir / "no" / "such" / "inv.csv"))
        self.assertEqual(len(self.prompts.errors), 1)

    def test_the_pdf_of_the_page_is_a_pdf_of_that_survey(self):
        tab = self.calculated()
        cap = []
        real = report.write_pdf
        with mock.patch.object(
            report, "write_pdf", side_effect=lambda p, a, o, **kw: real(p, a, o, capture=cap, **kw)
        ):
            self.assertTrue(tab.results.export_pdf(self.dir / "r.pdf"))
        self.assertTrue((self.dir / "r.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertIn("Requirement: Voice and video", cap)


class ApNamesTests(ResultsCase):
    def names_file(self, text, name="names.csv"):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_importing_names_labels_and_groups_the_aps_through_the_override_hook(self):
        tab = self.make()
        tab.survey.mark_clean()
        before = len(an.build_inventory(an.snapshot_of(tab.survey)))
        path = self.names_file(
            "bssid,name\n02:00:5e:00:53:10,Core\n02:00:5e:00:53:11,Core\n"
            "02:00:5e:00:53:12,Core\n02:00:5e:00:53:99,Elsewhere\n"
        )
        self.assertTrue(tab.import_ap_names(path))
        self.assertEqual(tab.survey.ap_names["02:00:5e:00:53:10"], "Core")
        self.assertEqual(hm.AP_NAME_OVERRIDES, tab.survey.ap_names)
        self.assertTrue(tab.survey.dirty)
        self.assertIn("Imported 4 names; 3 match", tab.message.text())
        inv = an.build_inventory(an.snapshot_of(tab.survey))
        # :10 :11 :12 are named Core: two radios (5 GHz channels 36 and 149), two rows
        self.assertEqual(sorted(e.name for e in inv).count("Core"), 2)
        self.assertEqual(len(inv), before)

    def test_a_bad_file_changes_nothing(self):
        tab = self.make()
        good = self.names_file("02:00:5e:00:53:10,Core\n")
        self.assertTrue(tab.import_ap_names(good))
        tab.survey.mark_clean()
        snapshot = dict(tab.survey.ap_names)
        for why, data in {
            "second line bad": "02:00:5e:00:53:11,Fine\nbogus,Nope\n",
            "no names": "bssid,name\n",
            "not utf-8": b"02:00:5e:00:53:11,caf\xe9\n",
        }.items():
            path = self.dir / "bad.csv"
            path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
            self.assertFalse(tab.import_ap_names(path), why)
            self.assertEqual(tab.survey.ap_names, snapshot, why)
            self.assertEqual(hm.AP_NAME_OVERRIDES, snapshot, why)
            self.assertFalse(tab.survey.dirty, why)
        empty = [t for _, t in self.prompts.errors if "no names" in t]
        self.assertTrue(empty and all("Nothing was imported" in t for t in empty))
        self.assertFalse(tab.import_ap_names(self.dir / "missing.csv"))
        self.assertEqual(len(self.prompts.errors), 4)
        self.assertTrue(all(t == "AP names" for t, _ in self.prompts.errors))

    def test_names_belong_to_their_survey_and_are_saved_with_it(self):
        tab = self.make()
        self.assertTrue(tab.import_ap_names(self.names_file("02:00:5e:00:53:10,Core\n")))
        path = self.dir / "named.wfsurvey"
        self.assertTrue(tab.save(path))
        tab.set_survey(sm.blank_survey())  # another survey: no names
        self.assertEqual(hm.AP_NAME_OVERRIDES, {})
        self.assertTrue(tab.open_survey_file(path))
        self.assertEqual(hm.AP_NAME_OVERRIDES, {"02:00:5e:00:53:10": "Core"})

    def test_the_dialog_path_and_the_button(self):
        tab = self.make()
        self.prompts.names_path = None
        tab.on_import_names()
        self.assertEqual(tab.survey.ap_names, {})
        self.prompts.names_path = str(self.names_file("02:00:5e:00:53:10,Core\n"))
        tab.show_results()
        wait_results(tab)
        tab.results.btn_names.click()
        self.assertEqual(tab.survey.ap_names, {"02:00:5e:00:53:10": "Core"})
        self.assertFalse(tab.results.is_current())  # the names changed what the result says
        wait_results(tab)
        self.assertIn("Core", [e.name for e in tab.results.analysis.inventory])

    def test_not_while_measuring(self):
        scanner = FakeScanner()
        scanner.release.clear()
        tab = self.make()
        tab.scan_fn = scanner
        self.addCleanup(scanner.release.set)
        tab.start_measurement(50.0, 50.0)
        self.assertFalse(tab.import_ap_names(self.names_file("02:00:5e:00:53:10,Core\n")))
        self.assertEqual(tab.survey.ap_names, {})
        scanner.release.set()


def settle(n=6):
    for _ in range(n):
        APP.processEvents()


class LayoutTests(ResultsCase):
    def test_every_control_is_visible_and_not_clipped_at_the_smallest_window(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        win.resize(win.minimumSize())
        win.show()
        settle()
        win.tabs.setCurrentIndex(ui.TAB_NAMES.index("survey"))
        settle()
        tab = win.survey_tab
        tab.show_results()
        wait_results(tab)
        settle()
        panel = tab.results
        self.assertEqual(win.size(), win.minimumSize())
        self.assertLessEqual(panel.minimumSizeHint().width(), panel.width())
        self.assertLessEqual(panel.minimumSizeHint().height(), panel.height())
        self.assertGreaterEqual(panel.tabs.height(), 100)  # room left to read the results
        area = panel.rect()
        seen = 0
        controls = [
            w
            for kind in (QPushButton, QCheckBox, QSpinBox, QComboBox)
            for w in panel.findChildren(kind)
        ]
        for w in controls:
            if not w.isVisible():
                continue
            seen += 1
            corner = w.mapTo(panel, w.rect().bottomRight())
            self.assertTrue(area.contains(w.mapTo(panel, w.rect().topLeft())), type(w).__name__)
            self.assertTrue(area.contains(corner), type(w).__name__)
            self.assertGreaterEqual(w.width(), w.minimumSizeHint().width(), type(w).__name__)
        self.assertGreaterEqual(seen, 8)  # back, profile, edit, 3 buttons, 2 check boxes
        self.assertGreaterEqual(panel.findings.height(), 100)  # the findings have room
        # every requirement row is fully visible: no scrolling to reach the third one
        scroll = panel.split.widget(0)
        last = panel.checks.rowCount() - 1
        self.assertEqual(last, 2)
        bottom = panel.checks.mapTo(scroll.viewport(), panel.checks.rect().bottomLeft()).y()
        self.assertLessEqual(bottom, scroll.viewport().height())
        self.assertGreaterEqual(
            panel.checks.height(),
            panel.checks.horizontalHeader().height()
            + sum(panel.checks.rowHeight(r) for r in range(last + 1)),
        )
        self.assertGreater(panel.findings.viewport().height(), 80)
        panel.btn_edit.setChecked(True)  # the four numbers can be shown; they fit too
        settle()
        for w in (panel.primary_spin, panel.second_spin, panel.max_spin, panel.co_spin):
            self.assertTrue(w.isVisible())
            self.assertTrue(area.contains(w.mapTo(panel, w.rect().bottomRight())))
        self.assertGreaterEqual(panel.findings.height(), 60)  # still usable with them shown
        for i in range(panel.tabs.count()):  # every tab can be opened and is not empty-sized
            panel.tabs.setCurrentIndex(i)
            settle(2)
            self.assertGreater(panel.tabs.currentWidget().height(), 40)

    def test_the_map_page_still_fits_across_with_the_new_button(self):
        tab = self.make()
        self.assertLessEqual(tab.map_page.minimumSizeHint().width(), 880)


class ContrastTests(ResultsCase):
    def check(self, palette):
        from PySide6.QtGui import QPalette

        from wifi_analyzer import theme

        label = theme.MutedLabel("secondary text")
        self.addCleanup(label.deleteLater)
        APP.setPalette(palette)
        settle()
        shown = label.palette().color(QPalette.ColorRole.WindowText)
        window = label.palette().color(QPalette.ColorRole.Window)
        return theme.contrast_ratio(shown, window), shown

    def test_secondary_text_reads_at_4_5_to_1_in_light_and_dark_and_follows_a_switch(self):
        from wifi_analyzer import theme

        self.addCleanup(lambda: APP.setPalette(APP.style().standardPalette()))
        light, c_light = self.check(theme.light_palette())
        dark, c_dark = self.check(theme.dark_palette())
        self.assertGreaterEqual(light, 4.5)
        self.assertGreaterEqual(dark, 4.5)
        self.assertNotEqual(c_light.name(), c_dark.name())
        std, _ = self.check(APP.style().standardPalette())
        self.assertGreaterEqual(std, 4.5)

    def test_the_floor_bites_when_the_plain_fade_would_be_too_faint(self):
        from PySide6.QtGui import QColor, QPalette

        from wifi_analyzer import theme

        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#ffffff"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#595959"))
        window, text = QColor("#ffffff"), QColor("#595959")
        self.assertLess(theme.contrast_ratio(theme.mix(text, window, 0.62), window), 4.5)
        self.assertGreaterEqual(theme.contrast_ratio(theme.muted_color(pal), window), 4.5)

    def test_a_label_that_switches_theme_while_it_exists_is_updated(self):
        from PySide6.QtGui import QPalette

        from wifi_analyzer import theme

        self.addCleanup(lambda: APP.setPalette(APP.style().standardPalette()))
        APP.setPalette(theme.light_palette())
        label = theme.MutedLabel("x")
        settle()
        before = label.palette().color(QPalette.ColorRole.WindowText).name()
        APP.setPalette(theme.dark_palette())
        settle()
        self.assertNotEqual(label.palette().color(QPalette.ColorRole.WindowText).name(), before)

    def test_the_old_disabled_label_pattern_was_below_4_5(self):
        """Why the helper exists: Qt's disabled text colour is far below the floor."""
        from PySide6.QtGui import QPalette

        from wifi_analyzer import theme

        pal = theme.light_palette()
        dis = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        self.assertLess(theme.contrast_ratio(dis, pal.color(QPalette.ColorRole.Window)), 4.5)

    def test_no_survey_module_greys_text_by_disabling_it(self):
        import re

        from test_report import ROOT

        pattern = re.compile(r"\.setEnabled\(False\)\s*(#.*)?\n")
        offenders = []
        for name in ("survey_results.py", "survey_ui.py", "survey_view.py"):
            text = (ROOT / "wifi_analyzer" / name).read_text(encoding="utf-8")
            for m in re.finditer(r"(\w+)\.setEnabled\(False\)", text):
                offenders.append((name, m.group(0)))
        self.assertEqual(offenders, [])
        self.assertTrue(pattern.search("lab.setEnabled(False)  # grey\n"))  # the guard bites

    def test_the_results_page_uses_the_helper_for_every_secondary_label(self):
        from wifi_analyzer import theme

        tab = self.make()
        muted = tab.results.findChildren(theme.MutedLabel)
        self.assertGreaterEqual(len(muted), 3)  # defaults hint, area note, privacy hint
        self.assertTrue(all(isinstance(w, theme.MutedLabel) for w in (tab.ap_hint, tab.readout)))


class NoNestedLoopTests(ResultsCase):
    def test_showing_results_and_saving_start_no_event_loop(self):
        tab = self.make()
        with mock.patch(
            "PySide6.QtCore.QEventLoop.exec", side_effect=AssertionError("nested loop")
        ):
            tab.show_results()
            wait_results(tab)
            self.assertTrue(tab.results.export_pdf(self.dir / "r.pdf"))


if __name__ == "__main__":
    unittest.main()
