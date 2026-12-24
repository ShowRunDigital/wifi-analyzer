"""Predictive planning: the maths. Pure Python, no Qt. A PREDICTION is never a measurement.

Model (the facts below were gathered on 2026-12-24; everything else is this project's choice):

    L(dB) = 20 log10(f_MHz) + N log10(d_m) + Pf(n) - 28        ITU-R P.1238 indoor model

with Pf(n) = 0 because the planner has one floor. The office exponent N = 31 at 5.2 GHz was
read from a SECONDARY source (https://en.wikipedia.org/wiki/ITU_model_for_indoor_attenuation);
the ITU text itself was not read. There is no verified N for 2.4 or 6 GHz: the band centre
frequencies and the exponent used there are PROJECT ASSUMPTIONS.

The received level of a virtual AP at a place is EIRP - L(d) - the loss of every wall that the
straight line from the AP to that place touches or crosses (each wall counted once; pieces of
one loss that meet end to end in a straight line are one wall, see _joined). The
receive antenna is taken as 0 dBi. Within 1 m of an AP the loss is held at its 1 m value (a
free-space-like floor), so no place is predicted stronger than 1 m from the antenna.

Why the default exponent is 20 and not 31: N = 31 is a fitted office value that already
allows for the walls and furniture of a typical office, so adding drawn walls on top of it
counts some obstruction twice. N = 20 is the free-space exponent (L is then within half a dB of
free-space loss), so the walls the engineer draws are the only obstruction and nothing is
counted twice. N is editable and saved with the survey.

A grid cell holds the value at its centre, so a wall that passes through a cell without
passing its centre is seen only through the cell that is on the other side of it.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from . import heatmap as hm
from . import parse
from . import survey_model as sm

PREDICT_STRONGEST = "predict-strongest"
PREDICT_SECOND = "predict-second"
PREDICT_TITLES = {
    PREDICT_STRONGEST: "Predicted strongest AP",
    PREDICT_SECOND: "Predicted second-strongest AP",
}
BANNER = "PREDICTION, not a measurement"

# Band centre frequencies (MHz). 5200 is the frequency the office exponent was given at; the
# other two are project assumptions (a mid-band value, not a channel).
BAND_MHZ: dict[str, float] = {parse.BAND_24: 2437.0, parse.BAND_5: 5200.0, parse.BAND_6: 6175.0}
FLOOR_M = 1.0  # a free-space-like floor: nothing is predicted stronger than at 1 m
OFFSET_DB = 28.0
MIN_WORK_NOTE = 4_000_000  # estimated wall tests above which the UI says it takes a while

MODEL_TEXT = (
    "Model: ITU-R P.1238 indoor model, L(dB) = 20 log10(f in MHz) + N log10(d in m) + Pf(n) - "
    "28, with Pf = 0 (one floor). The office exponent N = 31 at 5.2 GHz was read from a "
    "secondary source (Wikipedia, 'ITU model for indoor attenuation'); the ITU text itself was "
    "not read. There is no verified N for 2.4 or 6 GHz: the band frequencies used (2437, 5200 "
    "and 6175 MHz) and the exponent there are project assumptions. Predicted level = EIRP - L - "
    "the loss of every wall the straight line from the AP crosses; the receive antenna is "
    "taken as 0 dBi. The loss within 1 m of an AP is held at its 1 m value."
)
EXPONENT_NOTE = (
    "Default N = 20 (free space). N = 31 is the ITU-R P.1238 office value at 5.2 GHz and it "
    "already allows for some walls, so using it together with drawn walls would count some "
    "obstruction twice (double-count); use 31 only for an office with few or no drawn walls. "
    "Both are only estimates."
)
LIMITS_TEXT = (
    "A prediction is not a measurement. It ignores doors, furniture, people, floors, "
    "reflections and interference, treats every wall as a straight line of one loss value, and "
    "draws each cell from its centre. Wall losses are planning estimates that published "
    "sources disagree on widely."
)


def band_mhz(band: str) -> float:
    try:
        return BAND_MHZ[band]
    except KeyError:
        raise ValueError("the band must be 2.4 GHz, 5 GHz or 6 GHz") from None


def path_loss_db(f_mhz: float, n: float, d_m: float) -> float:
    """L = 20 log10(f) + N log10(d) - 28, with d held at FLOOR_M or more."""
    return 20.0 * math.log10(f_mhz) + n * math.log10(max(d_m, FLOOR_M)) - OFFSET_DB


# ------------------------------------------------------------------------------ geometry
Pt = tuple[float, float]


def _orient(p: Pt, q: Pt, r: Pt) -> int:
    v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (v > 0) - (v < 0)


def _within(p: Pt, q: Pt, r: Pt) -> bool:
    """r (known to be on the line through p and q) lies inside the box of p and q."""
    return min(p[0], q[0]) <= r[0] <= max(p[0], q[0]) and min(p[1], q[1]) <= r[1] <= max(p[1], q[1])


def segments_intersect(a: Pt, b: Pt, c: Pt, d: Pt) -> bool:
    """True if the closed segments ab and cd share a point: a proper crossing, an end on the
    other segment, a shared end, a collinear overlap or a collinear touch. Collinear segments
    with a gap between them do not intersect."""
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    if o1 != o2 and o3 != o4:
        return True
    return (
        (o1 == 0 and _within(a, b, c))
        or (o2 == 0 and _within(a, b, d))
        or (o3 == 0 and _within(c, d, a))
        or (o4 == 0 and _within(c, d, b))
    )


def point_segment_distance(p: Pt, a: Pt, b: Pt) -> float:
    """Distance from point p to the closed segment ab (for picking a wall with the mouse)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 == 0.0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


# ------------------------------------------------------------------------------ the inputs
@dataclass(frozen=True)
class PlanInput:
    """Everything a prediction depends on, frozen. A result carries the PlanInput it was
    computed from (its token), so it can be told apart from one for other inputs."""

    plan_w: int
    plan_h: int
    px_per_m: float
    walls: tuple[sm.Wall, ...]
    wall_dbs: tuple[float, ...]  # the loss of each wall, from the table or its own value
    losses: tuple[tuple[str, float], ...]  # the material table (an edit invalidates a result)
    aps: tuple[sm.VirtualAp, ...]
    exponent_n: float


def missing_input_reason(survey: sm.Survey) -> str:
    """Why no prediction can be made, or '' if one can."""
    if not survey.scale.px_per_m:
        return "No prediction without a scale: set the scale first (Set scale)."
    if not survey.virtual_aps:
        return "Place a virtual AP to see a prediction."
    return ""


def wall_db(wall: sm.Wall, table: dict[str, float]) -> float:
    return float(wall.loss_db) if wall.material == sm.MATERIAL_CUSTOM else table[wall.material]


def input_from(survey: sm.Survey) -> PlanInput | None:
    """The frozen inputs of a prediction, or None if the survey has no scale (no prediction is
    ever made without one)."""
    ppm = survey.scale.px_per_m
    if not ppm:
        return None
    table = dict(survey.wall_losses)
    return PlanInput(
        plan_w=survey.plan.width,
        plan_h=survey.plan.height,
        px_per_m=ppm,
        walls=tuple(survey.walls),
        wall_dbs=tuple(wall_db(w, table) for w in survey.walls),
        losses=tuple(sorted(table.items())),
        aps=tuple(survey.virtual_aps),
        exponent_n=survey.exponent_n,
    )


def _joined(
    walls: list[tuple[Pt, Pt, float]],
) -> list[tuple[Pt, Pt, float]]:
    """Walls of one loss that run in one straight line and meet end to end (they share an
    end point and lie on opposite sides of it) are one wall drawn in pieces: they are joined,
    so a path that passes exactly through the joint is counted once, not once per piece. Walls
    that meet at an angle (a real corner), that have a gap, that overlap or that differ in
    loss are never joined, so nothing is ever counted less than it is."""
    out = list(walls)
    merged = True
    while merged:
        merged = False
        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                (a0, a1, da), (b0, b1, db) = out[i], out[j]
                if da != db:
                    continue
                for s, pa in ((a0, a1), (a1, a0)):
                    for s2, pb in ((b0, b1), (b1, b0)):
                        if s != s2 or _orient(pa, s, pb) != 0:
                            continue
                        if (pa[0] - s[0]) * (pb[0] - s[0]) + (pa[1] - s[1]) * (pb[1] - s[1]) < 0:
                            out[i] = (pa, pb, da)
                            del out[j]
                            merged = True
                            break
                    if merged:
                        break
                if merged:
                    break
            if merged:
                break
    return out


def _boxes(inp: PlanInput) -> list[tuple[float, float, float, float, Pt, Pt, float]]:
    pieces = [
        ((w.x1, w.y1), (w.x2, w.y2), db) for w, db in zip(inp.walls, inp.wall_dbs, strict=True)
    ]
    return [
        (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]), p, q, db)
        for p, q, db in _joined(pieces)
    ]


def _walls_between(boxes: list, ax: float, ay: float, bx: float, by: float) -> float:
    lo_x, hi_x = (ax, bx) if ax <= bx else (bx, ax)
    lo_y, hi_y = (ay, by) if ay <= by else (by, ay)
    total = 0.0
    a, b = (ax, ay), (bx, by)
    for x0, y0, x1, y1, p, q, db in boxes:
        if x1 < lo_x or x0 > hi_x or y1 < lo_y or y0 > hi_y:
            continue
        if segments_intersect(a, b, p, q):
            total += db
    return total


def _rx(inp: PlanInput, boxes: list, ap: sm.VirtualAp, x: float, y: float) -> float:
    d_m = math.hypot(x - ap.x, y - ap.y) / inp.px_per_m
    loss = path_loss_db(band_mhz(ap.band), inp.exponent_n, d_m)
    return (ap.eirp_dbm - loss) - _walls_between(boxes, ap.x, ap.y, x, y)


def rx_dbm(inp: PlanInput, ap: sm.VirtualAp, x: float, y: float) -> float:
    """The predicted level of one virtual AP at plan position (x, y), in dBm."""
    return _rx(inp, _boxes(inp), ap, x, y)


def estimate_work(inp: PlanInput) -> float:
    """Rough number of wall tests compute() makes."""
    cells = min(hm.MAX_CELLS, inp.plan_w * inp.plan_h)
    return cells * len(inp.aps) * max(len(inp.walls), 1)


# ------------------------------------------------------------------------------ the grids
@dataclass(frozen=True)
class Prediction:
    token: PlanInput
    cols: int
    rows: int
    cell_px: int
    strongest: list[float]
    second: list[float]
    best: list[int]  # index of the strongest virtual AP in each cell (-1: none)

    def index_at(self, x: float, y: float) -> int | None:
        return hm.cell_index(x, y, self.cell_px, self.cols, self.rows)

    def grid(self, kind: str) -> hm.HeatGrid:
        """The layer as a heat grid the measured-heatmap painter can draw. Nothing in it is a
        measured point, so `held` is empty and no cell fades."""
        values = self.strongest if kind == PREDICT_STRONGEST else self.second
        return hm.HeatGrid(
            self.cols,
            self.rows,
            self.cell_px,
            list(values),
            [0.0] * len(values),
            1.0,
            {},
        )


def compute(
    inp: PlanInput,
    max_cells: int = hm.MAX_CELLS,
    cancel: Callable[[], bool] | None = None,
) -> Prediction:
    """Predict every cell; raises hm.Cancelled if cancel() turns true (checked every row)."""
    cell = max(1, math.ceil(math.sqrt(inp.plan_w * inp.plan_h / max_cells)))
    cols, rows = math.ceil(inp.plan_w / cell), math.ceil(inp.plan_h / cell)
    boxes = _boxes(inp)
    strongest = [float(sm.NOT_HEARD_DBM)] * (cols * rows)
    second = [float(sm.NOT_HEARD_DBM)] * (cols * rows)
    best = [-1] * (cols * rows)
    for r in range(rows):
        if cancel is not None and cancel():
            raise hm.Cancelled
        cy = (r + 0.5) * cell
        for c in range(cols):
            cx = (c + 0.5) * cell
            top = sec = -math.inf
            which = -1
            for i, ap in enumerate(inp.aps):
                v = _rx(inp, boxes, ap, cx, cy)
                if v > top:
                    sec, top, which = top, v, i
                elif v > sec:
                    sec = v
            k = r * cols + c
            if which >= 0:
                strongest[k], best[k] = top, which
            if sec > -math.inf:
                second[k] = sec
    return Prediction(inp, cols, rows, cell, strongest, second, best)


# ------------------------------------------------------------- prediction against a walk
@dataclass(frozen=True)
class PointError:
    point: int  # 0-based index into the survey's points (the report numbers them from 1)
    ap: int  # index of the virtual AP
    measured_dbm: int
    predicted_dbm: float
    error_db: float  # predicted - measured: positive means the prediction was too optimistic


@dataclass(frozen=True)
class ErrorSummary:
    n: int
    bias_db: float  # mean of the signed errors
    mae_db: float  # mean absolute error
    rmse_db: float
    worst_over_db: float  # the largest signed error (most optimistic)
    worst_under_db: float  # the smallest signed error (most pessimistic)


@dataclass(frozen=True)
class WalkError:
    entries: tuple[PointError, ...]
    summary: ErrorSummary | None
    per_ap: tuple[tuple[int, ErrorSummary], ...]
    not_heard: int  # (point, AP) pairs where the matched radio was not heard: no error is made up
    matched_aps: int  # virtual APs matched to a radio that was heard somewhere
    unheard_matches: int  # virtual APs matched to a radio no point heard
    points: int


def summarise(errors: list[float]) -> ErrorSummary | None:
    if not errors:
        return None
    n = len(errors)
    return ErrorSummary(
        n=n,
        bias_db=sum(errors) / n,
        mae_db=sum(abs(e) for e in errors) / n,
        rmse_db=math.sqrt(sum(e * e for e in errors) / n),
        worst_over_db=max(errors),
        worst_under_db=min(errors),
    )


def _radio_key(points: tuple[sm.Point, ...], bssid: str) -> str | None:
    """The AP key (heatmap.ap_key) of the radio that has this BSSID, or None if never heard."""
    for p in points:
        for r in p.readings:
            if r.bssid == bssid:
                return hm.ap_key(r)
    return None


def compare_walk(
    inp: PlanInput,
    points: tuple[sm.Point, ...],
    cancel: Callable[[], bool] | None = None,
) -> WalkError:
    """The prediction of each matched virtual AP against what the walk measured of its radio.
    Only points that heard the radio count; where it was not heard no error is invented (the
    -100 dBm 'not heard' stand-in is not a measurement)."""
    boxes = _boxes(inp)
    entries: list[PointError] = []
    not_heard = matched = unheard = 0
    for i, ap in enumerate(inp.aps):
        if ap.match_bssid is None:
            continue
        key = _radio_key(points, ap.match_bssid)
        if key is None:
            unheard += 1
            continue
        matched += 1
        for n, p in enumerate(points):
            if cancel is not None and n % 64 == 0 and cancel():
                raise hm.Cancelled
            got = [r.rssi_dbm for r in p.readings if hm.ap_key(r) == key]
            if not got:
                not_heard += 1
                continue
            measured = max(got)
            predicted = _rx(inp, boxes, ap, p.x, p.y)
            entries.append(PointError(n, i, measured, predicted, predicted - measured))
    entries.sort(key=lambda e: (e.point, e.ap))
    per_ap = []
    for i in sorted({e.ap for e in entries}):
        s = summarise([e.error_db for e in entries if e.ap == i])
        assert s is not None
        per_ap.append((i, s))
    return WalkError(
        tuple(entries),
        summarise([e.error_db for e in entries]),
        tuple(per_ap),
        not_heard,
        matched,
        unheard,
        len(points),
    )


def summary_text(w: WalkError) -> str:
    """The summary in words, with what it does and does not describe."""
    s = w.summary
    if s is None:
        if w.unheard_matches and not w.matched_aps:
            return "No comparison: the matched radio was not heard at any measured point."
        return "No comparison: match a virtual AP to a measured radio first."
    plural = "point" if s.n == 1 else "points"
    text = (
        f"Error = predicted minus measured, over {s.n} {plural}: mean {s.bias_db:+.1f} dB "
        f"(+ means the prediction was too optimistic), typical size {s.mae_db:.1f} dB, RMS "
        f"{s.rmse_db:.1f} dB, from {s.worst_under_db:+.1f} to {s.worst_over_db:+.1f} dB. "
    )
    if w.not_heard:
        text += f"{w.not_heard} point(s) did not hear the matched radio and are not counted. "
    text += (
        "This describes only this walk and the radios matched here; it says nothing about "
        "other places, bands or walls."
    )
    if s.n < 10:
        text += " Fewer than 10 points: too few for the summary to mean much."
    return text
