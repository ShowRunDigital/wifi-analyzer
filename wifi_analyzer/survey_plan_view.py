"""Painting for predictive planning. Qt only; the maths is in predict.py.

Everything here shows a PREDICTION, and says so: a "PREDICTION, not a measurement" label is
drawn on the map itself (so it travels with an exported picture and a PDF page), the legend
title carries it, and a measured heatmap is never painted under or beside it. The predicted
heat uses the same four bands as the measured one, split at the survey's pass level, with the
same hatch for the bands below it; it is drawn cell by cell without smoothing.

Walls are lines whose style depends on the material and whose loss is written beside them (the
loss is never left to colour). A virtual AP is a square with its number, name, band and EIRP
beside it (the diamonds of the measured AP estimates are not shown in this mode). Measured
points appear only when a virtual AP is matched to a measured radio, as marks whose colour and
shape give the size and sign of the error (predicted minus measured; the largest one where
several virtual APs meet at a point). The number is printed only where it plainly belongs to
its mark (labels.owns); every value is in the hover readout and the report.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPolygonF

from . import heatmap as hm
from . import predict as pr
from . import survey_model as sm
from .labels import OWN_MARGIN, Box, CentreIndex, Item, Placer, candidates, place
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
MARK_R = 5.5  # px (times mark scale): the half size of an error mark
MARK_OUTER = 7.0  # px: half the square an error mark and its halo take (kept clear)
NUMBER_GAP = 2.0  # px: from that square to the number beside it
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
    compare: bool = False  # "Compare with my walk": paint the error marks (never saved)
    sel_wall: int | None = None
    sel_ap: int | None = None
    wall_start: tuple[float, float] | None = None
    hover: tuple[float, float] | None = None
    drag: tuple[int, float, float] | None = None  # (virtual AP index, x, y) while it is dragged
    note: str = ""  # what to show instead of a prediction ("calculating...", "no scale")
    cache: dict = field(default_factory=dict)

    @property
    def shown_walk(self) -> pr.WalkError | None:
        """The walk errors the map shows: none unless the comparison is switched on."""
        return self.walk if self.compare else None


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

    aps: list[tuple[str, Box | None]] = field(default_factory=list)
    # per error mark, in point order; None: not printed
    errors: list[tuple[str, Box | None]] = field(default_factory=list)
    walls: dict[int, tuple[str, Box | None]] = field(default_factory=dict)  # None: no room

    def all_boxes(self) -> list[Box]:
        return (
            [b for _t, b in self.aps if b is not None]
            + [b for _t, b in self.errors if b is not None]
            + [b for _t, b in self.walls.values() if b is not None]
        )

    @property
    def hidden_errors(self) -> int:
        """Numbers not printed (a mark with no value has no number to print)."""
        return sum(1 for t, b in self.errors if b is None and t)

    @property
    def hidden_walls(self) -> int:
        return sum(1 for _t, b in self.walls.values() if b is None)

    def note(self) -> str:
        """What the map says when it had no room for every label ('' when it had)."""
        return hidden_text(self.hidden_errors, self.hidden_walls)


def hidden_text(errors: int, walls: int) -> str:
    """The note for numbers not printed: how many, and that the marks still show them all."""
    still = "rings still show every error"  # the rings carry each error's class by colour and shape
    if errors and walls:
        return f"{errors} error numbers, {walls} wall losses not printed; rings show every error"
    if errors:
        return f"{errors} error numbers not printed; {still}"
    if walls:
        return f"{walls} wall losses not printed; hover a wall"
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


# ------------------------------------------------------------------ the error marks
ERR_CLOSE_DB = 2  # whole dB: an error this small or smaller is "close" (project choice)
ERR_LARGE_DB = 6  # whole dB: this large or larger is "large"; in between is "moderate"
E_NONE, E_CLOSE = "none", "close"
E_OVER, E_OVER_LARGE = "over-moderate", "over-large"
E_UNDER, E_UNDER_LARGE = "under-moderate", "under-large"
# the key, in the order of the legend: text that says the thresholds and what the sign means
ERROR_KEY: list[tuple[str, str]] = [
    (E_OVER_LARGE, f"+{ERR_LARGE_DB} or more, too high"),
    (E_OVER, f"+{ERR_CLOSE_DB + 1} to +{ERR_LARGE_DB - 1}"),
    (E_CLOSE, f"within \u00b1{ERR_CLOSE_DB}"),
    (E_UNDER, f"-{ERR_CLOSE_DB + 1} to -{ERR_LARGE_DB - 1}"),
    (E_UNDER_LARGE, f"-{ERR_LARGE_DB} or less, too low"),
    (E_NONE, "no value"),
]
# Diverging: warm for a prediction too high (it promises coverage the walk did not find),
# purple for too low (blue is the heat map's), neutral grey between. Checked with the dataviz
# palette validator on white, on the lightest heat band and on the dark paper; the shape (up,
# down, circle, filled for large) tells the classes apart without colour.
_ERR_HEX_LIGHT = {"over": "#c2410c", "under": "#7e3fa6", "close": "#6b6b6b"}
_ERR_HEX_DARK = {"over": "#e8763a", "under": "#b085d6", "close": "#a0a0a0"}


def rounded_db(e: float) -> int:
    """An error in whole dB, half away from zero (what is printed and what is classed)."""
    return int(math.floor(abs(e) + 0.5)) * (1 if e > 0 else -1)


def error_text(e: float) -> str:
    db = rounded_db(e)
    return f"{db:+d}" if db else "0"


def error_class(e: float | None) -> str:
    """The class of a mark: by the error's size in whole dB and its sign."""
    if e is None or not math.isfinite(e):
        return E_NONE
    db = rounded_db(e)
    if abs(db) <= ERR_CLOSE_DB:
        return E_CLOSE
    if db > 0:
        return E_OVER_LARGE if db >= ERR_LARGE_DB else E_OVER
    return E_UNDER_LARGE if -db >= ERR_LARGE_DB else E_UNDER


@dataclass(frozen=True)
class ErrorRing:
    """One measured point on the planning map and its errors, one per matched virtual AP
    that was heard there (none: no value)."""

    point: int
    x: float
    y: float
    errors: tuple[pr.PointError, ...]

    @property
    def worst(self) -> pr.PointError | None:
        usable = [e for e in self.errors if math.isfinite(e.error_db)]
        return max(usable, key=lambda e: (abs(e.error_db), -e.ap)) if usable else None

    @property
    def size(self) -> float:
        """The largest absolute error, for the order numbers are placed in (-1: no value)."""
        w = self.worst
        return -1.0 if w is None else abs(w.error_db)

    @property
    def cls(self) -> str:
        w = self.worst
        return error_class(None if w is None else w.error_db)

    @property
    def text(self) -> str:
        w = self.worst
        return "" if w is None else error_text(w.error_db)


def error_rings(survey: sm.Survey, walk: pr.WalkError | None) -> list[ErrorRing]:
    """One mark per measured point of a walk with a matched radio, in point order: the points
    where no matched radio was heard too (no value, never shown as a zero error)."""
    if walk is None or (not walk.entries and not walk.matched_aps):
        return []
    by_point: dict[int, list[pr.PointError]] = {}
    for e in walk.entries:
        by_point.setdefault(e.point, []).append(e)
    return [
        ErrorRing(n, p.x, p.y, tuple(sorted(by_point.get(n, ()), key=lambda e: e.ap)))
        for n, p in enumerate(survey.points)
    ]


def ring_detail(ring: ErrorRing) -> str:
    """Every error at one measured point in words, for the readout (the map may print none,
    and prints only the largest)."""
    if ring.worst is None:
        return f"Point {ring.point + 1}: no error (no matched radio was heard here)"
    parts = [f"{error_text(e.error_db)} dB against virtual AP {e.ap + 1}" for e in ring.errors]
    label = dict(ERROR_KEY)[ring.cls]
    return f"Point {ring.point + 1}: predicted minus measured, {', '.join(parts)} ({label})"


def _mark_colour(cls: str, style: SceneStyle) -> QColor:
    table = _ERR_HEX_DARK if style.dark_paper else _ERR_HEX_LIGHT
    return QColor(table["over" if cls.startswith("over") else "under" if cls.startswith("under")
                        else "close"])  # fmt: skip


def _triangle(c: QPointF, r: float, up: bool) -> QPolygonF:
    k = -1.0 if up else 1.0  # the tip above the centre for a prediction too high
    return QPolygonF(
        [
            QPointF(c.x(), c.y() + k * r),
            QPointF(c.x() + 0.95 * r, c.y() - k * 0.65 * r),
            QPointF(c.x() - 0.95 * r, c.y() - k * 0.65 * r),
        ]
    )


def paint_error_mark(p: QPainter, c: QPointF, cls: str, style: SceneStyle, ms: float) -> None:
    """One error mark: a grey circle when close, a triangle pointing up (too high) or down (too
    low), hollow when moderate and filled when large; no value is a dotted circle with a cross.
    Each sits on a paper halo so it reads on any band of the heat map; its lines are the ink
    of that paper (a legend's text ink may differ)."""
    r = MARK_R * ms
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    colour = _mark_colour(cls, style)
    if cls in (E_CLOSE, E_NONE):
        rr = 0.8 * r
        p.setPen(QPen(style.paper, 4.5 * ms))
        p.setBrush(style.paper)
        p.drawEllipse(c, rr, rr)
        if cls == E_CLOSE:
            p.setPen(QPen(colour, 2.0 * ms))
            p.drawEllipse(c, rr, rr)
        else:
            p.setPen(QPen(style.paper_ink, 1.3 * ms, Qt.PenStyle.DotLine))
            p.drawEllipse(c, rr, rr)
            q = 0.4 * rr
            p.setPen(QPen(style.paper_ink, 1.2 * ms))
            p.drawLine(QPointF(c.x() - q, c.y() - q), QPointF(c.x() + q, c.y() + q))
            p.drawLine(QPointF(c.x() - q, c.y() + q), QPointF(c.x() + q, c.y() - q))
    else:
        tri = _triangle(c, r, cls.startswith("over"))
        join = Qt.PenJoinStyle.RoundJoin
        p.setPen(QPen(style.paper, 4.0 * ms, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, join))
        p.setBrush(style.paper)
        p.drawPolygon(tri)
        if cls in (E_OVER_LARGE, E_UNDER_LARGE):
            p.setPen(QPen(style.paper_ink, 1.2 * ms, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          join))  # fmt: skip
            p.setBrush(colour)
        else:
            p.setPen(QPen(colour, 2.0 * ms, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          join))  # fmt: skip
            p.setBrush(style.paper)
        p.drawPolygon(tri)
    p.restore()


def _key_font(font: QFont, ms: float) -> QFont:
    f = QFont(font)
    f.setPixelSize(max(round(11 * ms), 6))
    return f


KEY_TITLE = "Error, predicted - measured (dB):"


def _key_layout(
    font: QFont, x: float, y: float, width: float, ms: float, title: bool = True
) -> list[tuple]:
    """Where the key's title and entries go: ('title'|cls, text, x, y), wrapped to `width`.
    Without the title (a narrow legend) the entries' own words still say what they mean."""
    fm = QFontMetrics(_key_font(font, ms))
    row = fm.height() + 4 * ms
    out: list[tuple] = [("title", KEY_TITLE, x, y)] if title else []
    cx = x + fm.horizontalAdvance(KEY_TITLE) + 10 * ms if title else x
    cy = y
    for cls, label in ERROR_KEY:
        w = 2 * MARK_OUTER * ms + 3 * ms + fm.horizontalAdvance(label) + 10 * ms
        if cx + w > x + width and cx > x:
            cx, cy = x, cy + row
        out.append((cls, label, cx, cy))
        cx += w
    return out


def error_key_height(font: QFont, width: float, ms: float, title: bool = True) -> float:
    fm = QFontMetrics(_key_font(font, ms))
    last = _key_layout(font, 0.0, 0.0, width, ms, title)[-1]
    return last[3] + fm.height()


def paint_error_key(p: QPainter, x: float, y: float, width: float, style: SceneStyle,
                    ms: float, title: bool = True) -> float:  # fmt: skip
    """The key to the error marks from (x, y), wrapped to `width`; returns its height."""
    p.save()
    font = _key_font(p.font(), ms)
    p.setFont(font)
    fm = QFontMetrics(font)
    for cls, text, tx, ty in _key_layout(p.font(), x, y, width, ms, title):
        p.setPen(style.ink)
        if cls == "title":
            p.drawText(QPointF(tx, ty + fm.ascent()), text)
            continue
        paint_error_mark(p, QPointF(tx + MARK_OUTER * ms, ty + fm.height() / 2), cls, style, ms)
        p.setPen(style.ink)
        p.drawText(QPointF(tx + 2 * MARK_OUTER * ms + 3 * ms, ty + fm.ascent()), text)
    p.restore()
    return error_key_height(p.font(), width, ms, title)


def _text_item(
    font: QFont,
    text: str,
    cx: float,
    cy: float,
    r: float,
    ms: float,
    also: tuple = (),
) -> Item:
    fm = QFontMetrics(font)
    halo = HALO * ms
    return Item(cx, cy, r, fm.horizontalAdvance(text) + 2 * halo, fm.height(), also)


def number_places(cx: float, cy: float, w: float, h: float, ms: float) -> list[Box]:
    """The eight places a number may take beside its mark, nearest first: right, left, above,
    below (NUMBER_GAP off the square the mark keeps clear), then the four corners. Nothing is
    slid sideways, so a number never drifts towards a neighbour."""
    d = (MARK_OUTER + NUMBER_GAP) * ms
    return [
        Box(cx + d, cy - h / 2, w, h),
        Box(cx - d - w, cy - h / 2, w, h),
        Box(cx - w / 2, cy - d - h, w, h),
        Box(cx - w / 2, cy + d, w, h),
        Box(cx + d, cy - d - h, w, h),
        Box(cx + d, cy + d, w, h),
        Box(cx - d - w, cy - d - h, w, h),
        Box(cx - d - w, cy + d, w, h),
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
) -> PlanLabels:
    """Place the labels of the planning map so that none covers another label, a virtual AP,
    an error mark, the banner or anything in `avoid` (the scale bar, measured points). Virtual
    AP labels choose first, then the wall losses, then the error numbers, largest error first.
    A number is printed only at one of its own places (number_places) where it plainly belongs
    to its mark (labels.owns); otherwise it is not printed (None) and the note counts it. The
    same holds for a picture to export: its marks still show every error by colour and shape,
    and the report lists every value."""
    bounds = Box(0, 0, size.width(), size.height())
    fixed = [Box(r.x(), r.y(), r.width(), r.height()) for r in (avoid or [])]
    b = banner_box(font, ms)
    fixed.append(Box(b.x(), b.y(), b.width(), b.height()).inflated(2 * ms))
    n = hidden_note_box(font, ms, HIDDEN_WORST, size.width())  # kept free for the note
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
    rings = error_rings(survey, state.shown_walk)
    spots = [vp.to_screen(r.x, r.y) for r in rings]
    fixed += [_box(QPointF(*c), MARK_OUTER * ms) for c in spots]
    out = PlanLabels()
    ap_texts = [str(i + 1) if numbers_only else ap_label(i, ap) for i, ap in enumerate(aps)]
    out.aps = _place_aps(ap_texts, centres, bounds, fixed, ap_font, ms)
    fixed += [bx for _t, bx in out.aps if bx is not None]
    if len(walls) <= MAX_WALL_LABELS or state.sel_wall is not None:
        _place_walls(out, survey, state, walls, table, vp, font, ms, fixed)
    # the error numbers: only where each plainly belongs to its own mark
    owner = CentreIndex(spots)
    fm = QFontMetrics(err_font)
    items: list[Item] = []
    for k, ((cx, cy), ring) in enumerate(zip(spots, rings, strict=True)):
        w, h = fm.horizontalAdvance(ring.text) + 2 * HALO * ms, fm.height()
        ok = ()
        if ring.text:
            ok = tuple(
                bx for bx in number_places(cx, cy, w, h, ms) if owner.owns(bx, k, OWN_MARGIN * ms)
            )
        items.append(Item(cx, cy, MARK_OUTER * ms, w, h, places=ok))
    order = sorted(range(len(rings)), key=lambda k: (-rings[k].size, k))
    got = place([items[k] for k in order], bounds, fixed, drop=True)
    boxes: list[Box | None] = [None] * len(rings)
    for k, bx in zip(order, got, strict=True):
        boxes[k] = bx
    out.errors = [(r.text, bx) for r, bx in zip(rings, boxes, strict=True)]
    return out


def _place_aps(
    texts: list[str], centres: list[QPointF], bounds: Box, fixed: list[Box], font: QFont,
    ms: float,
) -> list[tuple[str, Box | None]]:  # fmt: skip
    """The virtual AP labels, in AP order. A label goes where it plainly belongs to its own
    marker rather than another AP's (labels.owns); failing that its number alone does (the
    name is in the readout); failing both, the full label goes where it hides least."""
    owner = CentreIndex([(c.x(), c.y()) for c in centres])
    placer = Placer(bounds, fixed)
    r, gap = 7 * ms + 1.5 * ms, 3 * ms
    out: list[tuple[str, Box | None]] = []
    for i, (text, c) in enumerate(zip(texts, centres, strict=True)):
        got: tuple[str, Box | None] | None = None
        for t in dict.fromkeys((text, str(i + 1))):  # the label, then its number alone
            item = _text_item(font, t, c.x(), c.y(), r, ms)
            mine = tuple(bx for bx in candidates(item, gap) if owner.owns(bx, i, OWN_MARGIN * ms))
            bx = placer.put(dataclasses.replace(item, places=mine), gap, drop=True)
            if bx is not None:
                got = (t, bx)
                break
        if got is None:
            got = (text, placer.put(_text_item(font, text, c.x(), c.y(), r, ms), gap))
        out.append(got)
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
    plan = Box(vp.ox, vp.oy, survey.plan.width * vp.zoom, survey.plan.height * vp.zoom)
    placed = place(items, plan, fixed, gap=2 * ms, drop=True)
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
    labels: PlanLabels,
) -> None:
    """Walls as lines styled by material, with the losses `labels` found room for."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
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
        text, box = labels.walls.get(i, ("", None))
        if box is not None:
            _draw_label(p, text, box, style, ms)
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
    labels: PlanLabels,
) -> None:
    """Virtual APs: a square with a cross (unlike the measured AP diamonds), then the label
    `labels` placed for it."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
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
        text, box = labels.aps[i]
        if box is not None:
            _draw_label(p, text, box, style, ms)
    p.restore()


def paint_errors(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    survey: sm.Survey,
    walk: pr.WalkError,
    ms: float,
    labels: PlanLabels,
) -> None:
    """The measured points of a matched radio as error marks (the class of the largest error
    there), each with its number where `labels` found it a place of its own. No measured
    value is painted as a heat colour."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(10 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    for n, ring in enumerate(error_rings(survey, walk)):
        paint_error_mark(p, QPointF(*vp.to_screen(ring.x, ring.y)), ring.cls, style, ms)
        if n < len(labels.errors):
            text, box = labels.errors[n]
            if box is not None:
                _draw_label(p, text, box, style, ms)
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
    """The `over` hook of paint_scene for planning: walls, virtual APs, error marks, the
    banner, and a note saying how many numbers were not printed."""
    walk = state.shown_walk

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
        )
        paint_walls(p, vp, style, walls, table, state.sel_wall, ms, labels)
        if walk is not None:
            paint_errors(p, vp, style, survey, walk, ms, labels)
        if state.wall_start is not None:
            paint_wall_in_progress(p, vp, style, state.wall_start, state.hover)
        paint_virtual_aps(p, vp, style, aps, state.sel_ap, state.drag, ms, labels)
        paint_banner(p, style, ms)
        if labels.note():
            paint_hidden_note(p, style, labels.note(), ms, size.width())
        if note:
            paint_note(p, style, note, ms)

    return paint


def _lines(fm: QFontMetrics, text: str, width: float, most: int) -> list[str]:
    """`text` wrapped at spaces to `width`, at most `most` lines; a cut last line ends in an
    ellipsis (the whole text is in the side panel and the exported legend)."""
    out: list[str] = []
    words = text.split()
    while words and len(out) < most:
        line = words.pop(0)
        while words and fm.horizontalAdvance(line + " " + words[0]) <= width:
            line += " " + words.pop(0)
        out.append(line)
    if words and out:
        rest = out[-1] + " " + " ".join(words)
        out[-1] = fm.elidedText(rest, Qt.TextElideMode.ElideRight, int(width))
    return out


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
    width = max(rect.right() - kx - 8, 60.0)
    mtop = top - 2
    if with_errors:  # the key to the error marks first (it is what the marks mean), then the
        # model in the lines left (the side panel has it in full)
        title = error_key_height(p.font(), width, 1.0) <= rect.bottom() - mtop - fm.height()
        mtop += paint_error_key(p, kx, mtop, width, style, 1.0, title) + 3
    most = max(int((rect.bottom() - 2 - mtop) // fm.height()), 0)
    for i, line in enumerate(_lines(fm, text, width, most)):
        p.drawText(QPointF(kx, mtop + i * fm.height() + fm.ascent()), line)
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
    banner is part of the picture, so it cannot be cut off from it, and so is the key to the
    error marks (in a strip under the plan) when there are any."""
    f = width_px / survey.plan.width
    ms = max(1.0, width_px / 700)
    w, h = max(width_px, 1), max(round(survey.plan.height * f), 1)
    strip = round(banner_strip(QFont(), ms))
    key_h = 0
    if error_rings(survey, walk):
        key_h = round(error_key_height(QFont(), w - 16 * ms, ms) + 12 * ms)
    img = QImage(w, h + strip + key_h, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, float(strip)
    under = prediction_under(
        pred, heat_for(pred, kind, survey, False), survey.plan.width, survey.plan.height
    )
    state = PlanState(layer=kind, prediction=pred, walk=walk, compare=True)  # report: always
    over = scene_over(
        survey, state, list(survey.walls), list(survey.virtual_aps), dict(survey.wall_losses),
        numbers_only=numbers_only,
    )  # fmt: skip
    p = QPainter(img)
    paint_scene(
        p, vp, survey, plan_image, None, None, spec_for(survey), [], style,
        QSize(w, h + strip), mark_scale=ms, scale_bar=False, under=under, over=over,
        rings=False,
    )  # fmt: skip
    if key_h:
        paint_error_key(p, 8 * ms, h + strip + 6 * ms, w - 16 * ms, style, ms)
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
