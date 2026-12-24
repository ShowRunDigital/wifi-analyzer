"""The floor-plan canvas, heatmap painting and legend. Qt only; the maths is in heatmap.py.

The map is always painted on 'paper': a floor-plan image is drawn as it is (plans are light),
and a blank grid follows the window's light or dark scheme. The heat colour scale is the
dataviz reference's single-hue blue sequential ramp (steps 100 to 700): light means weak in a
light scheme, and the ramp is reversed on dark paper so weak always recedes into the paper
and strong stands out. Colour is never the only cue: areas below the pass level carry a
diagonal hatch, unpainted areas stay paper-coloured with a dashed key, and each measured point
is a ring whose fill repeats its own value (hollow when the layer is not heard there).
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from . import heatmap as hm
from . import survey_model as sm
from .viewport import Viewport

# Blue sequential ramp, steps 100, 200 ... 700 (dataviz reference palette).
_BLUE_STEPS = ("#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e")
HEAT_ALPHA = 0.78
HIT_RADIUS_PX = 9.0
CLICK_SLOP_PX = 5.0
_INK_LIGHT, _INK_DARK = QColor("#191919"), QColor("#efefef")
_PAPER_LIGHT, _PAPER_DARK = QColor("#ffffff"), QColor("#191919")


def ramp_color(t: float, dark_paper: bool) -> QColor:
    """Colour for a position t in 0..1 along the scale (0 weak, 1 strong)."""
    steps = _BLUE_STEPS[::-1] if dark_paper else _BLUE_STEPS
    t = min(max(t, 0.0), 1.0) * (len(steps) - 1)
    i = min(int(t), len(steps) - 2)
    a, b, f = QColor(steps[i]), QColor(steps[i + 1]), t - i
    return QColor(
        round(a.red() + (b.red() - a.red()) * f),
        round(a.green() + (b.green() - a.green()) * f),
        round(a.blue() + (b.blue() - a.blue()) * f),
    )


def _fade(nearest: float, radius: float) -> float:
    """1 near a measured point, falling to 0.15 at the radius (the edge of what is painted)."""
    start = radius * (1 - hm.FADE_FRACTION)
    if nearest <= start:
        return 1.0
    return max(0.15, (radius - nearest) / (radius - start))


def heat_images(
    grid: hm.HeatGrid, spec: hm.LayerSpec, dark_paper: bool
) -> tuple[QImage, QImage | None]:
    """(colour image, failing-area mask or None), one pixel per grid cell."""
    lo, hi, _unit = hm.legend(spec)
    lut = [ramp_color(i / 255, dark_paper) for i in range(256)]
    n = grid.cols * grid.rows
    color = bytearray(4 * n)
    mask = bytearray(4 * n)
    any_fail = False
    for i, v in enumerate(grid.values):
        if v is None:
            continue
        a = _fade(grid.nearest_px[i] or 0.0, grid.radius_px)
        c = lut[round(min(max((v - lo) / (hi - lo), 0.0), 1.0) * 255)]
        alpha = round(255 * HEAT_ALPHA * a)
        k = 4 * i
        color[k : k + 4] = bytes(
            (c.blue() * alpha // 255, c.green() * alpha // 255, c.red() * alpha // 255, alpha)
        )
        if hm.failing(spec, v):
            any_fail = True
            m = round(255 * a)
            mask[k : k + 4] = bytes((m, m, m, m))
    img = QImage(
        bytes(color), grid.cols, grid.rows, 4 * grid.cols, QImage.Format.Format_ARGB32_Premultiplied
    )
    fail = None
    if any_fail:
        fail = QImage(
            bytes(mask),
            grid.cols,
            grid.rows,
            4 * grid.cols,
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        fail = fail.copy()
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


class SceneStyle:
    """Colours for one painting of the map."""

    def __init__(self, dark_paper: bool, surface: QColor, muted: QColor, accent: QColor) -> None:
        self.dark_paper = dark_paper
        self.paper = _PAPER_DARK if dark_paper else _PAPER_LIGHT
        self.ink = _INK_DARK if dark_paper else _INK_LIGHT
        self.grid = QColor(self.ink)
        self.grid.setAlpha(34)
        self.surface = surface
        self.muted = muted
        self.accent = accent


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
) -> None:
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
    if heat is not None and grid is not None:
        p.setClipRect(plan)
        extent = QRectF(0, 0, grid.cols * grid.cell_px, grid.rows * grid.cell_px)
        p.drawImage(extent, heat[0])
        p.setClipping(False)
    p.restore()

    if heat is not None and grid is not None and heat[1] is not None:
        # The hatch is only kept where the failing-area mask has alpha, so build the mask
        # first (in screen space, clipped to the plan) and then keep the hatch through it.
        mask = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(Qt.GlobalColor.transparent)
        mp = QPainter(mask)
        mp.translate(vp.ox, vp.oy)
        mp.scale(vp.zoom, vp.zoom)
        mp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        mp.setClipRect(plan)
        mp.drawImage(QRectF(0, 0, grid.cols * grid.cell_px, grid.rows * grid.cell_px), heat[1])
        mp.end()
        layer = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        lp = QPainter(layer)
        lp.fillRect(layer.rect(), QBrush(_hatch_tile(style.ink)))
        lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        lp.drawImage(0, 0, mask)
        lp.end()
        p.drawImage(0, 0, layer)

    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    lo, hi, _unit = hm.legend(spec)
    for i, pt in enumerate(survey.points):
        sx, sy = vp.to_screen(pt.x, pt.y)
        hollow = hm.LAYERS[spec.kind].signal and values[i] <= sm.NOT_HEARD_DBM
        fill = style.paper if hollow else ramp_color((values[i] - lo) / (hi - lo), style.dark_paper)
        if i == selected:
            p.setPen(QPen(style.accent, 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(sx, sy), 9, 9)
        p.setPen(QPen(style.ink, 1.5, Qt.PenStyle.DashLine if hollow else Qt.PenStyle.SolidLine))
        p.setBrush(fill)
        p.drawEllipse(QPointF(sx, sy), 5, 5)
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
    _paint_scale_bar(p, vp, survey, style, size)


def _paint_scale_bar(
    p: QPainter, vp: Viewport, survey: sm.Survey, style: SceneStyle, size: QSize
) -> None:
    ppm = survey.scale.px_per_m
    if not ppm:
        return
    unit_px = ppm * vp.zoom * (sm.M_PER_FT if survey.scale.unit == sm.UNIT_FT else 1.0)
    length = nice_length(140 / unit_px)  # in the user's unit
    px = length * unit_px
    label = f"{length:g} {survey.scale.unit}"
    fm = QFontMetrics(p.font())
    w = int(max(px, fm.horizontalAdvance(label)) + 16)
    box = QRectF(8, size.height() - 12 - fm.height() - 16, w, fm.height() + 16)
    bg = QColor(style.paper)
    bg.setAlpha(210)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(box, 3, 3)
    p.setPen(QPen(style.ink, 2))
    y = box.bottom() - 7
    p.drawLine(QPointF(box.left() + 8, y), QPointF(box.left() + 8 + px, y))
    p.drawLine(QPointF(box.left() + 8, y - 4), QPointF(box.left() + 8, y + 4))
    p.drawLine(QPointF(box.left() + 8 + px, y - 4), QPointF(box.left() + 8 + px, y + 4))
    p.drawText(QPointF(box.left() + 8, y - 8), label)


def paint_legend(
    p: QPainter, rect: QRectF, spec: hm.LayerSpec, survey: sm.Survey, style: SceneStyle
) -> None:
    """Colour scale with units, the hatch key and the not-painted key."""
    info = hm.LAYERS[spec.kind]
    lo, hi, unit = hm.legend(spec)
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
    p.drawText(QPointF(x0, y0 + fm.ascent()), title)

    bar = QRectF(x0, y0 + fm.height() + 6, min(330.0, rect.width() * 0.42), 12)
    steps = 56
    for i in range(steps):
        part = QRectF(
            bar.left() + bar.width() * i / steps, bar.top(), bar.width() / steps + 1, bar.height()
        )
        p.fillRect(part, ramp_color(i / (steps - 1), style.dark_paper))
    p.setPen(QPen(style.muted, 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(bar)
    ticks = 3 if info.signal else int(hi - lo)
    for i in range(ticks + 1):
        tx = bar.left() + bar.width() * i / ticks
        p.drawLine(QPointF(tx, bar.bottom()), QPointF(tx, bar.bottom() + 3))
        value = lo + (hi - lo) * i / ticks
        text = f"{value:.0f}"
        if info.signal and i == 0:
            text = f"{value:.0f} or weaker"
        elif not info.signal and i == ticks:
            text = f"{value:.0f}+"
        w = fm.horizontalAdvance(text)
        left = min(max(tx - w / 2, bar.left() - 4 if i else bar.left()), rect.right() - w - 4)
        p.setPen(style.ink)
        p.drawText(QPointF(left, bar.bottom() + 4 + fm.ascent()), text)
        p.setPen(QPen(style.muted, 1))

    kx = bar.right() + 32
    ky = y0 + 2
    p.setPen(style.ink)
    if info.signal:
        sw = QRectF(kx, ky, 22, 14)
        p.fillRect(sw, style.surface)
        p.fillRect(sw, QBrush(_hatch_tile(style.ink)))
        p.setPen(QPen(style.muted, 1))
        p.drawRect(sw)
        p.setPen(style.ink)
        p.drawText(
            QPointF(kx + 30, ky + fm.ascent()),
            f"Hatched: below the pass level, {spec.level_dbm} dBm",
        )
    ky += fm.height() + 6
    sw = QRectF(kx, ky, 22, 14)
    p.setPen(QPen(style.muted, 1, Qt.PenStyle.DashLine))
    p.setBrush(style.surface)
    p.drawRect(sw)
    p.setPen(style.ink)
    radius = survey.scale.format_length(survey.radius_m)
    p.drawText(QPointF(kx + 30, ky + fm.ascent()), f"Not painted: no measurement within {radius}")
    ky += fm.height() + 6
    p.drawText(
        QPointF(kx, ky + fm.ascent()),
        "Rings are measured points; hollow means not heard there",
    )


class SurveyView(QWidget):
    """The floor plan with the heatmap on it. Click, drag to pan, wheel to zoom."""

    plan_clicked = Signal(float, float)  # plan pixels
    point_clicked = Signal(int)
    hovered = Signal(object)  # (x, y) in plan pixels, or None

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
        self.selected: int | None = None
        self.pending: tuple[float, float] | None = None
        self.scale_marks: list[tuple[float, float]] = []
        self.mode = "measure"
        self._press: QPointF | None = None
        self._last: QPointF | None = None
        self._panning = False
        self._auto_fit = True  # keep the whole plan in view on resize until the user moves it
        self.setMinimumSize(320, 240)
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
            if mode in ("measure", "scale")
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
        """Recompute the heatmap (slow part) and repaint."""
        s = self.survey
        ppm = s.scale.px_per_m
        self.values = [hm.point_value(self.spec, p) for p in s.points]
        if ppm and s.points:
            self.grid = hm.compute_grid(
                s.plan.width, s.plan.height, ppm, s.points, self.spec, s.radius_m
            )
            self._heat = heat_images(self.grid, self.spec, self.dark_paper())
        else:
            self.grid, self._heat = None, None
        self.update()

    def style_now(self) -> SceneStyle:
        pal = self.palette()
        text, base = pal.color(QPalette.ColorRole.Text), pal.color(QPalette.ColorRole.Base)
        muted = QColor(
            round(text.red() * 0.5 + base.red() * 0.5),
            round(text.green() * 0.5 + base.green() * 0.5),
            round(text.blue() * 0.5 + base.blue() * 0.5),
        )
        return SceneStyle(self.dark_paper(), base, muted, pal.color(QPalette.ColorRole.Highlight))

    def value_text_at(self, x: float, y: float) -> str:
        """What the layer is at a plan position, in words (for the hover readout)."""
        if self.grid is None:
            return ""
        return hm.format_value(self.spec, self.grid.value_at(x, y))

    # ------------------------------------------------------------------- viewport
    def fit(self) -> None:
        self.vp.fit(self.survey.plan.width, self.survey.plan.height, self.width(), self.height())
        self._auto_fit = True
        self.update()

    def resizeEvent(self, event: object) -> None:
        if self._auto_fit:
            self.fit()

    def sizeHint(self) -> QSize:
        return QSize(720, 420)

    # --------------------------------------------------------------------- paint
    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        style = self.style_now()
        p.fillRect(self.rect(), style.surface)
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
        )
        if self.hasFocus():
            p.setPen(QPen(style.accent, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
        p.end()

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

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = self._last = event.position()
            self._panning = False
            self.setFocus()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (
                not self._panning
                and math.hypot(pos.x() - self._press.x(), pos.y() - self._press.y()) > CLICK_SLOP_PX
            ):
                self._panning = True
            if self._panning and self._last is not None:
                self.vp.pan(pos.x() - self._last.x(), pos.y() - self._last.y())
                self._auto_fit = False
                self.update()
            self._last = pos
        x, y = self._plan_pos(pos)
        inside = 0 <= x <= self.survey.plan.width and 0 <= y <= self.survey.plan.height
        self.hovered.emit((x, y) if inside else None)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        was_pan, self._press, self._last = self._panning, None, None
        self._panning = False
        if was_pan:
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
        longest = max(s.plan.width, s.plan.height)
        f = min(1.0, 2400 / longest)
        w, h = max(round(s.plan.width * f), 1), max(round(s.plan.height * f), 1)
        legend_h = 96
        img = QImage(max(w, 760), h + legend_h, QImage.Format.Format_ARGB32_Premultiplied)
        style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
        img.fill(style.paper)
        grid, heat = self.grid, self._heat
        if heat is not None and self.dark_paper():  # re-colour for white paper
            heat = heat_images(grid, self.spec, False) if grid is not None else None
        vp = Viewport()
        vp.zoom, vp.ox, vp.oy = f, 0.0, 0.0
        p = QPainter(img)
        paint_scene(
            p, vp, s, self.plan_image, heat, grid, self.spec, self.values, style, QSize(w, h)
        )
        paint_legend(p, QRectF(0, h, img.width(), legend_h), self.spec, s, style)
        p.end()
        return img


class LegendWidget(QWidget):
    """The legend under the map; it paints the same legend that is exported."""

    def __init__(self, view: SurveyView, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view = view
        self.setFixedHeight(90)
        self.setAccessibleName("Heatmap legend")

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        style = self.view.style_now()
        p.fillRect(self.rect(), style.surface)
        text = self.palette().color(QPalette.ColorRole.Text)
        style.ink = text
        paint_legend(p, QRectF(self.rect()), self.view.spec, self.view.survey, style)
        p.end()
