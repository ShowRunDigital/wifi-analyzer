"""The Survey tab: floor plan, stop-and-measure, layers, save/open and export. Qt only.

The data model is in survey_model.py, the interpolation in heatmap.py, the file format in
survey_file.py and the painting in survey_view.py. This file wires them to buttons and runs
the one scan worker. Every dialog goes through a Prompts object, so tests (and any later
automation) can replace them and nothing blocks.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QEventLoop, QIODevice, Qt, QTimer
from PySide6.QtGui import QImage, QImageReader, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import analysis as an
from . import (
    apnames,
    export,
    survey_active,
    survey_aps,
    survey_file,
    survey_latency,
    survey_measure,
    theme,
)
from . import heatmap as hm
from . import survey_compare as sc
from . import survey_model as sm
from .monitor import ConnectionSample
from .parse import ScanResult
from .survey_compare_runner import CompareRunner
from .survey_plan_ui import PlanPanel
from .survey_plan_view import TOOL_SELECT
from .survey_results import ResultsPanel
from .survey_view import LegendWidget, SurveyView
from .wlan_api import WlanError, open_location_settings

GRID = 8
SIDE_WIDTH = 190  # the compare and AP tools
PLAN_WIDTH = 300  # the planning tools
DIFF_PREFIX = "diff:"
COMPARE_DEBOUNCE_MS = 350
MEASURE_TIMEOUT_S = 60.0
MAX_IMAGE_FILE_BYTES = 100 * 1024 * 1024
MAX_IMAGE_SOURCE_PIXELS = 64_000_000
MAX_LOAD_SIDE = 4096  # larger plans are shrunk to this on load
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp")

AP_ASSUMPTION = (
    "Assumption: BSSIDs on the same band and channel that differ only in the last hex digit "
    "are counted as one AP (one radio, several SSIDs). Adjacent-channel and channel-width "
    "overlap are not counted."
)

ACTIVE_ASSUMPTION = (
    "Active layer: from the connection while measuring. Points without it are blank, not zero."
)

ScanFn = Callable[[float, float, float], ScanResult]  # (request_epoch, x_m, y_m)
ConnFn = Callable[[float, float], ConnectionSample]  # (x_m, y_m): the connection right now
Connector = Callable[[tuple[str, int], float], object]  # like socket.create_connection


class PlanError(Exception):
    """A floor plan could not be used; the message is safe to show."""


def plan_from_image_file(path: Path | str) -> sm.Plan:
    """Read a PNG, JPG or BMP floor plan and keep it as an embedded PNG."""
    target = Path(path)
    if target.suffix.lower() not in IMAGE_SUFFIXES:
        raise PlanError("Choose a PNG, JPG or BMP picture.")
    try:
        if not target.is_file() or target.stat().st_size > MAX_IMAGE_FILE_BYTES:
            raise PlanError("That picture is missing or larger than 100 MB.")
    except OSError as exc:
        raise PlanError(f"Could not read the picture: {exc.strerror or exc}") from exc
    reader = QImageReader(str(target))
    size = reader.size()
    if not size.isValid() or size.width() < 1 or size.height() < 1:
        raise PlanError("That file could not be read as a picture.")
    if size.width() * size.height() > MAX_IMAGE_SOURCE_PIXELS:
        raise PlanError("That picture is too large (over 64 megapixels).")
    image = reader.read()
    if image.isNull():
        raise PlanError("That file could not be read as a picture.")
    longest = max(image.width(), image.height())
    if longest > MAX_LOAD_SIDE:
        image = image.scaled(
            MAX_LOAD_SIDE,
            MAX_LOAD_SIDE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    for _attempt in range(6):
        png = _png_bytes(image)
        if png is not None and len(png) <= survey_file.MAX_PNG_BYTES:
            return sm.Plan(image.width(), image.height(), png)
        image = image.scaled(
            max(image.width() * 7 // 10, 1),
            max(image.height() * 7 // 10, 1),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    raise PlanError("That picture is too large to embed, even when shrunk.")


def _png_bytes(image: QImage) -> bytes | None:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    ok = image.save(buf, "PNG")
    buf.close()
    return bytes(data.data()) if ok else None


def check_plan_decodes(plan: sm.Plan) -> None:
    """Decode an opened file's PNG and require it to have the size the file states."""
    if plan.png is None:
        return
    image = QImage.fromData(plan.png, "PNG")
    if image.isNull() or (image.width(), image.height()) != (plan.width, plan.height):
        raise survey_file.SurveyFileError("The floor plan inside the file could not be read.")


class Prompts:
    """Every dialog the tab can show. Tests replace this class."""

    def open_plan(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent, "Floor plan", "", "Pictures (*.png *.jpg *.jpeg *.bmp)"
        )
        return path or None

    def open_survey(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent, "Open survey", "", "Wi-Fi survey (*.wfsurvey)"
        )
        return path or None

    def open_compare(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent, "Compare with another survey", "", "Wi-Fi survey (*.wfsurvey)"
        )
        return path or None

    def save_survey(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Save survey", suggested, "Wi-Fi survey (*.wfsurvey)"
        )
        return path or None

    def save_png(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Export heatmap", suggested, "PNG picture (*.png)"
        )
        return path or None

    def save_csv(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Export points", suggested, "CSV file (*.csv)"
        )
        return path or None

    def save_pdf(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Save report", suggested, "PDF report (*.pdf)"
        )
        return path or None

    def save_inventory_csv(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Export AP inventory", suggested, "CSV file (*.csv)"
        )
        return path or None

    def open_names(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent, "AP names (BSSID,name)", "", "CSV file (*.csv);;All files (*)"
        )
        return path or None

    def distance(self, parent: QWidget) -> tuple[float, str] | None:
        dialog = QDialog(parent)
        dialog.setWindowTitle("Set scale")
        form = QFormLayout(dialog)
        form.addRow(QLabel("How far apart are the two points you clicked?"))
        value = QDoubleSpinBox()
        value.setDecimals(2)
        value.setRange(0.01, 100000.0)
        value.setValue(10.0)
        unit = QComboBox()
        unit.addItem("metres", sm.UNIT_M)
        unit.addItem("feet", sm.UNIT_FT)
        row = QHBoxLayout()
        row.addWidget(value, 1)
        row.addWidget(unit)
        form.addRow(row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return value.value(), str(unit.currentData())

    def ask_unsaved(self, parent: QWidget, action: str) -> str:
        """'save', 'discard' or 'cancel'."""
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "Unsaved survey",
            f"The survey has unsaved changes. Save them before you {action}?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            parent,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        answer = box.exec()
        if answer == QMessageBox.StandardButton.Save:
            return "save"
        if answer == QMessageBox.StandardButton.Discard:
            return "discard"
        return "cancel"

    def confirm_overwrite(self, parent: QWidget, path: Path) -> bool:
        """Ask before replacing an existing file (the file dialog could not: it was shown the
        name without the .wfsurvey ending that this program adds)."""
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "Replace file?",
            f"{path.name} already exists. Replace it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            parent,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def error(self, parent: QWidget, title: str, text: str) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok, parent
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()


def _label(text: str, muted: bool = False, wrap: bool = False) -> QLabel:
    lab = theme.MutedLabel(text) if muted else QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(wrap)
    return lab


class SurveyTab(QWidget):
    def __init__(
        self,
        scan_fn: ScanFn,
        prompts: Prompts | None = None,
        clock: Callable[[], float] = time.time,
        survey: sm.Survey | None = None,
        demo_other: Callable[[], sm.Survey] | None = None,
        conn_fn: ConnFn | None = None,
        latency_connector: Connector | None = None,
    ) -> None:
        super().__init__()
        self.scan_fn = scan_fn
        self.conn_fn = conn_fn  # None: no connection data is recorded (nothing to ask)
        self.latency_connector = latency_connector
        self.prompts = prompts or Prompts()
        self._clock = clock
        self.survey = survey or sm.blank_survey()
        self.path: Path | None = None
        self._results: queue.Queue[tuple] = queue.Queue()
        self._stop = threading.Event()
        self._token = 0
        self._pending: dict | None = None
        self._exporting = False  # export_png is waiting for the heatmap
        self._thread: threading.Thread | None = None  # the last scan worker, maybe still running
        self._scale_points: list[tuple[float, float]] = []
        self.demo_other = demo_other  # --demo: a second synthetic walk to compare with
        self.other: sm.Survey | None = None  # the survey loaded with "Compare with..."
        self.other_name = ""
        self.other_is_before = True  # the open survey is the AFTER walk unless swapped
        self.comparison: sc.Comparison | None = None
        self._compare_runner = CompareRunner()
        self._compare_pick_layer = False  # show the difference layer when the first one is ready
        self._positions: tuple[survey_aps.ApPosition, ...] = ()
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self.poll)
        self._compare_timer = QTimer(self)
        self._compare_timer.setInterval(100)
        self._compare_timer.timeout.connect(self.poll_compare)
        self._compare_debounce = QTimer(self)
        self._compare_debounce.setSingleShot(True)
        self._compare_debounce.setInterval(COMPARE_DEBOUNCE_MS)
        self._compare_debounce.timeout.connect(self._start_compare)
        self._load_into_ui()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self.map_page = QWidget()
        self.stack.addWidget(self.map_page)
        col = QVBoxLayout(self.map_page)
        col.setContentsMargins(0, GRID, 0, GRID)  # no spare height: the map needs it (#30)
        col.setSpacing(GRID)

        row = QHBoxLayout()
        row.setSpacing(GRID)
        self.btn_plan = self._button(row, "Floor plan...", self.on_choose_plan)
        self.btn_plan.setToolTip("Load a PNG, JPG or BMP floor plan")
        self.btn_blank = self._button(row, "Blank grid", self.on_blank)
        self.btn_scale = self._button(row, "Set scale", self.begin_scale)
        self.btn_scale.setToolTip("Click two points a known distance apart, then type the distance")
        self.btn_fit = self._button(row, "Fit", lambda: self.view.fit())
        self.btn_fit.setToolTip(
            "Show the whole plan. Wheel zooms, drag pans, + - 0 and arrows work"
        )
        self.btn_planning = self._button(row, "Planning", self._on_planning_toggled)
        self.btn_planning.setCheckable(True)
        self.btn_planning.setToolTip(
            "Plan before you buy or move an AP: draw walls, place virtual APs and see a "
            "PREDICTION of the coverage. A prediction is never a measurement"
        )
        row.addStretch(1)
        self.btn_undo = self._button(row, "Undo", self.undo)
        self.btn_delete = self._button(row, "Delete point", self.delete_selected)
        self.btn_delete.setToolTip("Click a point on the plan to select it, then delete it")
        row.addStretch(1)
        self.btn_open = self._button(row, "Open survey...", self.on_open)
        self.btn_save = self._button(row, "Save survey...", self.on_save)
        col.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(GRID)
        row.addWidget(_label("Layer"))
        self.layer_box = QComboBox()
        for info in hm.LAYERS.values():
            self.layer_box.addItem(info.title, info.kind)
        for kind in sc.DIFF_KINDS:
            self.layer_box.addItem(f"Difference: {sc.DIFF_TITLES[kind]}", DIFF_PREFIX + kind)
        self._enable_diff_layers(False)
        self.layer_box.currentIndexChanged.connect(self._on_layer_changed)
        row.addWidget(self.layer_box)
        self.key_box = QComboBox()
        self.key_box.setMinimumContentsLength(24)
        self.key_box.currentIndexChanged.connect(self._on_key_changed)
        row.addWidget(self.key_box)
        row.addSpacing(GRID)
        row.addWidget(_label("Level"))
        self.level_spin = QSpinBox()
        self.level_spin.setRange(sm.MIN_LEVEL_DBM, sm.MAX_LEVEL_DBM)
        self.level_spin.setSuffix(" dBm")
        self.level_spin.setToolTip(
            "Pass level. Areas below it are hatched. It is also the 'at or above' level for "
            "the AP count and co-channel overlap layers. The default (-67 dBm) is this "
            "project's choice, not a standard."
        )
        self.level_spin.valueChanged.connect(self._on_level_changed)
        row.addWidget(self.level_spin)
        row.addWidget(_label("Radius"))
        self.radius_spin = QDoubleSpinBox()
        self.radius_spin.setDecimals(1)
        self.radius_spin.setToolTip(
            "Nothing is painted farther than this from a measured point. The default (8 m) "
            "is this project's choice, not a standard."
        )
        self.radius_spin.valueChanged.connect(self._on_radius_changed)
        row.addWidget(self.radius_spin)
        self._layer_row = row
        self._compare_index = row.count()  # "Compare with my walk" goes here in planning
        row.addStretch(1)
        self.btn_png = self._button(row, "Export PNG...", self.on_export_png)
        self.btn_csv = self._button(row, "Export CSV...", self.on_export_csv)
        self.btn_results = self._button(row, "Results...", self.show_results)
        self.btn_results.setToolTip(
            "Check the survey against a requirement, list findings and save a PDF report"
        )
        col.addLayout(row)

        self.ap_hint = _label(AP_ASSUMPTION, muted=True)
        self.ap_hint.setWordWrap(True)
        col.addWidget(self.ap_hint)
        self.active_hint = _label(ACTIVE_ASSUMPTION, muted=True)
        self.active_hint.setWordWrap(True)
        col.addWidget(self.active_hint)

        self.view = SurveyView(self.survey)
        self.view.plan_clicked.connect(self.on_plan_click)
        self.view.point_clicked.connect(self.select_point)
        self.view.hovered.connect(self._on_hover)
        self.view.working_changed.connect(self._on_working)
        self.view.failed.connect(self._on_heat_failed)
        self.legend = LegendWidget(self.view)
        # The plan is limited by the window's height, not its width, so the tools for
        # comparing and for AP positions sit beside the map and cost no height.
        body = QHBoxLayout()
        body.setSpacing(GRID)
        left = QVBoxLayout()
        left.setSpacing(GRID)
        left.addWidget(self.view, 1)
        left.addWidget(self.legend)
        body.addLayout(left, 1)
        self.side_stack = QStackedWidget()
        self.side_stack.addWidget(self._build_side_panel())
        self.planner = PlanPanel(self)
        plan_scroll = QScrollArea()
        plan_scroll.setWidget(self.planner)
        plan_scroll.setWidgetResizable(True)
        plan_scroll.setFrameShape(QFrame.Shape.NoFrame)
        plan_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        plan_scroll.setAccessibleName("Planning tools")
        self.side_stack.addWidget(plan_scroll)
        self.side_stack.setFixedWidth(SIDE_WIDTH)
        self._layer_row.insertWidget(self._compare_index, self.planner.compare)
        self.planner.compare.hide()  # shown in planning mode only
        self.view.hovered.connect(self.planner.on_hover)
        self.view.ap_moved.connect(self.planner.on_ap_moved)
        self.view.plan_cancel.connect(self.planner.cancel)
        body.addWidget(self.side_stack)
        col.addLayout(body, 1)

        row = QHBoxLayout()
        row.setSpacing(GRID)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(16 * GRID)
        self.progress.setTextVisible(False)
        self.progress.hide()
        row.addWidget(self.progress)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        row.addWidget(self.message, 1)
        self.btn_location = QPushButton("Open Location settings")
        self.btn_location.clicked.connect(lambda: open_location_settings())
        self.btn_location.hide()
        row.addWidget(self.btn_location)
        col.addLayout(row)
        self.readout = _label("", muted=True)
        col.addWidget(self.readout)

        self.results = ResultsPanel(self)
        self.stack.addWidget(self.results)

        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self.undo)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, activated=self.delete_selected)

    def _build_side_panel(self) -> QScrollArea:
        """Compare with another walk, and AP positions. Scrolls if the window is very short."""
        panel = QWidget()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, GRID // 2, 0)
        pl.setSpacing(GRID // 2)
        pl.addWidget(_label("Compare two walks"))
        self.btn_compare = self._button(pl, "Compare with...", self.on_compare)
        self.btn_compare.setToolTip(
            "Load another survey of the same plan and show what got better or worse. The open "
            "survey is the AFTER walk (use Swap if it is the earlier one)"
        )
        self.btn_demo_other = self._button(pl, "Demo walk", self.compare_with_demo)
        self.btn_demo_other.setToolTip("Compare with a second, synthetic walk of the demo plan")
        self.btn_demo_other.setVisible(self.demo_other is not None)
        self.btn_swap = self._button(pl, "Swap before and after", self.swap_comparison)
        self.btn_swap.setToolTip("Swap which walk is the before and which is the after")
        self.btn_clear_cmp = self._button(pl, "Clear comparison", self.clear_comparison)
        self.btn_clear_cmp.setToolTip("Stop comparing and forget the other survey")
        pl.addSpacing(GRID)
        pl.addWidget(_label("Access points"))
        self.aps_box = QCheckBox("Show positions")
        self.aps_box.setChecked(True)
        self.aps_box.setToolTip(
            "Where each AP probably is. These are ESTIMATES from where it was heard strongest "
            "(dashed: low confidence); a hand-placed position (solid) replaces the estimate"
        )
        self.aps_box.toggled.connect(self._on_show_aps)
        pl.addWidget(self.aps_box)
        self.ap_pick = QComboBox()
        self.ap_pick.setMinimumContentsLength(14)
        self.ap_pick.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.ap_pick.setToolTip("The access point to place or correct by hand")
        pl.addWidget(self.ap_pick)
        self.btn_place_ap = self._button(pl, "Place on the plan", self.begin_place_ap)
        self.btn_place_ap.setCheckable(True)
        self.btn_place_ap.setToolTip("Choose an AP, press this, then click where it really is")
        self.btn_unplace_ap = self._button(pl, "Remove placement", self.remove_ap_placement)
        self.btn_unplace_ap.setToolTip(
            "Remove the hand-placed position of this AP (the estimate returns)"
        )
        pl.addWidget(
            _label(
                "Diamonds: dashed is an estimate ('(low)' = low confidence), solid is placed by "
                "hand and labelled '(hand)'.",
                muted=True,
                wrap=True,
            )
        )
        pl.addSpacing(GRID)
        self._build_active_controls(pl)
        pl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(SIDE_WIDTH)
        scroll.setAccessibleName("Comparison and access point tools")
        return scroll

    def _build_active_controls(self, pl: QVBoxLayout) -> None:
        """Active tests: the weaker-AP threshold and the optional latency test."""
        pl.addWidget(_label("Active tests"))
        pl.addWidget(
            _label(
                "Every point also records the connection (network, AP, signal, rates).",
                muted=True,
                wrap=True,
            )
        )
        pl.addWidget(_label("Weaker-AP gap"))
        self.gap_spin = QDoubleSpinBox()
        self.gap_spin.setDecimals(1)
        self.gap_spin.setRange(sm.MIN_STICKY_GAP_DB, sm.MAX_STICKY_GAP_DB)
        self.gap_spin.setSuffix(" dB")
        self.gap_spin.setToolTip(
            "A point is flagged when the strongest radio of the connected network in the same "
            "scan is at least this much stronger than the connected one. The default (10 dB) "
            "is this project's choice, not a standard."
        )
        self.gap_spin.valueChanged.connect(self._on_gap_changed)
        pl.addWidget(self.gap_spin)
        self.latency_box = QCheckBox("Latency test")
        self.latency_box.setToolTip(
            "Off by default. Opens short TCP connections to the server below at every point."
        )
        self.latency_box.toggled.connect(self._on_latency_toggled)
        pl.addWidget(self.latency_box)
        self.latency_host = QLineEdit()
        self.latency_host.setPlaceholderText("host name or address")
        self.latency_host.setAccessibleName("Latency test host")
        self.latency_host.setMaxLength(survey_latency.MAX_HOST_CHARS)
        pl.addWidget(self.latency_host)
        self.latency_port = QSpinBox()
        self.latency_port.setRange(1, 65535)
        self.latency_port.setValue(443)
        self.latency_port.setPrefix("port ")
        self.latency_port.setAccessibleName("Latency test port")
        pl.addWidget(self.latency_port)
        self.latency_note = _label(survey_latency.NOTICE, muted=True, wrap=True)
        pl.addWidget(self.latency_note)
        self._on_latency_toggled(False)

    def _on_gap_changed(self, value: float) -> None:
        try:
            self.survey.set_sticky_gap(round(value, 1))
        except ValueError:
            return
        self.results.survey_changed()
        self._apply_spec()

    def _on_latency_toggled(self, on: bool) -> None:
        for w in (self.latency_host, self.latency_port, self.latency_note):
            w.setEnabled(on)

    def latency_target(self) -> survey_latency.Target | None:
        """The target typed in, or None if the latency test is off. Raises TargetError if it
        is on and the host or port cannot be used. It is read here, at the start of each
        measurement, and only ever held in memory."""
        if not self.latency_box.isChecked():
            return None
        return survey_latency.parse_target(self.latency_host.text(), self.latency_port.value())

    def _button(
        self, row: QHBoxLayout | QVBoxLayout, text: str, slot: Callable[[], object]
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.clicked.connect(lambda _checked=False: slot())
        row.addWidget(btn)
        return btn

    # ------------------------------------------------------------------- state
    def _load_into_ui(self) -> None:
        """Show self.survey: used at start and after a new plan or an opened file."""
        s = self.survey
        hm.set_ap_names(s.ap_names)  # this survey's AP names, and nobody else's
        for box in (self.level_spin, self.radius_spin, self.gap_spin):
            box.blockSignals(True)
        self.level_spin.setValue(s.level_dbm)
        self.gap_spin.setValue(s.sticky_gap_db)
        self._set_radius_spin()
        for box in (self.level_spin, self.radius_spin, self.gap_spin):
            box.blockSignals(False)
        self._rebuild_choices()
        self._drop_comparison()  # a comparison belongs to the survey it was made for
        self.view.set_survey(s)
        self.planner.load_survey()  # the walls and virtual APs are this survey's
        self._apply_spec()
        self._refresh_aps()
        self._update_buttons()
        self._show_default_hint()
        self.results.load_survey()
        if self.results_visible():
            self.results.on_shown()

    def _unit_factor(self) -> float:
        return sm.M_PER_FT if self.survey.scale.unit == sm.UNIT_FT else 1.0

    def _set_radius_spin(self) -> None:
        f = self._unit_factor()
        self.radius_spin.setSuffix(f" {self.survey.scale.unit}")
        self.radius_spin.setRange(sm.MIN_RADIUS_M / f, sm.MAX_RADIUS_M / f)
        self.radius_spin.setValue(round(self.survey.radius_m / f, 1))

    def _rebuild_choices(self) -> None:
        """Fill the network or AP list from the points; keep the selection if still there."""
        kind = self.layer_box.currentData()
        old = self.key_box.currentData()
        self.key_box.blockSignals(True)
        self.key_box.clear()
        if kind == hm.NETWORK:
            for ssid in hm.networks(self.survey.points):
                self.key_box.addItem(ssid, ssid)
        elif kind == hm.AP:
            for bssid, ssid, channel in hm.access_points(self.survey.points):
                ch = "" if channel is None else f"  ch {channel}"
                self.key_box.addItem(f"{ssid}  {bssid}{ch}", bssid)
        if old is not None:
            i = self.key_box.findData(old)
            if i >= 0:
                self.key_box.setCurrentIndex(i)
        self.key_box.setVisible(kind in (hm.NETWORK, hm.AP))
        self.ap_hint.setVisible(kind in (hm.SECOND, hm.AP_COUNT, hm.OVERLAP))
        self.active_hint.setVisible(kind in hm.ACTIVE_KINDS)
        text = ACTIVE_ASSUMPTION
        if kind == hm.CONNECTED:
            est = sum(
                1
                for p in self.survey.points
                if survey_active.connected_dbm(p) is not None
                and (p.active.start.rssi_estimated or p.active.end.rssi_estimated)
            )
            if est:
                text += (
                    " 1 point uses a signal Windows estimated."
                    if est == 1
                    else f" {est} points use a signal Windows estimated."
                )
        elif kind == hm.LATENCY:
            text += " A point where any connect failed is in the top band."
        self.active_hint.setText(text)
        self.layer_box.setToolTip(
            "A Difference layer needs a comparison (Compare with...)" if self.other is None else ""
        )
        self.key_box.blockSignals(False)

    def _diff_kind(self) -> str | None:
        """The difference layer chosen in the layer box, or None for an ordinary layer."""
        data = self.layer_box.currentData()
        if isinstance(data, str) and data.startswith(DIFF_PREFIX):
            return data[len(DIFF_PREFIX) :]
        return None

    def current_spec(self) -> hm.LayerSpec:
        kind = self.layer_box.currentData()
        if self._diff_kind() is not None:
            kind = hm.STRONGEST  # the view's own layer is not used while a difference shows
        key = self.key_box.currentData() if kind in (hm.NETWORK, hm.AP) else ""
        return hm.LayerSpec(kind, key or "", self.survey.level_dbm, self.survey.sticky_gap_db)

    def _apply_spec(self) -> None:
        diff = self._diff_kind()
        if diff is None:
            self.view.set_diff(None, refresh=False)
            self.view.set_spec(self.current_spec())
        else:
            self.view.set_diff(diff)
        self.legend.update()
        self._update_buttons()

    def set_layer(self, kind: str, key: str = "") -> None:
        self.layer_box.setCurrentIndex(max(self.layer_box.findData(kind), 0))
        self._rebuild_choices()
        if key:
            self.key_box.setCurrentIndex(max(self.key_box.findData(key), 0))
        self._apply_spec()

    def _on_layer_changed(self) -> None:
        self._rebuild_choices()
        self._apply_spec()

    def _on_key_changed(self) -> None:
        self._apply_spec()

    def _on_level_changed(self, value: int) -> None:
        self.survey.set_level(value)
        self._apply_spec()
        self._show_default_hint()

    def _on_radius_changed(self, value: float) -> None:
        self.survey.set_radius(round(value * self._unit_factor(), 4))
        self.results.survey_changed()
        self._apply_spec()
        self._show_default_hint()

    @property
    def planning(self) -> bool:
        """Planning mode is on: the map shows a PREDICTION and measuring is off."""
        return self.planner.active

    def _on_planning_toggled(self) -> None:
        self.set_planning(self.btn_planning.isChecked())

    def set_planning(self, on: bool) -> bool:
        """Switch between measuring and planning. Returns True if the mode is now `on`."""
        if on == self.planning:
            self.btn_planning.setChecked(on)
            return True
        if self._busy() or self.view.working:
            self.btn_planning.setChecked(self.planning)
            self.say("Wait for the measurement or the picture to finish first.")
            return False
        self._leave_special_modes()
        self.btn_planning.setChecked(on)
        self.planner.set_active(on)
        self.side_stack.setCurrentIndex(1 if on else 0)
        self.side_stack.setFixedWidth(PLAN_WIDTH if on else SIDE_WIDTH)
        self.planner.compare.setVisible(on)
        if on:
            self.planner.set_tool(TOOL_SELECT)
            self.say(
                "Planning: the map shows a PREDICTION, not a measurement. Measuring is off. "
                "No measured result changes."
            )
        else:
            self._apply_spec()
            self._show_default_hint()
        self._update_buttons()
        return True

    def _busy(self) -> bool:
        """A measurement or an export is in progress: nothing may change the survey or view."""
        return self.is_measuring() or self._exporting

    def _update_buttons(self) -> None:
        busy = self._busy()
        if self.planning:
            self.btn_undo.setEnabled(self.survey.can_undo_plan and not busy)
            self.btn_delete.setEnabled(self.planner.has_selection() and not busy)
            self.btn_delete.setText("Delete selected")
        else:
            self.btn_undo.setEnabled(self.survey.can_undo and not busy)
            self.btn_delete.setEnabled(self.view.selected is not None and not busy)
            self.btn_delete.setText("Delete point")
        for b in (self.btn_plan, self.btn_blank, self.btn_open, self.btn_scale):
            b.setEnabled(not busy)
        self.btn_png.setEnabled(not self._exporting)
        self.btn_results.setEnabled(not busy)
        for w in (self.layer_box, self.key_box, self.radius_spin):
            w.setEnabled(not self._exporting and not self.planning)
        self.level_spin.setEnabled(not self._exporting)
        self.btn_planning.setEnabled(not busy)
        self.btn_csv.setEnabled(not self.planning)
        has_other = self.other is not None
        self.btn_compare.setEnabled(not busy)
        self.btn_demo_other.setEnabled(not busy)
        self.btn_swap.setEnabled(has_other and not busy)
        self.btn_clear_cmp.setEnabled(has_other and not busy)
        has_ap = self.ap_pick.count() > 0
        self.ap_pick.setEnabled(has_ap and not busy)
        self.btn_place_ap.setEnabled(has_ap and not busy)
        self.btn_unplace_ap.setEnabled(has_ap and not busy and self._placed_by_hand())
        self.aps_box.setEnabled(not self._exporting)

    def say(self, text: str, location_button: bool = False) -> None:
        self.message.setText(text)
        if self.results_visible():
            self.results.status.setText(text)
        self.btn_location.setVisible(location_button)

    def _show_default_hint(self) -> None:
        if self.view.working:
            return  # the 'Calculating...' note stays until the map is done
        s = self.survey
        self.say(
            "Click the plan where you stand to measure. The default pass level "
            f"({sm.DEFAULT_LEVEL_DBM} dBm) and radius ({sm.DEFAULT_RADIUS_M:g} m) are this "
            f"project's choices; this survey uses {s.level_dbm} dBm and "
            f"{s.scale.format_length(s.radius_m)}. Change them to suit your site."
            if s.scale.px_per_m
            else "Set the scale first: choose Set scale, click two points, type the distance."
        )

    def _on_working(self, working: bool) -> None:
        if working:
            self.say(
                f"Calculating the heatmap for {len(self.survey.points)} points. It is exact (no "
                "point is skipped or merged), so a big survey takes a few seconds."
            )
        elif self.message.text().startswith("Calculating"):
            self._show_default_hint()

    def _on_heat_failed(self, text: str) -> None:
        self.say(text + " The points are kept; change the layer or radius to try again.")

    def _on_hover(self, pos: object) -> None:
        if pos is None:
            self.readout.setText("")
            return
        x, y = pos  # type: ignore[misc]
        ppm = self.survey.scale.px_per_m
        where = ""
        if ppm:
            where = (
                f"{self.survey.scale.format_length(x / ppm)}, "
                f"{self.survey.scale.format_length(y / ppm)}:  "
            )
        self.readout.setText(where + self.view.value_text_at(x, y))

    # --------------------------------------------------------------- measuring
    def is_measuring(self) -> bool:
        return self._pending is not None

    def on_plan_click(self, x: float, y: float) -> None:
        if self.view.mode == "scale":
            self._scale_click(x, y)
        elif self.view.mode == "plan":
            self.planner.on_click(x, y)
        elif self.view.mode == "place_ap":
            self.place_ap_at(x, y)
        elif self.view.mode == "diff":
            self.say("A difference map is showing. Choose a signal layer to measure.")
        else:
            self.start_measurement(x, y)

    def start_measurement(self, x: float, y: float) -> bool:
        """Start one measurement at plan position (x, y). Returns False if it did not start."""
        if self._exporting:
            self.say("A picture is being saved. Wait for it before measuring.")
            return False
        if self.planning:
            self.say("Planning is on. Press Planning again to measure.")
            return False
        if self.view.diff_kind is not None:
            self.say("A difference map is showing. Choose a signal layer to measure.")
            return False
        if self.is_measuring():
            self.say("A measurement is already running. Stay where you are until it finishes.")
            return False
        ppm = self.survey.scale.px_per_m
        if not ppm:
            self.say("Set the scale first: choose Set scale, click two points, type the distance.")
            return False
        if self._thread is not None and self._thread.is_alive():
            # a measurement that timed out may still be scanning: never run two at once
            self.say("The previous scan has not finished yet. Wait a moment and click again.")
            return False
        try:
            target = self.latency_target()
        except survey_latency.TargetError as exc:
            self.say(f"The latency test is on but cannot run: {exc}")
            return False
        epoch = self._clock()  # the scan is requested after this moment
        self._token += 1
        token = self._token
        self._pending = {"x": x, "y": y, "epoch": epoch, "token": token, "t0": time.monotonic()}
        self.view.pending = (x, y)
        self.view.update()
        self.progress.show()
        self.say("Measuring. Stand still until this finishes.")
        self._update_buttons()
        self._thread = threading.Thread(
            target=self._work, args=(token, epoch, x / ppm, y / ppm, target), daemon=True
        )
        self._thread.start()
        self._timer.start()
        return True

    def _link(self, x_m: float, y_m: float) -> sm.Link | None:
        """The connection right now, or None if it cannot be read or kept (the point then has
        no active data, and is not measured on the active layers)."""
        if self.conn_fn is None:
            return None
        try:
            return survey_measure.link_from_sample(self.conn_fn(x_m, y_m))
        except (WlanError, ValueError):
            return None

    def _work(
        self,
        token: int,
        epoch: float,
        x_m: float,
        y_m: float,
        target: survey_latency.Target | None = None,
    ) -> None:
        try:
            start = self._link(x_m, y_m)  # just before the scan
            got = survey_measure.measure(
                lambda: self.scan_fn(epoch, x_m, y_m), epoch, should_stop=self._stop.is_set
            )
            latency = None
            if target is not None:
                kw = {} if self.latency_connector is None else {"connector": self.latency_connector}
                latency = survey_latency.run_latency(target, should_stop=self._stop.is_set, **kw)
            end = self._link(x_m, y_m)  # just after everything
            active = None if start is None or end is None else sm.Active(start, end, latency)
            self._results.put((token, "ok", got, active))
        except survey_latency.LatencyStopped:
            self._results.put((token, "refused", "The measurement was stopped."))
        except WlanError as exc:
            self._results.put((token, "wlan", exc.kind, str(exc)))
        except survey_measure.MeasureError as exc:
            self._results.put((token, "refused", str(exc)))
        except Exception as exc:  # the worker must always report back; show the type only
            self._results.put((token, "internal", f"Unexpected error ({type(exc).__name__})."))

    def poll(self) -> None:
        """Take finished measurements from the worker (called by a timer; tests call it too)."""
        while True:
            try:
                item = self._results.get_nowait()
            except queue.Empty:
                break
            pending = self._pending
            if pending is None or item[0] != pending["token"]:
                continue  # a measurement that already timed out
            self._finish(pending, item)
        pending = self._pending
        if pending is not None:
            waited = time.monotonic() - pending["t0"]
            if waited > MEASURE_TIMEOUT_S:
                self._end_measurement()
                self.say("The measurement took too long and was dropped. Nothing was recorded.")
            else:
                self.say(f"Measuring. Stand still until this finishes ({waited:.0f} s).")
        if self._pending is None:
            self._timer.stop()

    def _end_measurement(self) -> None:
        self._pending = None
        self.view.pending = None
        self.progress.hide()
        self._update_buttons()
        self.view.update()

    def _finish(self, pending: dict, item: tuple) -> None:
        self._end_measurement()
        kind = item[1]
        if kind == "ok":
            got: survey_measure.Measurement = item[2]
            active: sm.Active | None = item[3]
            point = sm.Point(
                pending["x"], pending["y"], pending["epoch"], got.readings,
                got.ignored_old, got.age_unknown, active,
            )  # fmt: skip
            self.survey.add_point(point)
            self._after_points_changed()
            text = f"Point {len(self.survey.points)} recorded: {len(got.readings)} access points."
            text += self._active_text(point)
            if got.ignored_old:
                text += f" {got.ignored_old} older cached entries were ignored."
            if got.age_unknown:
                text += f" {got.age_unknown} entries had no usable age and were kept."
            if got.truncated:
                text += " Some entries were unreadable and skipped."
            self.say(text)
        elif kind == "wlan":
            self.say(item[3], location_button=item[2] == "access_denied")
        else:
            self.say(item[2])

    def _active_text(self, point: sm.Point) -> str:
        """What the active part of a new point says, for the message line. No names, no
        addresses and never the test target."""
        a = point.active
        if a is None:
            return " No connection data was recorded." if self.conn_fn is not None else ""
        text = " Not connected." if not a.start.connected and not a.end.connected else ""
        if a.dropped:
            text += " The connection changed during the point."
        if a.roamed:
            text += " It roamed during the point."
        if a.latency is not None:
            lat = a.latency
            if lat.median_ms is None:
                text += f" Latency: none of {lat.attempts} connects succeeded."
            else:
                text += (
                    f" Latency: median {lat.median_ms:.0f} ms, {lat.failed} of "
                    f"{lat.attempts} failed."
                )
        if survey_active.connected_dbm(point) is not None and (
            a.start.rssi_estimated or a.end.rssi_estimated
        ):
            text += " The signal is estimated by Windows from the link quality."
        st = survey_active.sticky_at(point, self.survey.sticky_gap_db)
        if st.state == survey_active.FLAGGED and st.gap_db is not None:
            text += f" Stayed on a weaker AP: {st.gap_db:g} dB below the strongest."
        return text

    def _after_points_changed(self) -> None:
        self.results.survey_changed()
        self._refresh_aps()
        self._rebuild_choices()
        self.view.selected = None
        self._apply_spec()
        self._update_buttons()

    # ------------------------------------------------------------ points, undo
    def select_point(self, index: int) -> None:
        self.view.selected = None if self.view.selected == index else index
        self.view.update()
        self._update_buttons()

    def delete_selected(self) -> bool:
        if self.planning:
            return self.planner.delete_selected()
        i = self.view.selected
        if i is None or self._busy() or not 0 <= i < len(self.survey.points):
            return False
        self.survey.remove_point(i)
        self._after_points_changed()
        self.say("Point deleted. Undo brings it back.")
        return True

    def undo(self) -> bool:
        if self._busy():
            return False
        if self.planning:
            return self.planner.undo()
        what = self.survey.undo()
        if what is None:
            self.say("Nothing to undo.")
            return False
        self._after_points_changed()
        self.say("Undid the last added point." if what == "add" else "Restored the deleted point.")
        return True

    # ------------------------------------------------------------------- scale
    def begin_scale(self) -> None:
        if self._busy():
            return
        self._leave_special_modes()
        self._scale_points = []
        self.view.scale_marks = []
        self.view.set_mode("scale")
        self.say("Click the first end of a distance you know (a door, a wall, a tape measure).")

    def _scale_click(self, x: float, y: float) -> None:
        self._scale_points.append((x, y))
        self.view.scale_marks = list(self._scale_points)
        self.view.update()
        if len(self._scale_points) < 2:
            self.say("Now click the other end.")
            return
        answer = self.prompts.distance(self)
        p1, p2 = self._scale_points
        self._scale_points = []
        self.view.scale_marks = []
        self.view.set_mode(self._base_mode())
        if answer is None:
            self.say("Scale not changed.")
        else:
            self.apply_scale(p1, p2, answer[0], answer[1])
        self.view.update()

    def _base_mode(self) -> str:
        return "plan" if self.planning else "measure"

    def apply_scale(
        self, p1: tuple[float, float], p2: tuple[float, float], distance: float, unit: str
    ) -> bool:
        try:
            scale = sm.Scale.from_points(p1, p2, distance, unit)
        except ValueError as exc:
            self.prompts.error(self, "Set scale", f"The scale was not changed: {exc}.")
            return False
        self.survey.set_scale(scale)
        self.results.survey_changed()
        self.planner.scale_changed()  # a prediction depends on the scale
        self._set_radius_spin_quiet()
        self._apply_spec()
        self._update_buttons()
        self.say(
            f"Scale set: the plan is {scale.format_length(self.survey.plan.width / scale.px_per_m)}"
            f" wide."
        )
        return True

    def _set_radius_spin_quiet(self) -> None:
        self.radius_spin.blockSignals(True)
        self._set_radius_spin()
        self.radius_spin.blockSignals(False)

    # ------------------------------------------------------------------ AP positions
    def _inventory(self) -> tuple[an.ApEntry, ...]:
        hm.set_ap_names(self.survey.ap_names)
        return an.build_inventory(an.snapshot_of(self.survey))

    def _refresh_aps(self) -> None:
        """Recompute where the APs are (estimates, or by hand) for the map and the AP list."""
        snap = an.snapshot_of(self.survey)
        hm.set_ap_names(snap.ap_names)
        inv = an.build_inventory(snap)
        self._positions = survey_aps.positions(snap, inv)
        self.view.set_ap_marks(list(self._positions))
        old = self.ap_pick.currentData()
        self.ap_pick.blockSignals(True)
        self.ap_pick.clear()
        for e in inv:
            ch = "?" if e.channel is None else str(e.channel)
            name = f" {e.name}" if e.name else ""
            self.ap_pick.addItem(f"AP {e.number}{name}  ch {ch}  {e.strongest_dbm} dBm", e.bssids)
        if old is not None:
            for i in range(self.ap_pick.count()):
                if set(self.ap_pick.itemData(i)) & set(old):
                    self.ap_pick.setCurrentIndex(i)
                    break
        self.ap_pick.blockSignals(False)
        self._update_buttons()

    def _picked_bssids(self) -> tuple[str, ...] | None:
        data = self.ap_pick.currentData()
        return tuple(data) if data else None

    def _placed_by_hand(self) -> bool:
        bssids = self._picked_bssids()
        return bool(bssids) and any(b in self.survey.ap_positions for b in bssids or ())

    def _on_show_aps(self, on: bool) -> None:
        self.view.show_aps = on
        self.view.update()
        self.legend.update()

    def _leave_special_modes(self) -> None:
        """Placing an AP and a difference map both take over the map clicks; scale setting and
        placing need the plain map."""
        self.btn_place_ap.setChecked(False)
        if self._diff_kind() is not None:
            self.layer_box.setCurrentIndex(self.layer_box.findData(hm.STRONGEST))
        if self.view.mode == "place_ap":
            self.view.set_mode("measure")

    def begin_place_ap(self) -> None:
        if self._busy() or not self.btn_place_ap.isChecked():
            self.view.set_mode("measure" if self.view.diff_kind is None else "diff")
            self.say("Placing cancelled.")
            return
        bssids = self._picked_bssids()
        if not bssids:
            self.btn_place_ap.setChecked(False)
            self.say("No access point has been heard yet, so there is none to place.")
            return
        if self._diff_kind() is not None:
            self.layer_box.setCurrentIndex(self.layer_box.findData(hm.STRONGEST))
        self.view.set_mode("place_ap")
        self.say(
            f"{self.ap_pick.currentText()}: click on the plan where this access point really "
            "is. Press Place again to cancel."
        )

    def place_ap_at(self, x: float, y: float) -> bool:
        """Record that the picked AP is at plan position (x, y), by hand."""
        bssids = self._picked_bssids()
        if not bssids or not (
            0 <= x <= self.survey.plan.width and 0 <= y <= self.survey.plan.height
        ):
            return False
        for b in bssids[1:]:  # one radio, one position: drop any older placement of its BSSIDs
            self.survey.clear_ap_position(b)
        self.survey.set_ap_position(bssids[0], x, y)
        self.btn_place_ap.setChecked(False)
        self.view.set_mode("measure")
        self.results.survey_changed(compare=False)
        self._refresh_aps()
        self.say(f"{self.ap_pick.currentText()} placed by hand. It is saved in the survey file.")
        return True

    def remove_ap_placement(self) -> bool:
        bssids = self._picked_bssids() or ()
        removed = [self.survey.clear_ap_position(b) for b in bssids]
        if not any(removed):
            self.say("That access point was not placed by hand.")
            return False
        self.results.survey_changed(compare=False)
        self._refresh_aps()
        self.say("The hand placement was removed; the estimate is shown again.")
        return True

    # ----------------------------------------------------------------- comparison
    def _enable_diff_layers(self, on: bool) -> None:
        model = self.layer_box.model()
        for i in range(self.layer_box.count()):
            data = self.layer_box.itemData(i)
            if isinstance(data, str) and data.startswith(DIFF_PREFIX):
                item = model.item(i)  # type: ignore[attr-defined]
                item.setEnabled(on)

    def compare_token(self) -> tuple:
        """Everything a comparison depends on. If it differs from a comparison's own token,
        that comparison describes something other than what is open now."""
        s = self.survey
        return (
            id(s),
            s.plan,
            s.scale,
            s.radius_m,
            tuple(s.points),
            s.requirement,
            tuple(sorted(s.ap_names.items())),
            id(self.other),
            self.other_is_before,
        )

    def comparison_pending(self) -> bool:
        """A comparison is wanted but the one on hand is missing or is not for what is open."""
        if self.other is None:
            return False
        return self.comparison is None or self.comparison.token != self.compare_token()

    def on_compare(self) -> None:
        if self._busy():
            return
        path = self.prompts.open_compare(self)
        if path:
            self.compare_with_file(path)

    def compare_with_file(self, path: Path | str) -> bool:
        """Load another survey (checked like any survey file) and compare the open one with it."""
        try:
            other = survey_file.load_survey(path)
            check_plan_decodes(other.plan)
        except survey_file.SurveyFileError as exc:
            self.prompts.error(self, "Compare with", f"This file was not used: {exc}")
            return False
        return self.set_other(other, Path(path).name)

    def compare_with_demo(self) -> bool:
        if self.demo_other is None:
            return False
        # the open demo survey is the walk before; the second demo walk is the one after
        return self.set_other(self.demo_other(), "the demo walk", other_is_before=False)

    def set_other(self, other: sm.Survey, name: str, other_is_before: bool = True) -> bool:
        problem = sc.alignment_problem(self.survey, other)
        if problem is not None:
            self.prompts.error(
                self, "Compare with", f"These two surveys were not compared. {problem}"
            )
            return False
        self.other, self.other_name = other, name
        self.other_is_before = other_is_before
        self._enable_diff_layers(True)
        self._rebuild_choices()
        self._compare_pick_layer = True
        self._start_compare()
        self._update_buttons()
        return True

    def swap_comparison(self) -> None:
        if self.other is None or self._busy():
            return
        self.other_is_before = not self.other_is_before
        self._start_compare()

    def clear_comparison(self) -> None:
        if self.other is None:
            return
        self._drop_comparison()
        self.say("The comparison was cleared.")

    def _drop_comparison(self) -> None:
        """Forget the other survey and any comparison, and leave a difference layer."""
        self._compare_runner.cancel()
        self._compare_debounce.stop()
        self._compare_timer.stop()
        self.other, self.other_name, self.comparison = None, "", None
        self.other_is_before = True
        self._compare_pick_layer = False
        was_diff = self._diff_kind() is not None
        self._enable_diff_layers(False)
        if was_diff:
            self.layer_box.setCurrentIndex(self.layer_box.findData(hm.STRONGEST))
        self.view.set_comparison(None)
        self._rebuild_choices()
        self.results.comparison_changed()
        self._update_buttons()

    def compare_stale(self) -> None:
        """The open survey changed: a comparison made before no longer describes it."""
        if self.other is None:
            return
        self._compare_runner.cancel()
        self.comparison = None
        self.view.set_comparison(None)
        self.results.comparison_changed()
        self.say("The comparison is out of date; recalculating...")
        self._compare_debounce.start()

    def _start_compare(self) -> None:
        other = self.other
        if other is None:
            return
        cur = an.snapshot_of(self.survey)
        oth = an.snapshot_of(other)
        before, after = (oth, cur) if self.other_is_before else (cur, oth)
        self.comparison = None
        self.view.set_comparison(None)
        self.results.comparison_changed()
        self._compare_runner.start(
            before, after, self.survey.requirement, self.survey.ap_names, self.compare_token()
        )
        self.say(
            "Calculating the comparison. Both walks are mapped exactly, so it can take a moment."
        )
        self._compare_timer.start()

    def poll_compare(self) -> None:
        """Take a finished comparison from the worker (a timer calls this; tests may too)."""
        for gen, got, error in self._compare_runner.poll():
            if gen != self._compare_runner.generation or self.other is None:
                continue
            if got is None:
                self.other, self.other_name = None, ""
                self._enable_diff_layers(False)
                self.prompts.error(self, "Compare with", error)
                self._update_buttons()
                continue
            self.comparison = got
            self.view.set_comparison(got)
            roles = (
                f"before: {self.other_name}, after: the open survey"
                if self.other_is_before
                else f"before: the open survey, after: {self.other_name}"
            )
            self.results.comparison_changed()
            if self._compare_pick_layer:
                self._compare_pick_layer = False
                self.set_layer(DIFF_PREFIX + hm.STRONGEST)
            self._apply_spec()
            self.view.update()
            self.say(
                f"Comparison ready ({roles}): after minus before, over what both walks measured "
                f"within {self.survey.scale.format_length(got.radius_m)}. "
                f"Up to {sc.NOISE_BAND_DB:g} dB is counted as unchanged."
            )
        if not self._compare_runner.busy() and self.comparison is not None:
            self._compare_timer.stop()

    # -------------------------------------------------------------- plan, files
    def confirm_discard(self, action: str) -> bool:
        """True if it is fine to replace the survey: it is saved, or the user said discard."""
        if not self.survey.dirty:
            return True
        answer = self.prompts.ask_unsaved(self, action)
        if answer == "save":
            return self.save()
        return answer == "discard"

    def confirm_close(self) -> bool:
        if self.confirm_discard("close the program"):
            self._stop.set()
            return True
        return False

    def set_survey(self, survey: sm.Survey, path: Path | None = None) -> None:
        self.survey = survey
        self.path = path
        self._load_into_ui()

    def on_blank(self) -> None:
        if self._busy() or not self.confirm_discard("start a blank grid"):
            return
        self.set_survey(sm.blank_survey())

    def on_choose_plan(self) -> None:
        if self._busy() or not self.confirm_discard("load a new floor plan"):
            return
        path = self.prompts.open_plan(self)
        if path:
            self.load_plan_file(path)

    def load_plan_file(self, path: Path | str) -> bool:
        try:
            plan = plan_from_image_file(path)
        except PlanError as exc:
            self.prompts.error(self, "Floor plan", str(exc))
            return False
        self.set_survey(sm.Survey(plan=plan, scale=sm.Scale(None, sm.UNIT_M)))
        self.say(
            "Floor plan loaded. Set the scale: choose Set scale, click two points, "
            "type the distance."
        )
        return True

    def on_open(self) -> None:
        if self._busy() or not self.confirm_discard("open another survey"):
            return
        path = self.prompts.open_survey(self)
        if path:
            self.open_survey_file(path)

    def open_survey_file(self, path: Path | str) -> bool:
        try:
            survey = survey_file.load_survey(path)
            check_plan_decodes(survey.plan)
        except survey_file.SurveyFileError as exc:
            self.prompts.error(self, "Open survey", f"This file was not opened: {exc}")
            return False
        self.set_survey(survey, Path(path))
        self.say(f"Opened {len(survey.points)} points.")
        return True

    def on_save(self) -> None:
        self.save()

    def save(self, path: Path | str | None = None) -> bool:
        """Save to `path`, else to the current file, else ask. Returns True if it was saved."""
        target = Path(path) if path else self.path
        if target is None:
            chosen = self.prompts.save_survey(self, "survey" + survey_file.EXTENSION)
            if not chosen:
                return False
            target = Path(chosen)
            if target.suffix.lower() != survey_file.EXTENSION:
                target = target.with_name(target.name + survey_file.EXTENSION)
                # the dialog only checked the name as typed, not this one
                if target.exists() and not self.prompts.confirm_overwrite(self, target):
                    return False
        try:
            survey_file.save_survey(target, self.survey)
        except survey_file.SurveyFileError as exc:
            self.prompts.error(self, "Save survey", str(exc))
            return False
        self.path = target
        self.survey.mark_clean()
        self.say(f"Saved {target.name}")
        return True

    # ------------------------------------------------------------------ results page
    def results_visible(self) -> bool:
        return self.stack.currentWidget() is self.results

    def show_results(self) -> None:
        if self._busy():
            return
        self.stack.setCurrentWidget(self.results)
        self.results.on_shown()

    def show_map(self) -> None:
        self.stack.setCurrentWidget(self.map_page)

    def sync_level(self, level_dbm: int) -> None:
        """The requirement's primary level became the map's pass level."""
        self.level_spin.setValue(level_dbm)

    def on_import_names(self) -> None:
        if self._busy():
            return
        path = self.prompts.open_names(self)
        if path:
            self.import_ap_names(path)

    def import_ap_names(self, path: Path | str) -> bool:
        """Replace this survey's AP names by those in a BSSID,name CSV file. All or nothing."""
        if self._busy():
            self.say("Wait for the measurement or the picture before importing names.")
            return False
        try:
            names = apnames.load_names(path)
        except apnames.NamesFileError as exc:
            self.prompts.error(self, "AP names", f"This file was not imported: {exc}")
            return False
        if not names:
            self.prompts.error(
                self,
                "AP names",
                "Nothing was imported: the file has no names. The names this survey already "
                "has were kept.",
            )
            return False
        self._install_names(names)
        heard = {r.bssid for p in self.survey.points for r in p.readings}
        matched = sum(1 for b in names if b in heard)
        self.say(
            f"Imported {len(names)} names; {matched} match access points heard in this survey."
        )
        return True

    def _install_names(self, names: dict[str, str]) -> None:
        self.survey.set_ap_names(names)
        hm.set_ap_names(names)
        self.results.survey_changed()
        self._refresh_aps()
        self._rebuild_choices()
        self._apply_spec()

    def controller_names_preview(self, names: dict[str, str]) -> tuple[dict[str, str], int]:
        """What "use the controller's AP names" would do: the names for the BSSIDs this survey
        heard (exact BSSIDs only), and how many of them replace a different name."""
        heard = {r.bssid for p in self.survey.points for r in p.readings}
        use = {b: n for b, n in names.items() if b in heard}
        replaced = sum(1 for b, n in use.items() if self.survey.ap_names.get(b, n) != n)
        return use, replaced

    def apply_controller_names(self, names: dict[str, str]) -> bool:
        """Add the controller's names for the BSSIDs this survey heard to its AP names (the
        other names are kept; a name for the same BSSID is replaced). All or nothing."""
        if self._busy():
            self.say("Wait for the measurement or the picture before using controller names.")
            return False
        use, _ = self.controller_names_preview(names)
        if not use:
            self.say("This survey has not heard any of the controller's radios: nothing named.")
            return False
        merged = {**self.survey.ap_names, **use}
        if len(merged) > sm.MAX_AP_NAMES:
            self.prompts.error(
                self,
                "AP names",
                f"A survey can hold at most {sm.MAX_AP_NAMES} AP names. The names were not used.",
            )
            return False
        self._install_names(merged)
        self.say(f"Named {len(use)} access point BSSIDs heard in this survey from the controller.")
        return True

    # ----------------------------------------------------------------- exports
    def on_export_png(self) -> None:
        path = self.prompts.save_png(self, "prediction.png" if self.planning else "heatmap.png")
        if path:
            self.export_png(path)

    def _export_token(self) -> tuple:
        """Everything the exported picture depends on. If it differs afterwards, the picture
        would show something other than what was asked for."""
        s, v = self.survey, self.view
        plan = (
            self.planning,
            self.planner.state.layer,
            tuple(s.walls),
            tuple(s.virtual_aps),
            tuple(sorted(s.wall_losses.items())),
            s.exponent_n,
        )
        return (
            id(s), v._gen, v.spec, s.plan, s.scale, s.radius_m, s.level_dbm, tuple(s.points), plan,
        )  # fmt: skip

    def export_png(self, path: Path | str) -> bool:
        """Save the heatmap picture of the survey, layer and settings as they are now.

        If the map is still being calculated this waits for it with the window still working
        (and says so). The picture is only written if nothing that it shows changed meanwhile:
        the controls that could change it are disabled, and anything that still got through (a
        survey opened by code, say) is caught by comparing the token taken at the start."""
        token = self._export_token()
        if self.planning and (
            self.planner.state.prediction is None or self.planner.report_result() is None
        ):
            self.say(
                "The picture was not saved: there is no prediction on the map yet ("
                + (self.planner.state.note or "wait for it")
                + ")."
            )
            return False
        if self.view.working:
            self._exporting = True
            self._update_buttons()
            try:
                done = self._wait_for_heatmap(Path(path).name, token)
            finally:
                self._exporting = False
                self._update_buttons()
            if self._export_token() != token:
                self.say(
                    "The picture was not saved: the survey or the layer changed while it was "
                    "waiting for the heatmap. Export again."
                )
                return False
            if not done:
                if not self.message.text().startswith("The heatmap could not"):
                    self.say("The picture was not saved: the heatmap calculation was stopped.")
                return False
        if self.view.grid is None and self.view.grid_expected():
            # stopped or failed earlier: a picture now would show the plan with no heatmap
            if not self.message.text().startswith("The heatmap could not"):
                self.say("The picture was not saved: the heatmap calculation was stopped.")
            return False
        image = self.view.render_export()
        if not image.save(str(path), "PNG"):
            self.prompts.error(self, "Export heatmap", "Could not write the picture.")
            return False
        self.say(f"Saved {Path(path).name}")
        return True

    def _wait_for_heatmap(self, name: str, token: tuple) -> bool:
        """Run the event loop until the calculation in progress ends, or until something the
        picture depends on changes. True if a map for the original request is ready."""
        loop = QEventLoop()

        def changed(working: bool) -> None:
            if not working:
                loop.quit()

        self.view.working_changed.connect(changed)
        try:
            while self.view.working and self._export_token() == token:
                self.say(
                    f"{name} will be saved when the heatmap calculation for "
                    f"{len(self.survey.points)} points finishes. The window keeps working."
                )
                loop.exec()
        finally:
            self.view.working_changed.disconnect(changed)
        return self.view.grid is not None and self._export_token() == token

    def on_export_csv(self) -> None:
        path = self.prompts.save_csv(self, "survey-points.csv")
        if path:
            self.export_csv(path)

    def export_csv(self, path: Path | str) -> bool:
        try:
            export.points_to_csv(path, self.survey)
        except OSError as exc:
            self.prompts.error(
                self, "Export points", f"Could not save the file: {exc.strerror or exc}"
            )
            return False
        self.say(f"Saved {Path(path).name}")
        return True

    def shutdown(self) -> None:
        self.planner.shutdown()
        self.results.shutdown()
        self.view.cancel_compute()
        self._stop.set()
        self._timer.stop()
        self._compare_runner.cancel()
        self._compare_timer.stop()
        self._compare_debounce.stop()
