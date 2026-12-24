"""Heatmap layers and interpolation. Pure Python, no Qt, no dependencies.

Method (this project's choice, not a standard): inverse-distance weighting with power 2
(Shepard's method) over the measured points within `radius_m` of a cell centre. A cell's value is
sum(v_i / d_i^2) / sum(1 / d_i^2). At a measured point the result is exactly the measured value.
A cell with no measured point within the radius gets no value at all, so coverage is never
invented far from where someone stood. A network not heard at a point counts as NOT_HEARD_DBM
there: that is a measurement, so it pulls the surface down like any other value.

The grid is coarse on purpose (at most MAX_CELLS cells); the picture is drawn smoothed. Points
are bucketed so each cell only looks at nearby points.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .survey_model import NOT_HEARD_DBM, Point, Reading

STRONGEST = "strongest"
NETWORK = "network"
AP = "ap"
SECOND = "second"
AP_COUNT = "count"
OVERLAP = "overlap"

MAX_CELLS = 12_000
FADE_FRACTION = 0.25  # the painted edge fades over the last quarter of the radius

DBM_LEGEND = (-90.0, -30.0)  # colour scale ends for signal layers
COUNT_LEGEND = (0.0, 6.0)


@dataclass(frozen=True)
class LayerInfo:
    kind: str
    title: str
    unit: str
    signal: bool  # a dBm layer: the pass level applies and failing areas are marked


LAYERS: dict[str, LayerInfo] = {
    i.kind: i
    for i in (
        LayerInfo(STRONGEST, "Strongest signal", "dBm", True),
        LayerInfo(NETWORK, "One network (SSID)", "dBm", True),
        LayerInfo(AP, "One access point (BSSID)", "dBm", True),
        LayerInfo(SECOND, "Second-strongest AP", "dBm", True),
        LayerInfo(AP_COUNT, "Number of APs at or above the level", "APs", False),
        LayerInfo(OVERLAP, "Co-channel overlap", "APs", False),
    )
}


@dataclass(frozen=True)
class LayerSpec:
    kind: str
    key: str = ""  # the SSID or BSSID for NETWORK and AP
    level_dbm: int = -67


def _best_per_ap(point: Point) -> list[Reading]:
    best: dict[str, Reading] = {}
    for r in point.readings:
        old = best.get(r.bssid)
        if old is None or r.rssi_dbm > old.rssi_dbm:
            best[r.bssid] = r
    return sorted(best.values(), key=lambda r: (-r.rssi_dbm, r.bssid))


def heard(spec: LayerSpec, point: Point) -> bool:
    """False when the layer's network or AP is not heard at the point (a real 'not heard')."""
    if spec.kind == NETWORK:
        return any(r.ssid == spec.key for r in point.readings)
    if spec.kind == AP:
        return any(r.bssid == spec.key for r in point.readings)
    if spec.kind == SECOND:
        return len(_best_per_ap(point)) >= 2
    if spec.kind == STRONGEST:
        return bool(point.readings)
    return True  # counts are always real numbers, zero included


def point_value(spec: LayerSpec, point: Point) -> float:
    """The layer's value at one point. dBm layers use NOT_HEARD_DBM when nothing matches."""
    aps = _best_per_ap(point)
    if spec.kind == STRONGEST:
        return float(aps[0].rssi_dbm) if aps else float(NOT_HEARD_DBM)
    if spec.kind == SECOND:
        return float(aps[1].rssi_dbm) if len(aps) >= 2 else float(NOT_HEARD_DBM)
    if spec.kind == NETWORK:
        got = [r.rssi_dbm for r in aps if r.ssid == spec.key]
        return float(max(got)) if got else float(NOT_HEARD_DBM)
    if spec.kind == AP:
        got = [r.rssi_dbm for r in aps if r.bssid == spec.key]
        return float(got[0]) if got else float(NOT_HEARD_DBM)
    if spec.kind == AP_COUNT:
        return float(sum(1 for r in aps if r.rssi_dbm >= spec.level_dbm))
    if spec.kind == OVERLAP:
        if not aps or aps[0].channel is None:
            return 0.0
        top = aps[0]
        return float(
            sum(
                1
                for r in aps[1:]
                if r.channel == top.channel and r.band == top.band and r.rssi_dbm >= spec.level_dbm
            )
        )
    raise ValueError(f"unknown layer {spec.kind!r}")


def failing(spec: LayerSpec, value: float) -> bool:
    """True where a signal layer is below the pass level. Count layers have no pass mark."""
    return LAYERS[spec.kind].signal and value < spec.level_dbm


def format_value(spec: LayerSpec, value: float | None) -> str:
    if value is None:
        return "no measurement nearby"
    info = LAYERS[spec.kind]
    if info.signal:
        return "not heard" if value <= NOT_HEARD_DBM else f"{value:.0f} dBm"
    return f"{value:.1f} {info.unit}"


def legend(spec: LayerSpec) -> tuple[float, float, str]:
    """(low end, high end, unit) of the colour scale."""
    info = LAYERS[spec.kind]
    lo, hi = DBM_LEGEND if info.signal else COUNT_LEGEND
    return lo, hi, info.unit


def networks(points: list[Point]) -> list[str]:
    return sorted({r.ssid for p in points for r in p.readings}, key=lambda s: (s.casefold(), s))


def access_points(points: list[Point]) -> list[tuple[str, str, int | None]]:
    """(bssid, ssid, channel) of every AP heard, strongest-ever first."""
    seen: dict[str, tuple[int, str, int | None]] = {}
    for p in points:
        for r in p.readings:
            old = seen.get(r.bssid)
            if old is None or r.rssi_dbm > old[0]:
                seen[r.bssid] = (r.rssi_dbm, r.ssid, r.channel)
    ordered = sorted(seen.items(), key=lambda kv: (-kv[1][0], kv[0]))
    return [(b, s, c) for b, (_rssi, s, c) in ordered]


def idw(
    x: float, y: float, samples: list[tuple[float, float, float]], radius_px: float
) -> tuple[float, float] | None:
    """Value at (x, y) and the distance to the nearest sample (px), or None if none is in range."""
    r2 = radius_px * radius_px
    num = den = 0.0
    nearest = math.inf
    for sx, sy, v in samples:
        d2 = (sx - x) ** 2 + (sy - y) ** 2
        if d2 > r2:
            continue
        if d2 < 1e-12:
            return v, 0.0
        w = 1.0 / d2
        num += w * v
        den += w
        nearest = min(nearest, d2)
    if den == 0.0:
        return None
    return num / den, math.sqrt(nearest)


@dataclass(frozen=True)
class HeatGrid:
    cols: int
    rows: int
    cell_px: int
    values: list[float | None]  # row-major; None: nothing measured within the radius
    nearest_px: list[float | None]
    radius_px: float

    def index_at(self, x: float, y: float) -> int | None:
        c, r = int(x // self.cell_px), int(y // self.cell_px)
        if x < 0 or y < 0 or c >= self.cols or r >= self.rows:
            return None
        return r * self.cols + c

    def value_at(self, x: float, y: float) -> float | None:
        i = self.index_at(x, y)
        return None if i is None else self.values[i]


def compute_grid(
    plan_w: int,
    plan_h: int,
    px_per_m: float,
    points: list[Point],
    spec: LayerSpec,
    radius_m: float,
    max_cells: int = MAX_CELLS,
) -> HeatGrid:
    radius_px = radius_m * px_per_m
    cell = max(1, math.ceil(math.sqrt(plan_w * plan_h / max_cells)))
    cols, rows = math.ceil(plan_w / cell), math.ceil(plan_h / cell)
    samples = [(p.x, p.y, point_value(spec, p)) for p in points]

    # Bucket the samples in squares of one radius; a cell only needs its 3 x 3 neighbourhood.
    buckets: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for s in samples:
        buckets.setdefault((int(s[0] // radius_px), int(s[1] // radius_px)), []).append(s)
    near: dict[tuple[int, int], list[tuple[float, float, float]]] = {}

    def candidates(bx: int, by: int) -> list[tuple[float, float, float]]:
        got = near.get((bx, by))
        if got is None:
            got = [
                s
                for dx in (-1, 0, 1)
                for dy in (-1, 0, 1)
                for s in buckets.get((bx + dx, by + dy), ())
            ]
            near[(bx, by)] = got
        return got

    values: list[float | None] = [None] * (cols * rows)
    nearest: list[float | None] = [None] * (cols * rows)
    r2 = radius_px * radius_px
    for r in range(rows):
        cy = (r + 0.5) * cell
        by = int(cy // radius_px)
        for c in range(cols):
            cx = (c + 0.5) * cell
            cand = candidates(int(cx // radius_px), by)
            if not cand:
                continue
            num = den = 0.0
            best = math.inf
            exact = None
            for sx, sy, v in cand:
                dx, dy = sx - cx, sy - cy
                d2 = dx * dx + dy * dy
                if d2 > r2:
                    continue
                if d2 < 1e-12:
                    exact = v
                    best = 0.0
                    break
                w = 1.0 / d2
                num += w * v
                den += w
                if d2 < best:
                    best = d2
            if exact is not None:
                values[r * cols + c], nearest[r * cols + c] = exact, 0.0
            elif den > 0.0:
                values[r * cols + c] = num / den
                nearest[r * cols + c] = math.sqrt(best)
    return HeatGrid(cols, rows, cell, values, nearest, radius_px)
