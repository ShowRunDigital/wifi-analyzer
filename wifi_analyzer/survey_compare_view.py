"""Painting for the comparison and the AP positions. Qt only; the maths is in survey_compare.py
and survey_aps.py.

The difference map is drawn like the heatmap: one colour per cell, no smoothing, clipped to the
circles of the common radius around the points of both walks. Colour is never the only cue:
places that got worse also carry a horizontal-line hatch, places measured in one walk only
carry grey vertical stripes (visibly unlike every class), and unpainted paper means nobody
measured there. The walks are told apart by shape: the after walk's points are circles, the
before walk's are squares.

AP positions are diamonds. An ESTIMATE is a dashed hollow diamond labelled "AP n" (with "(low)"
after it when the confidence is low); a position placed by hand is a solid diamond with a cross
labelled "AP n (hand)". The key under the map says the same words, and the readout and tooltip
have the long form ("AP 1 estimate (low)").
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPolygonF

from . import heatmap as hm
from . import survey_aps as sa
from . import survey_compare as sc
from . import survey_model as sm
from .labels import Box, Item, place
from .survey_view import HALO, SceneStyle, coverage_mask, masked_layer, paint_scene
from .viewport import Viewport


def diff_fill(cls: int, dark_paper: bool) -> QColor:
    """The colour of a class (drawn at HEAT_ALPHA over the paper)."""
    return QColor((sc.DIFF_HEX_DARK if dark_paper else sc.DIFF_HEX_LIGHT)[cls])


def diff_shown(cls: int, dark_paper: bool) -> QColor:
    return QColor(*sc.diff_rgb(cls, dark_paper))


def diff_images(dg: sc.DiffGrid, dark_paper: bool) -> tuple[QImage, QImage | None, QImage | None]:
    """(colour image, worse-areas mask, not-comparable mask), one pixel per grid cell."""
    fills = [diff_fill(i, dark_paper) for i in range(sc.N_CLASSES)]
    n = dg.cols * dg.rows
    colour, worse, stripe = bytearray(4 * n), bytearray(4 * n), bytearray(4 * n)
    any_worse = any_stripe = False
    alpha = round(255 * hm.HEAT_ALPHA)
    for i, cls in enumerate(dg.classes):
        k = 4 * i
        if cls < sc.N_CLASSES:
            c = fills[cls]
            colour[k : k + 4] = bytes(
                (c.blue() * alpha // 255, c.green() * alpha // 255, c.red() * alpha // 255, alpha)
            )
            if cls in (sc.C_MUCH_WORSE, sc.C_WORSE):
                any_worse = True
                worse[k : k + 4] = b"\xff\xff\xff\xff"
        elif cls == sc.C_NOT_COMPARABLE:
            any_stripe = True
            stripe[k : k + 4] = b"\xff\xff\xff\xff"
    fmt = QImage.Format.Format_ARGB32_Premultiplied

    def image(raw: bytearray) -> QImage:
        return QImage(bytes(raw), dg.cols, dg.rows, 4 * dg.cols, fmt).copy()

    return (
        image(colour),
        image(worse) if any_worse else None,
        image(stripe) if any_stripe else None,
    )


def _lines_tile(ink: QColor, vertical: bool, period: int = 6) -> QImage:
    tile = QImage(period, period, QImage.Format.Format_ARGB32_Premultiplied)
    tile.fill(Qt.GlobalColor.transparent)
    p = QPainter(tile)
    c = QColor(ink)
    c.setAlpha(230)
    p.setPen(QPen(c, 1.5))
    h = period / 2
    if vertical:
        p.drawLine(QPointF(h, 0), QPointF(h, period))
    else:
        p.drawLine(QPointF(0, h), QPointF(period, h))
    p.end()
    return tile


def worse_tile(ink: QColor) -> QImage:
    return _lines_tile(ink, vertical=False, period=5)


def stripe_tile(ink: QColor) -> QImage:
    return _lines_tile(ink, vertical=True, period=6)


def _patterned(tile: QImage, mask: QImage, size: QSize) -> QImage:
    out = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    hp = QPainter(out)
    hp.fillRect(out.rect(), QBrush(tile))
    hp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    hp.drawImage(0, 0, mask)
    hp.end()
    return out


def diff_under(cmp: sc.Comparison, kind: str, images: tuple, coverage: QImage | None):
    """The `under` hook of paint_scene: the difference layer of one kind."""
    dg = cmp.diffs[kind]
    colour, worse, stripe = images

    def paint(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, _ms: float) -> None:
        plan = QRectF(0, 0, cmp.after.plan.width, cmp.after.plan.height)
        extent = QRectF(0, 0, dg.cols * dg.cell_px, dg.rows * dg.cell_px)
        p.drawImage(0, 0, masked_layer(vp, plan, extent, colour, coverage, size))
        if worse is not None:
            layer = masked_layer(vp, plan, extent, worse, coverage, size)
            p.drawImage(0, 0, _patterned(worse_tile(style.paper_ink), layer, size))
        if stripe is not None:
            layer = masked_layer(vp, plan, extent, stripe, coverage, size)
            ink = QColor(style.muted)
            p.drawImage(0, 0, _patterned(stripe_tile(ink), layer, size))

    return paint


def paint_walk_points(
    p: QPainter, vp: Viewport, cmp: sc.Comparison, style: SceneStyle, ms: float
) -> None:
    """After-walk points as circles, before-walk points as squares, all plain (a ring has no
    band here: the difference is what the map shows)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(style.ink, 1.5 * ms))
    p.setBrush(style.ink)
    for pt in (*cmp.before.points, *cmp.after.points):  # labels keep clear of every point
        sx, sy = vp.to_screen(pt.x, pt.y)
        style.avoid.append(QRectF(sx - 7.5 * ms, sy - 7.5 * ms, 15 * ms, 15 * ms))
    for pt in cmp.before.points:
        sx, sy = vp.to_screen(pt.x, pt.y)
        p.drawRect(QRectF(sx - 3 * ms, sy - 3 * ms, 6 * ms, 6 * ms))
    p.setBrush(Qt.BrushStyle.NoBrush)  # hollow, so a square at the same place shows inside it
    for pt in cmp.after.points:
        sx, sy = vp.to_screen(pt.x, pt.y)
        p.drawEllipse(QPointF(sx, sy), 6 * ms, 6 * ms)
    p.restore()


def _diamond(c: QPointF, r: float) -> QPolygonF:
    return QPolygonF(
        [QPointF(c.x(), c.y() - r), QPointF(c.x() + r, c.y()), QPointF(c.x(), c.y() + r),
         QPointF(c.x() - r, c.y())]
    )  # fmt: skip


def mark_label(pos: sa.ApPosition) -> str:
    """Everything the label says, for the readout and tooltip."""
    if not pos.is_estimate:
        return f"AP {pos.number} (placed by hand)"
    return f"AP {pos.number} estimate" + (" (low)" if pos.low else "")


def mark_short(pos: sa.ApPosition) -> str:
    """What is written beside the diamond (screen, PNG and PDF alike): the number, '(low)' for
    a low-confidence estimate and '(hand)' for a position placed by hand. The key explains
    them; the readout has the long form."""
    if not pos.is_estimate:
        return f"AP {pos.number} (hand)"
    return f"AP {pos.number}" + (" (low)" if pos.low else "")


def paint_ap_marks(
    p: QPainter,
    vp: Viewport,
    style: SceneStyle,
    marks: list[sa.ApPosition],
    ms: float,
    size: QSize | None = None,
) -> None:
    """AP positions with their labels (a paper-coloured halo keeps the text readable on any
    colour). Estimates are dashed and hollow, positions placed by hand solid with a cross."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = p.font()
    font.setPixelSize(max(round(11 * ms), 6))
    font.setBold(True)
    p.setFont(font)
    boxes = mark_label_boxes(vp, marks, ms, font, size, style.avoid)
    for m, box in zip(marks, boxes, strict=True):
        sx, sy = vp.to_screen(m.x, m.y)
        c, r = QPointF(sx, sy), 8 * ms
        if m.is_estimate:
            pen = QPen(style.ink, 2 * ms, Qt.PenStyle.DashLine if m.low else Qt.PenStyle.SolidLine)
            if m.low:
                pen.setDashPattern([2.0, 2.0])
            p.setPen(pen)
            p.setBrush(style.paper)
            p.drawPolygon(_diamond(c, r))
        else:
            p.setPen(QPen(style.ink, 1.5 * ms))
            p.setBrush(style.accent)
            p.drawPolygon(_diamond(c, r))
            p.setPen(QPen(style.paper, 1.5 * ms))
            p.drawLine(QPointF(sx - 0.45 * r, sy), QPointF(sx + 0.45 * r, sy))
            p.drawLine(QPointF(sx, sy - 0.45 * r), QPointF(sx, sy + 0.45 * r))
        text = mark_short(m)
        at = QPointF(box.x + HALO * ms, box.y + QFontMetrics(font).ascent())
        halo = HALO * ms
        p.setPen(style.paper)
        for dx, dy in ((-halo, 0), (halo, 0), (0, -halo), (0, halo)):
            p.drawText(at + QPointF(dx, dy), text)
        p.setPen(style.ink)
        p.drawText(at, text)
    p.restore()


def mark_label_boxes(
    vp: Viewport,
    marks: list[sa.ApPosition],
    ms: float,
    font: QFont,
    size: QSize | None,
    avoid: list[QRectF] | None = None,
) -> list[Box]:
    """The box of each AP label: beside its diamond, clear of the other diamonds and labels
    and of `avoid` (screen rectangles: measured points, the scale bar)."""
    fm = QFontMetrics(font)
    halo = HALO * ms
    items, fixed = [], [Box(r.x(), r.y(), r.width(), r.height()) for r in (avoid or [])]
    for m in marks:
        sx, sy = vp.to_screen(m.x, m.y)
        text = mark_short(m)
        items.append(Item(sx, sy, 8 * ms, fm.horizontalAdvance(text) + 2 * halo, fm.height()))
        fixed.append(Box(sx - 9 * ms, sy - 9 * ms, 18 * ms, 18 * ms))
    bounds = (
        Box(0, 0, size.width(), size.height()) if size is not None else Box(-1e9, -1e9, 2e9, 2e9)
    )
    return place(items, bounds, fixed, gap=3 * ms)


def ap_over(marks: list[sa.ApPosition]):
    def paint(p: QPainter, vp: Viewport, style: SceneStyle, size: QSize, ms: float) -> None:
        paint_ap_marks(p, vp, style, marks, ms, size)

    return paint


def diff_hover_text(cmp: sc.Comparison, kind: str, x: float, y: float) -> str:
    return cmp.diffs[kind].text_at(x, y)


# ---------------------------------------------------------------------------------- legends
def paint_diff_legend(
    p: QPainter, rect: QRectF, cmp: sc.Comparison, kind: str, style: SceneStyle
) -> None:
    """The five classes, the two pattern keys and the shapes of the two walks' points."""
    fm = QFontMetrics(p.font())
    x0, y0 = rect.left() + 8, rect.top() + 6
    p.setPen(style.ink)
    p.drawText(
        QPointF(x0, y0 + fm.ascent()),
        f"Difference in {sc.DIFF_TITLES[kind]}: after minus before (dB)",
    )
    sw_w, sw_h = 80.0, 14.0
    top = y0 + fm.height() + 6
    heads = ("much worse", "worse", "unchanged", "better", "much better")
    ranges = (
        f"below -{sc.MUCH_DB:g}",
        f"-{sc.MUCH_DB:g} to -{sc.NOISE_BAND_DB:g}",
        f"within {sc.NOISE_BAND_DB:g}",
        f"+{sc.NOISE_BAND_DB:g} to +{sc.MUCH_DB:g}",
        f"above +{sc.MUCH_DB:g}",
    )
    for i in range(sc.N_CLASSES):
        box = QRectF(x0 + i * sw_w, top, sw_w - 4, sw_h)
        p.fillRect(box, style.paper)
        c = diff_fill(i, style.dark_paper)
        c.setAlphaF(hm.HEAT_ALPHA)
        p.fillRect(box, c)
        if i in (sc.C_MUCH_WORSE, sc.C_WORSE):
            p.fillRect(box, QBrush(worse_tile(style.paper_ink)))
        p.setPen(QPen(style.muted, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(box)
        p.setPen(style.ink)
        p.drawText(QPointF(box.left(), box.bottom() + 4 + fm.ascent()), heads[i])
        p.drawText(QPointF(box.left(), box.bottom() + 4 + fm.height() + fm.ascent()), ranges[i])
    kx = x0 + sc.N_CLASSES * sw_w + 12
    ky = y0 + 2
    sw = QRectF(kx, ky, 22, 14)
    p.fillRect(sw, style.paper)
    p.fillRect(sw, QBrush(stripe_tile(style.muted)))
    p.setPen(QPen(style.muted, 1))
    p.drawRect(sw)
    p.setPen(style.ink)
    p.drawText(QPointF(kx + 30, ky + fm.ascent()), "Not comparable: one walk only")
    ky += fm.height() + 4
    sw = QRectF(kx, ky, 22, 14)
    p.fillRect(sw, style.surface)  # unpainted: nothing on it, so it is the legend's own ground
    p.setPen(QPen(style.muted, 1, Qt.PenStyle.DashLine))
    p.drawRect(sw)
    p.setPen(style.ink)
    radius = cmp.after.scale.format_length(cmp.radius_m)
    p.drawText(QPointF(kx + 30, ky + fm.ascent()), f"Not painted: not within {radius} of both")
    ky += fm.height() + 4
    p.drawText(
        QPointF(kx, ky + fm.ascent()),
        "Circles: after walk. Squares: before walk.",
    )
    ky += fm.height() + 2
    p.drawText(
        QPointF(kx, ky + fm.ascent()),
        f"Hatched: got worse. Within {sc.NOISE_BAND_DB:g} dB is noise.",
    )


def paint_ap_key(p: QPainter, rect: QRectF, style: SceneStyle) -> None:
    """One line at the bottom of a legend: what the diamonds mean."""
    fm = QFontMetrics(p.font())
    y = rect.bottom() - fm.height() - 3
    x = rect.left() + 8
    cy = y + fm.height() / 2
    first = "AP n: estimated position (dashed; (low) = low confidence)"
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(style.ink, 1.5, Qt.PenStyle.DashLine)
    pen.setDashPattern([2.0, 2.0])
    p.setPen(pen)
    p.setBrush(style.paper)
    p.drawPolygon(_diamond(QPointF(x + 7, cy), 6))
    p.setPen(style.ink)
    p.drawText(QPointF(x + 18, y + fm.ascent()), first)
    x2 = x + 18 + fm.horizontalAdvance(first) + 24
    p.setPen(QPen(style.ink, 1))
    p.setBrush(style.accent)
    p.drawPolygon(_diamond(QPointF(x2 + 7, cy), 6))
    p.setPen(style.ink)
    p.drawText(QPointF(x2 + 18, y + fm.ascent()), "AP n (hand): placed by hand")
    p.restore()


# ----------------------------------------------------------------------------- exports
def render_diff_image(
    cmp: sc.Comparison, kind: str, plan_image: QImage | None, width_px: int,
    marks: list[sa.ApPosition] | None = None,
) -> QImage:  # fmt: skip
    """One difference map on white paper, `width_px` wide, for reports: marks are enlarged
    to stay readable when the picture is printed smaller. The legend is drawn by the report."""
    f = width_px / cmp.after.plan.width
    w, h = max(width_px, 1), max(round(cmp.after.plan.height * f), 1)
    img = QImage(w, h, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    cover = coverage_mask(cmp.coverage_survey())
    under = diff_under(cmp, kind, diff_images(cmp.diffs[kind], False), cover)
    ms = max(1.0, w / 700)
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, 0.0
    p = QPainter(img)

    def over(pp: QPainter, v: Viewport, st: SceneStyle, size: QSize, m: float) -> None:
        paint_walk_points(pp, v, cmp, st, m)
        if marks:
            paint_ap_marks(pp, v, st, marks, m, size)

    paint_scene(
        p, vp, cmp.after, plan_image, None, None, hm.LayerSpec(kind), [], style, QSize(w, h),
        mark_scale=ms, scale_bar=False, under=under, over=over, rings=False,
    )  # fmt: skip
    p.end()
    return img


def render_ap_image(
    snap: sm.Survey, plan_image: QImage | None, marks: list[sa.ApPosition], width_px: int
) -> QImage:
    """The plan with the measured points (numbered) and the AP positions, for reports."""
    f = width_px / snap.plan.width
    w, h = max(width_px, 1), max(round(snap.plan.height * f), 1)
    img = QImage(w, h, QImage.Format.Format_RGB32)
    style = SceneStyle(False, QColor("#ffffff"), QColor("#666666"), QColor("#0f6cbd"))
    img.fill(style.paper)
    vp = Viewport()
    vp.zoom, vp.ox, vp.oy = f, 0.0, 0.0
    p = QPainter(img)
    paint_scene(
        p, vp, snap, plan_image, None, None, hm.LayerSpec(hm.STRONGEST), [], style,
        QSize(w, h), numbers=False, mark_scale=max(1.0, w / 700), scale_bar=False,
        over=ap_over(marks),
    )  # fmt: skip
    p.end()
    return img
