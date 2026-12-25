"""The planning panel of the Survey tab: draw walls, place virtual APs, see the prediction.
Qt only; the maths is in predict.py and the painting in survey_plan_view.py.

Planning mode shows a PREDICTION in place of the measured heatmap and never mixes the two:
nothing here writes to the measured points, the requirement results or the comparison. Every
edit goes through the Survey's planning methods (so it can be undone and is saved with the
file), then the old prediction is dropped at once and a new one is calculated on a worker
thread. A result is accepted only if it was computed from exactly the inputs that are open now.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import analysis as an
from . import heatmap as hm
from . import parse, theme
from . import predict as pr
from . import survey_model as sm
from .predict_runner import PredictResult, PredictRunner
from .survey_plan_view import HIT_AP_PX, HIT_WALL_PX, TOOL_AP, TOOL_SELECT, TOOL_WALL, PlanState

if TYPE_CHECKING:
    from .survey_ui import SurveyTab

GRID = 8
DEBOUNCE_MS = 250
NO_MATCH = "(not matched)"


def _label(text: str, muted: bool = False, wrap: bool = True) -> QLabel:
    lab = theme.MutedLabel(text) if muted else QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(wrap)
    return lab


def _spin(
    lo: float, hi: float, suffix: str, step: float, tip: str, decimals: int = 1
) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setDecimals(decimals)
    box.setSingleStep(step)
    box.setSuffix(suffix)
    box.setToolTip(tip)
    return box


COMPARE_TIP = (
    "Shows where the prediction differs from what you measured: the prediction error at "
    "each measured point, on the map"
)


class PlanPanel(QWidget):
    def __init__(self, tab: SurveyTab) -> None:
        super().__init__()
        self.tab = tab
        self.active = False
        self.state = PlanState()
        self.result: PredictResult | None = None
        self.runner = PredictRunner()
        self._loading = False
        self._radios: list[tuple[str, ...]] = []
        self._poll = QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self.poll)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self.start)
        self._build()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, GRID // 2, 0)
        col.setSpacing(GRID // 2)
        col.addWidget(_label("Planning: a PREDICTION, not a measurement"))

        tools = QHBoxLayout()
        self.tool_group = QButtonGroup(self)
        self.tool_buttons: dict[str, QPushButton] = {}
        for tool, text, tip in (
            (TOOL_WALL, "Draw wall", "Click one end of a wall, then the other end"),
            (TOOL_SELECT, "Select", "Click a wall or a virtual AP; drag a virtual AP to move it"),
            (TOOL_AP, "Add AP", "Click the plan where a virtual AP should go"),
        ):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, t=tool: self.set_tool(t))
            self.tool_group.addButton(b)
            self.tool_buttons[tool] = b
            tools.addWidget(b)
        self.tool_buttons[TOOL_SELECT].setChecked(True)
        col.addLayout(tools)

        form = QFormLayout()
        self.material_box = QComboBox()
        for m in sm.MATERIALS:
            self.material_box.addItem(m, m)
        self.material_box.setToolTip("The material of the next wall you draw")
        self.material_box.setAccessibleName("Material of the next wall")
        form.addRow(_label("New wall", wrap=False), self.material_box)
        col.addLayout(form)

        col.addWidget(_label("Wall loss per material (planning estimates, dB)"))
        loss_form = QFormLayout()
        self.loss_spins: dict[str, QDoubleSpinBox] = {}
        for m in sm.MATERIALS:
            tip = (
                "The starting loss of a new custom wall"
                if m == sm.MATERIAL_CUSTOM
                else (f"Loss of every {m} wall. Editing it changes all of them")
            )
            box = _spin(sm.MIN_WALL_DB, sm.MAX_WALL_DB, " dB", 0.5, tip)
            box.setAccessibleName(f"{m} loss")
            box.valueChanged.connect(lambda v, mat=m: self._on_loss(mat, v))
            self.loss_spins[m] = box
            loss_form.addRow(_label(m, wrap=False), box)
        col.addLayout(loss_form)
        col.addWidget(_label(sm.WALL_LOSS_NOTE, muted=True))

        col.addWidget(_label("Walls"))
        self.wall_list = QListWidget()
        self.wall_list.setFixedHeight(5 * GRID * 3)
        self.wall_list.setAccessibleName("Walls")
        self.wall_list.currentRowChanged.connect(self._on_wall_row)
        col.addWidget(self.wall_list)
        wall_form = QFormLayout()
        self.wall_material = QComboBox()
        for m in sm.MATERIALS:
            self.wall_material.addItem(m, m)
        self.wall_material.setAccessibleName("Material of the selected wall")
        self.wall_material.activated.connect(self._on_wall_material)
        wall_form.addRow(_label("Material", wrap=False), self.wall_material)
        self.wall_db = _spin(
            sm.MIN_WALL_DB, sm.MAX_WALL_DB, " dB", 0.5, "The loss of this custom wall"
        )
        self.wall_db.setAccessibleName("Loss of the selected custom wall")
        self.wall_db.valueChanged.connect(self._on_wall_db)
        wall_form.addRow(_label("Custom loss", wrap=False), self.wall_db)
        col.addLayout(wall_form)

        col.addWidget(_label("Virtual APs"))
        self.ap_list = QListWidget()
        self.ap_list.setFixedHeight(5 * GRID * 3)
        self.ap_list.setAccessibleName("Virtual APs")
        self.ap_list.currentRowChanged.connect(self._on_ap_row)
        col.addWidget(self.ap_list)
        ap_form = QFormLayout()
        self.ap_name = QLineEdit()
        self.ap_name.setMaxLength(sm.MAX_AP_NAME_CHARS)
        self.ap_name.setAccessibleName("Name of the selected virtual AP")
        self.ap_name.editingFinished.connect(self._on_ap_edit)
        ap_form.addRow(_label("Name", wrap=False), self.ap_name)
        self.ap_band = QComboBox()
        for b in parse.BANDS:
            self.ap_band.addItem(b, b)
        self.ap_band.setAccessibleName("Band of the selected virtual AP")
        self.ap_band.activated.connect(self._on_ap_edit)
        ap_form.addRow(_label("Band", wrap=False), self.ap_band)
        self.ap_eirp = _spin(
            sm.MIN_EIRP_DBM,
            sm.MAX_EIRP_DBM,
            " dBm",
            1.0,
            "Transmit power including antenna gain (EIRP). The default is this project's choice",
        )
        self.ap_eirp.setAccessibleName("EIRP of the selected virtual AP")
        self.ap_eirp.valueChanged.connect(self._on_ap_edit)
        ap_form.addRow(_label("EIRP", wrap=False), self.ap_eirp)
        self.ap_x = _spin(0, 1e6, "", 0.5, "Distance from the plan's left edge", 1)
        self.ap_y = _spin(0, 1e6, "", 0.5, "Distance from the plan's top edge", 1)
        self.ap_x.setAccessibleName("X position of the selected virtual AP")
        self.ap_y.setAccessibleName("Y position of the selected virtual AP")
        self.ap_x.valueChanged.connect(self._on_ap_edit)
        self.ap_y.valueChanged.connect(self._on_ap_edit)
        ap_form.addRow(_label("X", wrap=False), self.ap_x)
        ap_form.addRow(_label("Y", wrap=False), self.ap_y)
        self.ap_match = QComboBox()
        self.ap_match.setMinimumContentsLength(12)
        self.ap_match.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.ap_match.setToolTip(
            "Match this virtual AP to a radio the walk measured, to see the prediction error"
        )
        self.ap_match.setAccessibleName("Measured radio matched to the selected virtual AP")
        self.ap_match.activated.connect(self._on_ap_edit)
        ap_form.addRow(_label("Measured radio", wrap=False), self.ap_match)
        col.addLayout(ap_form)

        row = QHBoxLayout()
        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setToolTip("Delete the selected wall or virtual AP (Delete key)")
        self.btn_delete.clicked.connect(lambda _c=False: self.delete_selected())
        row.addWidget(self.btn_delete)
        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setToolTip("Undo the last planning edit")
        self.btn_undo.clicked.connect(lambda _c=False: self.undo())
        row.addWidget(self.btn_undo)
        col.addLayout(row)

        col.addWidget(_label("Model"))
        model_form = QFormLayout()
        self.exponent = _spin(
            sm.MIN_EXPONENT,
            sm.MAX_EXPONENT,
            "",
            1.0,
            "Distance exponent N of the model. 20 is free space; 31 is the office value",
        )
        self.exponent.setAccessibleName("Distance exponent N")
        self.exponent.valueChanged.connect(self._on_exponent)
        model_form.addRow(_label("Exponent N", wrap=False), self.exponent)
        self.layer_box = QComboBox()
        for kind, title in pr.PREDICT_TITLES.items():
            self.layer_box.addItem(title, kind)
        self.layer_box.setAccessibleName("Predicted layer")
        self.layer_box.activated.connect(self._on_layer)
        model_form.addRow(_label("Layer", wrap=False), self.layer_box)
        col.addLayout(model_form)
        col.addWidget(_label(pr.EXPONENT_NOTE, muted=True))
        col.addWidget(_label(pr.MODEL_TEXT, muted=True))
        col.addWidget(_label(pr.LIMITS_TEXT, muted=True))

        col.addWidget(_label("Prediction against the measured walk"))
        # the box itself sits in the tab's layer row, beside the map, where it is seen at the
        # smallest window without scrolling this panel (the tab places it, #30)
        self.compare = QCheckBox("Compare with my walk")
        self.compare.setAccessibleName("Compare with my walk")
        self.compare.toggled.connect(self._on_compare)
        self.summary = _label("", muted=True)
        col.addWidget(self.summary)
        self.errors = QPlainTextEdit()
        self.errors.setReadOnly(True)
        self.errors.setFixedHeight(9 * GRID * 2)
        self.errors.setAccessibleName("Prediction error at each measured point")
        col.addWidget(self.errors)
        self.status = _label("", muted=True)
        col.addWidget(self.status)
        col.addStretch(1)

    # ------------------------------------------------------------------- helpers
    @property
    def survey(self) -> sm.Survey:
        return self.tab.survey

    def _say(self, text: str) -> None:
        self.tab.say(text)

    def _factor(self) -> float:
        """Metres per displayed unit."""
        return sm.M_PER_FT if self.survey.scale.unit == sm.UNIT_FT else 1.0

    def _to_unit(self, px: float) -> float:
        ppm = self.survey.scale.px_per_m
        return px / ppm / self._factor() if ppm else px

    def _from_unit(self, value: float) -> float:
        ppm = self.survey.scale.px_per_m
        return value * self._factor() * ppm if ppm else value

    def _unit_text(self, px: float) -> str:
        ppm = self.survey.scale.px_per_m
        return self.survey.scale.format_length(px / ppm) if ppm else f"{px:.0f} px"

    def _guard(self, fn) -> bool:
        """Run a model edit; a refused one (a limit, a bad value) is said in words."""
        try:
            fn()
        except ValueError as exc:
            self._say(f"Not changed: {exc}.")
            self._fill_widgets()
            return False
        return True

    # -------------------------------------------------------------------- modes
    def set_active(self, on: bool) -> None:
        self.active = on
        self.state.wall_start = None
        if on:
            self.state.layer = self.layer_box.currentData()
            self.tab.view.set_plan(self.state)
            self.load_survey()
        else:
            self.runner.cancel()
            self._debounce.stop()
            self._poll.stop()
            self.tab.view.set_plan(None)

    def set_tool(self, tool: str) -> None:
        self.state.tool = tool
        self.state.wall_start = None
        self.tool_buttons[tool].setChecked(True)
        self.tab.view.set_mode("plan")  # the cursor depends on the tool
        self.tab.view.update()
        self._say(
            {
                TOOL_WALL: "Click one end of the wall, then the other end. Escape cancels.",
                TOOL_SELECT: "Click a wall or a virtual AP to select it; drag a virtual AP to "
                "move it.",
                TOOL_AP: "Click the plan where the virtual AP should go.",
            }[tool]
        )

    def scale_changed(self) -> None:
        """The scale changed: lengths shown in the lists change, and so does every prediction."""
        self._fill_widgets()
        self._fill_lists()
        self.schedule()

    def load_survey(self) -> None:
        """A different survey (or the same one after a change) is open: show its planning."""
        self.state.sel_wall = self.state.sel_ap = None
        self.state.wall_start = None
        self.result = None
        self._fill_widgets()
        self._fill_lists()
        self._refresh_radios()
        self.schedule()

    # ---------------------------------------------------------------- the widgets
    def _fill_widgets(self) -> None:
        s = self.survey
        self._loading = True
        try:
            for m, box in self.loss_spins.items():
                box.setValue(s.wall_losses[m])
            self.exponent.setValue(s.exponent_n)
            unit = s.scale.unit
            for box in (self.ap_x, self.ap_y):
                box.setSuffix(f" {unit}")
            self._fill_selection()
        finally:
            self._loading = False
        self._update_buttons()

    def _fill_lists(self) -> None:
        s = self.survey
        self._loading = True
        try:
            self.wall_list.clear()
            for i, w in enumerate(s.walls):
                length = self._unit_text(((w.x2 - w.x1) ** 2 + (w.y2 - w.y1) ** 2) ** 0.5)
                self.wall_list.addItem(
                    f"{i + 1}  {w.material}  {pr.wall_db(w, s.wall_losses):g} dB  {length}"
                )
            self.ap_list.clear()
            for i, ap in enumerate(s.virtual_aps):
                self.ap_list.addItem(f"{i + 1}  {ap.name}  {ap.band}  {ap.eirp_dbm:g} dBm")
            if self.state.sel_wall is not None:
                self.wall_list.setCurrentRow(self.state.sel_wall)
            if self.state.sel_ap is not None:
                self.ap_list.setCurrentRow(self.state.sel_ap)
        finally:
            self._loading = False

    def _fill_selection(self) -> None:
        """The editors of the selected wall and virtual AP."""
        s, st = self.survey, self.state
        wall = s.walls[st.sel_wall] if st.sel_wall is not None else None
        self.wall_material.setEnabled(wall is not None)
        self.wall_db.setEnabled(wall is not None and wall.material == sm.MATERIAL_CUSTOM)
        if wall is not None:
            self.wall_material.setCurrentIndex(self.wall_material.findData(wall.material))
            if wall.loss_db is not None:
                self.wall_db.setValue(wall.loss_db)
        ap = s.virtual_aps[st.sel_ap] if st.sel_ap is not None else None
        for w in (self.ap_name, self.ap_band, self.ap_eirp, self.ap_x, self.ap_y, self.ap_match):
            w.setEnabled(ap is not None)
        if ap is not None:
            self.ap_name.setText(ap.name)
            self.ap_band.setCurrentIndex(self.ap_band.findData(ap.band))
            self.ap_eirp.setValue(ap.eirp_dbm)
            self.ap_x.setValue(round(self._to_unit(ap.x), 1))
            self.ap_y.setValue(round(self._to_unit(ap.y), 1))
            self._select_radio(ap.match_bssid)

    def _refresh_radios(self) -> None:
        """The measured radios a virtual AP can be matched to (built once per survey: the
        inventory of a big survey is not cheap)."""
        s = self.survey
        hm.set_ap_names(s.ap_names)
        inv = an.build_inventory(an.snapshot_of(s))
        self._radios = [e.bssids for e in inv]
        self._loading = True
        try:
            self.ap_match.clear()
            self.ap_match.addItem(NO_MATCH, None)
            for e in inv:
                ch = "?" if e.channel is None else str(e.channel)
                name = f" {e.name}" if e.name else ""
                self.ap_match.addItem(f"AP {e.number}{name}  ch {ch}  {e.band}", e.bssids[0])
            if self.state.sel_ap is not None:
                self._select_radio(s.virtual_aps[self.state.sel_ap].match_bssid)
        finally:
            self._loading = False

    def _select_radio(self, bssid: str | None) -> None:
        """Show which measured radio is matched. A radio is found by any of its BSSIDs."""
        index = 0
        if bssid is not None:
            for bssids in self._radios:
                if bssid in bssids:
                    index = max(self.ap_match.findData(bssids[0]), 0)
                    break
        self.ap_match.setCurrentIndex(index)

    def has_selection(self) -> bool:
        return self.state.sel_wall is not None or self.state.sel_ap is not None

    def _update_buttons(self) -> None:
        self.btn_delete.setEnabled(self.has_selection())
        self.btn_undo.setEnabled(self.survey.can_undo_plan)

    # ------------------------------------------------------------------ selection
    def _select(self, wall: int | None, ap: int | None) -> None:
        self.state.sel_wall, self.state.sel_ap = wall, ap
        self._loading = True
        try:
            self.wall_list.setCurrentRow(-1 if wall is None else wall)
            self.ap_list.setCurrentRow(-1 if ap is None else ap)
            self._fill_selection()
        finally:
            self._loading = False
        self._update_buttons()
        self.tab.view.update()

    def _on_wall_row(self, row: int) -> None:
        if not self._loading and row >= 0:
            self._select(row, None)

    def _on_ap_row(self, row: int) -> None:
        if not self._loading and row >= 0:
            self._select(None, row)

    def pick(self, x: float, y: float) -> tuple[int | None, int | None]:
        """(wall, virtual AP) under a plan position: an AP wins, then the nearest wall."""
        s, zoom = self.survey, self.tab.view.vp.zoom
        best_ap, best = None, HIT_AP_PX / zoom
        for i, ap in enumerate(s.virtual_aps):
            d = ((ap.x - x) ** 2 + (ap.y - y) ** 2) ** 0.5
            if d <= best:
                best_ap, best = i, d
        if best_ap is not None:
            return None, best_ap
        best_wall, best = None, HIT_WALL_PX / zoom
        for i, w in enumerate(s.walls):
            d = pr.point_segment_distance((x, y), (w.x1, w.y1), (w.x2, w.y2))
            if d <= best:
                best_wall, best = i, d
        return best_wall, None

    # --------------------------------------------------------------------- clicks
    def on_click(self, x: float, y: float) -> None:
        tool = self.state.tool
        if tool == TOOL_WALL:
            self._wall_click(x, y)
        elif tool == TOOL_AP:
            self.add_ap(x, y)
        else:
            self._select(*self.pick(x, y))

    def on_hover(self, pos: object) -> None:
        if self.active and self.state.wall_start is not None:
            self.state.hover = pos if isinstance(pos, tuple) else None
            self.tab.view.update()

    def _wall_click(self, x: float, y: float) -> None:
        st = self.state
        if st.wall_start is None:
            st.wall_start = (x, y)
            self._say("Now click the other end of the wall. Escape cancels.")
            self.tab.view.update()
            return
        x1, y1 = st.wall_start
        material = self.material_box.currentData()
        loss = self.survey.wall_losses[material] if material == sm.MATERIAL_CUSTOM else None
        try:
            wall = sm.Wall(x1, y1, x, y, material, loss)
        except ValueError:
            self._say("That wall is too short. Click the other end farther away.")
            return
        st.wall_start = None
        self.add_wall(wall)

    def add_wall(self, wall: sm.Wall) -> int | None:
        holder: list[int] = []
        if not self._guard(lambda: holder.append(self.survey.add_wall(wall))):
            return None
        self.state.wall_start = None
        self.edited(select_wall=holder[0])
        s = self.survey
        self._say(
            f"Wall {holder[0] + 1} added: {wall.material}, {pr.wall_db(wall, s.wall_losses):g} dB."
        )
        return holder[0]

    def add_ap(self, x: float, y: float, band: str = parse.BAND_5) -> int | None:
        s = self.survey
        if not (0 <= x <= s.plan.width and 0 <= y <= s.plan.height):
            return None
        used = {a.name for a in s.virtual_aps}
        k = 1
        while f"Virtual AP {k}" in used:
            k += 1
        ap = sm.VirtualAp(f"Virtual AP {k}", x, y, band, sm.DEFAULT_EIRP_DBM)
        holder: list[int] = []
        if not self._guard(lambda: holder.append(s.add_virtual_ap(ap))):
            return None
        self.edited(select_ap=holder[0])
        self._say(f"{ap.name} added. Edit its band, power and name on the right.")
        return holder[0]

    def on_ap_moved(self, index: int, x: float, y: float) -> None:
        s = self.survey
        if 0 <= index < len(s.virtual_aps):
            ap = s.virtual_aps[index]
            if self._guard(lambda: s.replace_virtual_ap(index, dataclasses.replace(ap, x=x, y=y))):
                self.edited(select_ap=index)
                self._say(f"{ap.name} moved.")

    def cancel(self) -> None:
        if self.state.wall_start is not None:
            self.state.wall_start = None
            self.tab.view.update()
            self._say("Wall cancelled.")

    # ---------------------------------------------------------------------- edits
    def edited(self, select_wall: int | None = None, select_ap: int | None = None) -> None:
        """The planning inputs changed: refresh the lists and widgets, drop the old prediction
        and calculate a new one."""
        st = self.state
        n_w, n_a = len(self.survey.walls), len(self.survey.virtual_aps)
        if select_wall is not None or select_ap is not None:
            st.sel_wall, st.sel_ap = select_wall, select_ap
        if st.sel_wall is not None and st.sel_wall >= n_w:
            st.sel_wall = None
        if st.sel_ap is not None and st.sel_ap >= n_a:
            st.sel_ap = None
        self._fill_lists()
        self._loading = True
        try:
            self._fill_selection()
        finally:
            self._loading = False
        self._update_buttons()
        self.tab._update_buttons()
        self.schedule()

    def delete_selected(self) -> bool:
        st, s = self.state, self.survey
        if st.sel_ap is not None:
            ap = s.virtual_aps[st.sel_ap]
            s.remove_virtual_ap(st.sel_ap)
            st.sel_ap = None
            self.edited()
            self._say(f"{ap.name} deleted. Undo brings it back.")
            return True
        if st.sel_wall is not None:
            s.remove_wall(st.sel_wall)
            st.sel_wall = None
            self.edited()
            self._say("Wall deleted. Undo brings it back.")
            return True
        return False

    def undo(self) -> bool:
        if self.survey.undo_plan() is None:
            self._say("Nothing to undo.")
            return False
        self._fill_widgets()
        self.edited()
        self._say("Undid the last planning edit.")
        return True

    def _on_loss(self, material: str, value: float) -> None:
        if not self._loading and self._guard(lambda: self.survey.set_wall_loss(material, value)):
            self.edited()

    def _on_exponent(self, value: float) -> None:
        if not self._loading and self._guard(lambda: self.survey.set_exponent(value)):
            self.edited()

    def _on_layer(self, _index: int = 0) -> None:
        self.state.layer = self.layer_box.currentData()
        self.tab.view.update()
        self.tab.legend.update()

    def _on_wall_material(self, _index: int = 0) -> None:
        i, s = self.state.sel_wall, self.survey
        if self._loading or i is None:
            return
        old, material = s.walls[i], self.wall_material.currentData()
        loss = s.wall_losses[material] if material == sm.MATERIAL_CUSTOM else None
        if material == old.material:
            return
        new = sm.Wall(old.x1, old.y1, old.x2, old.y2, material, loss)
        if self._guard(lambda: s.replace_wall(i, new)):
            self.edited()

    def _on_wall_db(self, value: float) -> None:
        i, s = self.state.sel_wall, self.survey
        if self._loading or i is None or s.walls[i].material != sm.MATERIAL_CUSTOM:
            return
        old = s.walls[i]
        new = sm.Wall(old.x1, old.y1, old.x2, old.y2, old.material, value)
        if self._guard(lambda: s.replace_wall(i, new)):
            self.edited()

    def _on_ap_edit(self, *_args: object) -> None:
        i, s = self.state.sel_ap, self.survey
        if self._loading or i is None:
            return
        old = s.virtual_aps[i]
        name = parse.sanitize_text(self.ap_name.text()).strip() or old.name
        try:
            new = sm.VirtualAp(
                name,
                min(max(self._from_unit(self.ap_x.value()), 0.0), float(s.plan.width)),
                min(max(self._from_unit(self.ap_y.value()), 0.0), float(s.plan.height)),
                self.ap_band.currentData(),
                self.ap_eirp.value(),
                self.ap_match.currentData(),
            )
        except ValueError as exc:
            self._say(f"Not changed: {exc}.")
            return
        if new != old:
            if self._guard(lambda: s.replace_virtual_ap(i, new)):
                self.edited()

    # ------------------------------------------------------------- the calculation
    def token_now(self) -> tuple | None:
        inp = pr.input_from(self.survey)
        if inp is None:
            return None
        return PredictRunner.make_token(inp, tuple(self.survey.points), self.survey.ap_names)

    def schedule(self) -> None:
        """Inputs changed: drop what was calculated and calculate again soon."""
        self.runner.cancel()
        self.result = None
        st = self.state
        st.prediction = st.walk = None
        st.note = self._wait_note()
        self._show_walk()
        self.tab.view.update()
        self.tab.legend.update()
        if self.active:
            self._debounce.start()

    def _wait_note(self) -> str:
        reason = pr.missing_input_reason(self.survey)
        return reason or "Calculating the prediction..."

    def start(self) -> None:
        """Calculate the prediction of the inputs that are open now (on a worker thread)."""
        s = self.survey
        reason = pr.missing_input_reason(s)
        self.state.note = reason or "Calculating the prediction..."
        if reason:
            self.tab.view.update()
            return
        inp = pr.input_from(s)
        assert inp is not None
        hm.set_ap_names(s.ap_names)
        self.runner.start(inp, tuple(s.points), s.ap_names)
        if pr.estimate_work(inp) > pr.MIN_WORK_NOTE:
            self._say("Calculating the prediction. Many walls and APs make this take a while.")
        self._poll.start()
        self.tab.view.update()

    def ensure_current(self) -> bool:
        """For a report: True if the prediction on hand is for the inputs open now. If not,
        a calculation is started (when there is something to predict) and False is returned."""
        s = self.survey
        if pr.missing_input_reason(s):
            return True  # nothing to predict
        if self.result is not None and self.result.token == self.token_now():
            return True
        if not self.runner.busy() and not self._debounce.isActive():
            self.start()
        return False

    def report_result(self) -> PredictResult | None:
        """The prediction for the report: only one calculated from the inputs open now."""
        if pr.missing_input_reason(self.survey):
            return None
        if self.result is not None and self.result.token == self.token_now():
            return self.result
        return None

    def is_pending(self) -> bool:
        """A prediction is wanted (there is a scale and a virtual AP) but none for the inputs
        open now is on hand."""
        if pr.missing_input_reason(self.survey):
            return False
        return self.result is None or self.result.token != self.token_now()

    def poll(self) -> None:
        """Take a finished calculation from the worker (a timer calls this; tests may too)."""
        for gen, got, error in self.runner.poll():
            if gen != self.runner.generation:
                continue  # an older run: its inputs are not the latest
            if got is None:
                self.state.note = error + " Change something to try again."
                self.tab.view.update()
                continue
            if got.token != self.token_now():
                self.schedule()  # computed from inputs that are not open any more: drop it
                continue
            self.result = got
            self.state.prediction, self.state.walk = got.prediction, got.walk
            self.state.note = ""
            self._show_walk()
            self.tab.view.update()
            self.tab.legend.update()
            cells = f"{got.prediction.cols} x {got.prediction.rows}"
            self._say(f"Prediction ready ({cells} cells). It is a PREDICTION, not a measurement.")
        if not self.runner.busy() and not self._debounce.isActive():
            self._poll.stop()

    def _show_walk(self) -> None:
        """The error summary and the error at each measured point."""
        walk = self.state.walk
        s = self.survey
        if walk is None:
            matched = any(a.match_bssid for a in s.virtual_aps)
            self.summary.setText(
                "The comparison is being calculated..."
                if matched and not pr.missing_input_reason(s)
                else "Match a virtual AP to a measured radio to compare it with the walk."
            )
            self.errors.setPlainText("")
            self._sync_compare()
            return
        self.summary.setText(pr.summary_text(walk))
        lines = []
        for e in walk.entries:
            ap = s.virtual_aps[e.ap] if e.ap < len(s.virtual_aps) else None
            who = ap.name if ap else "?"
            lines.append(
                f"Point {e.point + 1} vs {who}: measured {e.measured_dbm} dBm, predicted "
                f"{e.predicted_dbm:.0f} dBm, error {e.error_db:+.1f} dB"
            )
        self.errors.setPlainText("\n".join(lines))
        self._sync_compare()

    def compare_reason(self) -> str:
        """Why the comparison cannot be shown, or an empty string when it can."""
        s = self.survey
        if not s.points:
            return "This survey has no measured points to compare with."
        if not any(a.match_bssid for a in s.virtual_aps):
            return "Match a virtual AP to a measured radio to compare it with the walk."
        walk = self.state.walk
        if walk is not None and not walk.entries:
            return "No matched radio was heard at a measured point, so there is nothing to compare."
        return ""

    def _sync_compare(self) -> None:
        """Enable the box only when there is something to compare; the map shows marks only
        when it is both ticked and enabled."""
        reason = self.compare_reason()
        self.compare.setEnabled(not reason)
        self.compare.setToolTip(reason or COMPARE_TIP)
        on = self.compare.isChecked() and not reason
        if on != self.state.compare:
            self.state.compare = on
            self.tab.view.update()
            self.tab.legend.update()

    def _on_compare(self, _checked: bool) -> None:
        self._sync_compare()

    def shutdown(self) -> None:
        self.runner.cancel()
        self._debounce.stop()
        self._poll.stop()
