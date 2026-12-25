"""The floor-plan canvas, heatmap painting and legend. Qt only; the maths is in heatmap.py.

The map is always painted on 'paper': a floor-plan image is drawn as it is (plans are light),
and a blank grid follows the window's light or dark scheme. The heat colours are four bands of
the dataviz reference's single-hue blue ramp (see heatmap.BAND_HEX_*), split at the pass level
so there is a visible step there; the ramp is reversed on dark paper so weak is the darker
band and strong the lighter one. The legend swatches use the same compositing as the map
(ramp colour at HEAT_ALPHA over the paper). Colour is never the only cue: areas below the
pass level carry a diagonal hatch, unpainted areas stay paper-coloured with a dashed key, and
each measured point is a ring whose fill repeats its own band (hollow when the layer is not
heard there). Nothing is painted farther than the radius from a point: the picture is clipped
to the circles around the points.

A measured point is never shown better than it measured (see heatmap.py): its cell shows the
worst value it holds, the grid is drawn cell by cell with no smoothing (so a failing cell is
never blended with a passing neighbour), and the rings are drawn best first, worst last, so
where rings overlap the worse one is on top.
"""

from __future__ import annotations

import math
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QWidget

from . import heatmap as hm
from . import survey_model as sm
from .labels import Box
from .survey_aps import ApPosition
from .survey_compare import Comparison
from .viewport import Viewport

if TYPE_CHECKING:
    from .survey_plan_view import PlanState

# A hook that paints on the map: (painter, viewport, style, size, mark_scale).
Overlay = Callable[[QPainter, Viewport, "SceneStyle", QSize, float], None]


def _spv() -> ModuleType:
    """survey_plan_view, imported late because it imports this module."""
    from . import survey_plan_view

    return survey_plan_view


def _scv() -> ModuleType:
    """survey_compare_view, imported late because it imports this module."""
    from . import survey_compare_view

    return survey_compare_view


MIN_VIEW_HEIGHT = 120  # px; the least the map view asks of the layout
VIEW_FIRST = 230  # px the map is given before the legend gets more than LEGEND_MIN_SHOWN
LEGEND_MIN_SHOWN = 44  # px of the legend that always show (it scrolls when the window is short)
LEGEND_HEIGHT = 90  # px; an exported picture adds EXPORT_KEY_HEIGHT for the AP diamonds
EXPORT_KEY_HEIGHT = 20
HIT_RADIUS_PX = 9.0
HIT_WALL_PX = 6.0  # how near the pointer must be to a wall to read its loss
HIT_AP_PX = 12.0  # how near the pointer must be to an AP marker to read its details
HALO = 1.2  # px (times mark scale) of paper colour round a label
BAR_CORNERS = ("bl", "br", "tr", "tl")  # where the scale bar goes, first choice first
BAR_MAX_PX = 140  # the longest the bar itself is drawn, before mark scaling
CLICK_SLOP_PX = 5.0
_INK_LIGHT, _INK_DARK = QColor("#191919"), QColor("#efefef")
_PAPER_LIGHT, _PAPER_DARK = QColor(hm.PAPER_LIGHT), QColor(hm.PAPER_DARK)


def band_fill(band: int, dark_paper: bool) -> QColor:
    """The ramp colour of a band (drawn at HEAT_ALPHA over the paper)."""
    return QColor((hm.BAND_HEX_DARK if dark_paper else hm.BAND_HEX_LIGHT)[band])


def band_shown(band: int, dark_paper: bool) -> QColor:
    """The opaque colour a band looks like on paper (for markers and legend text contrast)."""
    return QColor(*hm.band_rgb(band, dark_paper))


def _fade(nearest: float, radius: float) -> float:
    """1 near a measured point, falling to MIN_FADE at the radius (the edge of what is painted)."""
    start = radius * (1 - hm.FADE_FRACTION)
    if nearest <= start:
        return 1.0
    return max(hm.MIN_FADE, (radius - nearest) / (radius - start))


def heat_images(
    grid: hm.HeatGrid, spec: hm.LayerSpec, dark_paper: bool
) -> tuple[QImage, QImage | None]:
    """(colour image, failing-area mask or None), one pixel per grid cell."""
    fills = [band_fill(i, dark_paper) for i in range(hm.N_BANDS)]
    n = grid.cols * grid.rows
    color = bytearray(4 * n)
    mask = bytearray(4 * n)
    any_fail = False
    for i, v in enumerate(grid.values):
        if v is None:
            continue
        a = _fade(grid.nearest_px[i] or 0.0, grid.radius_px)
        band = hm.band_index(spec, v)
        c = fills[band]
        alpha = round(255 * hm.HEAT_ALPHA * a)
        k = 4 * i
        color[k : k + 4] = bytes(
            (c.blue() * alpha // 255, c.green() * alpha // 255, c.red() * alpha // 255, alpha)
        )
        if hm.band_failing(spec, band):
            any_fail = True
            m = round(255 * a)
            mask[k : k + 4] = bytes((m, m, m, m))
    fmt = QImage.Format.Format_ARGB32_Premultiplied
    img = QImage(bytes(color), grid.cols, grid.rows, 4 * grid.cols, fmt)
    fail = None
    if any_fail:
        fail = QImage(bytes(mask), grid.cols, grid.rows, 4 * grid.cols, fmt).copy()
    return img.copy(), fail


def _hatch_tile(ink: QColor) -> QImage:
    tile = QImage(10, 10, QImage.Format.Format_ARGB32_Premultiplied)
    tile.fill(Qt.GlobalColor.transparent)
    p = QPainter(tile)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(ink)
    c.setAlpha(210)
    p.setPen(QPen(c, 1.6))
    p.drawLine(QPointF(-1, 11), QPointF(11, -1))
    p.drawLine(QPointF(4, 14), QPointF(14, 4))
    p.drawLine(QPointF(-4, 6), QPointF(6, -4))
    p.end()
    return tile


MASK_MAX_SIDE = 4096  # the coverage mask is at most this many pixels on its longer side


def coverage_mask(survey: sm.Survey) -> QImage | None:
    """A picture of the union of the circles (the survey's radius) around the points, covering
    the whole plan (stretched over it). Painting is masked by it, so no colour can extend past
    the radius, whatever the cell size. It is built once and cached by the view: painting
    through a mask is fast, while clipping to thousands of circles on every paint was not.
    The mask is at plan resolution (up to MASK_MAX_SIDE), so its edge is within a pixel or
    two of the true circle."""
    ppm = survey.scale.px_per_m
    if not ppm or not survey.points:
        return None
    w, h = survey.plan.width, survey.plan.height
    f = min(1.0, MASK_MAX_SIDE / max(w, h))
    mask = QImage(
        max(round(w * f), 1), max(round(h * f), 1), QImage.Format.Format_ARGB32_Premultiplied
    )
    mask.fill(Qt.GlobalColor.transparent)
    p = QPainter(mask)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(f, f)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255))
    r = survey.radius_m * ppm
    for pt in survey.points:
        p.drawEllipse(QPointF(pt.x, pt.y), r, r)
    p.end()
    return mask.convertToFormat(QImage.Format.Format_Alpha8)  # keeps the alpha channel


class SceneStyle:
    """Colours for one painting of the map."""

    def __init__(self, dark_paper: bool, surface: QColor, muted: QColor, accent: QColor) -> None:
        self.dark_paper = dark_paper
        self.paper = _PAPER_DARK if dark_paper else _PAPER_LIGHT
        self.ink = _INK_DARK if dark_paper else _INK_LIGHT
        self.paper_ink = self.ink  # ink that is drawn on the paper (hatch); ink may become text
        self.grid = QColor(self.ink)
        self.grid.setAlpha(34)
        self.surface = surface
        self.muted = muted
        self.accent = accent
        # Screen rectangles that labels must keep clear of (set by paint_scene before the
        # overlays are painted: the scale bar and the measured points).
        self.avoid: list[QRectF] = []


def masked_layer(
    vp: Viewport,
    plan: QRectF,
    extent: QRectF,
    image: QImage,
    coverage: QImage | None,
    size: QSize,
) -> QImage:
    """One grid picture in screen space, kept only inside the radius circles. The grid image
    is scaled WITHOUT smoothing: every screen pixel shows exactly one cell, so a cell is never
    blended with a neighbour. Only the radius mask (an alpha edge, no colour) is smoothed."""
    layer = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(Qt.GlobalColor.transparent)
    lp = QPainter(layer)
    lp.translate(vp.ox, vp.oy)
    lp.scale(vp.zoom, vp.zoom)
    lp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    lp.setClipRect(plan)
    lp.drawImage(extent, image)
    if coverage is not None:
        lp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        lp.drawImage(plan, coverage)
    lp.end()
    return layer


def heat_layers(
    vp: Viewport,
    plan: QRectF,
    grid: hm.HeatGrid,
    heat: tuple[QImage, QImage | None],
    coverage: QImage | None,
    size: QSize,
) -> tuple[QImage, QImage | None]:
    """The colour image and the failing-area mask in screen space, each kept only inside the
    radius circles (see masked_layer)."""
    extent = QRectF(0, 0, grid.cols * grid.cell_px, grid.rows * grid.cell_px)
    colour = masked_layer(vp, plan, extent, heat[0], coverage, size)
    fail = None if heat[1] is None else masked_layer(vp, plan, extent, heat[1], coverage, size)
    return colour, fail


def _ring_order(spec: hm.LayerSpec, values: list[float], n: int) -> list[int]:
    """Point indices in painting order: best value first, worst last, so where rings overlap
    the worse one is on top and a strong ring never hides a dead point. Points whose value is
    not known yet keep their order."""
    if len(values) < n:
        return list(range(n))
    sign = 1.0 if hm.higher_is_better(spec) else -1.0
    # a point with nothing measured on an active layer (NaN) is painted first, under the rest
    return sorted(
        range(n), key=lambda i: (-sign * values[i] if not math.isnan(values[i]) else -math.inf, i)
    )


def nice_length(max_metres: float) -> float:
    """The largest 1-2-5 length not above max_metres."""
    if max_metres <= 0:
        return 1.0
    mag = 10 ** math.floor(math.log10(max_metres))
    for m in (5, 2, 1):
        if m * mag <= max_metres:
            return m * mag
    return mag


def paint_scene(
    p: QPainter,
    vp: Viewport,
    survey: sm.Survey,
    plan_image: QImage | None,
    heat: tuple[QImage, QImage | None] | None,
    grid: hm.HeatGrid | None,
    spec: hm.LayerSpec,
    values: list[float],
    style: SceneStyle,
    size: QSize,
    selected: int | None = None,
    pending: tuple[float, float] | None = None,
    scale_marks: list[tuple[float, float]] | None = None,
    coverage: QImage | None = None,
    numbers: bool = False,
    mark_scale: float = 1.0,
    scale_bar: bool = True,
    under: Overlay | None = None,
    over: Overlay | None = None,
    rings: bool = True,
    avoid_points: list[tuple[float, float]] | None = None,
    bar_corners: tuple[str, ...] = BAR_CORNERS,
) -> None:
    """Paint the plan, the heat and the rings. With `numbers` each ring carries its point
    number (1 is the first point measured), the number a report's findings refer to.
    `mark_scale` enlarges rings, numbers and the scale bar for a picture that will be shown
    smaller than it is drawn. `under` is painted on the plan where the heat goes (instead of
    it, for a difference map) and `over` on top of the rings (AP positions); `rings=False`
    leaves the rings and numbers to them. `avoid_points` (plan pixels; default the survey's
    points) are the measured points the scale bar and the labels keep clear of."""
    ms = mark_scale
    plan = QRectF(0, 0, survey.plan.width, survey.plan.height)
    p.save()
    p.translate(vp.ox, vp.oy)
    p.scale(vp.zoom, vp.zoom)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if plan_image is not None:
        p.drawImage(plan, plan_image)
    else:
        p.fillRect(plan, style.paper)
        ppm = survey.scale.px_per_m
        if ppm:
            step = ppm  # 1 m lines, or 5 m lines when zoomed out
            while step * vp.zoom < 14:
                step *= 5
            p.setPen(QPen(style.grid, 0))
            x = 0.0
            while x <= survey.plan.width:
                p.drawLine(QPointF(x, 0), QPointF(x, survey.plan.height))
                x += step
            y = 0.0
            while y <= survey.plan.height:
                p.drawLine(QPointF(0, y), QPointF(survey.plan.width, y))
                y += step
    p.setPen(QPen(style.muted, 0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(plan)
    p.restore()

    bar = None
    if scale_bar:
        pts = avoid_points if avoid_points is not None else [(q.x, q.y) for q in survey.points]
        bar = scale_bar_layout(survey, vp, size, ms, p.font(), pts, bar_corners)
    style.avoid = point_boxes(vp, survey.points if rings else [], ms, numbers and rings)
    if bar is not None:
        style.avoid.append(QRectF(bar.box.x, bar.box.y, bar.box.w, bar.box.h))
    if under is not None:
        under(p, vp, style, size, ms)
    if heat is not None and grid is not None:
        if coverage is None:
            coverage = coverage_mask(survey)
        colour, fail = heat_layers(vp, plan, grid, heat, coverage, size)
        p.drawImage(0, 0, colour)
        if fail is not None:
            # The hatch is kept only where the failing-area mask has alpha.
            hatch = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
            hatch.fill(Qt.GlobalColor.transparent)
            hp = QPainter(hatch)
            hp.fillRect(hatch.rect(), QBrush(_hatch_tile(style.paper_ink)))
            hp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            hp.drawImage(0, 0, fail)
            hp.end()
            p.drawImage(0, 0, hatch)

    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for i in _ring_order(spec, values, len(survey.points) if rings else 0):
        pt = survey.points[i]
        sx, sy = vp.to_screen(pt.x, pt.y)
        known = i < len(values)  # not yet while a big heatmap is being calculated
        # hollow: not heard (a passive dBm layer) or nothing measured here (an active layer)
        hollow = known and (
            math.isnan(values[i])
            or (spec.kind in hm.NOT_HEARD_KINDS and values[i] <= sm.NOT_HEARD_DBM)
        )
        fill = (
            style.paper
            if hollow or not known
            else band_shown(hm.band_index(spec, values[i]), style.dark_paper)
        )
        if i == selected:
            p.setPen(QPen(style.accent, 3 * ms))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(sx, sy), 9 * ms, 9 * ms)
        pen_style = Qt.PenStyle.DashLine if hollow else Qt.PenStyle.SolidLine
        p.setPen(QPen(style.ink, 1.5 * ms, pen_style))
        p.setBrush(fill)
        p.drawEllipse(QPointF(sx, sy), 5 * ms, 5 * ms)
    if numbers and rings:
        _paint_numbers(p, vp, survey, style, ms)
    if over is not None:
        over(p, vp, style, size, ms)
    for n, (mx, my) in enumerate(scale_marks or []):
        sx, sy = vp.to_screen(mx, my)
        p.setPen(QPen(style.accent, 2))
        p.drawLine(QPointF(sx - 7, sy), QPointF(sx + 7, sy))
        p.drawLine(QPointF(sx, sy - 7), QPointF(sx, sy + 7))
        p.drawText(QPointF(sx + 9, sy - 6), str(n + 1))
    if len(scale_marks or []) == 2:
        a, b = (vp.to_screen(*m) for m in scale_marks or [])
        p.setPen(QPen(style.accent, 1.5, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(*a), QPointF(*b))
    if pending is not None:
        sx, sy = vp.to_screen(*pending)
        p.setPen(QPen(style.accent, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(sx, sy), 11, 11)
        p.drawEllipse(QPointF(sx, sy), 5, 5)
    if bar is not None:
        _paint_scale_bar(p, bar, style, ms)


def _segment_distance(x: float, y: float, w: sm.Wall) -> float:
    """Distance from (x, y) to the wall's line segment, in plan pixels."""
    dx, dy = w.x2 - w.x1, w.y2 - w.y1
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((x - w.x1) * dx + (y - w.y1) * dy) / n))
    return math.hypot(x - (w.x1 + t * dx), y - (w.y1 + t * dy))


def point_boxes(vp: Viewport, points: list, ms: float, numbers: bool) -> list[QRectF]:
    """The screen rectangle each measured point takes: its ring and, with numbers, the digits
    beside it (see _paint_numbers)."""
    out = []
    for n, pt in enumerate(points, start=1):
        sx, sy = vp.to_screen(pt.x, pt.y)
        r = 6.5 * ms
        box = QRectF(sx - r, sy - r, 2 * r, 2 * r)
        if numbers:
            w = (len(str(n)) * 7 + 2) * ms
            box = box.united(QRectF(sx + 7 * ms, sy - 17 * ms, w, 14 * ms))
        out.append(box)
    return out


def _paint_numbers(
    p: QPainter, vp: Viewport, survey: sm.Survey, style: SceneStyle, ms: float
) -> None:
    """Each point's number beside its ring, with a paper-coloured halo so it reads on any
    colour. Drawn as plain text."""
    p.save()
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    halo = 1.2 * ms
    for n, pt in enumerate(survey.points, start=1):
        sx, sy = vp.to_screen(pt.x, pt.y)
        at = QPointF(sx + 7 * ms, sy - 6 * ms)
        p.setPen(style.paper)
        for dx, dy in ((-halo, 0), (halo, 0), (0, -halo), (0, halo)):
            p.drawText(at + QPointF(dx, dy), str(n))
        p.setPen(style.ink)
        p.drawText(at, str(n))
    p.restore()


@dataclass(frozen=True)
class ScaleBar:
    box: Box
    px: float  # length of the bar
    label: str


def scale_bar_size(survey: sm.Survey, ms: float, font: QFont) -> tuple[float, float] | None:
    """The most room the scale bar's box can take (width, height), or None with no scale. Used
    to leave room for it when the map is fitted to the window."""
    if not survey.scale.px_per_m:
        return None
    f = QFont(font)
    if ms != 1.0:
        f.setPixelSize(max(round(12 * ms), 6))
    fm = QFontMetrics(f)
    pad = 8 * ms
    wide = max(BAR_MAX_PX * ms, fm.horizontalAdvance(f"500 {survey.scale.unit}"))
    return wide + 2 * pad, fm.height() + 2 * pad


def scale_bar_layout(
    survey: sm.Survey,
    vp: Viewport,
    size: QSize,
    ms: float,
    font: QFont,
    points: list[tuple[float, float]],
    corners: tuple[str, ...] = BAR_CORNERS,
) -> ScaleBar | None:
    """Where the scale bar goes: the first corner of the map (bottom left first) where its box
    covers no measured point, else the corner that covers the fewest."""
    ppm = survey.scale.px_per_m
    if not ppm:
        return None
    f = QFont(font)
    if ms != 1.0:
        f.setPixelSize(max(round(12 * ms), 6))
    unit_px = ppm * vp.zoom * (sm.M_PER_FT if survey.scale.unit == sm.UNIT_FT else 1.0)
    length = nice_length(BAR_MAX_PX * ms / unit_px)  # in the user's unit
    px = length * unit_px
    label = f"{length:g} {survey.scale.unit}"
    fm = QFontMetrics(f)
    pad = 8 * ms
    w = max(px, fm.horizontalAdvance(label)) + 2 * pad
    h = fm.height() + 2 * pad
    edge = 12 * ms
    spots = {
        "bl": (pad, size.height() - edge - h),
        "br": (size.width() - pad - w, size.height() - edge - h),
        "tr": (size.width() - pad - w, edge),
        "tl": (pad, edge),
    }
    shown = [vp.to_screen(x, y) for x, y in points]
    best: Box | None = None
    best_hits = 0
    for corner in corners:
        box = Box(*spots[corner], w, h)
        hits = sum(
            1 for sx, sy in shown if box.inflated(5 * ms).overlaps(Box(sx - 1, sy - 1, 2, 2))
        )
        if best is None or hits < best_hits:
            best, best_hits = box, hits
        if hits == 0:
            break
    assert best is not None
    return ScaleBar(best, px, label)


def _paint_scale_bar(p: QPainter, bar: ScaleBar, style: SceneStyle, ms: float = 1.0) -> None:
    p.save()
    if ms != 1.0:
        font = p.font()
        font.setPixelSize(max(round(12 * ms), 6))
        p.setFont(font)
    pad = 8 * ms
    box = QRectF(bar.box.x, bar.box.y, bar.box.w, bar.box.h)
    bg = QColor(style.paper)
    bg.setAlpha(210)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(box, 3 * ms, 3 * ms)
    p.setPen(QPen(style.ink, 2 * ms))
    y = box.bottom() - 7 * ms
    tick = 4 * ms
    px = bar.px
    p.drawLine(QPointF(box.left() + pad, y), QPointF(box.left() + pad + px, y))
    p.drawLine(QPointF(box.left() + pad, y - tick), QPointF(box.left() + pad, y + tick))
    p.drawLine(QPointF(box.left() + pad + px, y - tick), QPointF(box.left() + pad + px, y + tick))
    p.drawText(QPointF(box.left() + pad, y - 8 * ms), bar.label)
    p.restore()


def paint_legend(
    p: QPainter, rect: QRectF, spec: hm.LayerSpec, survey: sm.Survey, style: SceneStyle
) -> None:
    """Colour scale with units, the hatch key and the not-painted key."""
    info = hm.LAYERS[spec.kind]
    unit = hm.legend(spec)[2]
    fm = QFontMetrics(p.font())
    x0, y0 = rect.left() + 8, rect.top() + 6
    p.setPen(style.ink)
    title = f"{info.title} ({unit})"
    if spec.kind == hm.NETWORK:
        title = f"{info.title}: {spec.key} ({unit})"
    elif spec.kind == hm.AP:
        title = f"{info.title}: {spec.key} ({unit})"
    elif spec.kind in (hm.AP_COUNT, hm.OVERLAP):
        title += f", level {spec.level_dbm} dBm"
    elif spec.kind == hm.STICKY:
        title += f", flagged from {spec.gap_db:g} dB"
    p.drawText(QPointF(x0, y0 + fm.ascent()), title)

    # One swatch per band, composited exactly like the map: paper, then the ramp colour at
    # HEAT_ALPHA, then the hatch for the bands below the pass level.
    sw_w, sw_h = 88.0, 14.0
    top = y0 + fm.height() + 6
    for i, label in enumerate(hm.band_labels(spec)):
        box = QRectF(x0 + i * sw_w, top, sw_w - 4, sw_h)
        p.fillRect(box, style.paper)
        c = band_fill(i, style.dark_paper)
        c.setAlphaF(hm.HEAT_ALPHA)
        p.fillRect(box, c)
        if hm.band_failing(spec, i):
            p.fillRect(box, QBrush(_hatch_tile(style.paper_ink)))
        p.setPen(QPen(style.muted, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(box)
        p.setPen(style.ink)
        p.drawText(QPointF(box.left(), box.bottom() + 4 + fm.ascent()), label)
    p.drawText(
        QPointF(x0, top + sw_h + 4 + fm.height() + 6 + fm.ascent()),
        hm.cell_rule(spec) + "; cells are not blended",
    )

    kx = x0 + hm.N_BANDS * sw_w + 24
    ky = y0 + 2
    p.setPen(style.ink)
    if info.signal or spec.kind == hm.STICKY:
        sw = QRectF(kx, ky, 22, 14)
        p.fillRect(sw, style.paper)
        p.fillRect(sw, QBrush(_hatch_tile(style.paper_ink)))
        p.setPen(QPen(style.muted, 1))
        p.drawRect(sw)
        p.setPen(style.ink)
        key = (
            f"Hatched: stayed on a weaker AP, {spec.gap_db:g} dB or more"
            if spec.kind == hm.STICKY
            else f"Hatched: below the pass level, {spec.level_dbm} dBm"
        )
        p.drawText(QPointF(kx + 30, ky + fm.ascent()), key)
    ky += fm.height() + 6
    sw = QRectF(kx, ky, 22, 14)
    p.fillRect(sw, style.surface)  # unpainted: nothing on it, so it is the legend's own ground
    p.setPen(QPen(style.muted, 1, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(sw)
    p.setPen(style.ink)
    radius = survey.scale.format_length(survey.radius_m)
    p.drawText(QPointF(kx + 30, ky + fm.ascent()), f"Not painted: no measurement within {radius}")
    ky += fm.height() + 6
    p.drawText(
        QPointF(kx, ky + fm.ascent()),
        "Rings are measured points; hollow means "
        + ("nothing measured there" if spec.kind in hm.ACTIVE_KINDS else "not heard there"),
    )


def render_map_image(
    survey: sm.Survey,
    plan_image: QImage | None,
    grid: hm.HeatGrid | None,
    spec: hm.LayerSpec,
    values: list[float],
    width_px: int,
    coverage: QImage | None = None,
    numbers: bool = True,
    scale_bar: bool = False,
) -> QImage:
    """One layer's map on white paper, `width_px` wide, with the point numbers. For reports:
    rings and numbers are enlarged to stay readable when the picture is printed smaller.
    The legend is not part of it, and by default neither is the scale bar (it could hide a
    measured point; the report draws its own beside the picture)."""
    f = width_px / survey.plan.width
    w, h = max(width_px, 1), max(round(survey.plan.height * f), 1)
    img = QImage(w, h, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    heat = heat_images(grid, spec, False) if grid is not None else None
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, 0.0
    p = QPainter(img)
    paint_scene(
        p, vp, survey, plan_image, heat, grid, spec, values, style, QSize(w, h),
        coverage=coverage, numbers=numbers, mark_scale=max(1.0, w / 700), scale_bar=scale_bar,
    )  # fmt: skip
    p.end()
    return img


class SurveyView(QWidget):
    """The floor plan with the heatmap on it. Click, drag to pan, wheel to zoom."""

    resized = Signal()  # the view's size changed (the legend shares the column's height)
    plan_clicked = Signal(float, float)  # plan pixels
    point_clicked = Signal(int)
    hovered = Signal(object)  # (x, y) in plan pixels, or None
    ap_moved = Signal(int, float, float)  # planning: a virtual AP was dragged here (plan pixels)
    plan_cancel = Signal()  # planning: Escape was pressed
    working_changed = Signal(bool)  # a heatmap is being calculated off the UI thread
    failed = Signal(str)  # a calculation off the UI thread failed; the text is safe to show

    def __init__(self, survey: sm.Survey, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.survey = survey
        self.vp = Viewport()
        self.spec = hm.LayerSpec(hm.STRONGEST, level_dbm=survey.level_dbm)
        self.plan_image: QImage | None = None
        self._plan_png: bytes | None = None
        self.grid: hm.HeatGrid | None = None
        self._heat: tuple[QImage, QImage | None] | None = None
        self.values: list[float] = []
        self.working = False
        self._gen = 0  # bumped by every refresh; older results are dropped
        self._results: queue.Queue[tuple] = queue.Queue()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(50)
        self._poll_timer.timeout.connect(self.poll)
        self._cov_key: tuple | None = None
        self._cov_img: QImage | None = None
        self.selected: int | None = None
        self.pending: tuple[float, float] | None = None
        self.scale_marks: list[tuple[float, float]] = []
        self.mode = "measure"
        self.show_numbers = False  # draw each point's number (the findings refer to them)
        self.comparison: Comparison | None = None  # the difference maps (survey_compare)
        self.diff_kind: str | None = None  # showing that difference layer instead of the heat
        self.ap_marks: list[ApPosition] = []  # estimated and hand-placed AP positions
        self.show_aps = True
        self.plan: PlanState | None = None  # planning mode (survey_plan_view); None: measuring
        self._drag_ap: int | None = None
        self._diff_key: tuple | None = None
        self._diff_cache: tuple | None = None  # (images, coverage) for _diff_key
        self._press: QPointF | None = None
        self._last: QPointF | None = None
        self._panning = False
        self._auto_fit = True  # keep the whole plan in view on resize until the user moves it
        # Short enough that the view and the legend both fit at the smallest window: with a
        # taller minimum the layout let the legend cover the bottom of the map (#30).
        self.setMinimumSize(320, MIN_VIEW_HEIGHT)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoFillBackground(False)
        self.setAccessibleName("Floor plan and heatmap")
        self.set_mode("measure")

    # --------------------------------------------------------------------- state
    def set_survey(self, survey: sm.Survey) -> None:
        self.survey = survey
        self.selected = None
        self.pending = None
        self.scale_marks = []
        self._load_plan_image()
        self.fit()
        self.refresh()

    def _load_plan_image(self) -> None:
        png = self.survey.plan.png
        if png is None:
            self.plan_image, self._plan_png = None, None
        elif png is not self._plan_png:
            img = QImage.fromData(png, "PNG")
            self.plan_image = None if img.isNull() else img
            self._plan_png = png

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.setCursor(
            Qt.CursorShape.CrossCursor
            if mode in ("measure", "scale", "place_ap")
            or (mode == "plan" and self.plan is not None and self.plan.tool != "select")
            else Qt.CursorShape.ArrowCursor
        )

    def dark_paper(self) -> bool:
        return self.plan_image is None and self.survey.plan.png is None and self._scheme_dark()

    def _scheme_dark(self) -> bool:
        pal = self.palette()
        return (
            pal.color(QPalette.ColorRole.Window).lightness()
            < pal.color(QPalette.ColorRole.WindowText).lightness()
        )

    def set_spec(self, spec: hm.LayerSpec) -> None:
        self.spec = spec
        self.refresh()

    def refresh(self) -> None:
        """Recompute the heatmap and repaint. Small surveys are computed here; a big one (see
        heatmap.estimate_work) is computed on a worker thread, with a visible working state.
        Either way the result is exact: no point is merged, thinned or skipped."""
        self._gen += 1
        gen = self._gen
        s = self.survey
        ppm = s.scale.px_per_m
        self._set_working(False)
        if self.plan is not None:  # planning shows a prediction, never the measured heat
            self.values, self.grid, self._heat = [], None, None
            self.update()
            return
        if self.diff_kind is not None:  # the difference map replaces the heat: nothing to compute
            self.values, self.grid, self._heat = [], None, None
            self.update()
            return
        if not (ppm and s.points):
            self.values = [hm.point_value(self.spec, p) for p in s.points]
            self.grid, self._heat = None, None
            self.update()
            return
        points, spec, radius = list(s.points), self.spec, s.radius_m
        w, h = s.plan.width, s.plan.height
        if hm.estimate_work(w, h, len(points), radius * ppm) <= hm.SYNC_WORK:
            self.values = [hm.point_value(spec, p) for p in points]
            self.grid = hm.compute_grid(w, h, ppm, points, spec, radius)
            self._heat = heat_images(self.grid, spec, self.dark_paper())
            self.update()
            return
        self.grid, self._heat, self.values = None, None, []
        self._set_working(True)
        snapshot = sm.Survey(s.plan, s.scale, points, s.level_dbm, radius)  # frozen copy
        threading.Thread(target=self._compute, args=(gen, snapshot, spec), daemon=True).start()
        self._poll_timer.start()
        self.update()

    def grid_expected(self) -> bool:
        """True if refresh() builds a heatmap grid for what is on show: it needs a scale and at
        least one point, and the difference map and planning mode have none. A layer with no
        data or a filter that matches nothing still gets a grid (of cells that are not heard)."""
        s = self.survey
        if self.plan is not None:  # planning shows a prediction, never a measured grid
            return False
        return self.diff_kind is None and bool(s.scale.px_per_m) and bool(s.points)

    def refresh_now(self) -> None:
        """Like refresh() but always on this thread (for exports); may take a while."""
        self.cancel_compute()
        s, spec = self.survey, self.spec
        ppm = s.scale.px_per_m
        if self.diff_kind is not None or self.plan is not None:
            self.update()
            return
        self.values = [hm.point_value(spec, p) for p in s.points]
        if ppm and s.points:
            self.grid = hm.compute_grid(
                s.plan.width, s.plan.height, ppm, s.points, spec, s.radius_m
            )
            self._heat = heat_images(self.grid, spec, self.dark_paper())
        else:
            self.grid, self._heat = None, None
        self.update()

    def _compute(self, gen: int, snap: sm.Survey, spec: hm.LayerSpec) -> None:
        ppm = snap.scale.px_per_m or 1.0
        try:
            values = [hm.point_value(spec, p) for p in snap.points]
            grid = hm.compute_grid(
                snap.plan.width,
                snap.plan.height,
                ppm,
                snap.points,
                spec,
                snap.radius_m,
                cancel=lambda: gen != self._gen,
            )
            mask = coverage_mask(snap)  # also slow for thousands of points: do it here too
            self._results.put((gen, spec, values, grid, (self._cov_key_for(snap), mask)))
        except hm.Cancelled:
            pass
        except Exception as exc:  # the worker must report back; show the type only
            why = f"The heatmap could not be calculated ({type(exc).__name__})."
            self._results.put((gen, spec, None, None, None, why))

    def poll(self) -> None:
        """Take a finished calculation from the worker (a timer calls this; tests may too)."""
        while True:
            try:
                gen, spec, values, grid, cover, *error = self._results.get_nowait()
            except queue.Empty:
                break
            if gen != self._gen:
                continue
            self.values = values or []
            self.grid = grid
            if cover is not None:
                self._cov_key, self._cov_img = cover
            self._heat = heat_images(grid, spec, self.dark_paper()) if grid is not None else None
            self._set_working(False)
            self.update()
            if error:
                self.failed.emit(error[0])
        if not self.working:
            self._poll_timer.stop()

    def cancel_compute(self) -> None:
        """Stop any calculation in progress (the worker notices at its next row)."""
        self._gen += 1
        self._set_working(False)
        self._poll_timer.stop()

    def _set_working(self, working: bool) -> None:
        if working != self.working:
            self.working = working
            self.working_changed.emit(working)

    @staticmethod
    def _cov_key_for(s: sm.Survey) -> tuple:
        ppm = s.scale.px_per_m or 0.0
        return (s.radius_m * ppm, s.plan.width, s.plan.height, tuple((p.x, p.y) for p in s.points))

    def _coverage(self) -> QImage | None:
        """The radius mask, cached until the points, radius, scale or plan size change."""
        s = self.survey
        key = self._cov_key_for(s)
        if key != self._cov_key:
            self._cov_img = coverage_mask(s)
            self._cov_key = key
        return self._cov_img

    def style_now(self) -> SceneStyle:
        pal = self.palette()
        text, base = pal.color(QPalette.ColorRole.Text), pal.color(QPalette.ColorRole.Base)
        muted = QColor(
            round(text.red() * 0.5 + base.red() * 0.5),
            round(text.green() * 0.5 + base.green() * 0.5),
            round(text.blue() * 0.5 + base.blue() * 0.5),
        )
        return SceneStyle(self.dark_paper(), base, muted, pal.color(QPalette.ColorRole.Highlight))

    def detail_at(self, x: float, y: float) -> str:
        """The full words of an AP label under a plan position (the map writes only a short
        label), or an empty string."""
        reach = HIT_AP_PX / self.vp.zoom
        if self.plan is not None:
            found = [
                (math.hypot(ap.x - x, ap.y - y), _spv().ap_detail(i, ap))
                for i, ap in enumerate(self.survey.virtual_aps)
            ]
            table = dict(self.survey.wall_losses)
            for n, w in enumerate(self.survey.walls):
                d = _segment_distance(x, y, w) * self.vp.zoom
                if d <= HIT_WALL_PX:
                    loss = _spv().pr.wall_db(w, table)
                    found.append(
                        (d * 1.5 / self.vp.zoom, f"Wall {n + 1}: {w.material}, {loss:g} dB")
                    )
            for ring in _spv().error_rings(self.survey, self.plan.shown_walk):
                found.append(
                    (math.hypot(ring.x - x, ring.y - y) * 1.5, _spv().ring_detail(ring))
                )  # an AP marker wins where it sits on a ring
        else:
            found = [(math.hypot(m.x - x, m.y - y), _scv().mark_label(m)) for m in self._marks()]
        found = [f for f in found if f[0] <= reach]
        return min(found)[1] if found else ""

    def value_text_at(self, x: float, y: float) -> str:
        """What the layer is at a plan position, in words (for the hover readout). Where an
        AP, wall or ring label sits on the position too, its full words follow the value, so
        neither hides the other."""
        detail = "" if self.working else self.detail_at(x, y)
        base = self._layer_text_at(x, y)
        if detail and base:
            return f"{base}; {detail}"
        return detail or base

    def _layer_text_at(self, x: float, y: float) -> str:
        if self.plan is not None:
            return _spv().hover_text(self.plan, self.survey, x, y)
        if self.diff_kind is not None:
            if self.comparison is None:
                return "the comparison is being calculated..."
            return self.comparison.diffs[self.diff_kind].text_at(x, y)
        if self.working:
            return "calculating the heatmap..."
        if self.grid is None:
            return ""
        text = hm.format_value(self.spec, self.grid.value_at(x, y))
        i = self.grid.index_at(x, y)
        n = 0 if i is None else self.grid.held.get(i, 0)
        if n > 1:
            text += f" (the worst of {n} measured points in this cell)"
        return text

    # ------------------------------------------------------------------- viewport
    def fit(self) -> None:
        self.fit_viewport(self.vp, self.width(), self.height())
        self._auto_fit = True
        self.update()

    def fit_viewport(self, vp: Viewport, width: int, height: int) -> None:
        """Fit the whole plan into a view of this size, leaving a strip above it for the
        PREDICTION banner and one below it for the scale bar when they would otherwise
        cover the plan (beside a plan that is narrower than the view they need no strip)."""
        s = self.survey
        pw, ph = s.plan.width, s.plan.height
        font = self.font()
        banner = None
        if self.plan is not None:  # the banner and, beside it, the note that labels are hidden
            spv = _spv()
            banner = spv.banner_box(font, 1.0).united(
                spv.hidden_note_box(font, 1.0, spv.HIDDEN_WORST, width)
            )
        bar = scale_bar_size(s, 1.0, font)
        # The biggest fit that clears the banner and the bar: a strip is only given up where
        # the plan, fitted without it, would cover one of them.
        size = QSize(width, height)
        tops = (8.0, banner.bottom() + 8) if banner is not None else (8.0,)
        bottoms = (8.0, 12 + bar[1] + 4) if bar is not None else (8.0,)
        best: tuple[float, float, float] | None = None
        for top in tops:
            for bottom in bottoms:
                vp.fit(pw, ph, width, height, top=top, bottom=bottom)
                rect = QRectF(vp.ox, vp.oy, pw * vp.zoom, ph * vp.zoom)
                clear = banner is None or not rect.intersects(banner.adjusted(-4, -4, 4, 4))
                if bar is not None and clear:
                    lay = scale_bar_layout(s, vp, size, 1.0, font, [], ("bl",))
                    assert lay is not None
                    box = QRectF(lay.box.x, lay.box.y, lay.box.w, lay.box.h)
                    clear = not rect.intersects(box.adjusted(-4, -4, 4, 4))
                if clear and (best is None or vp.zoom > best[0]):
                    best = (vp.zoom, top, bottom)
        top, bottom = (best[1], best[2]) if best is not None else (tops[-1], bottoms[-1])
        vp.fit(pw, ph, width, height, top=top, bottom=bottom)

    def resizeEvent(self, event: object) -> None:
        if self._auto_fit:
            self.fit()
        self.resized.emit()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and self._auto_fit:
            self.fit()  # the banner, note and scale bar are measured in this font

    def sizeHint(self) -> QSize:
        return QSize(720, 420)

    # --------------------------------------------------------------------- paint
    def set_diff(self, kind: str | None, refresh: bool = True) -> None:
        """Show a difference layer (survey_compare.DIFF_KINDS) instead of the heat, or None.
        Measuring is off while a difference shows (a click would change one of the walks)."""
        self.diff_kind = kind
        if kind is None and self.mode == "diff":
            self.set_mode("measure")
        elif kind is not None and self.mode in ("measure", "diff"):
            self.set_mode("diff")
        if refresh:
            self.refresh()
        else:
            self.update()

    def set_comparison(self, comparison: Comparison | None) -> None:
        self.comparison = comparison
        self._diff_key = None
        self.update()

    def set_ap_marks(self, marks: list[ApPosition]) -> None:
        self.ap_marks = list(marks)
        self.update()

    def set_plan(self, state: PlanState | None) -> None:
        """Enter planning mode with this state, or leave it (None). A prediction replaces the
        measured heat on the map; the two are never painted together."""
        self.plan = state
        self._drag_ap = None
        self.set_mode("plan" if state is not None else "measure")
        self.refresh()

    def _marks(self) -> list[ApPosition]:
        if self.plan is not None:  # the measured AP estimates are not part of a prediction
            return []
        return self.ap_marks if self.show_aps else []

    def _diff_layers(self, dark: bool) -> tuple[tuple, QImage | None] | None:
        """The difference images and radius mask of the comparison and layer on show."""
        cmp, kind = self.comparison, self.diff_kind
        if cmp is None or kind is None:
            return None
        key = (id(cmp), kind, dark)
        if key != self._diff_key:
            self._diff_cache = (
                _scv().diff_images(cmp.diffs[kind], dark),
                coverage_mask(cmp.coverage_survey()),
            )
            self._diff_key = key
        assert self._diff_cache is not None
        return self._diff_cache

    def overlays(self, dark: bool) -> tuple[Overlay | None, Overlay | None, bool]:
        """(under, over, rings): what is painted for the layer on show besides the plan."""
        if self.plan is not None:
            return _spv().plan_overlays(self.plan, self.survey, dark)
        marks = self._marks()
        if self.diff_kind is None:
            return None, (_scv().ap_over(marks) if marks else None), True
        cmp = self.comparison
        layers = self._diff_layers(dark)
        under = None
        if cmp is not None and layers is not None:
            under = _scv().diff_under(cmp, self.diff_kind, layers[0], layers[1])

        def over(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, ms: float) -> None:
            if cmp is not None:
                _scv().paint_walk_points(p, vp, cmp, style, ms)
            if marks:
                _scv().paint_ap_marks(p, vp, style, marks, ms, size)

        return under, over, False

    def paint_legend_now(
        self, p: QPainter, rect: QRectF, style: SceneStyle, ap_key: bool = False
    ) -> None:
        """The legend of what is on show (the map, or the difference). `ap_key` adds the line
        about AP diamonds (an exported picture has no side panel to say it)."""
        if self.plan is not None:
            s = self.survey
            _spv().paint_prediction_legend(
                p, rect, self.plan.layer, s, style, self.plan.prediction, len(s.walls),
                len(s.virtual_aps),
                bool(_spv().error_rings(s, self.plan.shown_walk)),
            )  # fmt: skip
        elif self.diff_kind is not None and self.comparison is not None:
            _scv().paint_diff_legend(p, rect, self.comparison, self.diff_kind, style)
        elif self.diff_kind is not None:
            p.setPen(style.ink)
            p.drawText(QPointF(rect.left() + 8, rect.top() + 6 + p.fontMetrics().ascent()),
                       "The comparison is being calculated...")  # fmt: skip
        else:
            paint_legend(p, rect, self.spec, self.survey, style)
        if ap_key and self._marks():
            _scv().paint_ap_key(p, rect, style)

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        style = self.style_now()
        p.fillRect(self.rect(), style.surface)
        under, over, rings = self.overlays(style.dark_paper)
        paint_scene(
            p,
            self.vp,
            self.survey,
            self.plan_image,
            self._heat,
            self.grid,
            self.spec,
            self.values,
            style,
            self.size(),
            self.selected,
            self.pending,
            self.scale_marks,
            self._coverage() if self.grid is not None else None,
            self.show_numbers and rings,
            under=under,
            over=over,
            rings=rings,
            avoid_points=self._avoid_points(),
            bar_corners=BAR_CORNERS[:-1] if self.plan is not None else BAR_CORNERS,
        )
        if self.working:
            self._paint_working(p, style)
        if self.hasFocus():
            p.setPen(QPen(style.accent, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
        p.end()

    def _avoid_points(self) -> list[tuple[float, float]]:
        """Every measured point on show, in plan pixels (a comparison shows both walks)."""
        pts = [(q.x, q.y) for q in self.survey.points]
        if self.diff_kind is not None and self.comparison is not None:
            pts += [(q.x, q.y) for q in self.comparison.before.points]
        return pts

    def _paint_working(self, p: QPainter, style: SceneStyle) -> None:
        text = f"Calculating the heatmap for {len(self.survey.points)} points..."
        fm = QFontMetrics(p.font())
        box = QRectF(12, 12, fm.horizontalAdvance(text) + 24, fm.height() + 16)
        p.setPen(QPen(style.muted, 1))
        p.setBrush(style.surface)
        p.drawRoundedRect(box, 4, 4)
        p.setPen(style.ink)
        p.drawText(QPointF(box.left() + 12, box.top() + 8 + fm.ascent()), text)

    # -------------------------------------------------------------------- events
    def _plan_pos(self, pos: QPointF) -> tuple[float, float]:
        return self.vp.to_plan(pos.x(), pos.y())

    def _hit(self, pos: QPointF) -> int | None:
        best, best_d = None, HIT_RADIUS_PX
        for i, pt in enumerate(self.survey.points):
            sx, sy = self.vp.to_screen(pt.x, pt.y)
            d = math.hypot(sx - pos.x(), sy - pos.y())
            if d <= best_d:
                best, best_d = i, d
        return best

    def _hit_virtual_ap(self, pos: QPointF) -> int | None:
        """The virtual AP under the mouse, in planning mode with the select tool."""
        if self.plan is None or self.plan.tool != "select":
            return None
        best, best_d = None, 12.0
        for i, ap in enumerate(self.survey.virtual_aps):
            sx, sy = self.vp.to_screen(ap.x, ap.y)
            d = math.hypot(sx - pos.x(), sy - pos.y())
            if d <= best_d:
                best, best_d = i, d
        return best

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = self._last = event.position()
            self._panning = False
            self._drag_ap = self._hit_virtual_ap(event.position())
            self.setFocus()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (
                not self._panning
                and math.hypot(pos.x() - self._press.x(), pos.y() - self._press.y()) > CLICK_SLOP_PX
            ):
                self._panning = True
            if self._panning and self.plan is not None and self._drag_ap is not None:
                x, y = self._plan_pos(pos)
                s = self.survey
                self.plan.drag = (
                    self._drag_ap,
                    min(max(x, 0.0), float(s.plan.width)),
                    min(max(y, 0.0), float(s.plan.height)),
                )
                self.update()
            elif self._panning and self._last is not None:
                self.vp.pan(pos.x() - self._last.x(), pos.y() - self._last.y())
                self._auto_fit = False
                self.update()
            self._last = pos
        x, y = self._plan_pos(pos)
        inside = 0 <= x <= self.survey.plan.width and 0 <= y <= self.survey.plan.height
        self.setToolTip(self.detail_at(x, y) if inside else "")
        self.hovered.emit((x, y) if inside else None)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        was_pan, self._press, self._last = self._panning, None, None
        self._panning = False
        dragged, self._drag_ap = self._drag_ap, None
        if was_pan:
            if dragged is not None and self.plan is not None and self.plan.drag is not None:
                i, x, y = self.plan.drag
                self.plan.drag = None
                self.ap_moved.emit(i, x, y)
            return
        pos = event.position()
        hit = self._hit(pos) if self.mode == "measure" else None
        if hit is not None:
            self.point_clicked.emit(hit)
            return
        x, y = self._plan_pos(pos)
        if 0 <= x <= self.survey.plan.width and 0 <= y <= self.survey.plan.height:
            self.plan_clicked.emit(x, y)

    def leaveEvent(self, event: object) -> None:
        self.hovered.emit(None)

    def wheelEvent(self, event: QWheelEvent) -> None:
        steps = event.angleDelta().y() / 120
        if steps:
            pos = event.position()
            self.vp.zoom_at(pos.x(), pos.y(), 1.25**steps)
            self._auto_fit = False
            self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        cx, cy = self.width() / 2, self.height() / 2
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.vp.zoom_at(cx, cy, 1.25)
        elif key == Qt.Key.Key_Minus:
            self.vp.zoom_at(cx, cy, 0.8)
        elif key == Qt.Key.Key_0:
            self.fit()
        elif key == Qt.Key.Key_Escape and self.plan is not None:
            self.plan_cancel.emit()
            return
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 48
            self.vp.pan(
                {Qt.Key.Key_Left: step, Qt.Key.Key_Right: -step}.get(key, 0),
                {Qt.Key.Key_Up: step, Qt.Key.Key_Down: -step}.get(key, 0),
            )
        else:
            super().keyPressEvent(event)
            return
        self._auto_fit = self._auto_fit and key == Qt.Key.Key_0
        self.update()

    def zoom_by(self, factor: float) -> None:
        self.vp.zoom_at(self.width() / 2, self.height() / 2, factor)
        self._auto_fit = False
        self.update()

    # -------------------------------------------------------------------- export
    def render_export(self) -> QImage:
        """The heatmap as a picture on white paper, with the legend underneath."""
        s = self.survey
        if self.working:  # callers should wait (the Survey tab does); else finish it here
            self.refresh_now()
        if self.diff_kind is not None and self.comparison is None:
            raise ValueError("the comparison is not ready")
        longest = max(s.plan.width, s.plan.height)
        f = min(1.0, 2400 / longest)
        w, h = max(round(s.plan.width * f), 1), max(round(s.plan.height * f), 1)
        legend_h = LEGEND_HEIGHT + 6 + EXPORT_KEY_HEIGHT
        # a prediction's banner gets a strip of its own above the plan, so it covers nothing
        strip = round(_spv().banner_strip(self.font(), 1.0)) if self.plan is not None else 0
        img = QImage(max(w, 760), strip + h + legend_h, QImage.Format.Format_ARGB32_Premultiplied)
        style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
        img.fill(style.paper)
        grid, heat = self.grid, self._heat
        if heat is not None and self.dark_paper():  # re-colour for white paper
            heat = heat_images(grid, self.spec, False) if grid is not None else None
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = f, 0.0, float(strip)
        under, over, rings = self.overlays(False)
        p = QPainter(img)
        paint_scene(
            p, vp, s, self.plan_image, heat, grid, self.spec, self.values, style,
            QSize(w, strip + h),
            coverage=self._coverage() if grid is not None else None,
            under=under, over=over, rings=rings,
            avoid_points=self._avoid_points(),
            bar_corners=BAR_CORNERS[:-1] if self.plan is not None else BAR_CORNERS,
        )  # fmt: skip
        self.paint_legend_now(p, QRectF(0, strip + h, img.width(), legend_h), style, ap_key=True)
        p.end()
        return img


def legend_content_height(font: QFont) -> int:
    """The height the whole legend needs in this font (three text lines and a swatch row)."""
    return max(LEGEND_HEIGHT, 6 + 3 * QFontMetrics(font).height() + 14 + 4 + 6 + 6)


class LegendWidget(QScrollArea):
    """The legend under the map; it paints the same legend that is exported. The map has
    first call on the height: the legend takes what is left (all of it when the window is
    tall) and scrolls when that is less, so it never covers the map and none of its meaning
    is cut (#30)."""

    def __init__(self, view: SurveyView, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view = view
        self.canvas = _LegendCanvas(view)
        self.setWidget(self.canvas)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Heatmap legend")
        self._need = 0
        self._sync_content()
        view.resized.connect(self._later)

    def _sync_content(self) -> None:
        self._need = legend_content_height(self.font())
        self.canvas.setFixedHeight(self._need)
        self.setFixedHeight(self._need)

    def _later(self) -> None:
        """After the layout has placed both (while it is at it the legend's place is stale)."""
        QTimer.singleShot(0, self.balance)

    def balance(self) -> None:
        """Share the height of the map and legend column: the legend's height is what is
        left after the map has VIEW_FIRST, within LEGEND_MIN_SHOWN and the whole legend."""
        lay = self.parentWidget().layout() if self.parentWidget() is not None else None
        if lay is None or not self.isVisible():
            return
        total = self.geometry().bottom() + 1 - self.view.geometry().top()
        gap = max(self.geometry().top() - self.view.geometry().bottom() - 1, 0)
        want = max(min(total - gap - VIEW_FIRST, self._need), min(LEGEND_MIN_SHOWN, self._need))
        if want != self.height():
            self.setFixedHeight(want)

    def sizeHint(self) -> QSize:
        return QSize(320, self.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(120, self.height())

    def showEvent(self, event: QEvent) -> None:
        super().showEvent(event)
        self._later()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._sync_content()
            self._later()

    def update(self) -> None:  # the tab asks for a repaint after every change
        self.canvas.update()
        super().update()


class _LegendCanvas(QWidget):
    def __init__(self, view: SurveyView) -> None:
        super().__init__()
        self.view = view

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        style = self.view.style_now()
        p.fillRect(self.rect(), style.surface)
        text = self.palette().color(QPalette.ColorRole.Text)
        style.ink = text  # text colour; the hatch keeps paper_ink
        self.view.paint_legend_now(p, QRectF(self.rect()), style)
        p.end()
