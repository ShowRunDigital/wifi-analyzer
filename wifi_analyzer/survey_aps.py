"""Estimated access point positions, and positions placed by hand. Pure Python, no Qt.

Method (this project's choice, not a standard, and always shown as an ESTIMATE): a radio is
the unit of the AP inventory (heatmap.ap_key split by band and channel). For each radio take
the points where it was heard and keep the TOP_K strongest readings (one per point). The
estimate is the centroid of those points, each weighted by the power of its reading relative
to the strongest one (10 ** (dB below the strongest / 10)). So an AP heard much louder at one
point than anywhere else is placed at that point, and one heard about equally at several
points is placed between them. It can never lie outside the walked points: an AP outside the
walked area is placed at its edge, and that is flagged.

Confidence is LOW, with the reasons listed, when any of these holds; otherwise it is FAIR (it
is never "high": a position inferred from signal strength alone is an estimate):
  * it was heard at fewer than MIN_POINTS points;
  * its strongest reading is below WEAK_DBM (it was never heard near);
  * the readings that were used are spread out (some farther than SPREAD_RADII radii from
    the estimate), so they point in different directions;
  * its strongest reading is on the edge of the walked area (the boundary of the convex hull
    of all measured points), so the AP may be beyond it.

A position placed by hand (Survey.ap_positions, keyed by a BSSID of the radio) wins over the
estimate and is shown differently; the estimate is kept next to it for comparison.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import heatmap as hm
from . import survey_model as sm

if TYPE_CHECKING:  # analysis imports this module, so only the type is needed here
    from . import analysis as an

TOP_K = 4
MIN_POINTS = 3
WEAK_DBM = -75
SPREAD_RADII = 2.0
SOURCE_ESTIMATE, SOURCE_MANUAL = "estimate", "by hand"
CONF_LOW, CONF_FAIR = "low", "fair"


@dataclass(frozen=True)
class ApPosition:
    number: int  # the AP inventory number
    x: float  # plan pixels: the position that is shown
    y: float
    source: str  # SOURCE_ESTIMATE or SOURCE_MANUAL
    confidence: str  # CONF_LOW or CONF_FAIR for an estimate; "" for a position set by hand
    reasons: tuple[str, ...]  # why the confidence is low, in words
    points_used: int  # readings the estimate used
    estimate: tuple[float, float] | None  # the estimate, even when a hand position is shown

    @property
    def is_estimate(self) -> bool:
        return self.source == SOURCE_ESTIMATE

    @property
    def low(self) -> bool:
        return self.is_estimate and self.confidence == CONF_LOW


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def boundary_points(points: list[tuple[float, float]]) -> set[tuple[float, float]]:
    """The points on the boundary of their convex hull: its corners AND the points lying on
    its sides (a walk along a wall is on the edge of the walked area)."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return set(pts)

    def half(seq: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for p in seq:
            while len(out) >= 2 and _cross(out[-2], out[-1], p) < 0:
                out.pop()  # keeps collinear points: they are on a side
            out.append(p)
        return out

    lower, upper = half(pts), half(pts[::-1])
    hull = set(lower) | set(upper)
    if all(_cross(pts[0], pts[1], p) == 0 for p in pts[2:]):  # all in one line
        return set(pts)
    return hull


def _heard(snap: sm.Survey, inv: tuple[an.ApEntry, ...]) -> dict[int, list[tuple[int, int]]]:
    """Per inventory number: (rssi, point index) of the strongest reading at each point."""
    numbers = {(e.key, e.band, e.channel): e.number for e in inv}
    heard: dict[int, list[tuple[int, int]]] = {}
    for n, p in enumerate(snap.points):
        best: dict[int, int] = {}
        for r in p.readings:
            num = numbers.get((hm.ap_key(r), r.band, r.channel))
            if num is not None and r.rssi_dbm > best.get(num, -1000):
                best[num] = r.rssi_dbm
        for num, rssi in best.items():
            heard.setdefault(num, []).append((rssi, n))
    return heard


def _radius_px(snap: sm.Survey) -> float:
    ppm = snap.scale.px_per_m
    if ppm:
        return snap.radius_m * ppm
    return 0.25 * max(snap.plan.width, snap.plan.height)


def estimate_positions(snap: sm.Survey, inv: tuple[an.ApEntry, ...]) -> dict[int, ApPosition]:
    """The estimated position of every radio in the inventory (by inventory number)."""
    heard = _heard(snap, inv)
    edge = boundary_points([(p.x, p.y) for p in snap.points])
    radius_px = _radius_px(snap)
    out: dict[int, ApPosition] = {}
    for number, readings in heard.items():
        readings.sort(key=lambda t: (-t[0], t[1]))
        top = readings[:TOP_K]
        best = top[0][0]
        weights = [10 ** ((rssi - best) / 10.0) for rssi, _ in top]
        total = sum(weights)
        xs = [snap.points[n].x for _, n in top]
        ys = [snap.points[n].y for _, n in top]
        x = sum(w * v for w, v in zip(weights, xs, strict=True)) / total
        y = sum(w * v for w, v in zip(weights, ys, strict=True)) / total
        reasons: list[str] = []
        if len(readings) < MIN_POINTS:
            reasons.append(
                f"heard at only {len(readings)} point{'' if len(readings) == 1 else 's'}"
            )
        if best < WEAK_DBM:
            reasons.append(f"never heard stronger than {best} dBm")
        spread = max(math.hypot(px - x, py - y) for px, py in zip(xs, ys, strict=True))
        if spread > SPREAD_RADII * radius_px:
            reasons.append("the readings it was placed from are spread far apart")
        strongest_point = snap.points[top[0][1]]
        if (strongest_point.x, strongest_point.y) in edge:
            reasons.append("strongest at the edge of the walked area, so it may be beyond it")
        out[number] = ApPosition(
            number,
            x,
            y,
            SOURCE_ESTIMATE,
            CONF_LOW if reasons else CONF_FAIR,
            tuple(reasons),
            len(top),
            (x, y),
        )
    return out


def positions(snap: sm.Survey, inv: tuple[an.ApEntry, ...]) -> tuple[ApPosition, ...]:
    """What the map and the report show: a hand-placed position where there is one for the
    radio (any of its BSSIDs), else the estimate. Ordered by inventory number."""
    est = estimate_positions(snap, inv)
    out: list[ApPosition] = []
    for e in inv:
        guess = est.get(e.number)
        by_hand = next((snap.ap_positions[b] for b in e.bssids if b in snap.ap_positions), None)
        if by_hand is not None:
            out.append(
                ApPosition(
                    e.number,
                    by_hand[0],
                    by_hand[1],
                    SOURCE_MANUAL,
                    "",
                    (),
                    0,
                    None if guess is None else (guess.x, guess.y),
                )
            )
        elif guess is not None:
            out.append(guess)
    return tuple(out)


def basis_text(pos: ApPosition) -> str:
    """In words, for a table: 'estimate, low confidence (why)' or 'placed by hand'."""
    if not pos.is_estimate:
        return "placed by hand"
    if pos.confidence == CONF_LOW:
        return "estimate, low confidence: " + "; ".join(pos.reasons)
    return f"estimate, fair confidence, from {pos.points_used} readings"
