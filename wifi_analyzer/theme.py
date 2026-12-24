"""Colors that follow the system palette. Qt only; no QApplication is needed to import it.

Graphs read their colors from a palette through colors(), so they repaint correctly when
Windows switches between light and dark. The series colors are the validated categorical
palette from the dataviz reference (light and dark steps of the same eight hues).
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QLabel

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


def light_palette() -> QPalette:
    return _palette(
        window="#f3f3f3",
        base="#ffffff",
        alt="#f7f7f7",
        text="#191919",
        button="#fbfbfb",
        placeholder="#6b6b6b",
        link="#0f6cbd",
        highlight="#0f6cbd",
    )


def dark_palette() -> QPalette:
    return _palette(
        window="#202020",
        base="#191919",
        alt="#232323",
        text="#efefef",
        button="#2d2d2d",
        placeholder="#a0a0a0",
        link="#60a8f0",
        highlight="#2f7fd1",
    )


def _palette(
    *,
    window: str,
    base: str,
    alt: str,
    text: str,
    button: str,
    placeholder: str,
    link: str,
    highlight: str,
) -> QPalette:
    p = QPalette()
    role = QPalette.ColorRole
    for r, c in (
        (role.Window, window),
        (role.Base, base),
        (role.AlternateBase, alt),
        (role.WindowText, text),
        (role.Text, text),
        (role.ButtonText, text),
        (role.Button, button),
        (role.PlaceholderText, placeholder),
        (role.ToolTipBase, base),
        (role.ToolTipText, text),
        (role.Link, link),
        (role.Highlight, highlight),
        (role.HighlightedText, "#ffffff"),
        (role.Mid, mix(QColor(text), QColor(window), 0.25).name()),
    ):
        p.setColor(r, QColor(c))
    # Disabled controls: without these the style reuses the enabled text colours, so a
    # disabled button looks enabled in the dark palette.
    faded = mix(QColor(text), QColor(window), 0.4)
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, r, faded)
    return p
