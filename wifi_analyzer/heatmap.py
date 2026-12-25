"""Heatmap layers and interpolation. Pure Python, no Qt, no dependencies.

Method (this project's choice, not a standard): inverse-distance weighting with power 2
(Shepard's method) over the measured points within `radius_m` of a cell centre. A cell's value is
sum(v_i / d_i^2) / sum(1 / d_i^2). At a measured point the result is exactly the measured value.
A cell with no measured point within the radius gets no value at all, so coverage is never
invented far from where someone stood. A network not heard at a point counts as NOT_HEARD_DBM
there: that is a measurement, so it pulls the surface down like any other value.

Access points: one radio can advertise several SSIDs, each with its own BSSID. For "second
strongest AP", "APs at or above a level" and "co-channel overlap" those BSSIDs are grouped
into one AP by ap_key(): same band, same channel, and BSSIDs that are identical except for
the last hex digit (an unknown channel never merges). THIS IS AN ASSUMPTION about how vendors
number multi-SSID radios, not something the beacon says. Known limit: two separate radios on
one channel whose BSSIDs differ only in the last digit are merged into one. ap_key() is the
one place to change it (AP_NAME_OVERRIDES maps a BSSID to an AP name and wins over the
heuristic). The one-AP and one-SSID layers still work on single BSSIDs and SSIDs as heard.

The grid is coarse on purpose (at most MAX_CELLS cells, whose size depends only on the plan
size, never on the number of points). Points are bucketed so each cell only looks at nearby
points.

A measured point is never shown better than it measured. A cell that holds measured points
(on its area, edges included) shows the WORST of their own values instead of the interpolated
value at its centre, whatever the plan size, scale or radius: a cell holding a passing and a
failing point shows the failing one. "Worse" is per layer (worse()): a lower dBm, fewer APs at
or above the level, or more co-channel overlap. The picture is drawn cell by cell without
smoothing (survey_view), so a cell's colour is never blended with a neighbour's.

Active layers (0.8.0): the connected signal, the latency and the "stayed on a weaker AP" gap
come from what the laptop was connected to while it measured, not from what it heard. A point
with no such data (an older file, not connected, a connection that changed, no latency test)
has NO value on these layers, not a stand-in: it is left out of the map, so the map is blank
there rather than invented. "Worse" is per layer here too: a weaker connection, a slower
server, a bigger gap.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable
from dataclasses import dataclass, field

from . import survey_active
from .survey_model import MAX_LATENCY_MS, NOT_HEARD_DBM, Point, Reading

STRONGEST = "strongest"
NETWORK = "network"
AP = "ap"
SECOND = "second"
AP_COUNT = "count"
OVERLAP = "overlap"
CONNECTED = "connected"
LATENCY = "latency"
STICKY = "sticky"

# Failure on the latency layer. A point where ANY connect failed (one of five, or all) is put
# in a degraded class, whatever its median: it is never shown better than it behaved. The class
# is a value far above anything real (a real median is at most survey_model.MAX_LATENCY_MS,
# because a connect slower than the hard timeout counts as failed and the file refuses more), so
# it cannot be mistaken for a measured time; a cell that blends it with a good value stays
# above that range too. The screens say "connect failures", never a number, for these values.
LATENCY_DEGRADED_MS = 1e9
# Latency colour bands in ms (project choice, not a standard): below 20, 20-49, 50-149, 150+.
LATENCY_EDGES = (20.0, 50.0, 150.0)

MAX_CELLS = 12_000
FADE_FRACTION = 0.25  # the painted edge fades over the last quarter of the radius
MIN_FADE = 0.4  # ...but never fainter than this, so weak cells stay visibly painted
# The map is exact: every cell uses every measured point within the radius, however many
# there are. A big survey is therefore slow, so callers compute it off the UI thread when
# estimate_work() says so; nothing here averages, thins or skips points.
SYNC_WORK = 1_500_000  # estimated distance checks that are still fine on the UI thread

# Colour bands. dBm layers have four bands split at the pass level (below level-10, below the
# level, below level+10, above); count layers split at 0, 1, 2 and 3 or more. Single-hue blue
# from the dataviz reference ramp (steps 200, 350, 550, 700; reversed on dark paper, steps 600,
# 450, 250, 100). They were picked so that adjacent bands differ by CIELAB dE76 >= 13 after
# compositing at HEAT_ALPHA, also under protan, deutan and tritan simulation (tests check it).
BAND_HEX_LIGHT = ("#9dc8f7", "#519ced", "#1b64be", "#0e3d7e")
BAND_HEX_DARK = ("#1757ac", "#257de0", "#84b9f3", "#cce3fd")
PAPER_LIGHT, PAPER_DARK = "#ffffff", "#191919"
HEAT_ALPHA = 0.85
N_BANDS = 4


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
        LayerInfo(CONNECTED, "Connected signal (active)", "dBm", True),
        LayerInfo(LATENCY, "Latency to the test server (active)", "ms", False),
        LayerInfo(STICKY, "Stayed on a weaker AP (active)", "dB", False),
    )
}
ACTIVE_KINDS = (CONNECTED, LATENCY, STICKY)
# Layers where "not heard" is a real value (NOT_HEARD_DBM): every passive dBm layer.
NOT_HEARD_KINDS = (STRONGEST, NETWORK, AP, SECOND)


@dataclass(frozen=True)
class LayerSpec:
    kind: str
    key: str = ""  # the SSID or BSSID for NETWORK and AP
    level_dbm: int = -67
    gap_db: float = 10.0  # the STICKY threshold (the survey's own, editable)


AP_NAME_OVERRIDES: dict[str, str] = {}  # BSSID -> AP name; wins over the heuristic in ap_key


def set_ap_names(names: dict[str, str]) -> None:
    """Use `names` as the override table. The table is replaced in one step (a worker thread
    that is mid-calculation sees the old or the new table, never a half-filled one). The
    Survey tab calls this whenever it shows a survey, so one survey's names never leak into
    another."""
    global AP_NAME_OVERRIDES
    AP_NAME_OVERRIDES = dict(names)


def ap_key(r: Reading) -> str:
    """Which physical AP a reading belongs to. See the module docstring: an assumption."""
    name = AP_NAME_OVERRIDES.get(r.bssid)
    if name is not None:
        return "name:" + name
    if r.channel is None:  # channel unknown: nothing says these share a radio, so never merge
        return f"bssid:{r.bssid}"
    return f"{r.band}|{r.channel}|{r.bssid[:-1]}"


def _best_per_bssid(point: Point) -> list[Reading]:
    best: dict[str, Reading] = {}
    for r in point.readings:
        old = best.get(r.bssid)
        if old is None or r.rssi_dbm > old.rssi_dbm:
            best[r.bssid] = r
    return sorted(best.values(), key=lambda r: (-r.rssi_dbm, r.bssid))


def _best_per_ap(point: Point) -> list[Reading]:
    """The strongest reading of each AP (BSSIDs grouped by ap_key), strongest AP first."""
    best: dict[str, Reading] = {}
    for r in _best_per_bssid(point):  # already strongest first
        best.setdefault(ap_key(r), r)
    return list(best.values())


def strongest_per_ap(point: Point) -> list[Reading]:
    """The strongest reading of each AP at a point, strongest AP first (see ap_key)."""
    return _best_per_ap(point)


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


def has_value(spec: LayerSpec, point: Point) -> bool:
    """False where an active layer has nothing measured at the point (see the module note).
    A passive layer always has a value."""
    return not math.isnan(point_value(spec, point))


def _active_value(spec: LayerSpec, point: Point) -> float:
    """The value of an active layer, or NaN where nothing was measured."""
    if spec.kind == CONNECTED:
        dbm = survey_active.connected_dbm(point)
        return math.nan if dbm is None else float(dbm)
    if spec.kind == LATENCY:
        lat = None if point.active is None else point.active.latency
        if lat is None:
            return math.nan
        if lat.failed or lat.median_ms is None:
            return LATENCY_DEGRADED_MS
        return float(lat.median_ms)
    st = survey_active.sticky_at(point, spec.gap_db)
    if st.gap_db is None:  # not connected, uncertain or not measured: never a number
        return math.nan
    return st.gap_db


def point_value(spec: LayerSpec, point: Point) -> float:
    """The layer's value at one point. dBm layers use NOT_HEARD_DBM when nothing matches.
    Active layers return NaN where nothing was measured (see has_value)."""
    if spec.kind in ACTIVE_KINDS:
        return _active_value(spec, point)
    aps = _best_per_ap(point)
    if spec.kind == STRONGEST:
        return float(aps[0].rssi_dbm) if aps else float(NOT_HEARD_DBM)
    if spec.kind == SECOND:
        return float(aps[1].rssi_dbm) if len(aps) >= 2 else float(NOT_HEARD_DBM)
    if spec.kind == NETWORK:
        got = [r.rssi_dbm for r in point.readings if r.ssid == spec.key]
        return float(max(got)) if got else float(NOT_HEARD_DBM)
    if spec.kind == AP:  # one BSSID, as heard
        got = [r.rssi_dbm for r in point.readings if r.bssid == spec.key]
        return float(max(got)) if got else float(NOT_HEARD_DBM)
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


def higher_is_better(spec: LayerSpec) -> bool:
    """Which way is better on this layer: more co-channel overlap is worse, more of anything
    else (signal, APs at or above the level) is better."""
    return spec.kind not in (OVERLAP, LATENCY, STICKY)


def worse(spec: LayerSpec, a: float, b: float) -> float:
    """The worse of two values on this layer."""
    return min(a, b) if higher_is_better(spec) else max(a, b)


def cell_rule(spec: LayerSpec) -> str:
    """How a cell holding several measured points is shown, in words (legend, README)."""
    worst = {
        AP_COUNT: "fewest APs",
        OVERLAP: "most overlap",
        LATENCY: "slowest",
        STICKY: "largest gap",
    }.get(spec.kind, "weakest")
    return f"A cell with several measured points shows the {worst} of them"


def failing(spec: LayerSpec, value: float) -> bool:
    """True where a signal layer is below the pass level, or where the weaker-AP gap reaches
    its threshold. Count and latency layers have no pass mark."""
    if spec.kind == STICKY:
        return value >= spec.gap_db
    return LAYERS[spec.kind].signal and value < spec.level_dbm


def format_value(spec: LayerSpec, value: float | None) -> str:
    if value is None:
        if spec.kind in ACTIVE_KINDS:
            return "no active measurement nearby"
        return "no measurement nearby"
    info = LAYERS[spec.kind]
    if spec.kind in ACTIVE_KINDS:
        if spec.kind == LATENCY and value > MAX_LATENCY_MS:
            return "connect failures here or nearby"
        return f"{value:.0f} {info.unit}"
    if info.signal:
        return "not heard" if value <= NOT_HEARD_DBM else f"{value:.0f} dBm"
    return f"{value:.1f} {info.unit}"


def legend(spec: LayerSpec) -> tuple[float, float, str]:
    """(low, high, unit): the range the bands span, for display. The bands are in band_edges."""
    info = LAYERS[spec.kind]
    edges = band_edges(spec)
    return edges[0], edges[-1], info.unit


def band_edges(spec: LayerSpec) -> list[float]:
    """The N_BANDS - 1 values that split the bands (a value on an edge is in the upper band)."""
    if spec.kind == LATENCY:
        return list(LATENCY_EDGES)
    if spec.kind == STICKY:
        return [spec.gap_db / 2, spec.gap_db, spec.gap_db * 2]
    if LAYERS[spec.kind].signal:
        lv = float(spec.level_dbm)
        return [lv - 10, lv, lv + 10]
    return [0.5, 1.5, 2.5]


def band_index(spec: LayerSpec, value: float) -> int:
    return bisect.bisect_right(band_edges(spec), value)


def band_labels(spec: LayerSpec) -> list[str]:
    e = band_edges(spec)
    if spec.kind in (LATENCY, STICKY):
        unit = LAYERS[spec.kind].unit
        i = [f"{x:g}" for x in e]
        last = f"{i[2]} {unit} or more" + (
            ", or any connect failed" if spec.kind == LATENCY else ""
        )
        return [
            f"below {i[0]} {unit}",
            f"{i[0]} to under {i[1]}",
            f"{i[1]} to under {i[2]}",
            last,
        ]
    if LAYERS[spec.kind].signal:
        i = [round(x) for x in e]
        return [
            f"below {i[0]}",
            f"{i[0]} to {i[1] - 1}",
            f"{i[1]} to {i[2] - 1}",
            f"{i[2]} or more",
        ]
    return ["0", "1", "2", "3 or more"]


def band_failing(spec: LayerSpec, band: int) -> bool:
    """Bands below the pass level (signal layers only): the first two. On the weaker-AP layer
    the bands at or above the threshold (the last two) are the hatched ones."""
    if spec.kind == STICKY:
        return band >= 2
    return LAYERS[spec.kind].signal and band < 2


def _rgb(hexcolor: str) -> tuple[int, int, int]:
    return int(hexcolor[1:3], 16), int(hexcolor[3:5], 16), int(hexcolor[5:7], 16)


def band_rgb(band: int, dark_paper: bool) -> tuple[int, int, int]:
    """The opaque colour a band shows as: its ramp colour at HEAT_ALPHA over the paper."""
    fg = _rgb((BAND_HEX_DARK if dark_paper else BAND_HEX_LIGHT)[band])
    bg = _rgb(PAPER_DARK if dark_paper else PAPER_LIGHT)
    r, g, b = (round(f * HEAT_ALPHA + k * (1 - HEAT_ALPHA)) for f, k in zip(fg, bg, strict=True))
    return r, g, b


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


class Cancelled(Exception):
    """compute_grid was told to stop."""


def estimate_work(plan_w: int, plan_h: int, n_points: int, radius_px: float) -> float:
    """Rough number of point-to-cell distance checks compute_grid will make."""
    cells = min(MAX_CELLS, plan_w * plan_h)
    share = min(1.0, 9 * radius_px * radius_px / max(plan_w * plan_h, 1))  # the 3 x 3 buckets
    return cells * n_points * share


def cell_index(x: float, y: float, cell: int, cols: int, rows: int) -> int | None:
    """The cell that holds plan position (x, y), or None outside the grid. A position on the
    grid's far edge (a point at x = plan width is valid) belongs to the last cell."""
    if not (0 <= x <= cols * cell and 0 <= y <= rows * cell):
        return None
    c, r = min(int(x // cell), cols - 1), min(int(y // cell), rows - 1)
    return r * cols + c


@dataclass(frozen=True)
class HeatGrid:
    cols: int
    rows: int
    cell_px: int
    values: list[float | None]  # row-major; None: nothing measured within the radius
    nearest_px: list[float | None]
    radius_px: float
    held: dict[int, int] = field(default_factory=dict)  # cell -> measured points in it

    def index_at(self, x: float, y: float) -> int | None:
        return cell_index(x, y, self.cell_px, self.cols, self.rows)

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
    cancel: Callable[[], bool] | None = None,
) -> HeatGrid:
    """Exact inverse-distance map of the points; raises Cancelled if cancel() turns true."""
    radius_px = radius_m * px_per_m
    cell = max(1, math.ceil(math.sqrt(plan_w * plan_h / max_cells)))
    cols, rows = math.ceil(plan_w / cell), math.ceil(plan_h / cell)
    samples = [
        (p.x, p.y, v) for p in points if not math.isnan(v := point_value(spec, p))
    ]  # an active layer leaves out the points where nothing was measured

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
        if cancel is not None and cancel():
            raise Cancelled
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
    # A cell that holds measured points shows the worst of their own values, so no measured
    # point is ever shown better than it measured: not by the centre being off to one side,
    # not by a passing point sharing the cell. A point outside the grid holds no cell.
    held: dict[int, int] = {}
    for sx, sy, v in samples:
        index = cell_index(sx, sy, cell, cols, rows)
        if index is None:
            continue
        old = values[index] if index in held else None
        values[index] = v if old is None else worse(spec, old, v)
        nearest[index] = 0.0
        held[index] = held.get(index, 0) + 1
    return HeatGrid(cols, rows, cell, values, nearest, radius_px, held)
