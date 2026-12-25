"""The Qt window. The only modules that import PySide6 are this one, shell.py, theme.py,
graphs.py and the survey and controller pages.

Parsing, sort keys, chart geometry, history and export logic live in other modules that are
unit-tested. This file lays out widgets, runs the worker threads and shows what they return.
Colors come from the theme tokens (theme.py) in light and dark; the program follows the
Windows setting and switches live when it changes.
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
    QModelIndex,
    QPersistentModelIndex,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QCloseEvent,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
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
from .shell import (
    GRID,
    PAGES,
    BrandMark,
    DetailPanel,
    Rule,
    SideMenu,
    SummaryCards,
    Surface,
    TokenLabel,
    display_name,
    make_chip,
)
from .shell import label as _label
from .survey_ui import SurveyTab
from .wlan_api import WlanError, open_location_settings

SCAN_INTERVAL_S = 15.0
POLL_INTERVAL_S = 2.0
MAX_LOG_ROWS = 1000  # same as History's default event cap
APP_USER_MODEL_ID = "ShowRunDigital.WiFiAnalyzer"  # no spaces; groups the taskbar button
ICON_PATH = Path(__file__).resolve().parent / "assets" / "app.ico"
TAB_NAMES = tuple(key for key, _text, _icon in PAGES)
# pictures --screenshots writes besides one per page (each in light and dark)
EXTRA_SHOTS = (
    "survey-results",
    "survey-compare",
    "survey-plan",
    "survey-active",
    "survey-active-results",
)
DEMO_MEASURE_S = 1.0  # how long a demo measurement takes, so the progress shows
ALL_BANDS = "All"
ROW_HEIGHT = 5 * GRID
CARD_PAGES = ("networks", "channels", "connection")  # pages with the summary cards
COMPACT_BELOW = 141 * GRID  # narrower windows get the menu as an icon rail
NAME_MIN_WIDTH = 21 * GRID  # the Network column never gets narrower than this
_NO_PARENT = QModelIndex()  # default argument for model methods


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
    drop_order: int = 0  # 0: always shown; else hidden when narrow, the highest number first


COLUMNS: list[Column] = [
    Column(
        "ssid", "Network", NAME_MIN_WIDTH, lambda r: r.ssid.lower(), lambda r: display_name(r.ssid)
    ),
    Column("rssi", "Signal (dBm)", 20 * GRID, lambda r: r.rssi_dbm, lambda r: _s(r.rssi_dbm), True),
    Column("channel", "Ch", 6 * GRID, lambda r: r.channel, lambda r: _s(r.channel), True),
    Column("band", "Band", 8 * GRID, lambda r: r.band, lambda r: r.band),
    Column(
        "util",
        "Util %",
        8 * GRID,
        lambda r: r.utilisation_pct,
        lambda r: _s(r.utilisation_pct),
        True,
        drop_order=1,
    ),
    Column(
        "sta",
        "Clients",
        8 * GRID,
        lambda r: r.station_count,
        lambda r: _s(r.station_count),
        True,
        drop_order=2,
    ),
    Column("phy", "Standard", 14 * GRID, lambda r: r.phy_type, lambda r: r.phy_type, drop_order=3),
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


def _address_key(text: str) -> str:
    return text.lower().replace(":", "").replace("-", "")


def matches_filter(rec: parse.BssRecord, text: str, band: str) -> bool:
    """The Networks filter: a band (or All) and a text found in the name or the address
    (BSSID), ignoring case and the : and - separators of the address."""
    if band != ALL_BANDS and rec.band != band:
        return False
    needle = text.strip().lower()
    if not needle:
        return True
    if needle in rec.ssid.lower() or needle in rec.bssid.lower():
        return True
    key = _address_key(needle)
    return bool(key) and key in _address_key(rec.bssid)


class NetworkModel(QAbstractTableModel):
    """all_rows: every network in the current sort order. rows: those the filter shows."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.all_rows: list[parse.BssRecord] = []
        self.rows: list[parse.BssRecord] = []
        self.filter_text = ""
        self.band = ALL_BANDS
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
            if section == RSSI_COL:  # the number and its bar read as one, from the left
                return None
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
            return theme.tooltip_text(f"{display_name(rec.ssid)}\n{rec.bssid}")
        return None

    def _shown(self) -> list[parse.BssRecord]:
        return [r for r in self.all_rows if matches_filter(r, self.filter_text, self.band)]

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._sort = (column, order)
        self.layoutAboutToBeChanged.emit()
        self.all_rows = sort_records(
            self.all_rows, COLUMNS[column], order == Qt.SortOrder.DescendingOrder
        )
        self.rows = self._shown()
        self.layoutChanged.emit()

    def set_records(self, records: list[parse.BssRecord]) -> None:
        column, order = self._sort
        self.beginResetModel()
        self.all_rows = sort_records(
            list(records), COLUMNS[column], order == Qt.SortOrder.DescendingOrder
        )
        self.rows = self._shown()
        self.endResetModel()

    def set_filter(self, text: str, band: str) -> None:
        self.beginResetModel()
        self.filter_text, self.band = text, band
        self.rows = self._shown()
        self.endResetModel()

    @property
    def filtered(self) -> bool:
        return bool(self.filter_text.strip()) or self.band != ALL_BANDS


class NetworkDelegate(QStyledItemDelegate):
    """Paints a Networks row from tokens: name with the end of its address, the signal number
    plus a bar coloured by level (the bar never carries the meaning alone), the other cells
    as text. Selected rows get the selection fill and an accent edge; the row with the
    keyboard focus gets an accent line under it."""

    BAR_W = 12 * GRID
    NUM_W = 4 * GRID

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        t = theme.tokens_for(opt.palette)
        sf = QStyle.StateFlag
        selected = bool(opt.state & sf.State_Selected)
        hot = bool(opt.state & sf.State_MouseOver)
        view = opt.widget
        rect = QRectF(opt.rect)
        painter.save()
        painter.fillRect(rect, t.color("sel" if selected else ("soft" if hot else "card")))
        current = (
            isinstance(view, QAbstractItemView)
            and view.hasFocus()
            and view.currentIndex().row() == index.row()
        )
        painter.fillRect(
            QRectF(
                rect.left(), rect.bottom() - (1.5 if current else 0.0), rect.width(), 1.0 + current
            ),
            t.color("accent" if current else "line"),
        )
        col = COLUMNS[index.column()]
        area = rect.adjusted(GRID, 0, -GRID, 0)
        painter.setPen(t.color("text"))
        painter.setFont(opt.font)
        flags = int(Qt.AlignmentFlag.AlignVCenter)
        if col.id == "ssid":
            if selected:
                painter.fillRect(
                    QRectF(rect.left(), rect.top(), 3, rect.height()), t.color("accent")
                )
            self._paint_name(painter, opt, index, area, t)
        elif col.id == "rssi":
            self._paint_signal(painter, opt, index, area, t)
        else:
            if col.numeric:
                flags |= int(Qt.AlignmentFlag.AlignRight)
            if col.id == "phy":
                painter.setPen(t.color("mute"))
            shown = opt.fontMetrics.elidedText(
                str(index.data()), Qt.TextElideMode.ElideRight, int(area.width())
            )
            painter.drawText(area, flags, shown)
        painter.restore()

    def _paint_name(self, painter, opt, index, area, t) -> None:
        rec = index.model().rows[index.row()]
        tail = "..." + rec.bssid[-5:]
        bold = QFont(opt.font)
        bold.setBold(True)
        small = QFont(opt.font)
        small.setPointSizeF(small.pointSizeF() * 0.85)
        fm_tail = QFontMetrics(small)
        tail_w = fm_tail.horizontalAdvance(tail)
        fm_bold = QFontMetrics(bold)
        room = int(area.width())
        name = fm_bold.elidedText(
            display_name(rec.ssid), Qt.TextElideMode.ElideRight, max(room - tail_w - 6, 24)
        )
        painter.setFont(bold)
        painter.setPen(t.color("text"))
        mid = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.drawText(area, int(mid), name)
        used = fm_bold.horizontalAdvance(name) + 6
        if used + tail_w <= room:
            painter.setFont(small)
            painter.setPen(t.color("mute"))
            painter.drawText(area.adjusted(used, 0, 0, 0), int(mid), tail)

    def _paint_signal(self, painter, opt, index, area, t) -> None:
        rssi = index.data(Qt.ItemDataRole.UserRole)
        painter.setPen(t.color("text"))
        bold = QFont(opt.font)
        bold.setBold(True)
        painter.setFont(bold)
        painter.drawText(
            QRectF(area.left(), area.top(), self.NUM_W, area.height()),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            str(index.data()),
        )
        track = QRectF(area.left() + self.NUM_W + GRID, area.center().y() - 3, self.BAR_W, 6)
        if rssi is None or track.right() > area.right() + GRID:
            track.setWidth(max(0.0, area.right() - track.left()))
        if track.width() > 8 and rssi is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(t.color("track"))
            painter.drawRoundedRect(track, 3, 3)
            frac = (rssi - chart.RSSI_MIN) / (chart.RSSI_MAX - chart.RSSI_MIN)
            fill = QRectF(track.left(), track.top(), track.width() * min(1.0, max(0.08, frac)), 6)
            painter.setBrush(t.color(theme.signal_tone(rssi)))
            painter.drawRoundedRect(fill, 3, 3)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(COLUMNS[index.column()].width, ROW_HEIGHT)


class SortHeader(QHeaderView):
    """The Networks table heading: small capitals on the quiet fill, the sorted column in full
    strength with an arrow (drawn here, so no image is needed)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setFixedHeight(4 * GRID)
        self.setMouseTracking(True)

    def paintSection(self, painter: QPainter, rect: QRect, logical: int) -> None:
        t = theme.tokens_for(self.palette())
        model = self.model()
        here = self.isSortIndicatorShown() and self.sortIndicatorSection() == logical
        painter.save()
        painter.fillRect(rect, t.color("soft"))
        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, t.color("line"))
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 0.85)
        painter.setFont(font)
        painter.setPen(t.color("text" if here else "mute"))
        align = model.headerData(
            logical, Qt.Orientation.Horizontal, Qt.ItemDataRole.TextAlignmentRole
        )
        flags = (
            int(align) if align else int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        )
        inner = rect.adjusted(GRID, 0, -GRID - (GRID if here else 0), 0)
        text = str(model.headerData(logical, Qt.Orientation.Horizontal) or "").upper()
        shown = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, inner.width())
        painter.drawText(inner, flags, shown)
        if here:
            cy = rect.center().y()
            if flags & int(Qt.AlignmentFlag.AlignRight):  # the arrow sits at the cell's edge
                cx = rect.right() - GRID - 3
            else:  # or just after the left-aligned heading
                cx = inner.left() + painter.fontMetrics().horizontalAdvance(shown) + GRID
                cx = min(cx, rect.right() - GRID - 3)
            down = self.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
            dy = 2.5 if down else -2.5
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(t.color("text"))
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(cx - 3.5, cy - dy),
                        QPointF(cx + 3.5, cy - dy),
                        QPointF(cx, cy + dy),
                    ]
                )
            )
        painter.restore()


class NetworksTable(QTableView):
    """The Networks table. When it is narrow it drops the least important columns (Standard,
    then Clients, then Util %) rather than squeeze the network name; the selected-radio panel
    still shows them."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("networkTable")
        self.setHorizontalHeader(SortHeader(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setShowGrid(False)
        self.setMouseTracking(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.setItemDelegate(NetworkDelegate(self))
        self.setAccessibleName("Networks")
        self.setAccessibleDescription("Networks heard in the last scan. Select a row for details.")

    def setModel(self, model) -> None:  # fix the column sizes once there is a model
        super().setModel(model)
        hdr = self.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(4 * GRID)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i, c in enumerate(COLUMNS[1:], start=1):
            hdr.setSectionResizeMode(i, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(i, c.width)

    def shown_columns(self, width: int) -> list[str]:
        """The ids of the columns that fit in `width` pixels."""
        fixed = sum(c.width for c in COLUMNS[1:])
        hidden: set[str] = set()
        for c in sorted((c for c in COLUMNS if c.drop_order), key=lambda c: -c.drop_order):
            if width - fixed < NAME_MIN_WIDTH:
                fixed -= c.width
                hidden.add(c.id)
        return [c.id for c in COLUMNS if c.id not in hidden]

    def fit_columns(self) -> None:
        keep = self.shown_columns(self.viewport().width())
        for i, c in enumerate(COLUMNS):
            self.setColumnHidden(i, c.id not in keep)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_columns()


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
        t = theme.tokens_for(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(t.color("warn_bg"))
        p.drawRoundedRect(QRectF(self.rect()), GRID / 2, GRID / 2)
        p.setBrush(t.color("warn"))
        p.drawRoundedRect(QRectF(0, 0, GRID / 2, self.height()), 2, 2)
        p.end()


class Pages(QStackedWidget):
    """The pages the side menu switches between. tabText() gives a page its menu text."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.titles: list[str] = []

    def add_page(self, page: QWidget, title: str) -> None:
        self.titles.append(title)
        self.addWidget(page)

    def tabText(self, index: int) -> str:
        return self.titles[index]

    def minimumSizeHint(self) -> QSize:
        """The page shown, not the largest page: a stack would otherwise ask for the room of
        its biggest page even while a small one is open."""
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()


class StatusBar(QStatusBar):
    """A status bar without the divider lines some styles draw around each item."""

    def paintEvent(self, _event: object) -> None:
        t = theme.tokens_for(self.palette())
        p = QPainter(self)
        p.fillRect(self.rect(), t.color("bg"))
        p.fillRect(0, 0, self.width(), 1, t.color("line"))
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
        ensure_theme(get_app())
        self.source = source
        self.demo = demo
        self.records: list[parse.BssRecord] = []
        self.history = History()
        self.errors: dict[str, tuple[str, str]] = {}
        self.latest: ConnectionSample | None = None
        self._scanned_once = False
        self._last_scan_started = 0.0
        self._selected: str | None = None  # BSSID of the radio chosen in the table
        self._restoring = False  # true while the table is rebuilt, so that is not a click
        self._auto_selected = False
        self._q: queue.Queue[tuple] = queue.Queue()
        self._stop = threading.Event()
        self._scan_now = threading.Event()
        self._threads: list[threading.Thread] = []

        self.setWindowTitle("Wi-Fi Analyzer" + (" - DEMO (synthetic data)" if demo else ""))
        self.setWindowIcon(load_icon())
        self.setMinimumSize(960, 640)
        self.resize(1200, 760)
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
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.menu = SideMenu(__version__, self.demo)
        outer.addWidget(self.menu)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._build_header())

        body = QVBoxLayout()
        self.body_layout = body
        body.setContentsMargins(3 * GRID, 2 * GRID, 3 * GRID, 2 * GRID)
        body.setSpacing(3 * GRID // 2)
        self.banner = Banner()
        self.banner_text, self.banner_btn = self.banner.text, self.banner.button
        self.banner.hide()
        body.addWidget(self.banner)
        self.card = SummaryCards()
        body.addWidget(self.card)
        self.tabs = Pages()
        self.tabs.add_page(self._build_networks(), "Networks")
        self.tabs.add_page(self._build_channels(), "Channels")
        self.tabs.add_page(self._build_connection(), "Connection")
        self.survey_tab = SurveyTab(
            self._survey_scan,
            survey=syn.demo_survey() if self.demo else None,
            demo_other=syn.demo_survey_after if self.demo else None,
            conn_fn=self._survey_conn,
            latency_connector=syn.demo_connector if self.demo else None,
        )
        self.tabs.add_page(self.survey_tab, "Survey")
        self.controller_tab = ControllerTab(
            demo=self.demo,
            store=MemoryStore() if self.demo else None,
            survey=self.survey_tab,
        )
        self.tabs.add_page(self.controller_tab, "Controller")
        body.addWidget(self.tabs, 1)
        right.addLayout(body, 1)
        outer.addLayout(right, 1)
        self.setCentralWidget(central)

        self.menu.selected.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._on_page)
        self.tabs.currentChanged.connect(lambda _i: self.tabs.updateGeometry())
        for index in range(len(PAGES)):
            QShortcut(
                QKeySequence(f"Ctrl+{index + 1}"),
                self,
                activated=lambda i=index: self.tabs.setCurrentIndex(i),
            )
        self._on_page(0)
        self._set_compact(self.width() < COMPACT_BELOW)

        self.setStatusBar(StatusBar())
        self.status_label = QLabel("Starting...")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self.status_label.setContentsMargins(3 * GRID, 0, 0, 0)
        self.statusBar().addWidget(self.status_label, 1)
        version = _label(
            ("Demo data (synthetic)  |  " if self.demo else "") + f"v{__version__}", muted=True
        )
        version.setContentsMargins(0, 0, 3 * GRID, 0)
        self.statusBar().addPermanentWidget(version)

    def _build_header(self) -> QWidget:
        header = Surface(border="line", rule_below=True)
        row = QHBoxLayout(header)
        self.header_layout = row
        row.setContentsMargins(3 * GRID, 2 * GRID, 3 * GRID, 2 * GRID)
        row.setSpacing(2 * GRID)
        self.header_brand = BrandMark(28)  # shown with the icons when the side menu is hidden
        self.header_brand.hide()
        row.addWidget(self.header_brand)
        self.nav_row = QHBoxLayout()
        self.nav_row.setSpacing(GRID // 2)
        row.addLayout(self.nav_row)
        self.page_title = TokenLabel("Networks", "text", 1.6, True)
        self.page_title.setAccessibleName("Page title")
        row.addWidget(self.page_title)
        self.scan_status = TokenLabel("Waiting for the first scan", "mute")
        self.scan_status.setAccessibleName("Scan status")
        row.addWidget(self.scan_status, 1)
        self.scan_btn = QPushButton("Scan now")
        self.scan_btn.setProperty("primary", True)
        self.scan_btn.setToolTip(f"Scans are limited to one every {MIN_SCAN_INTERVAL_S:.0f} s")
        self.scan_btn.clicked.connect(self.on_scan_now)
        row.addWidget(self.scan_btn)
        return header

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._set_compact(self.width() < COMPACT_BELOW)

    def panel_room(self) -> int:
        """The width the Networks table panel gets in the current window size."""
        side = 2 * GRID if self.menu.compact else 3 * GRID
        gap = 3 * GRID // 2
        return self.width() - self.menu.width() - 2 * side - gap - self.detail.width()

    def _set_compact(self, compact: bool) -> None:
        """Narrow window: the menu becomes an icon rail and the side margins shrink."""
        self.menu.set_compact(compact, self.nav_row)
        self.header_brand.setVisible(compact)
        side = 2 * GRID if compact else 3 * GRID
        self.body_layout.setContentsMargins(side, 2 * GRID, side, 2 * GRID)
        self.header_layout.setContentsMargins(side, 2 * GRID, side, 2 * GRID)
        self._layout_toolbar(self.panel_room() >= self.toolbar_need)

    def _on_page(self, index: int) -> None:
        self.page_title.setText(PAGES[index][1])
        self.menu.set_current(index)
        # The survey and controller pages need the room, and have their own readouts
        self.card.setVisible(PAGES[index][0] in CARD_PAGES)

    def _tab(self) -> tuple[QWidget, QVBoxLayout]:
        tab = QWidget()
        col = QVBoxLayout(tab)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(GRID)
        return tab, col

    def _build_networks(self) -> QWidget:
        tab = QWidget()
        row = QHBoxLayout(tab)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3 * GRID // 2)
        panel = Surface()
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        self.toolbar = QWidget()
        self.toolbar_grid = QGridLayout(self.toolbar)
        self.toolbar_grid.setContentsMargins(14, 10, 14, 10)
        self.toolbar_grid.setHorizontalSpacing(GRID)
        self.toolbar_grid.setVerticalSpacing(GRID)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by name or BSSID")
        self.filter_edit.setAccessibleName("Filter by name or BSSID")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumWidth(28 * GRID)
        self.filter_edit.textChanged.connect(lambda _t: self.apply_filter())
        self.chips = QWidget()
        chips = QHBoxLayout(self.chips)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(GRID - 2)
        self.net_band_group = QButtonGroup(self)
        self.net_band_buttons: dict[str, QPushButton] = {}
        for band in (ALL_BANDS, *parse.BANDS):
            tip = "Show all bands" if band == ALL_BANDS else f"Show only {band} networks"
            btn = make_chip(band, tip, lambda b=band: self.set_network_band(b))
            self.net_band_group.addButton(btn)
            self.net_band_buttons[band] = btn
            chips.addWidget(btn)
        chips.addStretch(1)
        self.net_band_buttons[ALL_BANDS].setChecked(True)
        self.net_band = ALL_BANDS
        self.export_btn = QPushButton("Export CSV...")
        self.export_btn.clicked.connect(self.on_export_scan)
        self.toolbar_wide: bool | None = None
        self._layout_toolbar(True)
        self.toolbar_need = self.toolbar.minimumSizeHint().width()  # one row needs this much
        col.addWidget(self.toolbar)
        col.addWidget(Rule())

        self.model = NetworkModel(self)
        self.table = NetworksTable()
        self.table.setModel(self.model)
        hdr = self.table.horizontalHeader()
        hdr.setSortIndicatorShown(True)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(RSSI_COL, Qt.SortOrder.DescendingOrder)
        self.table.selectionModel().selectionChanged.connect(self._on_selection)
        self.table_stack = Placeholder(self.table)
        self.table_empty = self.table_stack.message
        self.table_stack.show_message("Scanning for networks...")
        col.addWidget(self.table_stack, 1)

        col.addWidget(Rule())
        foot = QHBoxLayout()
        foot.setContentsMargins(14, 6, 14, 6)
        self.count_label = TokenLabel("", "mute", 0.9)
        foot.addWidget(self.count_label, 1)
        foot.addWidget(TokenLabel("Click a heading to sort", "mute", 0.9))
        col.addLayout(foot)

        row.addWidget(panel, 1)
        self.detail = DetailPanel()
        row.addWidget(self.detail)
        return tab

    def _layout_toolbar(self, wide: bool) -> None:
        """One row when the panel is wide enough, else the band buttons drop to a second row."""
        if wide == self.toolbar_wide:
            return
        self.toolbar_wide = wide
        grid = self.toolbar_grid
        for w in (self.filter_edit, self.chips, self.export_btn):
            grid.removeWidget(w)
        for c in range(4):
            grid.setColumnStretch(c, 0)
        if wide:
            grid.addWidget(self.filter_edit, 0, 0)
            grid.addWidget(self.chips, 0, 1)
            grid.addWidget(self.export_btn, 0, 3)
            grid.setColumnStretch(2, 1)
        else:
            grid.addWidget(self.filter_edit, 0, 0, 1, 2)
            grid.addWidget(self.export_btn, 0, 2)
            grid.addWidget(self.chips, 1, 0, 1, 3)
            grid.setColumnStretch(1, 1)

    def _build_channels(self) -> QWidget:
        tab, col = self._tab()
        bar = QHBoxLayout()
        bar.setSpacing(GRID)
        self.band_group = QButtonGroup(self)
        self.band_buttons: dict[str, QPushButton] = {}
        for band in parse.BANDS:
            btn = QPushButton(band)
            btn.setCheckable(True)
            btn.setProperty("chip", True)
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

    def set_network_band(self, band: str) -> None:
        self.net_band_buttons[band].setChecked(True)
        self.net_band = band
        self.apply_filter()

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
            self.scan_status.setText(f"{len(res.records)} found, last scan {_clock(time.time())}")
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
                self.scan_status.setText("Last scan failed")
                self.refresh_table()
            elif self.latest is None:  # nothing was ever read: say so instead of "waiting"
                self.card.show_unavailable()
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
        self.scan_status.setText("Scanning...")
        self._scan_now.set()

    def refresh_table(self) -> None:
        scroll = self.table.verticalScrollBar().value()
        self._restoring = True
        try:
            self.model.set_records(self.records)
            self.table.verticalScrollBar().setValue(scroll)
            self._restore_selection()
        finally:
            self._restoring = False
        if self._selected is None and not self._auto_selected and self.model.rows:
            self._auto_selected = True  # show the strongest network's details at the start
            self.table.selectRow(0)
        self._update_counts()

    def apply_filter(self) -> None:
        """Show the networks that match the filter box and the band button."""
        self._restoring = True
        try:
            self.model.set_filter(self.filter_edit.text(), self.net_band)
            self._restore_selection()
        finally:
            self._restoring = False
        self._update_counts()

    def _restore_selection(self) -> None:
        """After the rows changed (new scan, new filter): select the same radio again, by its
        address. If the filter hides it, the panel still shows it."""
        self.table.clearSelection()
        if self._selected is not None:
            for row, rec in enumerate(self.model.rows):
                if rec.bssid == self._selected:
                    self.table.selectRow(row)
                    break
        self._update_detail()

    def _on_selection(self, *_args: object) -> None:
        if self._restoring:
            return
        rows = self.table.selectionModel().selectedRows()
        self._selected = self.model.rows[rows[0].row()].bssid if rows else None
        self._update_detail()

    def _update_detail(self) -> None:
        rec = next((r for r in self.records if r.bssid == self._selected), None)
        if rec is None and self._selected is not None:
            self.detail.show_missing()
        else:
            self.detail.show_record(rec)

    def _update_counts(self) -> None:
        total, shown = len(self.model.all_rows), len(self.model.rows)
        word = "network" if total == 1 else "networks"
        self.count_label.setText(
            f"{shown} of {total} {word}" if self.model.filtered else f"{total} {word}"
        )
        if self.model.filtered:
            self.export_btn.setToolTip(
                f"Saves all {total} {word} from the last scan, not only the {shown} shown."
            )
        else:
            self.export_btn.setToolTip(f"Saves all {total} {word} from the last scan.")
        if shown:
            self.table_stack.show_content()
        elif total:
            self.table_stack.show_message("No networks match the filter.")
        elif "scan" in self.errors:
            self.table_stack.show_message("No scan results. See the message above.")
        elif self._scanned_once:
            self.table_stack.show_message("No networks found.")
        else:
            self.table_stack.show_message("Scanning for networks...")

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
        recs = list(self.model.all_rows)  # every network, whatever the filter shows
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


_SCHEME = {"mode": "system"}  # what apply_scheme last asked for


def ensure_theme(app: QApplication) -> None:
    """Install the program's look once, following the Windows light or dark setting, and keep
    following it while the program runs."""
    if theme.installed(app):
        return
    theme.install(app, theme.system_is_dark(app))
    hints = app.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        hints.colorSchemeChanged.connect(lambda _scheme: _follow_system(app))


def _follow_system(app: QApplication) -> None:
    if _SCHEME["mode"] == "system":
        theme.install(app, theme.system_is_dark(app))


def apply_scheme(app: QApplication, scheme: str) -> None:
    """Force light or dark (for screenshots), or go back to following the system."""
    _SCHEME["mode"] = scheme
    want = {
        "light": Qt.ColorScheme.Light,
        "dark": Qt.ColorScheme.Dark,
        "system": Qt.ColorScheme.Unknown,
    }[scheme]
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(want)
    app.processEvents()
    theme.install(app, theme.system_is_dark(app) if scheme == "system" else scheme == "dark")
    app.processEvents()


def run(source: Any, demo: bool = False) -> int:
    app = get_app()
    ensure_theme(app)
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
    win.scan_status.setText("11 found, last scan 12:00:00")
    win.resize(1200, 760)
    win.show()
    focused = win.focusWidget()
    if focused is not None:
        focused.clearFocus()  # no focus ring in the pictures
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
        info = f"style: {theme.style_name(app)}\nplatform: {app.platformName()}\n"
        (out / "info.txt").write_text(info, encoding="utf-8")
        print(info, end="")
    finally:
        apply_scheme(app, "system")
        win.close()
    return 0
