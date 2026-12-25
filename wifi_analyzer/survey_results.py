"""The Results page of the Survey tab: requirement, pass or fail, findings, AP inventory, PDF.

Qt only; the judging is in analysis.py and the PDF in report.py. The calculation can take
seconds on a big survey (the maps are exact), so it runs on one worker thread and the page
says so; it never starts a nested event loop. A result is tied to the survey it was made
from: a PDF is only written while the result matches the survey exactly as it is now.
Every piece of text from the survey (network names, AP names) is shown as plain text.
"""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import analysis as an
from . import export, report, survey_active, survey_aps, theme
from . import heatmap as hm
from . import survey_compare as sc
from . import survey_model as sm

if TYPE_CHECKING:
    from .survey_ui import SurveyTab

GRID = 8
DEBOUNCE_MS = 350
PRIVACY_HINT = (
    "Reports hold real network names and addresses. Masking is off by default. It covers "
    "SSIDs, BSSIDs and AP names; it does not cover text inside the floor-plan picture, the "
    "times of the points or the size of the plan."
)
DEFAULTS_HINT = (
    "Profile numbers are this project's choices, not a standard. Edit any (it becomes "
    "Custom); the survey file keeps them."
)


def _label(text: str, muted: bool = False, wrap: bool = False) -> QLabel:
    lab = theme.MutedLabel(text) if muted else QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(wrap)
    return lab


def profile_for(req: sm.Requirement) -> str:
    """The profile whose numbers these are, else Custom."""
    for name, preset in sm.PRESETS.items():
        if name != sm.PROFILE_CUSTOM and (
            (preset.primary_dbm, preset.second_dbm, preset.cochannel_max, preset.cochannel_dbm)
            == (req.primary_dbm, req.second_dbm, req.cochannel_max, req.cochannel_dbm)
        ):
            return name
    return sm.PROFILE_CUSTOM


def share_cells(row: sc.ShareRow) -> tuple[str, str, str, str]:
    """Before, after, change and result of one comparison row, as table text."""
    if row.before_pct is None or row.after_pct is None or row.change_pp is None:
        return "-", "-", "-", row.verdict
    return (
        f"{row.before_pct:.1f} % of {row.common_m2 or 0:.0f} sq m",
        f"{row.after_pct:.1f} %",
        f"{row.change_pp:+.1f} points",
        row.verdict,
    )


def position_text(s: sm.Survey, pos: survey_aps.ApPosition | None) -> str:
    """Where an AP is, in the user's unit from the plan's top left, with how it is known."""
    if pos is None:
        return "-"
    ppm = s.scale.px_per_m
    where = (
        f"{s.scale.format_length(pos.x / ppm)}, {s.scale.format_length(pos.y / ppm)}"
        if ppm
        else f"{pos.x:.0f}, {pos.y:.0f} px"
    )
    return f"{where} ({survey_aps.basis_text(pos)})"


def findings_text(a: an.Analysis) -> str:
    if not a.findings:
        if a.checks:
            return "No findings in the measured area for the checks above."
        return "No findings. Nothing could be judged yet."
    parts = []
    for n, f in enumerate(a.findings, start=1):
        parts.append(
            f"{n}. {f.title}\n   {f.detail}\n   Where: {f.where}\n   Next step: {f.next_step}"
        )
    return "\n\n".join(parts)


def active_text(a: an.Analysis, names: dict[str, str] | None = None) -> str:
    """The active measurements, separate from the requirement results. Not masked: the screen
    shows the user's own survey (the report is where masking applies)."""
    names = a.snapshot.ap_names if names is None else names

    def where(bssid: str) -> str:
        name = names.get(bssid)
        return f"{name} ({bssid})" if name else bssid

    if a.active is None or not a.active.has_data:
        return (
            "No active data in this survey: nothing was measured for the connection, the "
            "latency or the weaker-AP check (an older file, or no connection data was kept)."
        )
    return "\n".join(survey_active.describe(a.active, lambda x: x, where))


class ResultsPanel(QWidget):
    def __init__(self, tab: SurveyTab) -> None:
        super().__init__()
        self.tab = tab
        self.analysis: an.Analysis | None = None
        self.busy = False
        self._gen = 0
        self._results: queue.Queue[tuple] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._build()
        self._poll = QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self.poll)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self.refresh)
        self.load_survey()

    @property
    def requirement(self) -> sm.Requirement:
        """The survey's own requirement: the controls show it and edit it, nothing else holds it."""
        return self.tab.survey.requirement

    # ------------------------------------------------------------------ layout
    def _spin(self, lo: int, hi: int, suffix: str, tip: str) -> QSpinBox:
        box = QSpinBox()
        box.setRange(lo, hi)
        box.setSuffix(suffix)
        box.setToolTip(tip)
        box.valueChanged.connect(self._on_edited)
        return box

    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 2 * GRID, 0, GRID)
        col.setSpacing(GRID)

        top = QHBoxLayout()
        top.setSpacing(GRID)
        self.btn_back = QPushButton("Back to the map")
        self.btn_back.clicked.connect(lambda _c=False: self.tab.show_map())
        top.addWidget(self.btn_back)
        top.addWidget(_label("Requirement"))
        self.profile_box = QComboBox()
        for name in sm.PROFILES:
            self.profile_box.addItem(name, name)
        self.profile_box.currentIndexChanged.connect(self._on_profile)
        top.addWidget(self.profile_box)
        self.btn_edit = QPushButton("Edit thresholds")
        self.btn_edit.setCheckable(True)
        self.btn_edit.setToolTip(
            "Show the four numbers of the requirement. They are hidden by default so that the "
            "findings have room at a small window; the rules are in the table anyway"
        )
        self.btn_edit.toggled.connect(lambda on: self.settings.setVisible(on))
        top.addWidget(self.btn_edit)
        top.addStretch(1)
        self.numbers_box = QCheckBox("Number the points on the map")
        self.numbers_box.setChecked(True)
        self.numbers_box.setToolTip(
            "The findings refer to these numbers; go back to the map to see them"
        )
        self.numbers_box.toggled.connect(self._on_numbers)
        top.addWidget(self.numbers_box)
        col.addLayout(top)

        self.settings = QWidget()
        sl = QVBoxLayout(self.settings)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(GRID)
        grid = QHBoxLayout()
        grid.setSpacing(GRID)
        lo, hi = sm.MIN_DBM, sm.MAX_DBM
        self.primary_spin = self._spin(
            lo, hi, " dBm", "The strongest AP must be at least this strong"
        )
        self.second_spin = self._spin(
            lo, hi, " dBm", "The second-strongest AP (another radio) at least this"
        )
        self.max_spin = self._spin(
            sm.MIN_COCHANNEL,
            sm.MAX_COCHANNEL,
            " APs",
            "At most this many APs, the strongest included, on the strongest AP's channel",
        )
        self.co_spin = self._spin(
            lo, hi, " dBm", "An AP counts as co-channel at or above this level"
        )
        for text, w in (
            ("Strongest AP at least", self.primary_spin),
            ("Second AP at least", self.second_spin),
            ("Co-channel: at most", self.max_spin),
            ("at or above", self.co_spin),
        ):
            grid.addWidget(_label(text))
            grid.addWidget(w)
        grid.addStretch(1)
        sl.addLayout(grid)
        sl.addWidget(_label(DEFAULTS_HINT, muted=True, wrap=True))
        self.settings.hide()
        col.addWidget(self.settings)

        row = QHBoxLayout()
        row.setSpacing(GRID)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(16 * GRID)
        self.progress.setTextVisible(False)
        self.progress.hide()
        row.addWidget(self.progress)
        self.status = _label("", wrap=True)
        row.addWidget(self.status, 1)
        col.addLayout(row)

        self.tabs = QTabWidget()
        # A splitter: the findings get the room that is left (drag the handle to change it);
        # the result table above scrolls if it is squeezed, so nothing is cut off.
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(2)
        scroll = QScrollArea()
        scroll.setMinimumHeight(70)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(GRID // 2)
        self.overall = QLabel()
        self.overall.setTextFormat(Qt.TextFormat.PlainText)
        self.overall.setWordWrap(True)
        big = QFont(self.overall.font())
        big.setBold(True)
        big.setPointSizeF(big.pointSizeF() * 1.3)
        self.overall.setFont(big)
        pl.addWidget(self.overall)
        self.checks = QTableWidget(0, 4)
        self.checks.setHorizontalHeaderLabels(
            ["Requirement", "Measured area meeting it", "Worst measured", "Result"]
        )
        self._tame(self.checks)
        self.checks.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            self.checks.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.ResizeToContents
            )
        pl.addWidget(self.checks)
        self.area_note = _label("", muted=True, wrap=True)
        pl.addWidget(self.area_note)
        self.findings = QPlainTextEdit()
        self.findings.setReadOnly(True)
        self.findings.setPlaceholderText("Findings appear here when the results are ready.")
        self.findings.setAccessibleName("Findings")
        self.findings.setMinimumHeight(100)
        scroll.setWidget(page)
        split.addWidget(scroll)
        split.addWidget(self.findings)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        self.split = split
        self.tabs.addTab(split, "Results and findings")
        self.active = QPlainTextEdit()
        self.active.setReadOnly(True)
        self.active.setPlaceholderText(
            "Active measurements appear here when the results are ready."
        )
        self.active.setAccessibleName("Active measurements")
        self.tabs.addTab(self.active, "Active tests")
        self.inventory = QTableWidget(0, 9)
        self.inventory.setHorizontalHeaderLabels(
            [
                "AP",
                "Name",
                "Address (BSSID)",
                "Network names",
                "Band",
                "Channel",
                "Strongest",
                "Points heard",
                "Position",
            ]  # fmt: skip
        )
        self._tame(self.inventory)
        head = self.inventory.horizontalHeader()
        for c in range(8):
            head.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        head.setMinimumSectionSize(40)
        self.inventory.setAccessibleName("Access point inventory")
        self.tabs.addTab(self.inventory, "Access points")
        self.tabs.addTab(self._build_comparison_tab(), "Comparison")
        col.addWidget(self.tabs, 1)

        grid2 = QGridLayout()
        grid2.setSpacing(GRID)
        self.btn_names = QPushButton("Import AP names...")
        self.btn_names.setToolTip("A CSV file of BSSID,name. Names group and label the APs")
        self.btn_names.clicked.connect(lambda _c=False: self.tab.on_import_names())
        self.btn_inv = QPushButton("Export AP inventory...")
        self.btn_inv.clicked.connect(lambda _c=False: self.on_export_inventory())
        self.mask_box = QCheckBox("Mask SSIDs, BSSIDs and AP names in the report")
        self.mask_box.setChecked(False)
        self.btn_pdf = QPushButton("Save PDF report...")
        self.btn_pdf.clicked.connect(lambda _c=False: self.on_save_pdf())
        grid2.addWidget(self.btn_names, 0, 0)
        grid2.addWidget(self.btn_inv, 0, 1)
        grid2.addWidget(self.mask_box, 0, 2)
        grid2.addWidget(self.btn_pdf, 0, 3)
        grid2.setColumnStretch(4, 1)
        col.addLayout(grid2)
        col.addWidget(_label(PRIVACY_HINT, muted=True, wrap=True))

    def _build_comparison_tab(self) -> QWidget:
        """A scrolling page: the table is shown in full and the page scrolls instead."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        page = QWidget()
        scroll.setWidget(page)
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, GRID, GRID, 0)
        pl.setSpacing(GRID // 2)
        self.cmp_status = _label("", wrap=True)
        pl.addWidget(self.cmp_status)
        self.cmp_table = QTableWidget(0, 5)
        self.cmp_table.setHorizontalHeaderLabels(
            ["Requirement", "Before: share of common area", "After", "Change", "Result"]
        )
        self._tame(self.cmp_table)
        self.cmp_table.setAccessibleName("Comparison of what each walk meets")
        pl.addWidget(self.cmp_table)
        self.cmp_note = _label("", muted=True, wrap=True)
        pl.addWidget(self.cmp_note)
        pl.addStretch(1)
        return scroll

    @staticmethod
    def _tame(table: QTableWidget) -> None:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setWordWrap(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setStretchLastSection(True)

    # ------------------------------------------------------------------- state
    def load_survey(self) -> None:
        """Show the survey the tab now holds: its requirement, and no result yet."""
        self._gen += 1  # a running calculation was for the previous survey
        self.analysis = None
        self.comparison_changed()
        self._set_widgets(self.requirement)
        self._set_busy(False)
        self._clear_views()
        self.status.setText("")
        self._update_buttons()

    def _set_widgets(self, req: sm.Requirement) -> None:
        widgets = (
            self.profile_box,
            self.primary_spin,
            self.second_spin,
            self.max_spin,
            self.co_spin,
        )
        for w in widgets:
            w.blockSignals(True)
        self.profile_box.setCurrentIndex(self.profile_box.findData(req.profile))
        self.primary_spin.setValue(req.primary_dbm)
        self.second_spin.setValue(req.second_dbm)
        self.max_spin.setValue(req.cochannel_max)
        self.co_spin.setValue(req.cochannel_dbm)
        for w in widgets:
            w.blockSignals(False)

    def _read_widgets(self) -> sm.Requirement:
        return sm.Requirement(
            str(self.profile_box.currentData()),
            self.primary_spin.value(),
            self.second_spin.value(),
            self.max_spin.value(),
            self.co_spin.value(),
        )

    def _give_table_room(self) -> None:
        """Size the splitter so every requirement row is fully visible; the note below the
        table may scroll, and the findings keep their minimum height."""
        need = self.overall.height() + self.checks.height() + GRID // 2
        total = sum(self.split.sizes()) or self.split.height()
        scroll = self.split.widget(0)
        full = scroll.widget().sizeHint().height() + 2  # the table and the note under it
        top = max(need, 70)
        total_room = max(total - self.findings.minimumHeight() - self.split.handleWidth(), 70)
        top = max(top, min(full, total_room))  # the note too, when the room allows
        top = min(top, total_room)
        self.split.setSizes([top, max(total - top, 1)])

    def _clear_views(self) -> None:
        self.overall.setText("")
        self.checks.setRowCount(0)
        self.checks.setFixedHeight(self.checks.horizontalHeader().height() + 4)
        self.area_note.setText("")
        self.findings.setPlainText("")
        self.active.setPlainText("")
        self.inventory.setRowCount(0)

    def _on_profile(self) -> None:
        name = str(self.profile_box.currentData())
        if name != sm.PROFILE_CUSTOM:
            self._set_widgets(sm.PRESETS[name])
        self._apply_requirement(self._read_widgets())

    def _on_edited(self) -> None:
        """A number was edited by hand: the profile is whichever one matches, else Custom."""
        req = self._read_widgets()
        name = profile_for(req)
        self.profile_box.blockSignals(True)
        self.profile_box.setCurrentIndex(self.profile_box.findData(name))
        self.profile_box.blockSignals(False)
        self._apply_requirement(sm.Requirement(name, req.primary_dbm, req.second_dbm,
                                               req.cochannel_max, req.cochannel_dbm))  # fmt: skip

    def _apply_requirement(self, req: sm.Requirement) -> None:
        old = self.requirement
        self.tab.survey.set_requirement(req)
        if req.primary_dbm != old.primary_dbm:
            self.tab.sync_level(req.primary_dbm)  # the map's pass level follows the requirement
        self._stale()  # the comparison judges the same requirement, so it is redone too

    def _on_numbers(self, on: bool) -> None:
        self.tab.view.show_numbers = on
        self.tab.view.update()

    # ---------------------------------------------------------------- the calculation
    def on_shown(self) -> None:
        self.tab.view.show_numbers = self.numbers_box.isChecked()
        self.tab.planner.ensure_current()  # a prediction for the report is calculated meanwhile
        self.refresh()

    def survey_changed(self, compare: bool = True) -> None:
        """The survey's points, scale, radius or names changed under an open or closed page.
        `compare=False` for a change a comparison does not depend on (an AP position)."""
        self._stale(compare)

    def _stale(self, compare: bool = True) -> None:
        """Results no longer match the survey. Recalculate soon if the page is on screen."""
        if compare:
            self.tab.compare_stale()
        self._gen += 1
        if self.busy:
            self._set_busy(False)
        self._update_buttons()
        if self.tab.results_visible():
            self.status.setText("Results are out of date; recalculating...")
            self._debounce.start()

    def is_current(self) -> bool:
        a = self.analysis
        return (
            a is not None
            and not self.busy
            and a.token == an.survey_token(self.tab.survey, self.requirement)
        )

    def refresh(self) -> None:
        """Start a calculation unless the shown result already matches the survey."""
        if self.is_current():
            return
        self._gen += 1
        gen = self._gen
        survey = self.tab.survey
        req = survey.requirement
        if req != self._read_widgets():  # set by code, not by the controls: show what is judged
            self._set_widgets(req)
        token = an.survey_token(survey, req)
        snap = an.snapshot_of(survey, req)  # frozen here, on this thread
        self._set_busy(True)
        self.status.setText(
            f"Calculating the results for {len(snap.points)} points. They are exact (no point "
            "is skipped or merged), so a big survey takes a few seconds."
        )
        self._thread = threading.Thread(
            target=self._work, args=(gen, snap, req, token), daemon=True
        )
        self._thread.start()
        self._poll.start()

    def _work(self, gen: int, snap: sm.Survey, req: sm.Requirement, token: tuple) -> None:
        try:
            got = an.analyse(snap, req, cancel=lambda: gen != self._gen, token=token)
            self._results.put((gen, got, ""))
        except hm.Cancelled:
            pass
        except Exception as exc:  # the worker must report back; show the type only
            self._results.put(
                (gen, None, f"The results could not be calculated ({type(exc).__name__}).")
            )

    def poll(self) -> None:
        """Take a finished calculation from the worker (a timer calls this; tests may too)."""
        while True:
            try:
                gen, got, error = self._results.get_nowait()
            except queue.Empty:
                break
            if gen != self._gen:
                continue
            self._set_busy(False)
            if got is None:
                self.status.setText(error + " Change a setting to try again.")
                continue
            self.analysis = got
            self._show(got)
        if not self.busy:
            self._poll.stop()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.progress.setVisible(busy)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.btn_pdf.setEnabled(not self.busy)
        self.btn_inv.setEnabled(not self.busy)
        self.btn_names.setEnabled(not self.busy)

    def shutdown(self) -> None:
        self._gen += 1
        self._poll.stop()
        self._debounce.stop()

    # ------------------------------------------------------------------ showing
    def comparison_changed(self) -> None:
        """Show the comparison the tab holds (or that there is none, or that it is out of date)."""
        tab = self.tab
        cmp = tab.comparison
        self.cmp_table.setRowCount(0)
        self.cmp_table.setFixedHeight(self.cmp_table.horizontalHeader().height() + 4)
        self.cmp_note.setText("")
        if tab.other is None:
            self.cmp_status.setText(
                "No comparison. Use Compare with... on the map page to load another survey of "
                "the same plan."
            )
            return
        if cmp is None:
            self.cmp_status.setText("The comparison is being calculated...")
            return
        before_name, after_name = (
            (tab.other_name, "the open survey")
            if tab.other_is_before
            else ("the open survey", tab.other_name)
        )
        self.cmp_status.setText(
            f"Before: {before_name}. After: {after_name}. Judged against the open survey's "
            f"requirement ({cmp.requirement.profile}), over the area both walks measured "
            f"within {cmp.after.scale.format_length(cmp.radius_m)} of a point."
        )
        self.cmp_table.setRowCount(len(cmp.shares))
        for r, row in enumerate(cmp.shares):
            self.cmp_table.setItem(r, 0, QTableWidgetItem(f"{row.title}: {row.rule}"))
            for col, text in enumerate(share_cells(row), start=1):
                self.cmp_table.setItem(r, col, QTableWidgetItem(text))
        self.cmp_table.resizeRowsToContents()
        self.cmp_table.setFixedHeight(
            self.cmp_table.horizontalHeader().height()
            + 4
            + sum(self.cmp_table.rowHeight(r) for r in range(len(cmp.shares)))
        )
        self.cmp_note.setText(
            sc.RULE_TEXT
            + " Shares are rounded down. A change is called improved or worse only if it "
            f"holds with the walks judged {sc.NOISE_BAND_DB:g} dB apart in the unfavourable "
            "direction; the co-channel count has no dB margin, so its change is shown but "
            "not rated." + (f" {cmp.note}" if cmp.note else "")
        )

    def _show(self, a: an.Analysis) -> None:
        s = a.snapshot
        self._update_buttons()
        if a.passed is None:
            self.overall.setText("Not fully judged" if a.checks else "Not judged")
            self.status.setText(a.note)
        else:
            self.overall.setText(
                "PASS: every measured area meets the requirement"
                if a.passed
                else "FAIL: part of the measured area does not meet the requirement"
            )
            self.status.setText(
                f"Results for {len(s.points)} points, requirement: {a.requirement.profile}."
            )
        self.checks.setRowCount(len(a.checks))
        for r, c in enumerate(a.checks):
            share = (
                "-"
                if c.share_pct is None
                else f"{c.share_pct:.1f} % of {c.measured_m2 or 0:.0f} sq m"
            )
            for col, text in enumerate(
                (
                    c.rule,
                    share,
                    c.worst,
                    c.verdict,
                )
            ):
                self.checks.setItem(r, col, QTableWidgetItem(text))
        self.checks.resizeRowsToContents()
        height = self.checks.horizontalHeader().height() + 2
        height += sum(self.checks.rowHeight(r) for r in range(len(a.checks)))
        self.checks.setFixedHeight(height)
        if a.checks:
            radius = s.scale.format_length(s.radius_m)
            self.area_note.setText(
                f"Measured area: within {radius} of a measured point. Nothing else is judged. "
                "Cells holding measured points show the worst of them, so a share is never "
                "better than the measurements."
            )
        else:
            self.area_note.setText("")
        self.findings.setPlainText(findings_text(a))
        self.active.setPlainText(active_text(a))
        self._give_table_room()
        QTimer.singleShot(0, self._give_table_room)  # again once the layout has settled
        self.inventory.setRowCount(len(a.inventory))
        placed = {p.number: p for p in a.positions}
        for r, e in enumerate(a.inventory):
            more = f" (+{len(e.bssids) - 1})" if len(e.bssids) > 1 else ""
            cells = (
                str(e.number),
                e.name,
                e.bssids[0] + more,
                ", ".join(e.ssids),
                e.band,
                "?" if e.channel is None else str(e.channel),
                f"{e.strongest_dbm} dBm (point {e.strongest_point})",
                str(e.points_heard),
                position_text(s, placed.get(e.number)),
            )
            for col, text in enumerate(cells):
                self.inventory.setItem(r, col, QTableWidgetItem(text))
        self.inventory.resizeRowsToContents()

    # ------------------------------------------------------------------- outputs
    def on_save_pdf(self) -> None:
        path = self.tab.prompts.save_pdf(self.tab, "survey-report.pdf")
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".pdf":
            target = target.with_name(target.name + ".pdf")
            if target.exists() and not self.tab.prompts.confirm_overwrite(self.tab, target):
                return
        self.export_pdf(target)

    def export_pdf(self, path: Path | str) -> bool:
        """Write the PDF of the result that is on screen, and only if it is the result of the
        survey as it is right now. Returns True if a PDF was written."""
        if self.busy:
            self.status.setText("The results are still being calculated. Save when they are done.")
            return False
        if not self.is_current():
            self.refresh()
            self.status.setText(
                "The report was not saved: the results do not match the survey as it is now. "
                "They are being recalculated; save again when they are done."
            )
            return False
        assert self.analysis is not None
        if self.tab.comparison_pending():
            self.status.setText(
                "The report was not saved: the comparison is out of date or still being "
                "calculated. Save again when it is done."
            )
            return False
        planner = self.tab.planner
        if not planner.ensure_current():
            self.status.setText(
                "The report was not saved: the prediction is being calculated. Save again when "
                "it is done."
            )
            return False
        options = report.ReportOptions(mask=self.mask_box.isChecked())
        self.status.setText(f"Writing {Path(path).name}. This takes a few seconds...")
        self.status.repaint()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            extra: dict = {} if self.tab.comparison is None else {"comparison": self.tab.comparison}
            if planner.report_result() is not None:
                extra["prediction"] = planner.report_result()
            pages = report.write_pdf(path, self.analysis, options, **extra)
        except report.ReportError as exc:
            self.tab.prompts.error(self.tab, "Save report", str(exc))
            self.status.setText("The report was not saved.")
            return False
        finally:
            QApplication.restoreOverrideCursor()
        self.status.setText(f"Saved {Path(path).name} ({pages} pages).")
        return True

    def on_export_inventory(self) -> None:
        path = self.tab.prompts.save_inventory_csv(self.tab, "ap-inventory.csv")
        if path:
            self.export_inventory(path)

    def export_inventory(self, path: Path | str) -> bool:
        """The inventory of the survey as it is now (it does not need the calculation)."""
        survey = self.tab.survey
        hm.set_ap_names(survey.ap_names)
        inv = an.build_inventory(an.snapshot_of(survey))
        try:
            export.inventory_to_csv(path, inv)
        except OSError as exc:
            self.tab.prompts.error(
                self.tab, "Export inventory", f"Could not save the file: {exc.strerror or exc}"
            )
            return False
        self.status.setText(f"Saved {Path(path).name}")
        return True
