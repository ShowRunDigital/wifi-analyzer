"""The comparison and the AP positions in the Survey tab, offscreen. No dialog is ever shown."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QImage, QPainter

from qt_env import ensure_app, wait_prediction
from test_heatmap import CVD, delta_e
from test_survey_results import ResultPrompts
from test_survey_ui import FakeScanner
from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import report, survey_file
from wifi_analyzer import survey_compare as sc
from wifi_analyzer import survey_compare_view as scv
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.survey_ui import DIFF_PREFIX, SurveyTab
from wifi_analyzer.survey_view import SceneStyle
from wifi_analyzer.viewport import Viewport

APP = ensure_app()
SAFETY_S = 60.0


class ComparePrompts(ResultPrompts):
    def __init__(self):
        super().__init__()
        self.compare_path = None
        self.compare_asked = 0

    def open_compare(self, parent):
        self.compare_asked += 1
        return self.compare_path


def wait_compare(tab, safety=SAFETY_S):
    """Poll until the comparison on hand matches the survey, or an error ended it."""
    if tab._compare_debounce.isActive():  # what the timer would do after its delay
        tab._compare_debounce.stop()
        tab._start_compare()
    end = time.monotonic() + safety
    while time.monotonic() < end:
        tab.poll_compare()
        APP.processEvents()
        if tab.comparison is not None or tab.other is None:
            return
        time.sleep(0.002)
    raise AssertionError("the comparison did not finish")


def wait_results(tab, safety=SAFETY_S):
    panel = tab.results
    if panel._debounce.isActive():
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


class CompareCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wf-compare-20-")
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(hm.set_ap_names, {})

    def make(self, survey=None, demo_other=None):
        self.prompts = ComparePrompts()
        tab = SurveyTab(
            FakeScanner(),
            prompts=self.prompts,
            survey=survey or syn.demo_survey(),
            demo_other=demo_other,
        )
        tab.resize(1000, 700)
        self.addCleanup(tab.shutdown)
        self.addCleanup(tab.deleteLater)
        return tab

    def other_file(self, survey=None, name="other.wfsurvey"):
        path = self.dir / name
        survey_file.save_survey(path, survey or syn.demo_survey_after())
        return path


class LoadingTests(CompareCase):
    def test_a_second_survey_is_compared_and_the_difference_layer_is_offered(self):
        tab = self.make()
        diff_items = [
            i
            for i in range(tab.layer_box.count())
            if str(tab.layer_box.itemData(i)).startswith("diff:")
        ]
        self.assertEqual(len(diff_items), 2)
        model = tab.layer_box.model()
        self.assertFalse(any(model.item(i).isEnabled() for i in diff_items))  # nothing to show yet
        self.assertTrue(tab.compare_with_file(self.other_file()))
        wait_compare(tab)
        self.assertIsNotNone(tab.comparison)
        self.assertTrue(all(model.item(i).isEnabled() for i in diff_items))
        self.assertEqual(tab.layer_box.currentData(), DIFF_PREFIX + hm.STRONGEST)
        self.assertEqual(tab.view.diff_kind, hm.STRONGEST)
        self.assertIs(tab.view.comparison, tab.comparison)
        self.assertEqual(tab.comparison.before.points, tab.other.points)  # the loaded file: before
        self.assertIn("Comparison ready", tab.message.text())

    def test_the_dialog_path_loads_the_chosen_file(self):
        tab = self.make()
        self.prompts.compare_path = str(self.other_file())
        tab.on_compare()
        wait_compare(tab)
        self.assertEqual(self.prompts.compare_asked, 1)
        self.assertIsNotNone(tab.comparison)
        self.prompts.compare_path = None
        tab.clear_comparison()
        tab.on_compare()  # cancelled dialog: nothing happens
        self.assertIsNone(tab.other)

    def test_a_different_plan_is_refused_with_the_reason_and_nothing_changes(self):
        tab = self.make()
        other = syn.demo_survey_after()
        other = sm.Survey(sm.Plan(600, 400, None), other.scale, [], radius_m=other.radius_m)
        path = self.dir / "small.wfsurvey"
        survey_file.save_survey(path, other)
        self.assertFalse(tab.compare_with_file(path))
        ((title, text),) = self.prompts.errors
        self.assertEqual(title, "Compare with")
        self.assertIn("different sizes", text)
        self.assertIsNone(tab.other)
        self.assertIsNone(tab.comparison)
        self.assertFalse(tab.btn_clear_cmp.isEnabled())

    def test_a_different_scale_and_a_different_picture_are_each_named(self):
        tab = self.make()
        s = syn.demo_survey_after()
        for label, other in (
            ("scales differ", sm.Survey(s.plan, sm.Scale(20.0, "m"), [], radius_m=5.0)),
            ("not the same", sm.Survey(sm.Plan(s.plan.width, s.plan.height, None), s.scale, [])),
        ):
            self.prompts.errors.clear()
            self.assertFalse(tab.set_other(other, "x"), label)
            self.assertIn(label, self.prompts.errors[0][1])

    def test_a_hostile_file_is_refused_like_any_survey_file(self):
        tab = self.make()
        for name, text in (
            ("bad.wfsurvey", "{"),
            ("evil.wfsurvey", json.dumps({"format": "wfsurvey", "schema": 99})),
            ("nan.wfsurvey", '{"format":"wfsurvey","schema":3,"x":NaN}'),
        ):
            path = self.dir / name
            path.write_text(text, encoding="utf-8")
            self.assertFalse(tab.compare_with_file(path), name)
        self.assertEqual(len(self.prompts.errors), 3)
        self.assertIsNone(tab.other)
        self.assertFalse(tab.compare_with_file(self.dir / "missing.wfsurvey"))

    def test_a_picture_that_does_not_decode_is_refused(self):
        tab = self.make()
        doc = json.loads(survey_file.dumps(syn.demo_survey_after()))
        import base64

        png = bytearray(base64.b64decode(doc["plan"]["png_base64"]))
        png[40:48] = b"\x00" * 8  # damage the pixel data, keep the header
        doc["plan"]["png_base64"] = base64.b64encode(bytes(png)).decode("ascii")
        path = self.dir / "damaged.wfsurvey"
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertFalse(tab.compare_with_file(path))
        self.assertIsNone(tab.other)

    def test_the_demo_walk_button_only_exists_in_demo(self):
        self.assertTrue(self.make(demo_other=syn.demo_survey_after).btn_demo_other.isEnabled())
        plain = self.make()
        self.assertTrue(plain.btn_demo_other.isHidden())
        self.assertFalse(plain.compare_with_demo())

    def test_clearing_forgets_the_other_survey_and_leaves_the_difference_layer(self):
        tab = self.make(demo_other=syn.demo_survey_after)
        tab.compare_with_demo()
        wait_compare(tab)
        tab.clear_comparison()
        self.assertIsNone(tab.other)
        self.assertIsNone(tab.view.comparison)
        self.assertIsNone(tab.view.diff_kind)
        self.assertEqual(tab.layer_box.currentData(), hm.STRONGEST)
        self.assertEqual(tab.view.mode, "measure")

    def test_opening_another_survey_drops_the_comparison(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        tab.set_survey(syn.demo_survey())
        self.assertIsNone(tab.other)
        self.assertIsNone(tab.comparison)
        self.assertIsNone(tab.view.diff_kind)

    def test_swapping_swaps_better_and_worse(self):
        tab = self.make(demo_other=syn.demo_survey_after)
        tab.compare_with_demo()
        wait_compare(tab)
        first = tab.comparison
        tab.swap_comparison()
        wait_compare(tab)
        second = tab.comparison
        self.assertIsNot(first, second)
        self.assertEqual(first.before.points, second.after.points)
        a, b = first.diffs[hm.STRONGEST], second.diffs[hm.STRONGEST]
        for x, y in zip(a.delta, b.delta, strict=True):
            if x is not None:
                self.assertAlmostEqual(x, -y, places=6)
        self.assertEqual(a.counts()[sc.C_BETTER], b.counts()[sc.C_WORSE])


class StaleTests(CompareCase):
    def test_a_change_to_the_open_survey_discards_the_comparison_and_recomputes_it(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        old = tab.comparison
        self.assertFalse(tab.comparison_pending())
        tab.survey.add_point(sm.Point(60.0, 60.0, 1.0, ()))
        tab.results.survey_changed()
        self.assertIsNone(tab.comparison)  # never shown for a survey it was not made from
        self.assertIsNone(tab.view.comparison)
        self.assertTrue(tab.comparison_pending())
        self.assertIn("out of date", tab.message.text())
        wait_compare(tab)
        self.assertIsNot(tab.comparison, old)
        self.assertEqual(len(tab.comparison.after.points), len(tab.survey.points))
        self.assertFalse(tab.comparison_pending())

    def test_a_late_result_for_an_older_survey_is_dropped(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        tab.survey.add_point(sm.Point(60.0, 60.0, 1.0, ()))
        tab.results.survey_changed()  # the first run is now for a survey that is gone
        wait_compare(tab)
        self.assertEqual(len(tab.comparison.after.points), len(tab.survey.points))

    def test_a_requirement_change_redoes_the_comparison_for_that_requirement(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        self.assertEqual(tab.comparison.requirement.profile, sm.PROFILE_VOICE)
        tab.results.profile_box.setCurrentIndex(tab.results.profile_box.findData(sm.PROFILE_DATA))
        wait_compare(tab)
        self.assertEqual(tab.comparison.requirement.profile, sm.PROFILE_DATA)

    def test_placing_an_ap_does_not_redo_the_comparison(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        first = tab.comparison
        tab.ap_pick.setCurrentIndex(0)
        tab.btn_place_ap.setChecked(True)
        tab.begin_place_ap()
        tab.layer_box.setCurrentIndex(tab.layer_box.findData(hm.STRONGEST))
        tab.view.set_mode("place_ap")
        self.assertTrue(tab.place_ap_at(100.0, 100.0))
        self.assertIs(tab.comparison, first)
        self.assertFalse(tab.comparison_pending())

    def test_measuring_is_off_while_a_difference_shows(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        self.assertEqual(tab.view.mode, "diff")
        before = len(tab.survey.points)
        self.assertFalse(tab.start_measurement(100.0, 100.0))
        tab.on_plan_click(100.0, 100.0)
        self.assertEqual(len(tab.survey.points), before)
        self.assertEqual(tab.view.scale_marks, [])
        tab.begin_scale()  # scale setting needs the plain map: it leaves the difference
        self.assertEqual(tab.view.mode, "scale")
        self.assertIsNone(tab.view.diff_kind)


class HeldWorkerTests(CompareCase):
    """A result that arrives late, for a survey that has since changed, is never shown."""

    def hold_first_run(self):
        """Make the first comparison finish its work, then wait for `release` before it reports."""
        release = threading.Event()
        real = sc.compare
        calls = []

        def compare(*args, **kwargs):
            n = len(calls)
            calls.append(n)
            kwargs["cancel"] = None  # this run computes to the end even though it is stale
            got = real(*args, **kwargs)
            if n == 0:
                self.assertTrue(release.wait(SAFETY_S))
            return got

        patcher = mock.patch.object(sc, "compare", compare)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        return release

    def wait_queued(self, tab, count):
        """Wait until the worker has put `count` results in its queue (no result is taken)."""
        end = time.monotonic() + SAFETY_S
        while tab._compare_runner._results.qsize() < count:
            self.assertLess(time.monotonic(), end, "the worker did not report")
            time.sleep(0.002)

    def test_a_result_for_the_survey_before_an_edit_is_never_shown(self):
        tab = self.make()
        release = self.hold_first_run()
        tab.compare_with_file(self.other_file())  # run 1: held after its work
        first_gen = tab._compare_runner.generation
        tab.survey.add_point(sm.Point(60.0, 60.0, 1.0, ()))
        tab.results.survey_changed()
        tab._compare_debounce.stop()
        tab._start_compare()  # run 2, for the edited survey; it is not held
        self.assertGreater(tab._compare_runner.generation, first_gen)
        self.wait_queued(tab, 1)  # run 2 is done, run 1 is still held
        release.set()
        self.wait_queued(tab, 2)  # the stale result is now queued after the good one
        tab.poll_compare()
        self.assertIsNotNone(tab.comparison)
        self.assertEqual(tab.comparison.token, tab.compare_token())
        self.assertEqual(len(tab.comparison.after.points), len(tab.survey.points))
        self.assertIs(tab.view.comparison, tab.comparison)

    def test_a_result_for_the_file_before_a_second_file_is_never_shown(self):
        tab = self.make()
        release = self.hold_first_run()
        tab.compare_with_file(self.other_file())  # run 1: held after its work
        tab.set_survey(syn.demo_survey())  # opening another survey drops the comparison
        self.assertIsNone(tab.other)
        smaller = syn.demo_survey_after()
        smaller.points = smaller.points[:20]
        self.assertTrue(tab.compare_with_file(self.other_file(smaller, "second.wfsurvey")))
        self.wait_queued(tab, 1)  # run 2 is done; run 1 is still held
        release.set()
        self.wait_queued(tab, 2)
        tab.poll_compare()
        self.assertIsNotNone(tab.comparison)
        self.assertEqual(len(tab.comparison.before.points), 20)  # the second file, not the first
        self.assertEqual(tab.comparison.token, tab.compare_token())

    def test_a_result_that_arrives_after_the_other_survey_was_cleared_is_dropped(self):
        tab = self.make()
        release = self.hold_first_run()
        tab.compare_with_file(self.other_file())
        tab.clear_comparison()
        release.set()
        self.wait_queued(tab, 1)
        tab.poll_compare()
        self.assertIsNone(tab.comparison)
        self.assertIsNone(tab.view.comparison)


class ResultsPageTests(CompareCase):
    def test_the_comparison_tab_shows_each_requirement_before_and_after(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        r = tab.results
        self.assertEqual(r.cmp_table.rowCount(), 3)
        before = r.cmp_table.item(0, 1).text()
        self.assertRegex(before, r"^\d+\.\d % of \d+ sq m$")
        self.assertRegex(r.cmp_table.item(0, 2).text(), r"^\d+\.\d %$")
        self.assertRegex(r.cmp_table.item(0, 3).text(), r"^[+-]\d+\.\d points$")
        self.assertIn(r.cmp_table.item(0, 4).text(), (sc.IMPROVED, sc.WORSE_VERDICT, sc.NO_CHANGE))
        self.assertEqual(r.cmp_table.item(2, 4).text(), sc.NOT_RATED)
        self.assertIn("After: the open survey", r.cmp_status.text())
        self.assertIn(f"{sc.NOISE_BAND_DB:g} dB", r.cmp_note.text())

    def test_with_nothing_loaded_it_says_so_and_while_calculating_it_says_that(self):
        tab = self.make()
        self.assertIn("No comparison", tab.results.cmp_status.text())
        self.assertEqual(tab.results.cmp_table.rowCount(), 0)
        tab.compare_with_file(self.other_file())
        self.assertIn("being calculated", tab.results.cmp_status.text())
        wait_compare(tab)

    def test_the_inventory_lists_a_position_for_every_ap_and_says_it_is_an_estimate(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        inv = tab.results.inventory
        self.assertEqual(inv.rowCount(), len(tab.results.analysis.inventory))
        for r in range(inv.rowCount()):
            self.assertIn("estimate", inv.item(r, 8).text())
        self.assertTrue(
            any("low confidence" in inv.item(r, 8).text() for r in range(inv.rowCount()))
        )


class PdfTests(CompareCase):
    def pdf(self, tab, mask=False):
        tab.show_results()
        wait_results(tab)
        tab.results.mask_box.setChecked(mask)
        cap = []
        real = report.write_pdf
        with mock.patch.object(
            report,
            "write_pdf",
            side_effect=lambda p, a, o, **kw: real(p, a, o, capture=cap, **kw),
        ) as spy:
            ok = tab.results.export_pdf(self.dir / "r.pdf")
        return ok, cap, spy

    def test_a_current_comparison_goes_into_the_report_and_none_means_no_section(self):
        tab = self.make()
        ok, cap, spy = self.pdf(tab)
        self.assertTrue(ok)
        self.assertNotIn("comparison", spy.call_args.kwargs)
        self.assertNotIn("Comparison with another walk", cap)
        self.assertIn("Estimated access point positions", cap)
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        ok, cap, spy = self.pdf(tab)
        self.assertTrue(ok)
        self.assertIs(spy.call_args.kwargs["comparison"], tab.comparison)
        self.assertIn("Comparison with another walk", cap)
        self.assertIn("Difference map: strongest signal", cap)
        self.assertIn("Difference map: second-strongest AP", cap)
        self.assertTrue((self.dir / "r.pdf").read_bytes().startswith(b"%PDF-"))

    def test_a_report_is_not_written_while_the_comparison_is_out_of_date(self):
        tab = self.make()
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        tab.show_results()
        wait_results(tab)
        tab.compare_stale()  # as if the survey had just changed under the page
        with mock.patch.object(report, "write_pdf") as write:
            self.assertFalse(tab.results.export_pdf(self.dir / "r.pdf"))
        write.assert_not_called()
        self.assertIn("comparison", tab.results.status.text())
        self.assertFalse((self.dir / "r.pdf").exists())

    def test_masking_covers_the_ap_names_in_the_new_sections_too(self):
        survey = syn.demo_survey()
        heard = sorted({r.bssid for p in survey.points for r in p.readings})
        survey.ap_names = {heard[0]: "Secret-Lobby-AP", heard[1]: "Secret-Lab-AP"}
        tab = self.make(survey)
        tab.compare_with_file(self.other_file())
        wait_compare(tab)
        ok, cap, _ = self.pdf(tab, mask=False)
        self.assertTrue(any("Secret-Lobby-AP" in t for t in cap))  # the names are there to hide
        ok, cap, _ = self.pdf(tab, mask=True)
        self.assertTrue(ok)
        text = "\n".join(cap)
        for secret in ("Secret-Lobby-AP", "Secret-Lab-AP", "Corp-Staff", "Corp-Guest", "02:00:5e"):
            self.assertNotIn(secret, text, secret)
        self.assertIn("Estimated access point positions", text)
        self.assertIn("Comparison with another walk", text)
        self.assertNotIn("other.wfsurvey", text)  # no file name of the other survey


class PlacementTests(CompareCase):
    def test_estimates_are_shown_by_default_and_the_box_hides_them(self):
        tab = self.make()
        self.assertEqual(
            len(tab.view.ap_marks), len(an.build_inventory(an.snapshot_of(tab.survey)))
        )
        self.assertTrue(all(m.is_estimate for m in tab.view.ap_marks))
        self.assertTrue(tab.view.show_aps)
        tab.aps_box.setChecked(False)
        self.assertFalse(tab.view.show_aps)
        self.assertEqual(tab.view._marks(), [])

    def test_placing_an_ap_by_clicking_the_plan_stores_it_and_it_survives_a_save(self):
        tab = self.make()
        tab.survey.mark_clean()
        tab.ap_pick.setCurrentIndex(1)
        number = int(tab.ap_pick.currentText().split()[1])
        estimate = next(m for m in tab.view.ap_marks if m.number == number)
        tab.btn_place_ap.setChecked(True)
        tab.begin_place_ap()
        self.assertEqual(tab.view.mode, "place_ap")
        tab.on_plan_click(123.0, 234.0)  # the click goes to the placement, not a measurement
        self.assertEqual(len(tab.survey.points), len(syn.demo_survey().points))
        self.assertEqual(tab.view.mode, "measure")
        self.assertFalse(tab.btn_place_ap.isChecked())
        placed = next(m for m in tab.view.ap_marks if m.number == number)
        self.assertEqual((placed.source, placed.x, placed.y), ("by hand", 123.0, 234.0))
        self.assertNotEqual((placed.x, placed.y), (estimate.x, estimate.y))
        self.assertEqual(placed.estimate, (estimate.x, estimate.y))
        self.assertTrue(tab.survey.dirty)
        path = self.dir / "placed.wfsurvey"
        self.assertTrue(tab.save(path))
        back = survey_file.load_survey(path)
        self.assertEqual(list(back.ap_positions.values()), [(123.0, 234.0)])
        self.assertEqual(back, tab.survey)

    def test_the_hand_position_makes_the_results_stale_and_is_in_the_inventory(self):
        tab = self.make()
        tab.show_results()
        wait_results(tab)
        self.assertTrue(tab.results.is_current())
        tab.show_map()
        tab.ap_pick.setCurrentIndex(0)
        tab.place_ap_at(50.0, 60.0)
        self.assertFalse(tab.results.is_current())
        tab.show_results()
        wait_results(tab)
        inv = tab.results.inventory
        self.assertTrue(
            any("placed by hand" in inv.item(r, 8).text() for r in range(inv.rowCount()))
        )

    def test_removing_a_placement_brings_the_estimate_back(self):
        tab = self.make()
        tab.ap_pick.setCurrentIndex(0)
        self.assertFalse(tab.btn_unplace_ap.isEnabled())
        tab.place_ap_at(50.0, 60.0)
        self.assertTrue(tab.btn_unplace_ap.isEnabled())
        self.assertTrue(tab.remove_ap_placement())
        self.assertTrue(all(m.is_estimate for m in tab.view.ap_marks))
        self.assertEqual(tab.survey.ap_positions, {})
        self.assertFalse(tab.remove_ap_placement())

    def test_a_click_outside_the_plan_places_nothing(self):
        tab = self.make()
        self.assertFalse(tab.place_ap_at(-5.0, 10.0))
        self.assertFalse(tab.place_ap_at(10.0, tab.survey.plan.height + 1.0))
        self.assertEqual(tab.survey.ap_positions, {})

    def test_with_no_ap_heard_there_is_nothing_to_place(self):
        tab = self.make(sm.blank_survey())
        self.assertFalse(tab.btn_place_ap.isEnabled())
        tab.btn_place_ap.setChecked(True)
        tab.begin_place_ap()
        self.assertFalse(tab.btn_place_ap.isChecked())
        self.assertNotEqual(tab.view.mode, "place_ap")


class PaintingTests(CompareCase):
    def paint(self, cmp, kind, dark, size=(1200, 720)):
        """The difference layer alone, at one screen pixel per plan pixel, on its paper."""
        style = SceneStyle(
            dark, QColor("#191919" if dark else "#ffffff"), QColor("#666"), QColor("#06f")
        )
        img = QImage(QSize(*size), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(style.paper)
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = 1.0, 0.0, 0.0
        images = scv.diff_images(cmp.diffs[kind], dark)
        under = scv.diff_under(cmp, kind, images, None)
        p = QPainter(img)
        under(p, vp, style, QSize(*size), 1.0)
        p.end()
        return img

    def test_every_painted_cell_has_exactly_the_colour_of_its_class(self):
        cmp = sc.compare(
            an.snapshot_of(syn.demo_survey()),
            an.snapshot_of(syn.demo_survey_after()),
            sm.DEFAULT_REQUIREMENT,
        )
        for dark in (False, True):
            dg = cmp.diffs[hm.STRONGEST]
            img = self.paint(cmp, hm.STRONGEST, dark)
            checked = set()
            for i, cls in enumerate(dg.classes):
                x = int((i % dg.cols + 0.5) * dg.cell_px)
                y = int((i // dg.cols + 0.5) * dg.cell_px)
                if x >= img.width() or y >= img.height():
                    continue
                c = img.pixelColor(x, y)
                if cls < sc.N_CLASSES and cls not in (sc.C_MUCH_WORSE, sc.C_WORSE):
                    want = QColor(*sc.diff_rgb(cls, dark))
                    got = (c.red(), c.green(), c.blue())
                    for g, w in zip(got, (want.red(), want.green(), want.blue()), strict=True):
                        self.assertLessEqual(abs(g - w), 2, (cls, dark, got))
                    checked.add(cls)
                elif cls == sc.C_UNMEASURED:
                    self.assertEqual(c.rgb(), QColor("#191919" if dark else "#ffffff").rgb())
            self.assertGreaterEqual(len(checked), 3, dark)  # same, better and much better at least

    def test_a_worse_cell_is_never_blended_into_a_neighbour(self):
        before = sm.Survey(sm.Plan(800, 400, None), sm.Scale(40.0, "m"), radius_m=4.0)
        after = sm.Survey(before.plan, before.scale, radius_m=4.0)

        def r(v):
            return sm.Reading("02:00:00:00:01:01", "Corp", v, 36, "5 GHz")

        for x in (5, 6, 7):  # a row of points; the middle one gets much worse
            before.points.append(sm.Point(x * 40.0, 200.0, 1.0, (r(-60),)))
            after.points.append(sm.Point(x * 40.0, 200.0, 1.0, (r(-85 if x == 6 else -60),)))
        cmp = sc.compare(before, after, sm.DEFAULT_REQUIREMENT)
        dg = cmp.diffs[hm.STRONGEST]
        i = dg.index_at(6 * 40.0, 200.0)
        self.assertEqual(dg.classes[i], sc.C_MUCH_WORSE)
        colour, worse, stripe = scv.diff_images(dg, False)
        self.assertIsNone(stripe)
        self.assertIsNotNone(worse)  # worse cells carry a pattern as well as a colour
        px = colour.pixelColor(i % dg.cols, i // dg.cols)
        want = scv.diff_fill(sc.C_MUCH_WORSE, False)
        for got, wanted in zip(
            (px.red(), px.green(), px.blue()), (want.red(), want.green(), want.blue()), strict=True
        ):
            self.assertLessEqual(abs(got - wanted), 2)
        self.assertEqual(worse.pixelColor(i % dg.cols, i // dg.cols).alpha(), 255)

    def test_not_comparable_cells_are_striped_and_unmeasured_ones_are_untouched(self):
        def s(v):
            reading = sm.Reading("02:00:00:00:01:01", "C", v, 36, "5 GHz")
            return sm.Survey(
                sm.Plan(800, 400, None),
                sm.Scale(40.0, "m"),
                [sm.Point(200.0, 200.0, 1.0, (reading,))],
                radius_m=3.0,
            )

        after = s(-60)
        after.points.append(sm.Point(600.0, 200.0, 1.0, after.points[0].readings))
        cmp = sc.compare(s(-60), after, sm.DEFAULT_REQUIREMENT)
        dg = cmp.diffs[hm.STRONGEST]
        _colour, _worse, stripe = scv.diff_images(dg, False)
        self.assertIsNotNone(stripe)
        i = dg.index_at(600.0, 200.0)
        self.assertEqual(dg.classes[i], sc.C_NOT_COMPARABLE)
        self.assertEqual(stripe.pixelColor(i % dg.cols, i // dg.cols).alpha(), 255)
        far = dg.index_at(400.0, 40.0)
        self.assertEqual(dg.classes[far], sc.C_UNMEASURED)
        self.assertEqual(stripe.pixelColor(far % dg.cols, far // dg.cols).alpha(), 0)

    def test_the_diverging_colours_are_told_apart_on_both_papers_also_for_colour_blind(self):
        for dark, paper in ((False, (255, 255, 255)), (True, (25, 25, 25))):
            shown = [sc.diff_rgb(i, dark) for i in range(sc.N_CLASSES)]
            for kind in CVD:
                for i in range(sc.N_CLASSES):
                    for j in range(i + 1, sc.N_CLASSES):
                        self.assertGreaterEqual(
                            delta_e(shown[i], shown[j], kind), 13.0, (dark, kind, i, j)
                        )
                self.assertGreaterEqual(
                    delta_e(shown[2], paper, kind), 8.0, (dark, kind)
                )  # grey vs paper

    def test_each_arm_is_monotone_in_lightness_away_from_the_grey_middle(self):
        from test_heatmap import lab

        for dark in (False, True):
            lightness = [lab(sc.diff_rgb(i, dark))[0] for i in range(sc.N_CLASSES)]
            sign = -1 if dark else 1  # ends are darker on white paper, lighter on dark paper
            self.assertLess(sign * lightness[0], sign * lightness[1])
            self.assertLess(sign * lightness[1], sign * lightness[2])
            self.assertLess(sign * lightness[4], sign * lightness[3])
            self.assertLess(sign * lightness[3], sign * lightness[2])

    def test_the_checker_bites_on_a_bad_palette(self):
        bad = [(200, 60, 60), (201, 61, 61), (201, 201, 201), (60, 60, 200), (61, 61, 201)]
        self.assertLess(min(delta_e(bad[0], bad[1], k) for k in CVD), 13.0)

    def test_the_view_and_the_export_show_the_difference_not_the_heat(self):
        tab = self.make(demo_other=syn.demo_survey_after)
        tab.compare_with_demo()
        wait_compare(tab)
        view = tab.view
        view.resize(900, 500)
        img = view.render_export()
        self.assertGreater(img.width(), 700)
        self.assertEqual(
            view.value_text_at(-5.0, -5.0), "no measurement nearby in either walk"
        )  # off the plan: nothing is claimed
        text = view.value_text_at(5 * 40.0, 5 * 40.0)
        self.assertRegex(text, r"(unchanged|better|worse|much)")
        self.assertIn("before", text)
        path = self.dir / "diff.png"
        self.assertTrue(tab.export_png(path))
        self.assertTrue(QImage(str(path)).width() > 700)

    def test_exporting_while_the_comparison_is_missing_does_not_crash(self):
        tab = self.make()
        tab.view.diff_kind = hm.STRONGEST
        with self.assertRaises(ValueError):
            tab.view.render_export()

    def test_the_legend_mentions_every_pattern_and_the_noise_width(self):
        cmp = sc.compare(
            an.snapshot_of(syn.demo_survey()),
            an.snapshot_of(syn.demo_survey_after()),
            sm.DEFAULT_REQUIREMENT,
        )
        drawn = []
        real = QPainter.drawText

        def spy(self, *args):
            drawn.append(args[-1])
            return real(self, *args)

        img = QImage(900, 120, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor("#fff"))
        style = SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#06f"))
        p = QPainter(img)
        with mock.patch.object(QPainter, "drawText", spy):
            scv.paint_diff_legend(p, QRectF(0, 0, 900, 120), cmp, hm.STRONGEST, style)
        p.end()
        text = " | ".join(str(t) for t in drawn)
        for word in (
            "much worse",
            "unchanged",
            "much better",
            "Not comparable",
            "Not painted",
            "Circles",
            "Squares",
            "Hatched",
            f"{sc.NOISE_BAND_DB:g} dB",
        ):
            self.assertIn(word, text)

    def test_ap_marks_are_painted_dashed_for_estimates_and_solid_for_hand_placed(self):
        est = scv.sa.ApPosition(1, 100.0, 100.0, "estimate", "low", ("r",), 2, None)
        hand = scv.sa.ApPosition(2, 300.0, 100.0, "by hand", "", (), 0, None)
        self.assertEqual(scv.mark_label(est), "AP 1 estimate (low)")
        self.assertEqual(scv.mark_label(hand), "AP 2 (placed by hand)")
        fair = scv.sa.ApPosition(3, 1.0, 1.0, "estimate", "fair", (), 4, None)
        self.assertEqual(scv.mark_label(fair), "AP 3 estimate")
        img = QImage(400, 200, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        style = SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#cc0000"))
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = 1.0, 0.0, 0.0
        p = QPainter(img)
        scv.paint_ap_marks(p, vp, style, [est, hand], 1.0, QSize(400, 200))
        p.end()
        centre_est = img.pixelColor(100, 100)
        centre_hand = img.pixelColor(298, 98)  # inside the diamond, off its cross
        self.assertEqual(centre_est.rgb(), QColor("#ffffff").rgb())  # an estimate is hollow
        self.assertEqual(centre_hand.red(), 204)  # a hand-placed one is filled with the accent

    def test_the_ap_label_moves_to_the_left_when_there_is_no_room_on_the_right(self):
        near_edge = scv.sa.ApPosition(1, 390.0, 100.0, "estimate", "fair", (), 4, None)
        img = QImage(400, 200, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        style = SceneStyle(False, QColor("#fff"), QColor("#666"), QColor("#06f"))
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = 1.0, 0.0, 0.0
        p = QPainter(img)
        scv.paint_ap_marks(p, vp, style, [near_edge], 1.0, QSize(400, 200))
        p.end()
        right = [img.pixelColor(x, y) for x in range(392, 400) for y in range(90, 110)]
        left = [img.pixelColor(x, y) for x in range(300, 380) for y in range(90, 110)]

        def inked(cs):
            return sum(1 for c in cs if c.red() < 100)

        self.assertGreater(inked(left), 20)  # the text is to the left of the diamond
        self.assertLess(inked(right), inked(left))


if __name__ == "__main__":
    unittest.main()
