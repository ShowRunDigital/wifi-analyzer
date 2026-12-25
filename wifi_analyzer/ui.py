"""The Qt window. The only module (with graphs.py and theme.py) that imports PySide6.

Parsing, sort keys, chart geometry, history and export logic live in other modules that are
unit-tested. This file lays out widgets, runs the worker threads and shows what they return.
Colors come from the palette, so the window follows Windows light and dark mode; no style
or stylesheet is forced.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabBar,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__, chart, export, parse, theme
from . import heatmap as hm
from . import synthetic as syn
from .controller_ui import ControllerTab, MemoryStore
from .graphs import ChannelGraph, SignalGraph
from .monitor import MIN_SCAN_INTERVAL_S, ConnectionSample, History
from .parse import ScanResult
from .survey_ui import SurveyTab
from .wlan_api import WlanError, open_location_settings

SCAN_INTERVAL_S = 15.0
POLL_INTERVAL_S = 2.0
MAX_LOG_ROWS = 1000  # same as History's default event cap
UNVERIFIED_RATE = "unit unverified, assumed kbps"
APP_USER_MODEL_ID = "ShowRunDigital.WiFiAnalyzer"  # no spaces; groups the taskbar button
ICON_PATH = Path(__file__).resolve().parent / "assets" / "app.ico"
TAB_NAMES = ("networks", "channels", "connection", "survey", "controller")
# pictures --screenshots writes besides one per tab (each in light and dark)
EXTRA_SHOTS = (
    "survey-results",
    "survey-compare",
    "survey-plan",
    "survey-active",
    "survey-active-results",
)
DEMO_MEASURE_S = 1.0  # how long a demo measurement takes, so the progress shows
_NO_PARENT = QModelIndex()  # default argument for model methods
GRID = 8  # spacing unit in px; every margin and gap is a multiple of it


def _s(value: object) -> str:
    return "-" if value is None else str(value)


def _clock(epoch: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(epoch))


# --------------------------------------------------------------------------- table model
@dataclass(frozen=True)
class Column:
    id: str
    heading: str
    width: int
    value: Callable[[parse.BssRecord], Any]  # sort value; None sorts last in either direction
    text: Callable[[parse.BssRecord], str]
    numeric: bool = False


COLUMNS: list[Column] = [
    Column("ssid", "Network", 160, lambda r: r.ssid.lower(), lambda r: r.ssid),
    Column("rssi", "Signal (dBm)", 144, lambda r: r.rssi_dbm, lambda r: str(r.rssi_dbm), True),
    Column("channel", "Channel", 72, lambda r: r.channel, lambda r: _s(r.channel), True),
    Column("band", "Band", 72, lambda r: r.band, lambda r: r.band),
    Column("width", "Width (MHz)", 96, lambda r: r.width_mhz, lambda r: r.width_label or "-", True),
    Column("bssid", "BSSID", 136, lambda r: r.bssid, lambda r: r.bssid),
    Column("sta", "Stations", 72, lambda r: r.station_count, lambda r: _s(r.station_count), True),
    Column(
        "util", "Util %", 64, lambda r: r.utilisation_pct, lambda r: _s(r.utilisation_pct), True
    ),
    Column("phy", "PHY", 112, lambda r: r.phy_type, lambda r: r.phy_type),
]
RSSI_COL = 1


def sort_records(
    records: list[parse.BssRecord], column: Column, descending: bool
) -> list[parse.BssRecord]:
    """Sort by a column's real value (numbers as numbers). Unknown values always go last."""
    known = [r for r in records if column.value(r) is not None]
    unknown = [r for r in records if column.value(r) is None]
    known.sort(key=column.value, reverse=descending)
    return known + unknown


class NetworkModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[parse.BssRecord] = []
        self._sort = (RSSI_COL, Qt.SortOrder.DescendingOrder)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = 0) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section].heading
        if role == Qt.ItemDataRole.TextAlignmentRole and COLUMNS[section].numeric:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = 0) -> Any:
        if not index.isValid():
            return None
        col, rec = COLUMNS[index.column()], self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return col.text(rec)
        if role == Qt.ItemDataRole.UserRole:
            return rec.rssi_dbm
        if role == Qt.ItemDataRole.TextAlignmentRole and col.numeric:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and col.id == "ssid":
            return theme.tooltip_text(f"{rec.ssid}\n{rec.bssid}")
        return None

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._sort = (column, order)
        self.layoutAboutToBeChanged.emit()
        self.rows = sort_records(self.rows, COLUMNS[column], order == Qt.SortOrder.DescendingOrder)
        self.layoutChanged.emit()

    def set_records(self, records: list[parse.BssRecord]) -> None:
        column, order = self._sort
        self.beginResetModel()
        self.rows = sort_records(
            list(records), COLUMNS[column], order == Qt.SortOrder.DescendingOrder
        )
        self.endResetModel()


class SignalDelegate(QStyledItemDelegate):
    """The number plus a bar, colored by level. The bar never carries meaning alone."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        rssi = index.data(Qt.ItemDataRole.UserRole)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        fg = opt.palette.color(
            QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        )
        area = opt.rect.adjusted(GRID, 0, -GRID, 0)
        painter.save()
        painter.setPen(fg)
        painter.drawText(
            QRect(area.left(), area.top(), 40, area.height()),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        track = QRectF(area.left() + 40 + GRID, area.center().y() - 3, area.width() - 40 - GRID, 6)
        if track.width() > 8 and rssi is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.mix(fg, opt.palette.color(QPalette.ColorRole.Base), 0.18))
            painter.drawRoundedRect(track, 3, 3)
            frac = (rssi - chart.RSSI_MIN) / (chart.RSSI_MAX - chart.RSSI_MIN)
            fill = QRectF(track.left(), track.top(), track.width() * min(1.0, max(0.0, frac)), 6)
            painter.setBrush(theme.signal_color(rssi))
            painter.drawRoundedRect(fill, 3, 3)
        painter.restore()


# ----------------------------------------------------------------------- small widgets
def _label(text: str = "", scale: float = 1.0, bold: bool = False, muted: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)  # SSIDs and errors are never markup
    font = QFont(label.font())
    if scale != 1.0:
        font.setPointSizeF(font.pointSizeF() * scale)
    font.setBold(bold)
    label.setFont(font)
    if muted:
        label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return label


class SignalBars(QWidget):
    """Four bars; how many are lit and their color come from the signal level."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rssi: int | None = None
        self.setFixedSize(40, 40)

    def set_rssi(self, rssi: int | None) -> None:
        self.rssi = rssi
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        off = theme.mix(
            pal.color(QPalette.ColorRole.WindowText), pal.color(QPalette.ColorRole.Window), 0.18
        )
        lit = theme.signal_level(self.rssi)
        color = theme.signal_color(self.rssi)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(4):
            h = 10 + i * 8
            p.setBrush(color if i < lit else off)
            p.drawRoundedRect(QRectF(2 + i * 10, 38 - h, 6, h), 2, 2)
        p.end()


class Card(QFrame):
    """A rounded panel drawn from the palette."""

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        base = pal.color(QPalette.ColorRole.Base)
        edge = theme.mix(pal.color(QPalette.ColorRole.Text), base, 0.16)
        p.setPen(QPen(edge, 1))
        p.setBrush(base)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), GRID, GRID)
        p.end()


class ConnectionCard(Card):
    """The current connection, always visible above the tabs."""

    STATS = (
        ("signal", "Signal"),
        ("channel", "Channel"),
        ("band", "Band"),
        ("rx", "Receive, unit unverified"),
        ("tx", "Transmit, unit unverified"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(2 * GRID, 2 * GRID, 2 * GRID, 2 * GRID)
        row.setSpacing(2 * GRID)
        self.bars = SignalBars()
        row.addWidget(self.bars)
        names = QVBoxLayout()
        names.setSpacing(GRID // 2)
        self.ssid = _label("Waiting for data", 1.7, bold=True)
        self.detail = _label("", muted=True)
        self.ssid.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        names.addWidget(self.ssid)
        names.addWidget(self.detail)
        row.addLayout(names, 1)
        self.captions: dict[str, QLabel] = {}
        self.values: dict[str, QLabel] = {}
        for key, caption in self.STATS:
            col = QVBoxLayout()
            col.setSpacing(GRID // 2)
            cap = _label(caption, 0.85, muted=True)
            val = _label("-", 1.3, bold=True)
            if key in ("rx", "tx"):
                cap.setToolTip(f"Link rate from Windows ({UNVERIFIED_RATE})")
            col.addWidget(cap)
            col.addWidget(val)
            col.addStretch(1)
            self.captions[key], self.values[key] = cap, val
            row.addLayout(col)

    def show_sample(self, s: ConnectionSample | None, band: str | None) -> None:
        if s is None:
            return
        if not s.connected:
            self.ssid.setText("Not connected")
            self.detail.setText(s.note or "No Wi-Fi connection right now")
            self.bars.set_rssi(None)
            for v in self.values.values():
                v.setText("-")
            return
        self.ssid.setText(s.ssid or "(no name)")
        self.detail.setText(f"Connected  |  {s.bssid or 'BSSID unknown'}")
        self.bars.set_rssi(s.rssi_dbm)
        est = " (estimated)" if s.rssi_estimated else ""
        quality = "" if s.quality is None else f", {s.quality}%"
        self.values["signal"].setText(f"{_s(s.rssi_dbm)} dBm{quality}{est}")
        self.values["channel"].setText(_s(s.channel))
        self.values["band"].setText(band or "-")
        self.values["rx"].setText("-" if s.rx_kbps is None else f"{s.rx_kbps / 1000:.0f} Mbps")
        self.values["tx"].setText("-" if s.tx_kbps is None else f"{s.tx_kbps / 1000:.0f} Mbps")


class Banner(QFrame):
    """A warning strip with a message and an optional action button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(2 * GRID, GRID, 2 * GRID, GRID)
        row.setSpacing(2 * GRID)
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.button = QPushButton("Open Location settings")
        self.button.clicked.connect(lambda: open_location_settings())
        row.addWidget(self.text, 1)
        row.addWidget(self.button)

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        pal = self.palette()
        window = pal.color(QPalette.ColorRole.Window)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.mix(theme.WARNING, window, 0.22))
        p.drawRoundedRect(QRectF(self.rect()), GRID / 2, GRID / 2)
        p.setBrush(theme.WARNING)
        p.drawRoundedRect(QRectF(0, 0, GRID / 2, self.height()), 2, 2)
        p.end()


class TabBar(QTabBar):
    """Tabs painted from the palette, so they look the same in every style.

    The current tab has bold, full-strength text and an accent underline (the palette's
    highlight color, which on Windows is the user's accent color). The others are quieter.
    The bar is filled with the window color, so no strip shows behind the tabs.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setMouseTracking(True)
        self._hover = -1

    def tab_font(self, index: int) -> QFont:
        font = QFont(self.font())
        font.setBold(index == self.currentIndex())
        return font

    def tab_text_color(self, index: int) -> QColor:
        pal = self.palette()
        text, window = (
            pal.color(QPalette.ColorRole.WindowText),
            pal.color(QPalette.ColorRole.Window),
        )
        if index == self.currentIndex():
            return text
        return theme.mix(text, window, 0.85 if index == self._hover else 0.68)

    def tabSizeHint(self, index: int) -> QSize:
        bold = QFont(self.font())
        bold.setBold(True)  # always size for bold, so selecting a tab does not shift the others
        width = QFontMetrics(bold).horizontalAdvance(self.tabText(index))
        return QSize(width + 4 * GRID, 5 * GRID)

    def minimumTabSizeHint(self, index: int) -> QSize:
        return self.tabSizeHint(index)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hover = self.tabAt(event.position().toPoint())
        if hover != self._hover:
            self._hover = hover
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: object) -> None:
        pal = self.palette()
        window, text = (
            pal.color(QPalette.ColorRole.Window),
            pal.color(QPalette.ColorRole.WindowText),
        )
        p = QPainter(self)
        p.fillRect(self.rect(), window)
        rule = theme.mix(text, window, 0.15)
        p.fillRect(0, self.height() - 1, self.width(), 1, rule)
        current = self.currentIndex()
        for i in range(self.count()):
            rect = self.tabRect(i)
            p.setFont(self.tab_font(i))
            p.setPen(self.tab_text_color(i))
            p.drawText(
                rect.adjusted(0, 0, 0, -3), int(Qt.AlignmentFlag.AlignCenter), self.tabText(i)
            )
            if i == current:
                p.fillRect(
                    rect.left() + GRID // 2,
                    rect.bottom() - 2,
                    rect.width() - GRID,
                    3,
                    pal.color(QPalette.ColorRole.Highlight),
                )
                if self.hasFocus():
                    p.setPen(QPen(text, 1, Qt.PenStyle.DotLine))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRect(rect.adjusted(GRID // 2, GRID // 2, -GRID // 2, -5))
        p.end()


class Tabs(QTabWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTabBar(TabBar(self))
        self.setDocumentMode(True)


class StatusBar(QStatusBar):
    """A status bar without the divider lines some styles draw around each item."""

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().color(QPalette.ColorRole.Window))
        p.end()


class Placeholder(QStackedWidget):
    """Shows a message in place of content until there is content."""

    def __init__(self, content: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.content = content
        self.message = _label("", 1.1, muted=True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.addWidget(self.message)
        self.addWidget(content)

    def show_message(self, text: str) -> None:
        self.message.setText(text)
        self.setCurrentWidget(self.message)

    def show_content(self) -> None:
        self.setCurrentWidget(self.content)


# -------------------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, source: Any, demo: bool = False, autostart: bool = True) -> None:
        super().__init__()
        self.source = source
        self.demo = demo
        self.records: list[parse.BssRecord] = []
        self.history = History()
        self.errors: dict[str, tuple[str, str]] = {}
        self.latest: ConnectionSample | None = None
        self._scanned_once = False
        self._last_scan_started = 0.0
        self._q: queue.Queue[tuple] = queue.Queue()
        self._stop = threading.Event()
        self._scan_now = threading.Event()
        self._threads: list[threading.Thread] = []

        self.setWindowTitle("Wi-Fi Analyzer" + (" - DEMO (synthetic data)" if demo else ""))
        self.setWindowIcon(load_icon())
        self.setMinimumSize(960, 640)
        self.resize(1120, 760)
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._drain)
        if autostart:
            for target in (self._scan_loop, self._conn_loop):
                thread = threading.Thread(target=target, daemon=True)
                thread.start()
                self._threads.append(thread)
            self._timer.start()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())
        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFrameShadow(QFrame.Shadow.Plain)
        outer.addWidget(rule)

        body = QVBoxLayout()
        body.setContentsMargins(2 * GRID, 2 * GRID, 2 * GRID, GRID)
        body.setSpacing(2 * GRID)
        self.banner = Banner()
        self.banner_text, self.banner_btn = self.banner.text, self.banner.button
        self.banner.hide()
        body.addWidget(self.banner)
        self.card = ConnectionCard()
        body.addWidget(self.card)
        self.tabs = Tabs()
        self.tabs.addTab(self._build_networks(), "Networks")
        self.tabs.addTab(self._build_channels(), "Channels")
        self.tabs.addTab(self._build_connection(), "Connection")
        self.survey_tab = SurveyTab(
            self._survey_scan,
            survey=syn.demo_survey() if self.demo else None,
            demo_other=syn.demo_survey_after if self.demo else None,
            conn_fn=self._survey_conn,
            latency_connector=syn.demo_connector if self.demo else None,
        )
        self.tabs.addTab(self.survey_tab, "Survey")
        self.controller_tab = ControllerTab(
            demo=self.demo,
            store=MemoryStore() if self.demo else None,
            survey=self.survey_tab,
        )
        self.tabs.addTab(self.controller_tab, "Controller")
        body.addWidget(self.tabs, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(central)

        self.setStatusBar(StatusBar())
        self.status_label = QLabel("Starting...")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().addPermanentWidget(
            _label(("Demo data  |  " if self.demo else "") + f"v{__version__}", muted=True)
        )

    def _build_header(self) -> QWidget:
        header = QWidget()
        row = QHBoxLayout(header)
        row.setContentsMargins(2 * GRID, 3 * GRID // 2, 2 * GRID, 3 * GRID // 2)
        row.setSpacing(2 * GRID)
        logo = QLabel()
        logo.setTextFormat(Qt.TextFormat.PlainText)
        logo.setPixmap(load_icon().pixmap(4 * GRID, 4 * GRID))
        row.addWidget(logo)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(_label("Wi-Fi Analyzer", 1.5, bold=True))
        sub = (
            "Demo mode: synthetic data" if self.demo else "Read-only scanner and connection monitor"
        )
        titles.addWidget(_label(sub, 0.9, muted=True))
        row.addLayout(titles)
        row.addStretch(1)
        self.scan_btn = QPushButton("Scan now")
        self.scan_btn.setToolTip(f"Scans are limited to one every {MIN_SCAN_INTERVAL_S:.0f} s")
        self.scan_btn.clicked.connect(self.on_scan_now)
        row.addWidget(self.scan_btn)
        return header

    def _tab(self) -> tuple[QWidget, QVBoxLayout]:
        tab = QWidget()
        col = QVBoxLayout(tab)
        col.setContentsMargins(0, 2 * GRID, 0, GRID)
        col.setSpacing(GRID)
        return tab, col

    def _build_networks(self) -> QWidget:
        tab, col = self._tab()
        bar = QHBoxLayout()
        self.count_label = _label("", muted=True)
        bar.addWidget(self.count_label)
        bar.addStretch(1)
        bar.addWidget(_label("Click a heading to sort", 0.9, muted=True))
        export_btn = QPushButton("Export CSV...")
        export_btn.clicked.connect(self.on_export_scan)
        bar.addWidget(export_btn)
        col.addLayout(bar)

        self.model = NetworkModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(RSSI_COL, SignalDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(4 * GRID)
        hdr = self.table.horizontalHeader()
        hdr.setMinimumSectionSize(8 * GRID)
        hdr.setStretchLastSection(True)
        hdr.setSortIndicatorShown(True)
        for i, c in enumerate(COLUMNS):
            self.table.setColumnWidth(i, c.width)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(RSSI_COL, Qt.SortOrder.DescendingOrder)
        self.table_stack = Placeholder(self.table)
        self.table_empty = self.table_stack.message
        self.table_stack.show_message("Scanning for networks...")
        col.addWidget(self.table_stack, 1)
        return tab

    def _build_channels(self) -> QWidget:
        tab, col = self._tab()
        bar = QHBoxLayout()
        bar.setSpacing(GRID)
        self.band_group = QButtonGroup(self)
        self.band_buttons: dict[str, QPushButton] = {}
        for band in parse.BANDS:
            btn = QPushButton(band)
            btn.setCheckable(True)
            btn.setMinimumWidth(10 * GRID)
            self.band_group.addButton(btn)
            self.band_buttons[band] = btn
            btn.clicked.connect(lambda _checked=False, b=band: self.set_band(b))
            bar.addWidget(btn)
        bar.addStretch(1)
        bar.addWidget(
            _label(
                "Dashed outline: width not reported by the beacon (20 MHz drawn)", 0.9, muted=True
            )
        )
        col.addLayout(bar)
        self.channel_graph = ChannelGraph()
        col.addWidget(self.channel_graph, 1)
        self.band_buttons[parse.BAND_24].setChecked(True)
        return tab

    def _build_connection(self) -> QWidget:
        tab, col = self._tab()
        col.addWidget(_label("Signal, last 5 minutes", 1.1, bold=True))
        self.signal_graph = SignalGraph()
        col.addWidget(self.signal_graph, 3)
        bar = QHBoxLayout()
        bar.addWidget(_label("Roam, disconnect and reconnect log", 1.1, bold=True))
        bar.addStretch(1)
        btn = QPushButton("Export history CSV...")
        btn.clicked.connect(self.on_export_history)
        bar.addWidget(btn)
        col.addSpacing(GRID)
        col.addLayout(bar)
        self.log = QTableWidget(0, 3)
        self.log.setHorizontalHeaderLabels(["Time", "Event", "Detail"])
        self.log.verticalHeader().setVisible(False)
        self.log.setShowGrid(False)
        self.log.setAlternatingRowColors(True)
        self.log.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log.verticalHeader().setDefaultSectionSize(4 * GRID)
        self.log.setColumnWidth(0, 12 * GRID)
        self.log.setColumnWidth(1, 12 * GRID)
        self.log.horizontalHeader().setStretchLastSection(True)
        self.log.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.log_stack = Placeholder(self.log)
        self.log_empty = self.log_stack.message
        self.log_stack.show_message("No roams, disconnects or reconnects yet.")
        col.addWidget(self.log_stack, 2)
        return tab

    def _survey_scan(self, _request_epoch: float, x_m: float, y_m: float) -> ScanResult:
        """One scan for the Survey tab, run on its own worker thread (never the UI thread)."""
        at = getattr(self.source, "scan_at", None)  # the demo source knows where you stand
        if at is not None:
            time.sleep(DEMO_MEASURE_S)
            return at(x_m, y_m)
        return self.source.scan()

    def _survey_conn(self, x_m: float, y_m: float) -> ConnectionSample:
        """The connection for the Survey tab, read on its worker thread."""
        at = getattr(self.source, "connection_at", None)  # the demo source knows where you stand
        return at(x_m, y_m) if at is not None else self.source.connection()

    def set_band(self, band: str) -> None:
        self.band_buttons[band].setChecked(True)
        self.channel_graph.set_band(band)

    # ----------------------------------------------------------------- workers
    def _scan_loop(self) -> None:
        while not self._stop.is_set():
            self._last_scan_started = time.monotonic()
            try:
                self._q.put(("scan", self.source.scan()))
            except WlanError as exc:
                self._q.put(("error", "scan", exc.kind, str(exc)))
            except Exception as exc:  # the worker must survive; show the type only
                self._q.put(
                    ("error", "scan", "internal", f"Unexpected error ({type(exc).__name__}).")
                )
            self._scan_now.wait(SCAN_INTERVAL_S)
            self._scan_now.clear()

    def _conn_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._q.put(("conn", self.source.connection()))
            except WlanError as exc:
                self._q.put(("error", "conn", exc.kind, str(exc)))
            except Exception as exc:  # the worker must survive; show the type only
                self._q.put(
                    ("error", "conn", "internal", f"Unexpected error ({type(exc).__name__}).")
                )
            self._stop.wait(POLL_INTERVAL_S)

    # ------------------------------------------------------------ main thread
    def _on_callback_exception(self, exc_type: Any, exc: BaseException, tb: Any) -> None:
        """Installed as sys.excepthook: a windowed exe has no console to show errors in."""
        if sys.stderr is not None:
            traceback.print_exception(exc_type, exc, tb)
        self.errors["ui-callback"] = (
            "internal",
            f"Unexpected error ({exc_type.__name__}). The window may not update correctly; "
            "close and reopen the program.",
        )
        self.show_errors()

    def _drain(self) -> None:
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            self._handle_safely(item)

    def _handle_safely(self, item: tuple) -> None:
        key = f"ui-{item[0]}"
        try:
            self._handle(item)
        except Exception as exc:  # one bad message must not stop the polling
            self.errors[key] = (
                "internal",
                f"Internal error ({type(exc).__name__}) while showing {item[0]} data. "
                "Results may be stale.",
            )
            self.show_errors()
        else:
            if self.errors.pop(key, None) is not None:
                self.show_errors()

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "scan":
            res: parse.ScanResult = item[1]
            self.errors.pop("scan", None)
            self._scanned_once = True
            self.records = res.records
            extra = f" {res.note}" if res.note else ""
            if res.truncated:
                extra += " Some entries were unreadable and skipped."
            self.set_status(f"{len(res.records)} networks at {_clock(time.time())}.{extra}")
            self.refresh_table()
            self.channel_graph.set_records(self.records)
            self.controller_tab.set_scan(self.records)
            if self.latest is not None:
                self.card.show_sample(self.latest, self._band_of(self.latest))
        elif kind == "conn":
            sample: ConnectionSample = item[1]
            self.errors.pop("conn", None)
            self.latest = sample
            for ev in self.history.add(sample):
                self._add_log_row(ev.time, ev.kind, ev.detail)
            self.card.show_sample(sample, self._band_of(sample))
            self.signal_graph.set_samples(list(self.history.samples), sample.connected)
        elif kind == "error":
            _, which, err_kind, message = item
            if err_kind == "too_soon":
                self.set_status(message)
                return
            self.errors[which] = (err_kind, message)
            if which == "scan":
                self.refresh_table()
        self.show_errors()

    def _band_of(self, sample: ConnectionSample) -> str | None:
        # The connection query has no band; look the BSSID up in the latest scan.
        if not sample.bssid:
            return None
        for rec in self.records:
            if rec.bssid == sample.bssid:
                return rec.band
        return None

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _add_log_row(self, when: float, kind: str, detail: str) -> None:
        self.log.insertRow(0)
        for i, text in enumerate((_clock(when), kind, detail)):
            self.log.setItem(0, i, QTableWidgetItem(text))
        while self.log.rowCount() > MAX_LOG_ROWS:
            self.log.removeRow(self.log.rowCount() - 1)
        self.log_stack.show_content()

    def show_errors(self) -> None:
        if not self.errors:
            self.banner.hide()
            return
        denied = [m for k, m in self.errors.values() if k == "access_denied"]
        message = denied[0] if denied else next(iter(self.errors.values()))[1]
        self.banner_text.setText(message)
        self.banner_btn.setVisible(bool(denied))
        self.banner.show()

    # ----------------------------------------------------------------- actions
    def on_scan_now(self) -> None:
        wait = MIN_SCAN_INTERVAL_S - (time.monotonic() - self._last_scan_started)
        if wait > 0:
            self.set_status(
                f"Scans are limited to one every {MIN_SCAN_INTERVAL_S:.0f} s. "
                f"Try again in {wait:.0f} s."
            )
            return
        self.set_status("Scanning...")
        self._scan_now.set()

    def refresh_table(self) -> None:
        selected = self._selected_bssid()
        scroll = self.table.verticalScrollBar().value()
        self.model.set_records(self.records)
        self.table.verticalScrollBar().setValue(scroll)
        if selected is not None:
            for row, rec in enumerate(self.model.rows):
                if rec.bssid == selected:
                    self.table.selectRow(row)
                    break
        n = len(self.records)
        self.count_label.setText(f"{n} network{'' if n == 1 else 's'}")
        if n:
            self.table_stack.show_content()
        elif "scan" in self.errors:
            self.table_stack.show_message("No scan results. See the message above.")
        elif self._scanned_once:
            self.table_stack.show_message("No networks found.")
        else:
            self.table_stack.show_message("Scanning for networks...")

    def _selected_bssid(self) -> str | None:
        idx = self.table.currentIndex()
        if idx.isValid() and 0 <= idx.row() < len(self.model.rows):
            return self.model.rows[idx.row()].bssid
        return None

    def _save_path(self, name: str) -> str:
        path, _filter = QFileDialog.getSaveFileName(self, "Export CSV", name, "CSV file (*.csv)")
        return path

    def _export(self, name: str, writer: Callable[[str], None]) -> None:
        path = self._save_path(name)
        if not path:
            return
        try:
            writer(path)
        except OSError as exc:
            box = QMessageBox(
                QMessageBox.Icon.Critical,
                "Export failed",
                f"Could not save the file: {exc.strerror or exc}",
                QMessageBox.StandardButton.Ok,
                self,
            )
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()
        else:
            self.set_status(f"Saved {path}")

    def on_export_scan(self) -> None:
        recs = list(self.model.rows)
        self._export("wifi-scan.csv", lambda p: export.scan_to_csv(p, recs))

    def on_export_history(self) -> None:
        rows = self.history.rows()
        self._export("wifi-connection-history.csv", lambda p: export.history_to_csv(p, rows))

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.survey_tab.confirm_close():
            event.ignore()
            return
        self._stop.set()
        self._scan_now.set()
        self._timer.stop()
        self.controller_tab.shutdown()
        super().closeEvent(event)


# ------------------------------------------------------------------------ app plumbing
def set_app_user_model_id() -> bool:
    """Give Windows a stable app identity (taskbar grouping, icon). No effect elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        return False
    return True


def load_icon() -> QIcon:
    return QIcon(str(ICON_PATH))


def get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        set_app_user_model_id()  # must come before the first window exists
        app = QApplication(sys.argv[:1])
        app.setApplicationName("Wi-Fi Analyzer")
        app.setApplicationVersion(__version__)
        app.setWindowIcon(load_icon())
    return app


def apply_scheme(app: QApplication, scheme: str) -> None:
    """Force light or dark (for screenshots), or go back to following the system.

    The offscreen platform ignores the request, so when the palette did not change the
    palette is set by hand.
    """
    want = {
        "light": Qt.ColorScheme.Light,
        "dark": Qt.ColorScheme.Dark,
        "system": Qt.ColorScheme.Unknown,
    }[scheme]
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(want)
    app.processEvents()
    if scheme == "system":
        app.setPalette(app.style().standardPalette())
    elif theme.is_dark(app.palette()) != (scheme == "dark"):
        app.setPalette(theme.dark_palette() if scheme == "dark" else theme.light_palette())
    app.processEvents()


def run(source: Any, demo: bool = False) -> int:
    app = get_app()
    win = MainWindow(source, demo=demo)
    sys.excepthook = win._on_callback_exception
    win.show()
    return app.exec()


class _FakeClock:
    def __init__(self) -> None:
        self.t = time.time()

    def __call__(self) -> float:
        return self.t


RESULTS_WAIT_S = 120.0  # a limit so a stuck calculation fails the run instead of hanging it


def _grab_results(win: MainWindow, app: QApplication, path: Path) -> bool:
    """Screenshot of the Survey tab's Results page, once its calculation has finished."""
    tab = win.survey_tab
    win.tabs.setCurrentIndex(TAB_NAMES.index("survey"))
    tab.show_results()
    end = time.monotonic() + RESULTS_WAIT_S
    while tab.results.busy and time.monotonic() < end:
        app.processEvents()
        tab.results.poll()
        time.sleep(0.01)
    try:
        if tab.results.busy or tab.results.analysis is None:
            sys.stderr.write("The results did not finish for the screenshot.\n")
            return False
        app.processEvents()
        if not win.grab().save(str(path), "PNG"):
            sys.stderr.write(f"Could not write {path}\n")
            return False
        return True
    finally:
        tab.show_map()


def _grab_active(win: MainWindow, app: QApplication, path: Path) -> bool:
    """Screenshot of the Survey tab on the weaker-AP layer of the demo walk."""
    tab = win.survey_tab
    win.tabs.setCurrentIndex(TAB_NAMES.index("survey"))
    tab.show_map()
    tab.set_layer(hm.STICKY)
    try:
        end = time.monotonic() + RESULTS_WAIT_S
        while tab.view.working and time.monotonic() < end:
            app.processEvents()
            tab.view.poll()
            time.sleep(0.01)
        app.processEvents()
        if tab.view.grid is None or not win.grab().save(str(path), "PNG"):
            sys.stderr.write(f"Could not write {path}\n")
            return False
        return True
    finally:
        tab.set_layer(hm.STRONGEST)


def _grab_active_results(win: MainWindow, app: QApplication, path: Path) -> bool:
    """Screenshot of the Results page on its Active tests tab (apart from the requirements)."""
    tab = win.survey_tab
    win.tabs.setCurrentIndex(TAB_NAMES.index("survey"))
    tab.show_results()
    end = time.monotonic() + RESULTS_WAIT_S
    while tab.results.busy and time.monotonic() < end:
        app.processEvents()
        tab.results.poll()
        time.sleep(0.01)
    try:
        if tab.results.busy or tab.results.analysis is None:
            sys.stderr.write("The results did not finish for the screenshot.\n")
            return False
        tab.results.tabs.setCurrentWidget(tab.results.active)
        app.processEvents()
        if not win.grab().save(str(path), "PNG"):
            sys.stderr.write(f"Could not write {path}\n")
            return False
        return True
    finally:
        tab.results.tabs.setCurrentIndex(0)
        tab.show_map()


def _grab_compare(win: MainWindow, app: QApplication, path: Path) -> bool:
    """Screenshot of the Survey tab showing the difference map of the demo walk against a
    second demo walk, once the comparison has been calculated."""
    tab = win.survey_tab
    win.tabs.setCurrentIndex(TAB_NAMES.index("survey"))
    tab.show_map()
    if not tab.compare_with_demo():
        sys.stderr.write("The demo comparison could not be started.\n")
        return False
    end = time.monotonic() + RESULTS_WAIT_S
    while tab.comparison is None and time.monotonic() < end:
        app.processEvents()
        tab.poll_compare()
        time.sleep(0.01)
    try:
        if tab.comparison is None:
            sys.stderr.write("The comparison did not finish for the screenshot.\n")
            return False
        app.processEvents()
        if not win.grab().save(str(path), "PNG"):
            sys.stderr.write(f"Could not write {path}\n")
            return False
        return True
    finally:
        tab.clear_comparison()


def _grab_plan(win: MainWindow, app: QApplication, path: Path) -> bool:
    """Screenshot of the Survey tab in planning mode: the demo walls and virtual APs and the
    PREDICTION they give, once it has been calculated."""
    tab = win.survey_tab
    win.tabs.setCurrentIndex(TAB_NAMES.index("survey"))
    tab.show_map()
    if not tab.set_planning(True):
        sys.stderr.write("Planning mode could not be started.\n")
        return False
    planner = tab.planner
    try:
        planner._select(None, 0)
        end = time.monotonic() + RESULTS_WAIT_S
        while planner.state.prediction is None and time.monotonic() < end:
            if planner._debounce.isActive():  # what the timer would do after its delay
                planner._debounce.stop()
                planner.start()
            app.processEvents()
            planner.poll()
            time.sleep(0.01)
        if planner.state.prediction is None:
            sys.stderr.write("The prediction did not finish for the screenshot.\n")
            return False
        app.processEvents()
        if not win.grab().save(str(path), "PNG"):
            sys.stderr.write(f"Could not write {path}\n")
            return False
        return True
    finally:
        tab.set_planning(False)


def render_screenshots(outdir: Path | str) -> int:
    """Render every tab from demo data to PNG, in light and dark, plus the survey results page
    and the comparison of the demo walk with a second one. Returns an exit code."""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    app = get_app()
    clock = _FakeClock()
    now = clock.t
    src = syn.DemoSource(clock=clock)
    win = MainWindow(src, demo=True, autostart=False)
    win._handle(("scan", src.scan()))
    samples = 100
    for n in range(samples):
        clock.t = now - (samples - 1 - n) * 2.7
        win._handle(("conn", src.connection()))
    win.signal_graph.now = now
    win.set_status("11 networks at 12:00:00. Demo data (synthetic)")
    win.resize(1120, 760)
    win.show()
    try:
        for scheme in ("light", "dark"):
            apply_scheme(app, scheme)
            for index, tab in enumerate(TAB_NAMES):
                win.tabs.setCurrentIndex(index)
                if tab == "channels":
                    win.set_band(parse.BAND_5)
                app.processEvents()
                path = out / f"{tab}-{scheme}.png"
                if not win.grab().save(str(path), "PNG"):
                    sys.stderr.write(f"Could not write {path}\n")
                    return 1
            path = out / f"survey-results-{scheme}.png"
            if not _grab_results(win, app, path):
                return 1
            path = out / f"survey-compare-{scheme}.png"
            if not _grab_compare(win, app, path):
                return 1
            path = out / f"survey-plan-{scheme}.png"
            if not _grab_plan(win, app, path):
                return 1
            path = out / f"survey-active-{scheme}.png"
            if not _grab_active(win, app, path):
                return 1
            path = out / f"survey-active-results-{scheme}.png"
            if not _grab_active_results(win, app, path):
                return 1
        info = f"style: {app.style().name()}\nplatform: {app.platformName()}\n"
        (out / "info.txt").write_text(info, encoding="utf-8")
        print(info, end="")
    finally:
        apply_scheme(app, "system")
        win.close()
    return 0
