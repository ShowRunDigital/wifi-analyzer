"""The look of the program: named colour tokens, the palettes and the stylesheet built from
them. Qt only; no QApplication is needed to import it.

Every colour the window uses is a field of Tokens (LIGHT or DARK). The palettes, the
stylesheet and the custom-painted widgets all read those fields, so a colour is changed in one
place. Graphs read their colors from a palette through colors(), so they repaint correctly when
Windows switches between light and dark. The series colors are the validated categorical
palette from the dataviz reference (light and dark steps of the same eight hues).
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLabel,
    QProxyStyle,
    QStyle,
    QStyleOption,
    QWidget,
)

_SERIES_LIGHT = (
    "#257de0",
    "#f47230",
    "#00b894",
    "#f2a600",
    "#ee7fac",
    "#008a17",
    "#6a4ce2",
    "#ec4647",
)
_SERIES_DARK = (
    "#338ced",
    "#e76624",
    "#00a888",
    "#d28e05",
    "#e24d8b",
    "#0aac23",
    "#9887ef",
    "#eb6263",
)
# Status colors are fixed and always shown next to a number or label, never alone.
GOOD = QColor("#0aac23")
WARNING = QColor("#fbb315")
CRITICAL = QColor("#dc3c3d")


@dataclass(frozen=True)
class Colors:
    dark: bool
    surface: QColor
    text: QColor
    muted: QColor
    grid: QColor
    axis: QColor
    series: tuple[QColor, ...]
    line: QColor  # the signal line
    roam: QColor
    accent: QColor


def tooltip_text(text: str) -> str:
    """Tooltip markup that displays `text` exactly as given.

    Qt shows a tooltip as rich text when it looks like markup, so text from the air (an SSID
    such as "<h1>x</h1>") must be escaped. The span makes the result rich text every time, so
    even text that Qt would not detect as markup (an entity such as "&amp;") is shown as is.
    """
    escaped = html.escape(text, quote=True).replace("\n", "<br>")
    return f"<span style='white-space:pre-wrap'>{escaped}</span>"


def mix(a: QColor, b: QColor, t: float) -> QColor:
    """a at weight t, b at weight 1 - t."""
    return QColor(
        round(a.red() * t + b.red() * (1 - t)),
        round(a.green() * t + b.green() * (1 - t)),
        round(a.blue() * t + b.blue() * (1 - t)),
    )


def _linear(channel: int) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(c: QColor) -> float:
    return 0.2126 * _linear(c.red()) + 0.7152 * _linear(c.green()) + 0.0722 * _linear(c.blue())


def contrast_ratio(a: QColor, b: QColor) -> float:
    """WCAG contrast ratio of two colours (1 to 21)."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


MIN_TEXT_CONTRAST = 4.5


def muted_color(palette: QPalette) -> QColor:
    """Secondary text: the text colour faded toward the window colour, but never so far that
    it drops under 4.5:1 against the window (so it reads in light and in dark)."""
    window = palette.color(QPalette.ColorRole.Window)
    text = palette.color(QPalette.ColorRole.Text)
    for step in range(62, 101, 2):
        c = mix(text, window, step / 100)
        if contrast_ratio(c, window) >= MIN_TEXT_CONTRAST:
            return c
    return text


class MutedLabel(QLabel):
    """Plain-text secondary label. Unlike a disabled label (whose colour can be 1.6:1) its
    colour is derived from the palette with a contrast floor, and is redone when the
    palette changes (light and dark)."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._apply()

    def _apply(self) -> None:
        want = muted_color(self.palette())
        if self.palette().color(QPalette.ColorRole.WindowText) != want:
            pal = self.palette()
            pal.setColor(QPalette.ColorRole.WindowText, want)
            self.setPalette(pal)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self._apply()
        super().changeEvent(event)


def is_dark(palette: QPalette) -> bool:
    return (
        palette.color(QPalette.ColorRole.Window).lightness()
        < palette.color(QPalette.ColorRole.WindowText).lightness()
    )


def colors(palette: QPalette) -> Colors:
    dark = is_dark(palette)
    surface = palette.color(QPalette.ColorRole.Base)
    text = palette.color(QPalette.ColorRole.Text)
    series = tuple(QColor(c) for c in (_SERIES_DARK if dark else _SERIES_LIGHT))
    return Colors(
        dark=dark,
        surface=surface,
        text=text,
        muted=mix(text, surface, 0.62),
        grid=mix(text, surface, 0.12),
        axis=mix(text, surface, 0.45),
        series=series,
        line=series[0],
        roam=series[7],
        accent=palette.color(QPalette.ColorRole.Highlight),
    )


def signal_color(rssi_dbm: int | None) -> QColor:
    """Status color for a signal level. Always paired with the dBm number."""
    if rssi_dbm is None:
        return QColor(Qt.GlobalColor.gray)
    if rssi_dbm >= -67:
        return GOOD
    if rssi_dbm >= -75:
        return WARNING
    return CRITICAL


def signal_level(rssi_dbm: int | None) -> int:
    """0 to 4 bars."""
    if rssi_dbm is None:
        return 0
    for level, floor in ((4, -55), (3, -65), (2, -72), (1, -82)):
        if rssi_dbm >= floor:
            return level
    return 0


# ----------------------------------------------------------------------------- tokens
@dataclass(frozen=True)
class Tokens:
    """One theme: every colour the window uses, by name (hex strings)."""

    name: str
    bg: str  # window background
    card: str  # panels, cards, inputs
    line: str  # hairlines and borders
    text: str
    mute: str  # secondary text
    soft: str  # quiet fill: table header, detail box, disabled controls
    accent: str  # primary buttons, focus, selected menu item of a page
    accent_hover: str
    onaccent: str  # text on accent
    sel: str  # selected row
    good: str
    fair: str
    weak: str
    track: str  # the empty part of a signal bar
    warn: str  # the stripe of the warning banner
    warn_bg: str
    nav_bg: str  # the side menu (dark in both themes)
    nav_text: str
    nav_mute: str
    nav_hover: str
    nav_active: str
    nav_active_text: str

    def color(self, token: str) -> QColor:
        return QColor(getattr(self, token))


LIGHT = Tokens(
    name="light",
    bg="#F4F6F9",
    card="#FFFFFF",
    line="#DFE5EC",
    text="#131A24",
    mute="#525E6D",
    soft="#EEF2F7",
    accent="#1D5BC7",
    accent_hover="#174CA6",
    onaccent="#FFFFFF",
    sel="#E8F0FE",
    good="#137A43",
    fair="#8A5A00",
    weak="#B42318",
    track="#E4E9F0",
    warn="#C98A00",
    warn_bg="#FFF4D6",
    nav_bg="#101828",
    nav_text="#C9D2E0",
    nav_mute="#9AA8BD",
    nav_hover="#1B2638",
    nav_active="#1D5BC7",
    nav_active_text="#FFFFFF",
)
DARK = Tokens(
    name="dark",
    bg="#0D121A",
    card="#151C27",
    line="#283244",
    text="#E8EDF5",
    mute="#9DAABC",
    soft="#1C2533",
    accent="#6EA2FF",
    accent_hover="#8AB4FF",
    onaccent="#0B1220",
    sel="#1B2A47",
    good="#4CC38A",
    fair="#E5B454",
    weak="#FF8A80",
    track="#283244",
    warn="#E5B454",
    warn_bg="#33290F",
    nav_bg="#101828",
    nav_text="#C9D2E0",
    nav_mute="#9AA8BD",
    nav_hover="#1B2638",
    nav_active="#1D5BC7",
    nav_active_text="#FFFFFF",
)

# Every (text colour, background) pair of tokens that text is drawn in. The tests hold each
# one to MIN_TEXT_CONTRAST in both themes, so adding a pair here is how new text is vetted.
TEXT_PAIRS: tuple[tuple[str, str], ...] = (
    ("text", "bg"),
    ("text", "card"),
    ("text", "soft"),
    ("text", "sel"),
    ("mute", "bg"),
    ("mute", "card"),
    ("mute", "soft"),
    ("mute", "sel"),
    ("good", "card"),
    ("good", "soft"),
    ("fair", "card"),
    ("fair", "soft"),
    ("weak", "card"),
    ("weak", "soft"),
    ("accent", "bg"),
    ("accent", "card"),
    ("onaccent", "accent"),
    ("onaccent", "accent_hover"),
    ("text", "warn_bg"),
    ("nav_text", "nav_bg"),
    ("nav_text", "nav_hover"),
    ("nav_mute", "nav_bg"),
    ("nav_active_text", "nav_bg"),
    ("nav_active_text", "nav_active"),
)


def tokens_for(palette: QPalette) -> Tokens:
    """The tokens that go with a palette: dark ones when the palette is dark."""
    return DARK if is_dark(palette) else LIGHT


def token_contrast(t: Tokens, fg: str, bg: str) -> float:
    return contrast_ratio(t.color(fg), t.color(bg))


def signal_tone(rssi_dbm: int | None) -> str:
    """ "good", "fair" or "weak" by the same thresholds as signal_color, "none" if unknown."""
    if rssi_dbm is None:
        return "none"
    if rssi_dbm >= -67:
        return "good"
    if rssi_dbm >= -75:
        return "fair"
    return "weak"


TONE_WORDS = {"good": "Good", "fair": "Fair", "weak": "Weak", "none": "No signal"}


def palette_for(t: Tokens) -> QPalette:
    p = QPalette()
    role = QPalette.ColorRole
    window, text = QColor(t.bg), QColor(t.text)
    for r, c in (
        (role.Window, t.bg),
        (role.Base, t.card),
        (role.AlternateBase, t.soft),
        (role.WindowText, t.text),
        (role.Text, t.text),
        (role.ButtonText, t.text),
        (role.Button, t.card),
        (role.PlaceholderText, t.mute),
        (role.ToolTipBase, t.card),
        (role.ToolTipText, t.text),
        (role.Link, t.accent),
        (role.Highlight, t.accent),
        (role.HighlightedText, t.onaccent),
        (role.Mid, mix(text, window, 0.25).name()),
    ):
        p.setColor(r, QColor(c))
    # Disabled controls: without these the style reuses the enabled text colours, so a
    # disabled button looks enabled in the dark palette.
    faded = mix(text, window, 0.4)
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, r, faded)
    return p


def light_palette() -> QPalette:
    return palette_for(LIGHT)


def dark_palette() -> QPalette:
    return palette_for(DARK)


# ------------------------------------------------------------------------- stylesheet
def stylesheet(t: Tokens) -> str:
    """The application stylesheet: buttons, inputs, tables, tabs, tooltips from the tokens.

    Check boxes, radio buttons and focus rings are drawn by ThemeStyle (no image files).
    """
    return f"""
QToolTip {{ background: {t.card}; color: {t.text}; border: 1px solid {t.line};
    padding: 4px 6px; }}
QPushButton {{ background: {t.card}; color: {t.text}; border: 1px solid {t.line};
    border-radius: 7px; padding: 0 8px; min-height: 28px; }}
QPushButton:hover {{ background: {t.soft}; }}
QPushButton:pressed {{ background: {t.sel}; }}
QPushButton:disabled {{ background: {t.soft}; color: {t.mute}; }}
QPushButton:focus {{ border: 2px solid {t.accent}; padding: 0 7px; }}
QPushButton:checked {{ background: {t.accent}; color: {t.onaccent}; border-color: {t.accent}; }}
QPushButton:checked:hover {{ background: {t.accent_hover}; }}
QPushButton:checked:focus {{ border: 2px solid {t.text}; }}
QPushButton[primary="true"] {{ background: {t.accent}; color: {t.onaccent};
    border: 1px solid {t.accent}; font-weight: 600; padding: 0 18px; min-height: 32px; }}
QPushButton[primary="true"]:hover {{ background: {t.accent_hover}; }}
QPushButton[primary="true"]:disabled {{ background: {t.soft}; color: {t.mute};
    border-color: {t.line}; }}
QPushButton[primary="true"]:focus {{ border: 2px solid {t.text}; padding: 0 17px; }}
QPushButton[chip="true"] {{ border-radius: 14px; font-weight: 600; padding: 0 14px; }}
QPushButton[chip="true"]:focus {{ padding: 0 13px; }}
QLineEdit[frame="true"], QPlainTextEdit, QTextEdit, QListWidget {{ background: {t.card};
    color: {t.text}; border: 1px solid {t.line}; border-radius: 7px; padding: 0 8px;
    selection-background-color: {t.accent}; selection-color: {t.onaccent}; }}
QLineEdit[frame="true"] {{ min-height: 28px; padding: 0 10px; }}
QLineEdit[frame="true"]:focus, QPlainTextEdit:focus, QTextEdit:focus, QListWidget:focus
    {{ border: 1px solid {t.accent}; }}
QLineEdit[frame="true"]:disabled {{ background: {t.soft}; color: {t.mute}; }}
QTableView, QTableWidget {{ background: {t.card}; alternate-background-color: {t.soft};
    color: {t.text}; border: 1px solid {t.line}; gridline-color: {t.line};
    selection-background-color: {t.sel}; selection-color: {t.text}; }}
QTabWidget::pane {{ border: 1px solid {t.line}; border-radius: 6px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {t.mute}; padding: 7px 14px;
    border: 0; border-bottom: 2px solid transparent; margin-right: 4px; }}
QTabBar::tab:hover {{ color: {t.text}; }}
QTabBar::tab:selected {{ color: {t.text}; font-weight: 600; border-bottom: 2px solid {t.accent}; }}
QTabBar:focus::tab:selected {{ background: {t.sel}; }}
QTableView#networkTable {{ border: 0; }}
QCheckBox, QRadioButton {{ spacing: 6px; }}
"""


class ThemeStyle(QProxyStyle):
    """Fusion with the program's check boxes, radio buttons and focus ring drawn from tokens.

    Drawn in code so no image files are needed. The colours come from the option's palette,
    so a widget given a palette of its own (as the tests do) is drawn with that theme.
    """

    BASE = "fusion"

    def __init__(self) -> None:
        super().__init__(self.BASE)

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        pe = QStyle.PrimitiveElement
        if element in (pe.PE_IndicatorCheckBox, pe.PE_IndicatorRadioButton):
            self._indicator(element == pe.PE_IndicatorRadioButton, option, painter)
        elif element == pe.PE_FrameFocusRect and not isinstance(widget, QAbstractItemView):
            t = tokens_for(option.palette)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(t.accent), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(option.rect).adjusted(1, 1, -1, -1), 4, 4)
            painter.restore()
        else:
            super().drawPrimitive(element, option, painter, widget)

    @staticmethod
    def _indicator(radio: bool, option: QStyleOption, painter: QPainter) -> None:
        t = tokens_for(option.palette)
        sf = QStyle.StateFlag
        on = bool(option.state & sf.State_On)
        partial = bool(option.state & sf.State_NoChange)
        enabled = bool(option.state & sf.State_Enabled)
        hot = bool(option.state & sf.State_MouseOver)
        lit = (on or partial) and enabled
        box = QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5)
        side = min(box.width(), box.height())
        box = QRectF(box.center().x() - side / 2, box.center().y() - side / 2, side, side)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge = t.accent if lit or hot else t.mute  # disabled ones keep the shape, quietly
        fill = t.accent if lit else (t.card if enabled else t.soft)
        painter.setPen(QPen(QColor(edge if enabled else t.mute), 1.5))
        painter.setBrush(QColor(fill))
        if radio:
            painter.drawEllipse(box)
        else:
            painter.drawRoundedRect(box, 2.5, 2.5)
        mark = QColor(t.onaccent if lit else (t.text if enabled else t.mute))
        painter.setPen(QPen(mark, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        c, w = box.center(), box.width()
        if radio and on:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(mark)
            painter.drawEllipse(c, w * 0.18, w * 0.18)
        elif not radio and partial:
            painter.drawLine(c.x() - w * 0.22, c.y(), c.x() + w * 0.22, c.y())
        elif not radio and on:
            painter.setPen(
                QPen(
                    mark,
                    2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawPolyline(
                [
                    c + QPointF(-w * 0.22, 0.02 * w),
                    c + QPointF(-w * 0.05, 0.2 * w),
                    c + QPointF(w * 0.24, -0.18 * w),
                ]
            )
        painter.restore()


# ------------------------------------------------------------------------- installing
INSTALLED_PROPERTY = "wifi_analyzer_theme"


def install(app: QApplication, dark: bool) -> None:
    """Make light or dark the look of the whole program (palette and stylesheet)."""
    t = DARK if dark else LIGHT
    if not installed(app):  # the style is set once; with a stylesheet app.style() is a wrapper
        app.setStyle(ThemeStyle())
    app.setPalette(palette_for(t))
    app.setStyleSheet(stylesheet(t))
    app.setProperty(INSTALLED_PROPERTY, t.name)


def installed(app: QApplication) -> bool:
    return app.property(INSTALLED_PROPERTY) is not None


def system_is_dark(app: QApplication) -> bool:
    """Whether Windows (or the platform) is in dark mode right now."""
    scheme = app.styleHints().colorScheme()
    if scheme != Qt.ColorScheme.Unknown:
        return scheme == Qt.ColorScheme.Dark
    return is_dark(app.style().standardPalette())


def style_name(app: QApplication) -> str:
    """The Qt style in use ("fusion" under the program's own ThemeStyle)."""
    return ThemeStyle.BASE if installed(app) else app.style().name()
