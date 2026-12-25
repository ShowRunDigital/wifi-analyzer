"""Planning in the Survey tab, offscreen. No dialog is ever shown (Prompts is replaced) and no
test waits on the clock for anything but a safety limit."""

import json
import math
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QLabel, QScrollArea

from qt_env import ensure_app, wait_prediction
from test_survey_results import ResultPrompts, wait_results
from test_survey_ui import FakeScanner, click, mouse
from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import predict as pr
from wifi_analyzer import predict_runner, report, survey_file, theme, ui
from wifi_analyzer import survey_model as sm
from wifi_analyzer import survey_plan_view as spv
from wifi_analyzer import synthetic as syn
from wifi_analyzer.survey_ui import SurveyTab
from wifi_analyzer.survey_view import SceneStyle

APP = ensure_app()


def plain_survey(scale=10.0):
    return sm.Survey(sm.Plan(1000, 600, None), sm.Scale(scale, "m"))


def custom_wall(x1, y1, x2, y2, db=10.0):
    return sm.Wall(x1, y1, x2, y2, sm.MATERIAL_CUSTOM, db)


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


class PlanCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wf-plan-21-")
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(hm.set_ap_names, {})

    def make(self, survey=None, planning=True):
        self.prompts = ResultPrompts()
        self.scanner = FakeScanner()
        tab = SurveyTab(
            self.scanner, prompts=self.prompts, survey=survey if survey is not None else None
        )
        tab.resize(1000, 700)
        self.addCleanup(tab.shutdown)
        self.addCleanup(tab.deleteLater)
        if planning:
            self.assertTrue(tab.set_planning(True))
        return tab

    def cell_value(self, tab, x, y, kind=pr.PREDICT_STRONGEST):
        wait_prediction(tab)
        pred = tab.planner.state.prediction
        self.assertIsNotNone(pred)
        i = pred.index_at(x, y)
        return (pred.strongest if kind == pr.PREDICT_STRONGEST else pred.second)[i]


class ModeTests(PlanCase):
    def test_planning_replaces_measuring_and_changes_no_measured_result(self):
        tab = self.make(syn.demo_survey(), planning=False)
        before = an.analyse(an.snapshot_of(tab.survey))
        points = list(tab.survey.points)
        self.assertTrue(tab.set_planning(True))
        self.assertEqual(tab.view.mode, "plan")
        self.assertTrue(tab.planning)
        sx, sy = tab.view.vp.to_screen(300.0, 300.0)
        tab.planner.set_tool(spv.TOOL_SELECT)
        click(tab.view, sx, sy)  # in planning a click never measures
        self.assertEqual(self.scanner.calls, [])
        self.assertFalse(tab.start_measurement(100.0, 100.0))
        self.assertIn("Planning", tab.message.text())
        tab.planner.add_wall(custom_wall(100, 100, 300, 100))
        tab.planner.add_ap(500.0, 300.0)
        self.assertEqual(tab.survey.points, points)
        after = an.analyse(an.snapshot_of(tab.survey))
        self.assertEqual(
            (before.passed, before.checks, before.values),
            (after.passed, after.checks, after.values),
        )
        self.assertTrue(tab.set_planning(False))
        self.assertEqual(tab.view.mode, "measure")
        self.assertIsNone(tab.view.plan)
        self.assertEqual(tab.survey.points, points)

    def test_the_measured_map_is_never_under_the_prediction(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        self.assertIsNone(tab.view.grid)  # no measured heat grid is held while planning
        self.assertEqual(tab.view.values, [])
        self.assertEqual(tab.view._marks(), [])  # nor the measured AP diamonds
        under, over, rings = tab.view.overlays(False)
        self.assertIsNotNone(under)
        self.assertFalse(rings)

    def test_busy_states_refuse_the_switch(self):
        tab = self.make(syn.demo_survey(), planning=False)
        tab._pending = {"x": 1}  # a measurement is running
        self.assertFalse(tab.set_planning(True))
        self.assertFalse(tab.planning)
        self.assertFalse(tab.btn_planning.isChecked())
        tab._pending = None

    def test_the_toolbar_fits_at_the_smallest_size(self):
        tab = self.make(syn.demo_survey())
        tab.resize(960, 640)
        tab.show()
        APP.processEvents()
        wait_prediction(tab)
        APP.processEvents()
        self.assertGreaterEqual(tab.view.width(), 320)
        for b in (tab.btn_planning, tab.btn_open, tab.btn_save, tab.btn_png, tab.btn_results):
            self.assertLessEqual(b.mapTo(tab, b.rect().topRight()).x(), tab.width(), b.text())
        scroll = tab.side_stack.currentWidget()
        self.assertIsInstance(scroll, QScrollArea)
        self.assertFalse(scroll.horizontalScrollBar().isVisible())
        self.assertLessEqual(
            tab.side_stack.mapTo(tab, tab.side_stack.rect().topRight()).x(), tab.width()
        )
        tab.hide()


class WallTests(PlanCase):
    def test_draw_with_two_clicks_a_material_and_the_table_loss(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.set_tool(spv.TOOL_WALL)
        pl.material_box.setCurrentIndex(pl.material_box.findData(sm.MATERIAL_BRICK))
        view = tab.view
        a, b = view.vp.to_screen(200.0, 100.0), view.vp.to_screen(200.0, 400.0)
        click(view, *a)
        self.assertEqual(tab.survey.walls, [])
        self.assertIsNotNone(pl.state.wall_start)
        click(view, *b)
        self.assertEqual(len(tab.survey.walls), 1)
        w = tab.survey.walls[0]
        self.assertEqual(w.material, sm.MATERIAL_BRICK)
        self.assertAlmostEqual(w.x1, 200.0, places=3)
        self.assertAlmostEqual(w.y2, 400.0, places=3)
        self.assertIsNone(pl.state.wall_start)
        self.assertTrue(tab.survey.dirty)
        self.assertEqual(pl.wall_list.count(), 1)
        self.assertIn("Brick", pl.wall_list.item(0).text())
        self.assertIn("12 dB", pl.wall_list.item(0).text())

    def test_escape_cancels_a_wall_in_progress_and_a_short_wall_is_refused(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.set_tool(spv.TOOL_WALL)
        pl.on_click(100.0, 100.0)
        self.assertIsNotNone(pl.state.wall_start)
        APP.sendEvent(
            tab.view,
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
        )
        self.assertIsNone(pl.state.wall_start)
        pl.on_click(100.0, 100.0)
        pl.on_click(100.2, 100.2)  # the same place: not a wall
        self.assertEqual(tab.survey.walls, [])
        self.assertIn("too short", tab.message.text())

    def test_select_edit_material_delete_and_undo(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        i = pl.add_wall(custom_wall(100, 100, 300, 100, 7.0))
        self.assertEqual(i, 0)
        pl.set_tool(spv.TOOL_SELECT)
        sx, sy = tab.view.vp.to_screen(200.0, 102.0)
        click(tab.view, sx, sy)  # a click near the wall selects it
        self.assertEqual(pl.state.sel_wall, 0)
        self.assertTrue(pl.wall_db.isEnabled())
        pl.wall_db.setValue(9.5)
        self.assertEqual(tab.survey.walls[0].loss_db, 9.5)
        pl.wall_material.setCurrentIndex(pl.wall_material.findData(sm.MATERIAL_GLASS))
        pl._on_wall_material()
        self.assertEqual(tab.survey.walls[0].material, sm.MATERIAL_GLASS)
        self.assertFalse(pl.wall_db.isEnabled())
        self.assertTrue(tab.delete_selected())  # the Delete key and button reach the wall
        self.assertEqual(tab.survey.walls, [])
        for _ in range(3):
            self.assertTrue(tab.undo())  # delete, material, loss
        self.assertEqual(tab.survey.walls[0], custom_wall(100, 100, 300, 100, 7.0))
        self.assertTrue(tab.undo())
        self.assertEqual(tab.survey.walls, [])
        self.assertFalse(tab.undo())
        self.assertIn("Nothing to undo", tab.message.text())

    def test_editing_a_material_loss_changes_every_wall_of_it_and_is_undoable(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        for y in (100, 200):
            pl.add_wall(sm.Wall(300, y, 300, y + 50, sm.MATERIAL_BRICK, None))
        tab.survey.add_virtual_ap(sm.VirtualAp("A", 0, 100, "5 GHz", 20.0))
        pl.schedule()
        before = self.cell_value(tab, 500.0, 120.0)
        pl.loss_spins[sm.MATERIAL_BRICK].setValue(20.0)
        self.assertEqual(tab.survey.wall_losses[sm.MATERIAL_BRICK], 20.0)
        after = self.cell_value(tab, 500.0, 120.0)
        self.assertAlmostEqual(before - after, 8.0)  # 12 -> 20 dB through one wall
        tab.undo()
        self.assertEqual(tab.survey.wall_losses[sm.MATERIAL_BRICK], 12.0)
        self.assertEqual(pl.loss_spins[sm.MATERIAL_BRICK].value(), 12.0)

    def test_the_wall_limit_refuses_and_says_so(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        tab.survey.walls = [custom_wall(0, i, 9, i) for i in range(sm.MAX_WALLS)]
        self.assertIsNone(pl.add_wall(custom_wall(0, 999 % 600, 5, 590)))
        self.assertEqual(len(tab.survey.walls), sm.MAX_WALLS)
        self.assertIn("at most", tab.message.text())


class PredictionTests(PlanCase):
    def test_a_virtual_ap_gives_the_formula_and_a_wall_costs_exactly_its_loss(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.add_ap(100.0, 300.0)
        ap = tab.survey.virtual_aps[0]
        self.assertEqual((ap.band, ap.eirp_dbm), ("5 GHz", sm.DEFAULT_EIRP_DBM))
        x, y = 204.0, 300.0
        open_ = self.cell_value(tab, x, y)
        inp = pr.input_from(tab.survey)
        pred = pl.state.prediction
        i = pred.index_at(x, y)
        cx, cy = ((i % pred.cols) + 0.5) * pred.cell_px, ((i // pred.cols) + 0.5) * pred.cell_px
        d_m = ((cx - 100.0) ** 2 + (cy - 300.0) ** 2) ** 0.5 / 10.0
        by_hand = 20.0 - (20 * math.log10(5200.0) + 20 * math.log10(d_m) - 28)
        self.assertAlmostEqual(open_, by_hand, places=6)
        self.assertEqual(inp.exponent_n, 20.0)
        pl.add_wall(custom_wall(150, 200, 150, 400, 10.0))
        walled = self.cell_value(tab, x, y)
        self.assertAlmostEqual(open_ - walled, 10.0, places=9)
        beyond = self.cell_value(tab, 120.0, 300.0)  # between the AP and the wall: untouched
        self.assertLess(abs(beyond - open_), 40)
        pl.add_wall(custom_wall(800, 200, 800, 400, 10.0))  # not between: nothing changes
        self.assertEqual(self.cell_value(tab, x, y), walled)

    def test_moving_an_ap_with_the_mouse_updates_the_map(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.add_ap(200.0, 300.0)
        wait_prediction(tab)
        before = list(pl.state.prediction.strongest)
        pl.set_tool(spv.TOOL_SELECT)
        view = tab.view
        a = view.vp.to_screen(200.0, 300.0)
        b = view.vp.to_screen(600.0, 300.0)
        mouse(view, QEvent.Type.MouseButtonPress, *a)
        mouse(view, QEvent.Type.MouseMove, a[0] + 30, a[1])  # past the click slop: a drag
        mouse(view, QEvent.Type.MouseMove, *b)
        mouse(view, QEvent.Type.MouseButtonRelease, *b, Qt.MouseButton.NoButton)
        moved = tab.survey.virtual_aps[0]
        self.assertAlmostEqual(moved.x, 600.0, delta=1.5)
        self.assertAlmostEqual(moved.y, 300.0, delta=1.5)
        self.assertEqual(len(tab.survey.virtual_aps), 1)
        self.assertEqual(self.scanner.calls, [])
        wait_prediction(tab)
        after = tab.planner.state.prediction
        self.assertNotEqual(before, after.strongest)
        self.assertEqual(after.token.aps[0].x, moved.x)
        self.assertTrue(tab.undo())  # one drag is one undo step
        self.assertEqual(tab.survey.virtual_aps[0].x, 200.0)

    def test_the_ap_fields_edit_name_band_power_and_position(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.add_ap(200.0, 300.0)
        pl.ap_name.setText("Lobby")
        pl.ap_name.editingFinished.emit()
        pl.ap_band.setCurrentIndex(pl.ap_band.findData("6 GHz"))
        pl._on_ap_edit()
        pl.ap_eirp.setValue(15.0)
        pl.ap_x.setValue(30.0)  # metres
        ap = tab.survey.virtual_aps[0]
        self.assertEqual((ap.name, ap.band, ap.eirp_dbm), ("Lobby", "6 GHz", 15.0))
        self.assertAlmostEqual(ap.x, 300.0)
        low = self.cell_value(tab, 300.0, 300.0)
        pl.ap_eirp.setValue(25.0)
        self.assertAlmostEqual(self.cell_value(tab, 300.0, 300.0) - low, 10.0, places=9)

    def test_the_second_layer_needs_a_second_ap(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        pl.add_ap(200.0, 300.0)
        pl.layer_box.setCurrentIndex(pl.layer_box.findData(pr.PREDICT_SECOND))
        pl._on_layer()
        self.assertEqual(pl.state.layer, pr.PREDICT_SECOND)
        wait_prediction(tab)
        self.assertEqual(
            tab.view.value_text_at(500.0, 300.0).split("(")[0].strip(), "PREDICTION: not heard"
        )
        pl.add_ap(800.0, 300.0)
        wait_prediction(tab)
        self.assertIn("dBm", tab.view.value_text_at(500.0, 300.0))
        self.assertIn("not a measurement", tab.view.value_text_at(500.0, 300.0))

    def test_no_scale_no_prediction(self):
        tab = self.make(sm.Survey(sm.Plan(1000, 600, None), sm.Scale(None, "m")))
        tab.planner.add_ap(200.0, 300.0)
        self.assertIsNone(pr.input_from(tab.survey))
        tab.planner.start()
        self.assertIsNone(tab.planner.runner._thread)  # nothing was even started
        self.assertIsNone(tab.planner.state.prediction)
        self.assertIn("scale", tab.planner.state.note.lower())
        self.assertFalse(tab.export_png(self.dir / "p.png"))
        self.assertFalse((self.dir / "p.png").exists())
        tab.apply_scale((0, 0), (100, 0), 10.0, "m")  # now there is one
        wait_prediction(tab)
        self.assertIsNotNone(tab.planner.state.prediction)

    def test_a_scale_change_drops_the_prediction_and_makes_a_new_one(self):
        tab = self.make(plain_survey())
        tab.planner.add_ap(200.0, 300.0)
        old = self.cell_value(tab, 400.0, 300.0)
        tab.apply_scale((0, 0), (100, 0), 20.0, "m")  # 5 px per metre instead of 10
        self.assertIsNone(tab.planner.state.prediction)  # the old one is dropped at once
        new = self.cell_value(tab, 400.0, 300.0)
        self.assertLess(new, old)  # twice as far in metres, so weaker
        self.assertEqual(tab.planner.state.prediction.token.px_per_m, 5.0)

    def test_a_result_for_old_inputs_is_dropped(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        gate, started = threading.Event(), threading.Event()
        real = pr.compute
        calls = []

        def slow(inp, max_cells=hm.MAX_CELLS, cancel=None):
            calls.append(inp)
            if len(calls) == 1:
                started.set()
                gate.wait(30)  # the first run waits here while the survey is edited
                # it is not cancelled in this stand-in, so its result will be offered
                return real(inp, max_cells, None)
            return real(inp, max_cells, cancel)

        with mock.patch.object(predict_runner.pr, "compute", side_effect=slow):
            pl.add_ap(200.0, 300.0)
            pl._debounce.stop()
            pl.start()
            self.assertTrue(started.wait(30))
            pl.add_ap(700.0, 300.0)  # the inputs change while the first run is working
            self.assertIsNone(pl.state.prediction)
            gate.set()
            pl.runner._thread.join(30)
            pl.poll()
            self.assertIsNone(pl.state.prediction)  # the first run's result was not shown
            wait_prediction(tab)
        self.assertEqual(len(pl.state.prediction.token.aps), 2)
        self.assertEqual(pl.result.token, pl.token_now())

    def _good_result(self, tab):
        tab.planner.add_ap(200.0, 300.0)
        wait_prediction(tab)
        good = tab.planner.result
        self.assertIsNotNone(good)
        tab.planner.runner.cancel()
        tab.planner.schedule()  # drop it: it is offered again below
        tab.planner._debounce.stop()
        return good

    def test_a_latest_run_whose_inputs_differ_from_the_open_ones_is_dropped(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        good = self._good_result(tab)
        tab.survey.walls.append(custom_wall(100, 100, 300, 100))  # changed without a signal
        pl.runner._results.put((pl.runner.generation, good, ""))
        pl.poll()
        self.assertIsNone(pl.state.prediction)
        self.assertIsNone(pl.result)

    def test_an_older_run_is_dropped_even_if_its_inputs_still_match(self):
        tab = self.make(plain_survey())
        pl = tab.planner
        good = self._good_result(tab)
        pl.runner._results.put((pl.runner.generation - 1, good, ""))
        pl.poll()
        self.assertIsNone(pl.state.prediction)
        pl.runner._results.put((pl.runner.generation, good, ""))  # the control: the latest is shown
        pl.poll()
        self.assertIs(pl.state.prediction, good.prediction)

    def test_the_hover_says_prediction(self):
        tab = self.make(plain_survey())
        tab.planner.add_ap(200.0, 300.0)
        wait_prediction(tab)
        sx, sy = tab.view.vp.to_screen(300.0, 300.0)
        mouse(tab.view, QEvent.Type.MouseMove, sx, sy)
        self.assertIn("PREDICTION", tab.readout.text())
        self.assertIn("not a measurement", tab.readout.text())


class MarkingTests(PlanCase):
    def legend_texts(self, tab):
        img = QImage(900, 120, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.white)
        p = QPainter(img)
        rec = Recorder(p)
        style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
        tab.view.paint_legend_now(rec, QRectF(0, 0, 900, 120), style)
        p.end()
        return rec.texts

    def test_the_legend_says_prediction_and_the_measured_legend_does_not(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        text = " ".join(self.legend_texts(tab))
        self.assertIn(pr.BANNER.upper(), text)
        self.assertIn("planning estimates", text)
        self.assertIn("N = 28", text)  # the model line is in the legend too
        tab.set_planning(False)  # the negative case: the measured legend has no such words
        self.assertNotIn("PREDICTION", " ".join(self.legend_texts(tab)))

    def test_the_map_carries_the_banner_into_an_exported_picture(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        self.prompts.png_path = str(self.dir / "p.png")
        tab.on_export_png()
        got = QImage(str(self.dir / "p.png"))
        self.assertFalse(got.isNull())
        with mock.patch.object(spv, "paint_banner", lambda *a, **k: None):
            bare = tab.view.render_export()  # the guard: without the banner the picture differs
        full = tab.view.render_export()
        self.assertNotEqual(full, bare)
        top_left = QRectF(0, 0, 330, 40).toRect()
        self.assertNotEqual(full.copy(top_left), bare.copy(top_left))
        self.assertEqual(got.size(), full.size())

    def test_a_planning_export_works_for_a_survey_with_points_and_a_scale(self):
        tab = self.make(syn.demo_survey())
        self.assertTrue(tab.survey.points and tab.survey.scale.px_per_m)
        self.assertTrue(tab.view.grid is None and not tab.view.grid_expected())
        wait_prediction(tab)
        path = self.dir / "p.png"
        self.assertTrue(tab.export_png(path))
        self.assertFalse(QImage(str(path)).isNull())
        self.assertNotIn("stopped", tab.message.text())
        with mock.patch.object(spv, "paint_banner", lambda *a, **k: None):
            bare = tab.view.render_export()
        self.assertNotEqual(QImage(str(path)), bare)  # the saved picture carries the banner
        tab.set_planning(False)  # measuring again: the measured rule is as it was
        self.assertTrue(tab.view.grid_expected())

    def _refused(self, tab, why):
        path = self.dir / "refused.png"
        self.assertFalse(tab.export_png(path), why)
        self.assertFalse(path.exists(), why)
        self.assertIn("not saved", tab.message.text(), why)

    def test_a_pending_stopped_failed_or_stale_prediction_is_never_exported(self):
        tab = self.make(syn.demo_survey())
        pl = tab.planner
        wait_prediction(tab)
        # pending: an edit dropped the old prediction and the new one has not come yet
        pl.add_ap(900.0, 500.0)
        pl._debounce.stop()
        self.assertIsNone(pl.state.prediction)
        self._refused(tab, "pending")
        # stopped: the run was cancelled before it finished
        pl.start()
        pl.runner.cancel()
        pl.runner._thread.join(30)
        pl.poll()
        self.assertIsNone(pl.state.prediction)
        self._refused(tab, "stopped")
        # failed: the calculation raised
        with mock.patch.object(predict_runner.pr, "compute", side_effect=RuntimeError("x")):
            pl.start()
            pl.runner._thread.join(30)
            pl.poll()
        self.assertIsNone(pl.state.prediction)
        self.assertIn("could not be calculated", pl.state.note)
        self._refused(tab, "failed")
        # stale: the inputs changed without the panel being told; the held result is not theirs
        wait_prediction(tab)
        self.assertTrue(tab.export_png(self.dir / "ok.png"))
        tab.survey.walls.append(custom_wall(100, 100, 300, 100))
        self._refused(tab, "stale")

    def test_the_banner_is_drawn_on_the_map_widget(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        img = QImage(tab.view.size(), QImage.Format.Format_ARGB32_Premultiplied)
        with mock.patch.object(spv, "paint_banner", lambda *a, **k: None):
            tab.view.render(img)
            bare = img.copy()
        tab.view.render(img)
        self.assertNotEqual(img, bare)

    def test_the_export_file_name_and_the_helper_text_say_what_it_is(self):
        tab = self.make(syn.demo_survey())
        seen = []
        self.prompts.save_png = lambda parent, suggested: seen.append(suggested)
        tab.on_export_png()
        self.assertEqual(seen, ["prediction.png"])
        self.assertIn("PREDICTION", tab.planner.findChildren(QLabel)[0].text())

    def test_helper_text_has_the_contrast_floor_in_light_and_dark(self):
        tab = self.make(syn.demo_survey())
        app = ui.get_app()
        try:
            for scheme in ("light", "dark"):
                ui.apply_scheme(app, scheme)
                APP.processEvents()
                muted = [
                    lb
                    for lb in tab.planner.findChildren(QLabel)
                    if isinstance(lb, theme.MutedLabel)
                ]
                self.assertGreaterEqual(len(muted), 6)
                for lb in muted:
                    ratio = theme.contrast_ratio(
                        lb.palette().color(lb.foregroundRole()),
                        lb.palette().color(lb.backgroundRole()),
                    )
                    self.assertGreaterEqual(
                        ratio, theme.MIN_TEXT_CONTRAST, (scheme, lb.text()[:30])
                    )
        finally:
            ui.apply_scheme(app, "system")

    def test_every_label_is_plain_text(self):
        tab = self.make(syn.demo_survey())
        labels = tab.planner.findChildren(QLabel)
        self.assertGreater(len(labels), 15)
        self.assertEqual(
            [lb.text() for lb in labels if lb.textFormat() != Qt.TextFormat.PlainText], []
        )


class CompareTests(PlanCase):
    def test_a_matched_radio_gives_a_signed_error_per_point_and_a_summary(self):
        tab = self.make(syn.demo_survey())
        pl = tab.planner
        wait_prediction(tab)
        walk = pl.state.walk
        self.assertEqual(walk.matched_aps, 2)  # the demo matches two of its virtual APs
        self.assertIn("Error = predicted minus measured", pl.summary.text())
        self.assertIn("only this walk", pl.summary.text())
        lines = pl.errors.toPlainText().splitlines()
        self.assertEqual(len(lines), len(walk.entries))
        e = walk.entries[0]
        self.assertIn(f"Point {e.point + 1} vs", lines[0])
        self.assertIn(f"{e.error_db:+.1f} dB", lines[0])
        self.assertEqual(e.error_db, e.predicted_dbm - e.measured_dbm)

    def test_choosing_a_radio_for_a_virtual_ap_compares_it_and_clearing_removes_it(self):
        s = syn.demo_survey()
        s.virtual_aps = [replace(a, match_bssid=None) for a in s.virtual_aps]
        tab = self.make(s)
        pl = tab.planner
        wait_prediction(tab)
        self.assertIsNone(pl.state.walk.summary)
        self.assertIn("No comparison", pl.summary.text())
        pl._select(None, 2)  # "Demo AP C"
        radio = next(
            i for i in range(pl.ap_match.count()) if pl.ap_match.itemData(i) == "02:00:5e:00:53:12"
        )
        pl.ap_match.setCurrentIndex(radio)
        pl._on_ap_edit()
        self.assertEqual(tab.survey.virtual_aps[2].match_bssid, "02:00:5e:00:53:12")
        wait_prediction(tab)
        self.assertGreater(pl.state.walk.summary.n, 10)
        pl.ap_match.setCurrentIndex(0)
        pl._on_ap_edit()
        wait_prediction(tab)
        self.assertIsNone(pl.state.walk.summary)

    def test_a_walk_that_changed_makes_the_comparison_stale(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        old = tab.planner.result
        tab.set_planning(False)
        tab.survey.remove_point(0)  # the measured points are edited
        self.assertNotEqual(old.token, tab.planner.token_now())
        tab.set_planning(True)
        wait_prediction(tab)
        self.assertEqual(tab.planner.result.walk.points, len(tab.survey.points))


class FileTests(PlanCase):
    def test_save_open_round_trip_through_the_tab(self):
        tab = self.make(syn.demo_survey())
        tab.planner.add_wall(custom_wall(10, 10, 200, 10, 4.5))
        tab.planner.add_ap(300.0, 300.0)
        tab.survey.set_exponent(31.0)
        self.assertTrue(tab.survey.dirty)
        path = self.dir / "plan.wfsurvey"
        self.assertTrue(tab.save(path))
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], survey_file.SCHEMA)
        self.assertEqual(len(doc["walls"]), 9)
        self.assertEqual(len(doc["virtual_aps"]), 6)
        other = self.make(plain_survey())
        self.assertTrue(other.open_survey_file(path))
        self.assertEqual(other.survey.walls, tab.survey.walls)
        self.assertEqual(other.survey.virtual_aps, tab.survey.virtual_aps)
        self.assertEqual(other.survey.exponent_n, 31.0)
        self.assertEqual(other.planner.wall_list.count(), 9)
        self.assertEqual(other.planner.exponent.value(), 31.0)
        wait_prediction(other)  # still in planning mode: the opened survey is predicted
        self.assertEqual(other.planner.state.prediction.token.exponent_n, 31.0)

    def test_an_older_file_opens_with_no_planning(self):
        doc = survey_file.survey_to_doc(syn.demo_survey())
        for key in ("walls", "virtual_aps", "wall_losses", "exponent_n", "sticky_gap_db"):
            del doc[key]
        for p in doc["points"]:
            p.pop("active", None)  # the active fields came with schema 5
        doc["schema"] = 3
        path = self.dir / "old.wfsurvey"
        path.write_text(json.dumps(doc), encoding="utf-8")
        tab = self.make(plain_survey())
        self.assertTrue(tab.open_survey_file(path))
        self.assertEqual((tab.survey.walls, tab.survey.virtual_aps), ([], []))
        self.assertIn("Place a virtual AP", tab.planner.state.note)

    def test_opening_another_survey_resets_the_selection_and_the_prediction(self):
        tab = self.make(syn.demo_survey())
        wait_prediction(tab)
        tab.planner._select(None, 1)
        first = tab.planner.result
        tab.set_survey(plain_survey())
        self.assertIsNone(tab.planner.state.sel_ap)
        self.assertIsNone(tab.planner.state.prediction)
        self.assertNotEqual(tab.planner.token_now(), first.token)


class ReportTests(PlanCase):
    def pdf(self, tab, mask=False):
        tab.set_planning(False)
        tab.show_results()
        wait_results(tab)
        tab.results.mask_box.setChecked(mask)
        cap = []
        real = report.write_pdf
        with mock.patch.object(
            report, "write_pdf", side_effect=lambda p, a, o, **kw: real(p, a, o, capture=cap, **kw)
        ):
            ok = tab.results.export_pdf(self.dir / "r.pdf")
        return ok, cap

    def test_the_pdf_has_a_marked_prediction_section_and_names_are_masked_on_request(self):
        s = syn.demo_survey()
        s.virtual_aps[0] = replace(s.virtual_aps[0], name="Secret-Boardroom")
        tab = self.make(s, planning=False)
        ok, cap = self.pdf(tab)
        self.assertTrue(ok)
        self.assertTrue((self.dir / "r.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertIn("Predicted coverage (planning)", cap)
        self.assertIn(pr.BANNER.upper() + ".", cap)
        self.assertTrue(any("Secret-Boardroom" in t for t in cap))
        self.assertTrue(any("Prediction against the measured walk" in t for t in cap))
        ok, cap = self.pdf(tab, mask=True)
        self.assertTrue(ok)
        text = "\n".join(cap)
        self.assertIn("Predicted coverage (planning)", text)
        for secret in ("Secret-Boardroom", "Demo AP", "02:00:5e", "Corp-Staff", "Planned AP"):
            self.assertNotIn(secret, text, secret)

    def test_the_pdf_lists_every_per_point_error_with_nothing_cut(self):
        tab = self.make(syn.demo_survey(), planning=False)
        ok, cap = self.pdf(tab)
        self.assertTrue(ok)
        walk = tab.planner.result.walk
        self.assertEqual(len({e.point for e in walk.entries}), 51)
        self.assertGreater(len(walk.entries), 51)  # several virtual APs meet at some points
        need: dict[str, int] = {}
        for e in walk.entries:
            need[f"{e.error_db:+.1f} dB"] = need.get(f"{e.error_db:+.1f} dB", 0) + 1
        for text, count in need.items():
            self.assertGreaterEqual(cap.count(text), count, text)
        self.assertTrue(any(f"All {len(walk.entries)} errors" in t for t in cap))

    def test_a_masked_report_never_draws_a_virtual_ap_name_into_the_map_picture(self):
        s = syn.demo_survey()
        s.virtual_aps[0] = replace(s.virtual_aps[0], name="Secret-Boardroom")
        tab = self.make(s, planning=False)
        drawn = []
        real = spv.ap_label

        def spy(i, ap):
            drawn.append(ap.name)
            return real(i, ap)

        with mock.patch.object(spv, "ap_label", spy):
            ok, _ = self.pdf(tab, mask=True)
            self.assertTrue(ok)
            self.assertEqual(drawn, [])  # masked: only the numbers go into the pictures
            ok, _ = self.pdf(tab, mask=False)  # the control: unmasked pictures do carry names
            self.assertTrue(ok)
        self.assertIn("Secret-Boardroom", drawn)

    def test_no_virtual_ap_means_no_section(self):
        s = syn.demo_survey()
        s.virtual_aps = []
        tab = self.make(s, planning=False)
        ok, cap = self.pdf(tab)
        self.assertTrue(ok)
        self.assertNotIn("Predicted coverage (planning)", cap)

    def test_a_report_waits_for_a_prediction_that_matches_the_survey(self):
        tab = self.make(syn.demo_survey(), planning=False)
        tab.show_results()
        panel = tab.results
        panel.poll()
        while panel.busy:
            APP.processEvents()
            panel.poll()
        tab.planner.result = None  # as if the survey had just changed
        with mock.patch.object(report, "write_pdf") as write:
            self.assertFalse(panel.export_pdf(self.dir / "r.pdf"))
        write.assert_not_called()
        self.assertIn("prediction", panel.status.text())
        wait_prediction(tab)
        self.assertTrue(panel.export_pdf(self.dir / "r.pdf"))

    def test_the_verdicts_of_the_report_do_not_depend_on_the_prediction(self):
        with_p = self.make(syn.demo_survey(), planning=False)
        bare_s = syn.demo_survey()
        bare_s.walls, bare_s.virtual_aps = [], []
        without = self.make(bare_s, planning=False)
        for tab in (with_p, without):
            tab.show_results()
            wait_results(tab)
        a, b = with_p.results.analysis, without.results.analysis
        self.assertEqual((a.passed, a.checks, a.findings), (b.passed, b.checks, b.findings))
        self.assertEqual(with_p.results.overall.text(), without.results.overall.text())

    def test_the_render_helper_refuses_a_prediction_of_other_points(self):
        a = an.analyse(an.snapshot_of(syn.demo_survey()))
        s = syn.demo_survey()
        inp = pr.input_from(s)
        other_points = tuple(s.points[1:])
        got = predict_runner.PredictResult(
            predict_runner.PredictRunner.make_token(inp, other_points, {}),
            pr.compute(inp),
            pr.compare_walk(inp, other_points),
        )
        with self.assertRaises(report.ReportError):
            report.write_pdf(self.dir / "x.pdf", a, prediction=got)
        self.assertFalse((self.dir / "x.pdf").exists())


if __name__ == "__main__":
    unittest.main()
