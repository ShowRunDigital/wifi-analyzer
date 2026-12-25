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
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QPainter, QPen

from . import heatmap as hm
from . import predict as pr
from . import survey_model as sm
from .labels import Box, Item, place
from .survey_compare_view import _patterned
from .survey_view import (
    HALO,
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
RING_OUTER = 4.75  # px (times mark scale): an error ring's radius and half its pen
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


AP_NAME_CHARS = 12  # a longer name is cut on the map; the whole of it is in the readout


def ap_label(i: int, ap: sm.VirtualAp) -> str:
    """What is written beside a virtual AP on the map: its number and a short name."""
    name = ap.name if len(ap.name) <= AP_NAME_CHARS else ap.name[: AP_NAME_CHARS - 1] + "\u2026"
    return f"{i + 1} {name}"


def ap_detail(i: int, ap: sm.VirtualAp) -> str:
    """Everything about a virtual AP, for the readout and tooltip."""
    return f"Virtual AP {i + 1} {ap.name}: {ap.eirp_dbm:g} dBm EIRP, {ap.band}"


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


def _banner_font(font: QFont, ms: float) -> QFont:
    f = QFont(font)
    f.setPixelSize(max(round(13 * ms), 7))
    f.setBold(True)
    return f


def banner_box(font: QFont, ms: float, text: str = pr.BANNER) -> QRectF:
    """Where the PREDICTION label is: top left, on an opaque plate."""
    fm = QFontMetrics(_banner_font(font, ms))
    pad = 6 * ms
    return QRectF(8 * ms, 8 * ms, fm.horizontalAdvance(text) + 2 * pad, fm.height() + pad)


def banner_strip(font: QFont, ms: float) -> float:
    """The height above a picture that holds the banner, so it covers nothing of the plan."""
    return banner_box(font, ms).bottom() + 8 * ms


def paint_banner(p: QPainter, style: SceneStyle, ms: float, text: str = pr.BANNER) -> None:
    """The label that makes the picture a prediction, top left, on an opaque plate."""
    p.save()
    font = _banner_font(p.font(), ms)
    p.setFont(font)
    fm = QFontMetrics(font)
    pad = 6 * ms
    box = banner_box(p.font(), ms, text)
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


def _bold(font: QFont, px: int, ms: float) -> QFont:
    f = QFont(font)
    f.setPixelSize(max(round(px * ms), 6))
    f.setBold(True)
    return f


@dataclass
class PlanLabels:
    """Where each label of the planning map goes, in screen pixels. A label is its text and
    the box it takes (halo included)."""

    aps: list[tuple[str, Box]] = field(default_factory=list)
    errors: list[tuple[str, Box | None]] = field(default_factory=list)  # None: no room
    walls: dict[int, tuple[str, Box | None]] = field(default_factory=dict)  # None: no room

    def all_boxes(self) -> list[Box]:
        return (
            [b for _t, b in self.aps]
            + [b for _t, b in self.errors if b is not None]
            + [b for _t, b in self.walls.values() if b is not None]
        )

    @property
    def hidden_errors(self) -> int:
        return sum(1 for _t, b in self.errors if b is None)

    @property
    def hidden_walls(self) -> int:
        return sum(1 for _t, b in self.walls.values() if b is None)

    def note(self) -> str:
        """What the map says when it had no room for every label ('' when it had)."""
        return hidden_text(self.hidden_errors, self.hidden_walls)


def hidden_text(errors: int, walls: int) -> str:
    if errors and walls:
        return f"{errors} error numbers, {walls} wall losses hidden; hover or zoom in"
    if errors:
        return f"{errors} error numbers hidden; hover a ring or zoom in"
    if walls:
        return f"{walls} wall losses hidden; hover a wall or zoom in"
    return ""


def hidden_note_box(font: QFont, ms: float, text: str, view_w: float | None = None) -> QRectF:
    """The plate for the hidden-labels note: in the banner's row, to its right; under the
    banner when a view only `view_w` wide has no room for it there."""
    b = banner_box(font, ms)
    f = QFont(font)
    f.setPixelSize(max(round(12 * ms), 7))
    w = QFontMetrics(f).horizontalAdvance(text) + 12 * ms
    x = b.right() + 8 * ms
    if view_w is not None and x + w > view_w - 8 * ms:
        return QRectF(b.left(), b.bottom() + 4 * ms, w, b.height())
    return QRectF(x, b.top(), w, b.height())


HIDDEN_WORST = hidden_text(999, 99)  # the longest the note gets, for the room to leave for it


def paint_hidden_note(
    p: QPainter, style: SceneStyle, text: str, ms: float, view_w: float | None = None
) -> None:
    p.save()
    font = p.font()
    font.setPixelSize(max(round(12 * ms), 7))
    p.setFont(font)
    fm = QFontMetrics(font)
    box = hidden_note_box(p.font(), ms, text, view_w)
    p.setPen(QPen(style.muted, 1))
    p.setBrush(style.paper)
    p.drawRect(box)
    p.setPen(style.ink)
    p.drawText(
        QPointF(box.left() + 6 * ms, box.top() + (box.height() - fm.height()) / 2 + fm.ascent()),
        text,
    )
    p.restore()


def error_detail(walk: pr.WalkError, index: int) -> str:
    """The errors at one measured point in words, for the readout (the map may have no room
    for its number)."""
    parts = [
        f"{e.error_db:+.0f} dB against virtual AP {e.ap + 1}"
        for e in sorted(walk.entries, key=lambda e: e.ap)
        if e.point == index
    ]
    return f"Point {index + 1}: predicted minus measured, " + ", ".join(parts)


def _text_item(
    font: QFont,
    text: str,
    cx: float,
    cy: float,
    r: float,
    ms: float,
    also: tuple = (),
    tight: bool = False,
) -> Item:
    fm = QFontMetrics(font)
    halo = HALO * ms
    # digits, signs and a slash do not reach the descender, so the box is one ascent tall
    # (and drawn from its top by the ascent): two rows of numbers fit between rings
    h = fm.ascent() + 1 if tight else fm.height()
    return Item(cx, cy, r, fm.horizontalAdvance(text) + 2 * halo, h, also)


def error_groups(walk: pr.WalkError) -> list[tuple[int, str, float]]:
    """One (point index, text, largest absolute error) per ring: a point heard against two
    matched virtual APs has one ring and one label with an error per AP, in AP order
    ('+2/-4')."""
    by_point: dict[int, list[pr.PointError]] = {}
    for e in walk.entries:
        by_point.setdefault(e.point, []).append(e)
    return [
        (
            n,
            "/".join(f"{e.error_db:+.0f}" for e in sorted(es, key=lambda e: e.ap)),
            max(abs(e.error_db) for e in es),
        )
        for n, es in by_point.items()
    ]


def _box(c: QPointF, r: float) -> Box:
    return Box(c.x() - r, c.y() - r, 2 * r, 2 * r)


def plan_labels(
    survey: sm.Survey,
    state: PlanState,
    walls: list[sm.Wall],
    aps: list[sm.VirtualAp],
    table: dict[str, float],
    vp: Viewport,
    size: QSize,
    ms: float,
    font: QFont,
    avoid: list[QRectF] | None = None,
    numbers_only: bool = False,
    keep_all: bool = False,
) -> PlanLabels:
    """Place every label of the planning map so that none covers another label, a virtual AP,
    an error ring, the banner or anything in `avoid` (the scale bar, measured points). Virtual
    AP labels choose first, then the error numbers, then the wall losses. An error number
    with no free place is left off the map (its box is None) and is in the readout instead,
    unless `keep_all` (a picture to export, which has no readout)."""
    bounds = Box(0, 0, size.width(), size.height())
    fixed = [Box(r.x(), r.y(), r.width(), r.height()) for r in (avoid or [])]
    b = banner_box(font, ms)
    fixed.append(Box(b.x(), b.y(), b.width(), b.height()).inflated(2 * ms))
    n = hidden_note_box(
        font, ms, HIDDEN_WORST, size.width()
    )  # kept free in case labels end up hidden
    fixed.append(Box(n.x(), n.y(), n.width(), n.height()).inflated(2 * ms))
    ap_font, err_font = _bold(font, 11, ms), _bold(font, 10, ms)
    # markers of the virtual APs (and the ring that shows one is selected)
    centres = []
    for i, ap in enumerate(aps):
        x, y = (
            (state.drag[1], state.drag[2])
            if state.drag is not None and state.drag[0] == i
            else (ap.x, ap.y)
        )
        c = QPointF(*vp.to_screen(x, y))
        centres.append(c)
        fixed.append(_box(c, 7 * ms + (6 * ms if i == state.sel_ap else 1.5 * ms)))
    # error rings and where their numbers go unless something else is in the way
    walk = state.walk
    rings: list[tuple[str, QPointF]] = []
    worsts: list[float] = []
    if walk is not None:
        for n, text, worst in error_groups(walk):
            pt = survey.points[n]
            rings.append((text, QPointF(*vp.to_screen(pt.x, pt.y))))
            worsts.append(worst)
    err_items = [
        _text_item(err_font, t, c.x(), c.y(), RING_OUTER * ms, ms, tight=True) for t, c in rings
    ]
    for _t, c in rings:
        fixed.append(_box(c, RING_OUTER * ms))
    out = PlanLabels()
    ap_texts = [str(i + 1) if numbers_only else ap_label(i, ap) for i, ap in enumerate(aps)]
    ap_items = [
        _text_item(ap_font, t, c.x(), c.y(), 7 * ms + 1.5 * ms, ms)
        for t, c in zip(ap_texts, centres, strict=True)
    ]
    # the largest errors choose first, so a big one is never hidden while a small one is shown
    order = sorted(range(len(err_items)), key=lambda k: (-worsts[k], k))

    def place_errors(blockers: list[Box], drop: bool) -> list[Box | None]:
        got = place([err_items[k] for k in order], bounds, blockers, gap=0.5 * ms, drop=drop)
        placed: list[Box | None] = [None] * len(err_items)
        for k, bx in zip(order, got, strict=True):
            placed[k] = bx
        return placed

    # First a trial of the error numbers with only the markers in the way: where they would go
    # tells the AP and wall labels what they may cover if they must (the smallest errors),
    # which is better than a label taking a big error's place just because it chose first.
    trial = place_errors(list(fixed), drop=True)
    soft = [(bx, 1.0 + worsts[k]) for k, bx in enumerate(trial) if bx is not None]
    placed = place(ap_items, bounds, fixed, gap=3 * ms, soft=soft)
    out.aps = list(zip(ap_texts, placed, strict=True))
    fixed += [bx for bx in placed if bx is not None]
    if len(walls) <= MAX_WALL_LABELS or state.sel_wall is not None:
        _place_walls(out, survey, state, walls, table, vp, font, ms, fixed, soft, keep_all)
    placed = place_errors(fixed, drop=not keep_all)
    out.errors = [(t, bx) for (t, _c), bx in zip(rings, placed, strict=True)]
    return out


def _place_walls(
    out: PlanLabels,
    survey: sm.Survey,
    state: PlanState,
    walls: list[sm.Wall],
    table: dict[str, float],
    vp: Viewport,
    font: QFont,
    ms: float,
    fixed: list[Box],
    soft: list[tuple[Box, float]],
    keep_all: bool,
) -> None:
    """The wall losses: each inside the plan beside its wall, or left off (and counted)."""
    wall_font = _bold(font, 11, ms)
    idx, items = [], []
    for i, w in enumerate(walls):
        if len(walls) > MAX_WALL_LABELS and i != state.sel_wall:
            continue
        a, c = vp.to_screen(w.x1, w.y1), vp.to_screen(w.x2, w.y2)
        text = wall_label(w, table)
        if i == state.sel_wall:
            text = f"{w.material} {text}"
        mid = ((a[0] + c[0]) / 2, (a[1] + c[1]) / 2)
        # if the middle is crowded the label slides along the wall
        along = tuple(
            (a[0] + (c[0] - a[0]) * t, a[1] + (c[1] - a[1]) * t) for t in (0.3, 0.7, 0.15, 0.85)
        )
        idx.append((i, text))
        items.append(_text_item(wall_font, text, mid[0], mid[1], 3 * ms, ms, along))
    # a wall's loss stays inside the plan beside its wall, or is left off (and said so)
    plan = Box(vp.ox, vp.oy, survey.plan.width * vp.zoom, survey.plan.height * vp.zoom)
    placed = place(items, plan, fixed, gap=2 * ms, drop=not keep_all, soft=soft)
    out.walls = {i: (t, bx) for (i, t), bx in zip(idx, placed, strict=True)}
    fixed += [bx for bx in placed if bx is not None]  # the error numbers keep clear of them


def _draw_label(p: QPainter, text: str, box: Box, style: SceneStyle, ms: float) -> None:
    fm = QFontMetrics(p.font())
    _halo_text(p, QPointF(box.x + HALO * ms, box.y + fm.ascent()), text, style, ms)


def paint_walls(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    walls: list[sm.Wall],
    table: dict[str, float],
    selected: int | None,
    ms: float,
    labels: PlanLabels | None = None,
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
        if labels is not None:
            if i in labels.walls and labels.walls[i][1] is not None:
                text, box = labels.walls[i]
                _draw_label(p, text, box, style, ms)
        elif label_all or i == selected:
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
    labels: PlanLabels | None = None,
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
        if labels is not None:
            text, box = labels.aps[i]
            _draw_label(p, text, box, style, ms)
            continue
        text = str(i + 1) if numbers_only else ap_label(i, ap)
        at = QPointF(sx + r + 4 * ms, sy + 4 * ms)
        if size is not None:
            width = fm.horizontalAdvance(text)
            if at.x() + width > size.width():
                at = QPointF(sx - r - 4 * ms - width, at.y())
        _halo_text(p, at, text, style, ms)
    p.restore()


def paint_errors(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    survey: sm.Survey,
    walk: pr.WalkError,
    ms: float,
    labels: PlanLabels | None = None,
) -> None:
    """The measured points of a matched radio as small rings with the signed error beside them
    (predicted minus measured). No measured value is painted as a heat colour."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(10 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    for n, (index, text, _worst) in enumerate(error_groups(walk)):
        pt = survey.points[index]
        sx, sy = vp.to_screen(pt.x, pt.y)
        p.setPen(QPen(style.ink, 1.5 * ms))
        p.setBrush(style.paper)
        p.drawEllipse(QPointF(sx, sy), 4 * ms, 4 * ms)
        if labels is not None:
            text, box = labels.errors[n]
            if box is not None:
                _draw_label(p, text, box, style, ms)
        else:
            _halo_text(p, QPointF(sx + 6 * ms, sy - 5 * ms), text, style, ms)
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
    keep_all: bool = False,
) -> Overlay:
    """The `over` hook of paint_scene for planning: walls, virtual APs, errors, the banner,
    and a note when the screen had no room for every number."""
    walk = state.walk

    def paint(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, ms: float) -> None:
        labels = plan_labels(
            survey,
            state,
            walls,
            aps,
            table,
            vp,
            size,
            ms,
            p.font(),
            style.avoid,
            numbers_only,
            keep_all,
        )
        paint_walls(p, vp, style, walls, table, state.sel_wall, ms, labels)
        if walk is not None and walk.entries:
            paint_errors(p, vp, style, survey, walk, ms, labels)
        if state.wall_start is not None:
            paint_wall_in_progress(p, vp, style, state.wall_start, state.hover)
        paint_virtual_aps(
            p, vp, style, aps, state.sel_ap, state.drag, ms, size, numbers_only, labels
        )
        paint_banner(p, style, ms)
        if labels.note():
            paint_hidden_note(p, style, labels.note(), ms, size.width())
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
    ms = max(1.0, width_px / 700)
    w, h = max(width_px, 1), max(round(survey.plan.height * f), 1)
    strip = round(banner_strip(QFont(), ms))
    img = QImage(w, h + strip, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, float(strip)
    under = prediction_under(
        pred, heat_for(pred, kind, survey, False), survey.plan.width, survey.plan.height
    )
    state = PlanState(layer=kind, prediction=pred, walk=walk)
    over = scene_over(
        survey, state, list(survey.walls), list(survey.virtual_aps), dict(survey.wall_losses),
        numbers_only=numbers_only, keep_all=True,
    )  # fmt: skip
    p = QPainter(img)
    paint_scene(
        p, vp, survey, plan_image, None, None, spec_for(survey), [], style,
        QSize(w, h + strip), mark_scale=ms, scale_bar=False, under=under, over=over,
        rings=False,
    )  # fmt: skip
    p.end()
    return img


def plan_overlays(
    state: PlanState, survey: sm.Survey, dark: bool, keep_all: bool = False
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
        keep_all=keep_all,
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
