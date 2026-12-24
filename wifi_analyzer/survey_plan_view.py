"""Painting for predictive planning. Qt only; the maths is in predict.py.

Everything here shows a PREDICTION, and says so: a "PREDICTION, not a measurement" label is
drawn on the map itself (so it travels with an exported picture and a PDF page), the legend
title carries it, and a measured heatmap is never painted under or beside it. The predicted
heat uses the same four bands as the measured one, split at the survey's pass level, with the
same hatch for the bands below it; it is drawn cell by cell without smoothing.

Walls are lines whose style depends on the material and whose loss is written beside them (the
loss is never left to colour). A virtual AP is a square with its number, name, band and EIRP
beside it (the diamonds of the measured AP estimates are not shown in this mode). Measured
points appear only when a virtual AP is matched to a measured radio, as small rings carrying
the signed error: predicted minus measured.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QImage, QPainter, QPen

from . import heatmap as hm
from . import predict as pr
from . import survey_model as sm
from .survey_compare_view import _patterned
from .survey_view import (
    Overlay,
    SceneStyle,
    _hatch_tile,
    heat_images,
    masked_layer,
    paint_scene,
)
from .viewport import Viewport

TOOL_WALL, TOOL_SELECT, TOOL_AP = "wall", "select", "ap"
HIT_WALL_PX = 7.0
HIT_AP_PX = 12.0
MAX_WALL_LABELS = 40  # more walls than this are labelled only when selected

_DASHES: dict[str, tuple[Qt.PenStyle, float]] = {
    sm.MATERIAL_DRYWALL: (Qt.PenStyle.SolidLine, 2.0),
    sm.MATERIAL_GLASS: (Qt.PenStyle.DotLine, 3.0),
    sm.MATERIAL_COATED_GLASS: (Qt.PenStyle.DashDotLine, 3.0),
    sm.MATERIAL_BRICK: (Qt.PenStyle.DashLine, 3.5),
    sm.MATERIAL_CONCRETE: (Qt.PenStyle.SolidLine, 5.0),
    sm.MATERIAL_CUSTOM: (Qt.PenStyle.DashDotDotLine, 3.0),
}


@dataclass
class PlanState:
    """What the map needs to show planning. The survey itself is the view's own."""

    tool: str = TOOL_SELECT
    layer: str = pr.PREDICT_STRONGEST
    prediction: pr.Prediction | None = None  # None until one for the current inputs exists
    walk: pr.WalkError | None = None
    sel_wall: int | None = None
    sel_ap: int | None = None
    wall_start: tuple[float, float] | None = None
    hover: tuple[float, float] | None = None
    drag: tuple[int, float, float] | None = None  # (virtual AP index, x, y) while it is dragged
    note: str = ""  # what to show instead of a prediction ("calculating...", "no scale")
    cache: dict = field(default_factory=dict)


def ap_label(i: int, ap: sm.VirtualAp) -> str:
    return f"{i + 1} {ap.name}: {ap.eirp_dbm:g} dBm, {ap.band}"


def wall_label(w: sm.Wall, table: dict[str, float]) -> str:
    return f"{pr.wall_db(w, table):g} dB"


def spec_for(survey: sm.Survey) -> hm.LayerSpec:
    """The band split of a predicted layer: the same signal bands as a measured one."""
    return hm.LayerSpec(hm.STRONGEST, level_dbm=survey.level_dbm)


def heat_for(
    pred: pr.Prediction, kind: str, survey: sm.Survey, dark: bool
) -> tuple[QImage, QImage | None]:
    return heat_images(pred.grid(kind), spec_for(survey), dark)


def prediction_under(pred: pr.Prediction, images: tuple[QImage, QImage | None], plan_w: int,
                     plan_h: int) -> Overlay:  # fmt: skip
    """The `under` hook of paint_scene: the predicted layer over the whole plan (nothing is
    clipped to a radius: a prediction has no measured points to be near)."""
    colour, fail = images

    def paint(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, _ms: float) -> None:
        plan = QRectF(0, 0, plan_w, plan_h)
        extent = QRectF(0, 0, pred.cols * pred.cell_px, pred.rows * pred.cell_px)
        p.drawImage(0, 0, masked_layer(vp, plan, extent, colour, None, size))
        if fail is not None:
            layer = masked_layer(vp, plan, extent, fail, None, size)
            p.drawImage(0, 0, _patterned(_hatch_tile(style.paper_ink), layer, size))

    return paint


def _halo_text(p: QPainter, at: QPointF, text: str, style: SceneStyle, ms: float) -> None:
    halo = 1.2 * ms
    p.setPen(style.paper)
    for dx, dy in ((-halo, 0), (halo, 0), (0, -halo), (0, halo)):
        p.drawText(at + QPointF(dx, dy), text)
    p.setPen(style.ink)
    p.drawText(at, text)


def paint_banner(p: QPainter, style: SceneStyle, ms: float, text: str = pr.BANNER) -> None:
    """The label that makes the picture a prediction, top left, on an opaque plate."""
    p.save()
    font = p.font()
    font.setPixelSize(max(round(13 * ms), 7))
    font.setBold(True)
    p.setFont(font)
    fm = QFontMetrics(font)
    pad = 6 * ms
    box = QRectF(8 * ms, 8 * ms, fm.horizontalAdvance(text) + 2 * pad, fm.height() + pad)
    p.setPen(QPen(style.ink, 1.5 * ms))
    p.setBrush(style.paper)
    p.drawRect(box)
    p.setPen(style.ink)
    p.drawText(QPointF(box.left() + pad, box.top() + pad / 2 + fm.ascent()), text)
    p.restore()


def paint_note(p: QPainter, style: SceneStyle, text: str, ms: float) -> None:
    """A line under the banner (why there is no prediction on the map)."""
    p.save()
    font = p.font()
    font.setPixelSize(max(round(12 * ms), 7))
    p.setFont(font)
    fm = QFontMetrics(font)
    box = QRectF(8 * ms, 8 * ms + fm.height() + 14 * ms, fm.horizontalAdvance(text) + 12 * ms,
                 fm.height() + 6 * ms)  # fmt: skip
    p.setPen(QPen(style.muted, 1))
    p.setBrush(style.paper)
    p.drawRect(box)
    p.setPen(style.ink)
    p.drawText(QPointF(box.left() + 6 * ms, box.top() + 3 * ms + fm.ascent()), text)
    p.restore()


def paint_walls(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    walls: list[sm.Wall],
    table: dict[str, float],
    selected: int | None,
    ms: float,
) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    label_all = len(walls) <= MAX_WALL_LABELS
    for i, w in enumerate(walls):
        a, b = vp.to_screen(w.x1, w.y1), vp.to_screen(w.x2, w.y2)
        dash, width = _DASHES[w.material]
        if i == selected:
            p.setPen(QPen(style.accent, (width + 4) * ms, Qt.PenStyle.SolidLine))
            p.drawLine(QPointF(*a), QPointF(*b))
        pen = QPen(style.ink, width * ms, dash)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.setPen(pen)
        p.drawLine(QPointF(*a), QPointF(*b))
        if label_all or i == selected:
            mid = QPointF((a[0] + b[0]) / 2 + 4 * ms, (a[1] + b[1]) / 2 - 4 * ms)
            text = wall_label(w, table)
            _halo_text(p, mid, f"{w.material} {text}" if i == selected else text, style, ms)
    p.restore()


def _square(p: QPainter, c: QPointF, r: float) -> None:
    p.drawRect(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))


def paint_virtual_aps(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    aps: list[sm.VirtualAp],
    selected: int | None,
    drag: tuple[int, float, float] | None,
    ms: float,
    size: QSize | None = None,
    numbers_only: bool = False,
) -> None:
    """Virtual APs: a square with a cross (unlike the measured AP diamonds), then its label.
    `numbers_only` labels only the number (a report that masks names)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    fm = QFontMetrics(font)
    for i, ap in enumerate(aps):
        x, y = (drag[1], drag[2]) if drag is not None and drag[0] == i else (ap.x, ap.y)
        sx, sy = vp.to_screen(x, y)
        c, r = QPointF(sx, sy), 7 * ms
        if i == selected:
            p.setPen(QPen(style.accent, 3 * ms))
            p.setBrush(Qt.BrushStyle.NoBrush)
            _square(p, c, r + 4 * ms)
        p.setPen(QPen(style.ink, 2 * ms))
        p.setBrush(style.accent)
        _square(p, c, r)
        p.setPen(QPen(style.paper, 1.5 * ms))
        p.drawLine(QPointF(sx - 0.55 * r, sy), QPointF(sx + 0.55 * r, sy))
        p.drawLine(QPointF(sx, sy - 0.55 * r), QPointF(sx, sy + 0.55 * r))
        text = str(i + 1) if numbers_only else ap_label(i, ap)
        at = QPointF(sx + r + 4 * ms, sy + 4 * ms)
        if size is not None:
            width = fm.horizontalAdvance(text)
            if at.x() + width > size.width():
                at = QPointF(sx - r - 4 * ms - width, at.y())
        _halo_text(p, at, text, style, ms)
    p.restore()


def paint_errors(
    p: QPainter, vp: Viewport, style: SceneStyle, survey: sm.Survey, walk: pr.WalkError, ms: float
) -> None:
    """The measured points of a matched radio as small rings with the signed error beside them
    (predicted minus measured). No measured value is painted as a heat colour."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(10 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    for e in walk.entries:
        pt = survey.points[e.point]
        sx, sy = vp.to_screen(pt.x, pt.y)
        p.setPen(QPen(style.ink, 1.5 * ms))
        p.setBrush(style.paper)
        p.drawEllipse(QPointF(sx, sy), 4 * ms, 4 * ms)
        _halo_text(p, QPointF(sx + 6 * ms, sy - 5 * ms), f"{e.error_db:+.0f}", style, ms)
    p.restore()


def paint_wall_in_progress(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    start: tuple[float, float],
    hover: tuple[float, float] | None,
) -> None:
    sx, sy = vp.to_screen(*start)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(style.accent, 3))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(sx, sy), 6, 6)
    if hover is not None:
        p.setPen(QPen(style.accent, 2, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(sx, sy), QPointF(*vp.to_screen(*hover)))
    p.restore()


def scene_over(
    survey: sm.Survey,
    state: PlanState,
    walls: list[sm.Wall],
    aps: list[sm.VirtualAp],
    table: dict[str, float],
    note: str = "",
    numbers_only: bool = False,
) -> Overlay:
    """The `over` hook of paint_scene for planning: walls, virtual APs, errors, the banner."""
    walk = state.walk

    def paint(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, ms: float) -> None:
        paint_walls(p, vp, style, walls, table, state.sel_wall, ms)
        if walk is not None and walk.entries:
            paint_errors(p, vp, style, survey, walk, ms)
        if state.wall_start is not None:
            paint_wall_in_progress(p, vp, style, state.wall_start, state.hover)
        paint_virtual_aps(p, vp, style, aps, state.sel_ap, state.drag, ms, size, numbers_only)
        paint_banner(p, style, ms)
        if note:
            paint_note(p, style, note, ms)

    return paint


def paint_prediction_legend(
    p: QPainter,
    rect: QRectF,
    kind: str,
    survey: sm.Survey,
    style: SceneStyle,
    pred: pr.Prediction | None,
    n_walls: int,
    n_aps: int,
    with_errors: bool = False,
) -> None:
    """Colour scale, hatch key and the model in one line each. The title says PREDICTION."""
    spec = spec_for(survey)
    fm = QFontMetrics(p.font())
    x0, y0 = rect.left() + 8, rect.top() + 6
    p.setPen(style.ink)
    p.drawText(
        QPointF(x0, y0 + fm.ascent()),
        f"{pr.BANNER.upper()}: {pr.PREDICT_TITLES[kind]} (dBm)",
    )
    sw_w, sw_h = 80.0, 14.0
    top = y0 + fm.height() + 6
    for i, label in enumerate(hm.band_labels(spec)):
        box = QRectF(x0 + i * sw_w, top, sw_w - 4, sw_h)
        p.fillRect(box, style.paper)
        c = QColor((hm.BAND_HEX_DARK if style.dark_paper else hm.BAND_HEX_LIGHT)[i])
        c.setAlphaF(hm.HEAT_ALPHA)
        p.fillRect(box, c)
        if hm.band_failing(spec, i):
            p.fillRect(box, QBrush(_hatch_tile(style.paper_ink)))
        p.setPen(QPen(style.muted, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(box)
        p.setPen(style.ink)
        p.drawText(QPointF(box.left(), box.bottom() + 4 + fm.ascent()), label)
    # the right-hand column (wrapped to the room there is) holds the model, the counts and
    # the key to the error rings
    kx = x0 + hm.N_BANDS * sw_w + 16
    cell = ""
    if pred is not None and survey.scale.px_per_m:
        cell = f"; cell {survey.scale.format_length(pred.cell_px / survey.scale.px_per_m)}"
    text = (
        f"ITU-R P.1238 (secondary source), N = {survey.exponent_n:g}. "
        f"{n_walls} walls (losses are planning estimates), {n_aps} virtual APs{cell}."
    )
    if with_errors:
        text += " Rings: error in dB, predicted - measured."
    box = QRectF(kx, top - 2, max(rect.right() - kx - 8, 60.0), rect.bottom() - top)
    p.drawText(box, int(Qt.TextFlag.TextWordWrap), text)
    y = top + sw_h + 4 + fm.height() + 6
    p.drawText(
        QPointF(x0, y + fm.ascent()),
        f"Hatched: predicted below {survey.level_dbm} dBm",
    )


def render_prediction_image(
    survey: sm.Survey,
    plan_image: QImage | None,
    pred: pr.Prediction,
    kind: str,
    width_px: int,
    walk: pr.WalkError | None = None,
    numbers_only: bool = False,
) -> QImage:
    """One predicted layer on white paper, `width_px` wide, for exports and reports. The
    banner is part of the picture, so it cannot be cut off from it."""
    f = width_px / survey.plan.width
    w, h = max(width_px, 1), max(round(survey.plan.height * f), 1)
    img = QImage(w, h, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, 0.0
    under = prediction_under(
        pred, heat_for(pred, kind, survey, False), survey.plan.width, survey.plan.height
    )
    state = PlanState(layer=kind, prediction=pred, walk=walk)
    over = scene_over(
        survey, state, list(survey.walls), list(survey.virtual_aps), dict(survey.wall_losses),
        numbers_only=numbers_only,
    )  # fmt: skip
    p = QPainter(img)
    paint_scene(
        p, vp, survey, plan_image, None, None, spec_for(survey), [], style, QSize(w, h),
        mark_scale=max(1.0, w / 700), scale_bar=False, under=under, over=over, rings=False,
    )  # fmt: skip
    p.end()
    return img


def plan_overlays(
    state: PlanState, survey: sm.Survey, dark: bool
) -> tuple[Overlay | None, Overlay | None, bool]:
    """(under, over, rings) of the map in planning mode. The predicted image is cached on the
    state until the prediction, layer, paper or pass level change."""
    under: Overlay | None = None
    pred = state.prediction
    if pred is not None:
        key = (id(pred), state.layer, dark, survey.level_dbm)
        if state.cache.get("key") != key:
            images = heat_for(pred, state.layer, survey, dark)
            state.cache = {
                "key": key,
                "under": prediction_under(pred, images, survey.plan.width, survey.plan.height),
            }
        under = state.cache["under"]
    over = scene_over(
        survey,
        state,
        list(survey.walls),
        list(survey.virtual_aps),
        dict(survey.wall_losses),
        "" if pred is not None else state.note,
    )
    return under, over, False


def hover_text(state: PlanState, survey: sm.Survey, x: float, y: float) -> str:
    """What the hover readout says at a plan position in planning mode."""
    pred = state.prediction
    if pred is None:
        return state.note
    i = pred.index_at(x, y)
    if i is None:
        return ""
    values = pred.strongest if state.layer == pr.PREDICT_STRONGEST else pred.second
    spec = hm.LayerSpec(hm.STRONGEST)
    best = pred.best[i]
    text = f"PREDICTION: {hm.format_value(spec, values[i])}"
    if state.layer == pr.PREDICT_STRONGEST and 0 <= best < len(survey.virtual_aps):
        text += f" from {survey.virtual_aps[best].name}"
    return text + " (not a measurement)"
