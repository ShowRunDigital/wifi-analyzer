"""The frame of the window: side menu, icons, cards and the selected-radio panel (Qt).

Everything here is painted from theme tokens (theme.tokens_for(palette)), so it follows light and
dark mode, and the icons are drawn in code (no image files). Nothing here reads a scan or a
sample; ui.py feeds these widgets.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import parse, theme
from .monitor import ConnectionSample

GRID = 8  # spacing unit in px; every margin and gap is a multiple of it
MENU_WIDTH = 26 * GRID  # 208, as in the design
UNVERIFIED_RATE = "unit unverified, assumed kbps"

# (key, menu text, icon name); the order is the order of the pages
PAGES: tuple[tuple[str, str, str], ...] = (
    ("networks", "Networks", "wifi"),
    ("channels", "Channels", "channels"),
    ("connection", "Connection", "pulse"),
    ("survey", "Survey", "map"),
    ("controller", "Controller", "server"),
)


def _s(value: object) -> str:
    return "-" if value is None else str(value)


NO_NAME = "(no name)"


def display_name(ssid: str | None) -> str:
    """A network name as shown anywhere in the window: one line, nothing invisible.

    A name from the air can hold control characters (a newline, an escape, a right-to-left
    override). Each is shown as a visible mark (the Unicode control picture for the C0 ones,
    <U+XXXX> for the rest) so it cannot break a row, hide text or reorder what follows. An empty
    name is "(no name)". Display only: the stored name, the filter and the CSV keep the original.
    """
    if not ssid:
        return NO_NAME
    out = []
    for ch in ssid:
        code = ord(ch)
        if code < 0x20:
            out.append(chr(0x2400 + code))
        elif code == 0x7F:
            out.append("\u2421")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            out.append(f"<U+{code:04X}>")
        else:
            out.append(ch)
    return "".join(out)


# ----------------------------------------------------------------------------- icons
def _stroke(p: QPainter, color: QColor, width: float = 2.0) -> None:
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(
        QPen(
            color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        )
    )


def _arc(cx: float, cy: float, radius: float, half_deg: float) -> QPainterPath:
    """The top part of a circle, centred on straight up."""
    path = QPainterPath()
    box = QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius)
    path.arcMoveTo(box, 90 + half_deg)
    path.arcTo(box, 90 + half_deg, -2 * half_deg)
    return path


def draw_icon(p: QPainter, name: str, rect: QRectF, color: QColor) -> None:
    """A 24-unit line icon scaled into rect. Names: wifi, channels, pulse, map, server."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(rect.width() / 24.0, rect.height() / 24.0)
    _stroke(p, color)
    if name == "wifi":
        for radius, half in ((15.0, 41.8), (10.0, 40.5), (5.0, 36.9)):
            p.drawPath(_arc(12, 20.2, radius, half))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(12, 20.2), 1.3, 1.3)
    elif name == "channels":
        p.drawLine(QPointF(3, 20), QPointF(21, 20))
        for x0, rise, run in ((4, 12, 8), (10, 15, 10)):
            path = QPainterPath(QPointF(x0, 20))
            path.cubicTo(x0 + run / 4, 20 - rise, x0 + run * 0.75, 20 - rise, x0 + run, 20)
            p.drawPath(path)
    elif name == "pulse":
        p.drawPolyline(
            [QPointF(*pt) for pt in ((3, 12), (7, 12), (10, 5), (14, 19), (17, 12), (21, 12))]
        )
    elif name == "map":
        p.drawPolygon(
            [
                QPointF(*pt)
                for pt in ((3, 6), (9, 4), (15, 6), (21, 4), (21, 18), (15, 20), (9, 18), (3, 20))
            ]
        )
        p.drawLine(QPointF(9, 4), QPointF(9, 18))
        p.drawLine(QPointF(15, 6), QPointF(15, 20))
    elif name == "server":
        p.drawRoundedRect(QRectF(3, 4, 18, 7), 2, 2)
        p.drawRoundedRect(QRectF(3, 13, 18, 7), 2, 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(7, 7.5), 1.2, 1.2)
        p.drawEllipse(QPointF(7, 16.5), 1.2, 1.2)
    p.restore()


class BrandMark(QWidget):
    """The logo: four nested discs on a rounded square, drawn in code."""

    def __init__(self, size: int = 30, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 30.0, self.height() / 30.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1D5BC7"))
        p.drawRoundedRect(QRectF(0, 0, 30, 30), 7, 7)
        for radius, color in ((10, "#2FB98A"), (6.5, "#F6C445"), (3, "#F2702F")):
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(15, 15), radius, radius)
        p.end()


# ----------------------------------------------------------------------- small widgets
def label(text: str = "", scale: float = 1.0, bold: bool = False, muted: bool = False) -> QLabel:
    """A plain-text label (SSIDs and errors are never markup)."""
    lb = QLabel(text)
    lb.setTextFormat(Qt.TextFormat.PlainText)
    font = QFont(lb.font())
    if scale != 1.0:
        font.setPointSizeF(font.pointSizeF() * scale)
    font.setBold(bold)
    lb.setFont(font)
    if muted:
        lb.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return lb


class TokenLabel(QLabel):
    """A plain-text label painted in a theme token (text, mute, good, ...), elided with "..."
    when it does not fit, so a long network name never widens the window. The full text is
    the label's text() and, when cut, its tooltip."""

    def __init__(
        self,
        text: str = "",
        token: str = "text",
        scale: float = 1.0,
        bold: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        font = QFont(self.font())
        if scale != 1.0:
            font.setPointSizeF(font.pointSizeF() * scale)
        font.setBold(bold)
        self.setFont(font)
        self.token = token

    def set_token(self, token: str) -> None:
        if token != self.token:
            self.token = token
            self.update()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.refresh_tip()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.refresh_tip()

    def elided_text(self) -> str:
        return QFontMetrics(self.font()).elidedText(
            self.text(), Qt.TextElideMode.ElideRight, self.contentsRect().width()
        )

    def refresh_tip(self) -> None:
        """The full text as a tooltip while it is cut with "..." (shown literally)."""
        tip = theme.tooltip_text(self.text()) if self.elided_text() != self.text() else ""
        if self.toolTip() != tip:
            self.setToolTip(tip)

    def minimumSizeHint(self) -> QSize:
        return QSize(16, super().minimumSizeHint().height())

    def paintEvent(self, _event: object) -> None:
        t = theme.tokens_for(self.palette())
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(t.color(self.token))
        rect = self.contentsRect()
        flags = int(self.alignment() | Qt.AlignmentFlag.AlignVCenter)
        p.drawText(rect, flags, self.elided_text())
        p.end()
        self.refresh_tip()


class Surface(QFrame):
    """A rounded panel filled and outlined from tokens (fill "card", "soft" ...). With
    rule_below it is a flat strip with a line along its bottom edge instead."""

    def __init__(
        self,
        fill: str = "card",
        border: str | None = "line",
        radius: float = 10.0,
        rule_below: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.fill, self.border, self.radius, self.rule_below = fill, border, radius, rule_below

    def paintEvent(self, _event: object) -> None:
        t = theme.tokens_for(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.rule_below:
            p.fillRect(self.rect(), t.color(self.fill))
            p.fillRect(0, self.height() - 1, self.width(), 1, t.color(self.border or "line"))
        else:
            p.setPen(QPen(t.color(self.border), 1) if self.border else Qt.PenStyle.NoPen)
            p.setBrush(t.color(self.fill))
            p.drawRoundedRect(
                QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.radius, self.radius
            )
        p.end()


class Rule(QFrame):
    """A one-pixel line in the line colour."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(1)

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), theme.tokens_for(self.palette()).color("line"))
        p.end()


# --------------------------------------------------------------------------- side menu
class NavButton(QAbstractButton):
    """One menu entry: icon and text on a rounded row, accent filled when it is the page
    shown, with a visible focus ring for the keyboard."""

    def __init__(self, text: str, icon: str, tip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_name = icon
        self.setText(text)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(text)
        self.setAccessibleDescription(tip)
        self.setToolTip(tip)
        self.setMouseTracking(True)

    compact = False  # icon only, in the header (set by the menu when the window is narrow)
    menu: SideMenu | None = None
    ring = False  # the keyboard focus ring is showing

    def focusInEvent(self, event: QFocusEvent) -> None:
        """The ring shows when the focus arrived by the keyboard (Tab, Shift+Tab, a shortcut),
        not when a window is merely activated or a mouse click chose the entry."""
        keyboard = (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.ring = event.reason() in keyboard
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self.ring = False
        super().focusOutEvent(event)

    def sizeHint(self) -> QSize:
        return (
            QSize(5 * GRID, 9 * GRID // 2)
            if self.compact
            else QSize(MENU_WIDTH - 3 * GRID, 5 * GRID)
        )

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint() if self.compact else QSize(14 * GRID, 5 * GRID)

    def paintEvent(self, _event: object) -> None:
        t = theme.tokens_for(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        on = self.isChecked()
        # In the header (compact) the entries sit on the card colour, not on the dark menu
        idle, hover = ("text", "soft") if self.compact else ("nav_text", "nav_hover")
        if on or self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(t.color("nav_active" if on else hover))
            p.drawRoundedRect(rect, 7, 7)
        fg = t.color("nav_active_text" if on else idle)
        left = rect.center().x() - 8.5 if self.compact else 12
        draw_icon(p, self.icon_name, QRectF(left, rect.center().y() - 8.5, 17, 17), fg)
        font = QFont(self.font())
        font.setBold(on)
        p.setFont(font)
        p.setPen(fg)
        if not self.compact:
            p.drawText(
                QRectF(39, 0, rect.width() - 47, rect.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self.text(),
            )
        if self.ring:
            p.setBrush(Qt.BrushStyle.NoBrush)
            ring = "accent" if self.compact and not on else "nav_active_text"
            p.setPen(QPen(t.color(ring), 2))
            p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
        p.end()

    def keyPressEvent(self, event) -> None:
        keys = {Qt.Key.Key_Up: -1, Qt.Key.Key_Left: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_Right: 1}
        step = keys.get(Qt.Key(event.key()))
        if step is not None and self.menu is not None:
            self.menu.move_focus(self, step)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


class SideMenu(QFrame):
    """The left menu. Arrow keys move between entries and open the page at once."""

    selected = Signal(int)

    def __init__(self, version: str, demo: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(MENU_WIDTH)
        self.setAccessibleName("Main menu")
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 18, 12, 18)
        col.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 8, 18)
        brand.setSpacing(10)
        self.brand = brand
        brand.addWidget(BrandMark())
        self.brand_name = TokenLabel("Wi-Fi Analyzer", "nav_active_text", 1.15, True)
        brand.addWidget(self.brand_name, 1)
        col.addLayout(brand)
        self.group = QButtonGroup(self)
        self.buttons: list[NavButton] = []
        for index, (_key, text, icon) in enumerate(PAGES):
            btn = NavButton(text, icon, f"{text} (Ctrl+{index + 1})", self)
            btn.menu = self
            self.group.addButton(btn, index)
            self.buttons.append(btn)
            col.addWidget(btn)
        self.col = col
        self.first_button_slot = col.indexOf(self.buttons[0])
        self.group.idClicked.connect(self.selected.emit)
        col.addStretch(1)
        self.foot = QWidget()
        foot = QVBoxLayout(self.foot)
        foot.setContentsMargins(12, 0, 12, 0)
        foot.setSpacing(2)
        self.demo = demo
        self.demo_label = TokenLabel("Demo data (synthetic)", "nav_mute", 0.9)
        self.demo_label.setVisible(demo)
        foot.addWidget(self.demo_label)
        foot.addWidget(TokenLabel(f"Version {version}", "nav_mute", 0.9))
        col.addWidget(self.foot)
        self.compact = False

    def set_compact(self, compact: bool, row: QHBoxLayout | None = None) -> None:
        """Narrow window: the menu hides and its entries move, icons only, into `row` (in the
        header), so the page keeps the whole width. Wide again: they move back. The names stay
        as tooltips and accessible names."""
        if compact == self.compact:
            return
        self.compact = compact
        for i, btn in enumerate(self.buttons):
            btn.compact = compact
            if compact and row is not None:
                self.col.removeWidget(btn)
                row.addWidget(btn)
            else:
                if row is not None:
                    row.removeWidget(btn)
                self.col.insertWidget(self.first_button_slot + i, btn)
            btn.updateGeometry()
            btn.update()
        self.setVisible(not compact)

    def set_current(self, index: int) -> None:
        self.buttons[index].setChecked(True)

    def move_focus(self, from_button: NavButton, step: int) -> None:
        i = self.buttons.index(from_button) + step
        if 0 <= i < len(self.buttons):
            self.buttons[i].setFocus(Qt.FocusReason.TabFocusReason)
            self.buttons[i].click()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), theme.tokens_for(self.palette()).color("nav_bg"))
        p.end()


# ---------------------------------------------------------------------- summary cards
class SummaryCards(QWidget):
    """The current connection: the network, signal, channel and the two link rates.

    Honest states: before the first reading every card says it is waiting, when Wi-Fi is not
    connected the cards say so (with the reason Windows gave), and when the reading failed
    they point at the message above. A rate is always labelled "Unit unverified".
    """

    # (key, caption, number format hint)
    CARDS = (
        ("signal", "Signal"),
        ("channel", "Channel"),
        ("rx", "Receive rate"),
        ("tx", "Transmit rate"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        first = Surface()
        first.setAccessibleName("Connected network")
        col = QVBoxLayout(first)
        col.setContentsMargins(16, 12, 16, 12)
        col.setSpacing(2)
        self.caption = TokenLabel("Connected to", "mute", 0.9)
        self.ssid = TokenLabel("Waiting for data", "text", 1.5, True)
        self.detail = TokenLabel("", "mute", 0.9)
        for w in (self.caption, self.ssid, self.detail):
            col.addWidget(w)
        grid.addWidget(first, 0, 0)
        grid.setColumnStretch(0, 2)
        self.captions: dict[str, TokenLabel] = {}
        self.values: dict[str, TokenLabel] = {}
        self.notes: dict[str, TokenLabel] = {}
        for i, (key, caption) in enumerate(self.CARDS, start=1):
            card = Surface()
            card.setAccessibleName(caption)
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 12, 16, 12)
            box.setSpacing(2)
            cap = TokenLabel(caption, "mute", 0.9)
            val = TokenLabel("-", "text", 1.6, True)
            note = TokenLabel("", "mute", 0.9)
            for w in (cap, val, note):
                box.addWidget(w)
            self.captions[key], self.values[key], self.notes[key] = cap, val, note
            grid.addWidget(card, 0, i)
            grid.setColumnStretch(i, 1)
        # The band is shown under the channel number
        self.values["band"] = self.notes["channel"]
        for key in ("rx", "tx"):
            tip = f"Link rate from Windows ({UNVERIFIED_RATE})"
            for w in (self.captions[key], self.values[key], self.notes[key]):
                w.setToolTip(tip)
        self.show_waiting()

    def _clear(self, note: str = "") -> None:
        for key, _caption in self.CARDS:
            self.values[key].setText("-")
            self.values[key].set_token("text")
            self.notes[key].setText(note)
        self._unverified()

    def _unverified(self) -> None:
        for key in ("rx", "tx"):
            self.notes[key].setText("Unit unverified")

    def show_waiting(self) -> None:
        self.ssid.setText("Waiting for data")
        self.detail.setText("No reading from Windows yet")
        self._clear()

    def show_unavailable(self) -> None:
        self.ssid.setText("No connection data")
        self.detail.setText("The reading failed. See the message above.")
        self._clear()

    def show_sample(self, s: ConnectionSample | None, band: str | None) -> None:
        if s is None:
            return
        if not s.connected:
            self.ssid.setText("Not connected")
            self.detail.setText(s.note or "No Wi-Fi connection right now")
            self._clear()
            return
        self.ssid.setText(display_name(s.ssid))
        self.detail.setText(f"Connected  |  {s.bssid or 'BSSID unknown'}")
        tone = theme.signal_tone(s.rssi_dbm)
        self.values["signal"].setText("-" if s.rssi_dbm is None else f"{s.rssi_dbm} dBm")
        self.values["signal"].set_token("text" if tone == "none" else tone)
        words = [] if tone == "none" else [theme.TONE_WORDS[tone]]
        if s.quality is not None:
            words.append(f"{s.quality}%")
        est = " (estimated)" if s.rssi_estimated else ""
        self.notes["signal"].setText(", ".join(words) + est)
        self.values["channel"].setText(_s(s.channel))
        self.notes["channel"].setText(band or "-")
        for key, kbps in (("rx", s.rx_kbps), ("tx", s.tx_kbps)):
            self.values[key].setText("-" if kbps is None else f"{kbps / 1000:.0f} Mbps")
        self._unverified()


# ------------------------------------------------------------------------ detail panel
class DetailPanel(Surface):
    """The selected radio: its name, address, signal and the facts the table has no room for."""

    ROWS = (
        ("channel", "Channel"),
        ("band", "Band"),
        ("width", "Width"),
        ("phy", "Standard"),
        ("util", "Channel use"),
        ("sta", "Clients"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setFixedWidth(30 * GRID)
        self.setAccessibleName("Selected radio")
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(10)
        col.addWidget(TokenLabel("SELECTED RADIO", "mute", 0.85, True))
        self.name = TokenLabel("", "text", 1.3, True)
        self.bssid = TokenLabel("", "mute", 0.9)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(self.name)
        names.addWidget(self.bssid)
        col.addLayout(names)
        self.box = Surface(fill="soft", border=None, radius=8)
        inner = QVBoxLayout(self.box)
        inner.setContentsMargins(12, 10, 12, 10)
        inner.setSpacing(0)
        inner.addWidget(TokenLabel("Signal", "mute", 0.9))
        self.signal = TokenLabel("", "text", 1.9, True)
        self.word = TokenLabel("", "text", 0.9, True)
        inner.addWidget(self.signal)
        inner.addWidget(self.word)
        col.addWidget(self.box)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self.fields: dict[str, TokenLabel] = {}
        self.field_captions: list[TokenLabel] = []
        for row, (key, caption) in enumerate(self.ROWS):
            cap = TokenLabel(caption, "mute")
            val = TokenLabel("", "text")
            val.setAlignment(Qt.AlignmentFlag.AlignRight)
            grid.addWidget(cap, row, 0)
            grid.addWidget(val, row, 1)
            self.fields[key] = val
            self.field_captions.append(cap)
        grid.setColumnStretch(0, 1)
        grid.setColumnMinimumWidth(1, 90)
        col.addLayout(grid)
        self.empty = TokenLabel("Select a network in the table to see its details.", "mute")
        self.empty.setWordWrap(True)
        self.empty.setMinimumHeight(5 * GRID)
        col.addWidget(self.empty)
        col.addStretch(1)
        self.show_record(None)

    def show_missing(self) -> None:
        """The chosen radio is not in the latest scan."""
        self.show_record(None)
        self.empty.setText("The selected network was not in the latest scan.")

    def show_record(self, rec: parse.BssRecord | None) -> None:
        self.empty.setText("Select a network in the table to see its details.")
        have = rec is not None
        self.empty.setVisible(not have)
        self.box.setVisible(have)
        self.name.setVisible(have)
        self.bssid.setVisible(have)
        for w in (*self.fields.values(), *self.field_captions):
            w.setVisible(have)
        if rec is None:
            self.name.setText("")
            self.bssid.setText("")
            return
        tone = theme.signal_tone(rec.rssi_dbm)
        self.name.setText(display_name(rec.ssid))
        self.bssid.setText(rec.bssid)
        token = "mute" if tone == "none" else tone  # unknown: no colour of a level
        self.signal.setText("-" if rec.rssi_dbm is None else f"{rec.rssi_dbm} dBm")
        self.signal.set_token(token)
        self.word.setText("Unknown" if tone == "none" else theme.TONE_WORDS[tone])
        self.word.set_token(token)
        util = rec.utilisation_pct
        values = {
            "channel": _s(rec.channel),
            "band": rec.band,
            "width": f"{rec.width_label} MHz" if str(rec.width_label).isdigit() else "-",
            "phy": rec.phy_type,
            "util": "-" if util is None else f"{util:g} %",
            "sta": _s(rec.station_count),
        }
        for key, text in values.items():
            self.fields[key].setText(text)


def make_chip(text: str, tip: str, on_click: Callable[[], None]) -> QPushButton:
    """A pill-shaped, checkable button (the band filters)."""
    btn = QPushButton(text)
    btn.setCheckable(True)
    btn.setProperty("chip", True)
    btn.setAccessibleName(tip)
    btn.setToolTip(tip)
    btn.clicked.connect(lambda _checked=False: on_click())
    return btn
