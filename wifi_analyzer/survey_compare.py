"""Compare two walks of the same plan: a difference map and the change in what is met. No Qt.

Every rule here is this project's own choice, said again in the report and the README.

Alignment. Two surveys are compared only if they describe the same place: the same floor-plan
picture (identical bytes) or two blank grids, the same size in pixels and the same scale. If
anything differs, alignment_problem() says which and nothing is compared; there is no
guessing, rescaling or shifting.

The common radius. Both walks are mapped again with the SMALLER of their two radii, so a cell
is "measured" in a walk only if a point of that walk is within the radius both can claim.

The difference of a cell is "after minus before", in dB, for the strongest signal and the
second-strongest AP, and only where BOTH walks have a value in that cell. A cell with a value
in one walk only is "not comparable"; a cell with neither is not painted.

Never rosier than the points. A cell that holds measured points shows the WORST of them in
its walk (heatmap.py). The difference is the WORSE of two readings of the change: weakest
point against weakest point, and strongest against strongest. A cell is therefore called
improved only if both its weakest and its strongest reading improved, and the improvement
shown is the smaller of the two. If either got worse, that is what the cell shows.

Noise. Signal readings jitter by a few dB with nothing changed. A difference of up to
NOISE_BAND_DB either way (inclusive) is "unchanged". Beyond that a change is "better" or
"worse", and beyond MUCH_DB "much better" or "much worse". The widths are project choices.

Shares. For each requirement of the open survey, the share of the COMMON area (cells with a
value in both walks) that meets it, before and after. Shares are rounded down; the change is
never larger than the difference of the rounded shares. For the two dBm requirements a
change is called improved or worse only when it holds even if the after-walk is held to the
level plus the noise band and the before-walk to the level minus it; otherwise "no supported
change". The co-channel count has no dB margin, so its change is shown but not rated.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from . import analysis as an
from . import heatmap as hm
from . import survey_model as sm

NOISE_BAND_DB = 3.0
MUCH_DB = 10.0
EPS = 1e-6

C_MUCH_WORSE, C_WORSE, C_SAME, C_BETTER, C_MUCH_BETTER = 0, 1, 2, 3, 4
C_NOT_COMPARABLE = 5  # a value in one walk only
C_UNMEASURED = 6  # neither walk measured here
N_CLASSES = 5  # the diverging classes
CLASS_LABELS = (
    f"much worse (more than {MUCH_DB:g} dB down)",
    f"worse ({NOISE_BAND_DB:g} to {MUCH_DB:g} dB down)",
    f"unchanged (within {NOISE_BAND_DB:g} dB)",
    f"better ({NOISE_BAND_DB:g} to {MUCH_DB:g} dB up)",
    f"much better (more than {MUCH_DB:g} dB up)",
)
# Diverging colours, worse to better: two hues (red and blue, the dataviz reference's
# diverging pair) with a neutral grey middle, each arm monotone in lightness away from the
# middle. Picked so that adjacent classes differ by CIELAB dE76 >= 13 after compositing at
# HEAT_ALPHA, also under protan, deutan and tritan simulation, and so does every pair of
# classes (tests check it). On dark paper the ends are the lighter steps, as for the heat.
DIFF_HEX_LIGHT = ("#a50f15", "#f08c78", "#c9c9c9", "#7fb2ee", "#0e3d7e")
DIFF_HEX_DARK = ("#ff8f89", "#b8423f", "#5a5a5a", "#2f6fbf", "#a9d0fb")
DIFF_KINDS = (hm.STRONGEST, hm.SECOND)
DIFF_TITLES = {hm.STRONGEST: "strongest signal", hm.SECOND: "second-strongest AP"}

IMPROVED, WORSE_VERDICT = "Improved", "Worse"
NO_CHANGE, NOT_RATED = "No supported change", "Change not rated"
NOT_JUDGED, PART_JUDGED = "Not judged", "Not fully judged"

RULE_TEXT = (
    f"Difference = after minus before, in dB, only where both walks have a value within "
    f"the common radius (the smaller of the two radii); other places are 'not comparable' "
    f"(measured in one walk only) or not painted. A cell holding several measured points "
    f"shows the worst of them in each walk, and its difference is the worse of the "
    f"weakest-against-weakest and strongest-against-strongest changes, so it is never "
    f"better than its points show. Up to {NOISE_BAND_DB:g} dB either way is 'unchanged' "
    f"(measurement noise, this project's choice); more than {MUCH_DB:g} dB is 'much'."
)


class CompareError(Exception):
    """The two surveys cannot be compared. The message says why, in plain words."""


def diff_rgb(cls: int, dark_paper: bool) -> tuple[int, int, int]:
    """The opaque colour a class shows as: its colour at HEAT_ALPHA over the paper."""
    fg = hm._rgb((DIFF_HEX_DARK if dark_paper else DIFF_HEX_LIGHT)[cls])
    bg = hm._rgb(hm.PAPER_DARK if dark_paper else hm.PAPER_LIGHT)
    a = hm.HEAT_ALPHA
    r, g, b = (round(f * a + k * (1 - a)) for f, k in zip(fg, bg, strict=True))
    return r, g, b


def alignment_problem(a: sm.Survey, b: sm.Survey) -> str | None:
    """None if the two surveys describe the same place, else which thing differs."""
    pa, pb = a.scale.px_per_m, b.scale.px_per_m
    if not pa or not pb:
        return "The scale is not set in both surveys, so they cannot be aligned."
    if (a.plan.width, a.plan.height) != (b.plan.width, b.plan.height):
        return (
            f"The floor plans have different sizes ({a.plan.width} by {a.plan.height} and "
            f"{b.plan.width} by {b.plan.height} pixels), so the surveys cannot be aligned."
        )
    if a.plan.png != b.plan.png:
        return (
            "The floor plan pictures are not the same (one may be a blank grid, or the "
            "picture differs), so it cannot be known that both surveys are of one place."
        )
    if abs(pa - pb) > 1e-6 * max(pa, pb):
        return (
            f"The scales differ ({pa:.4g} and {pb:.4g} pixels per metre), so the surveys "
            "cannot be aligned."
        )
    return None


def classify(delta: float) -> int:
    """The diverging class of a difference in dB."""
    if abs(delta) <= NOISE_BAND_DB + EPS:
        return C_SAME
    if delta > 0:
        return C_BETTER if delta <= MUCH_DB + EPS else C_MUCH_BETTER
    return C_WORSE if delta >= -MUCH_DB - EPS else C_MUCH_WORSE


def cell_delta(worst_b: float, worst_a: float, best_b: float, best_a: float) -> float:
    """The change of a cell, never rosier than its points: the smaller of the change of the
    weakest and the change of the strongest."""
    return min(worst_a - worst_b, best_a - best_b)


@dataclass(frozen=True)
class DiffGrid:
    kind: str  # hm.STRONGEST or hm.SECOND
    cols: int
    rows: int
    cell_px: int
    classes: list[int]  # per cell, row-major: C_*
    delta: list[float | None]  # dB, after minus before; None unless comparable
    before: list[float | None]  # each walk's cell value (worst of its points), dBm
    after: list[float | None]
    held_before: dict[int, int] = field(default_factory=dict)  # cell -> measured points
    held_after: dict[int, int] = field(default_factory=dict)

    def index_at(self, x: float, y: float) -> int | None:
        return hm.cell_index(x, y, self.cell_px, self.cols, self.rows)

    def counts(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for c in self.classes:
            out[c] = out.get(c, 0) + 1
        return out

    def text_at(self, x: float, y: float) -> str:
        """The hover readout, in words."""
        i = self.index_at(x, y)
        if i is None or self.classes[i] == C_UNMEASURED:
            return "no measurement nearby in either walk"
        b, a = self.before[i], self.after[i]
        spec = hm.LayerSpec(self.kind)
        if self.classes[i] == C_NOT_COMPARABLE:
            which = "the before walk" if a is None else "the after walk"
            return f"not comparable: measured in {which} only"
        d = self.delta[i]
        assert d is not None and b is not None and a is not None
        words = ("much worse", "worse", "unchanged", "better", "much better")[self.classes[i]]
        text = f"{words} ({d:+.0f} dB; before {hm.format_value(spec, b)}, "
        text += f"after {hm.format_value(spec, a)})"
        n = max(self.held_before.get(i, 0), self.held_after.get(i, 0))
        if n > 1:
            text += f" (cell holds {n} points: shows the worse of its changes)"
        return text


def class_areas(dg: DiffGrid, plan: sm.Plan, px_per_m: float) -> dict[int, float]:
    """The area (square metres) of each class C_*; an edge cell counts what lies on the plan."""
    weights = an._cell_weights(hm.HeatGrid(dg.cols, dg.rows, dg.cell_px, [], [], 0.0), plan)
    cell_m2 = (dg.cell_px / px_per_m) ** 2
    out: dict[int, float] = {}
    for cls, w in zip(dg.classes, weights, strict=True):
        out[cls] = out.get(cls, 0.0) + w * cell_m2
    return out


@dataclass(frozen=True)
class ShareRow:
    kind: str
    title: str
    rule: str
    common_m2: float | None  # None: nothing measured in both walks
    before_pct: float | None  # rounded down
    after_pct: float | None
    change_pp: float | None  # percentage points, never better than the rounded shares show
    verdict: str


@dataclass(frozen=True)
class Comparison:
    token: tuple  # what both surveys and the requirement looked like; see compare()
    before: sm.Survey  # frozen copies: a report is written from these, never from live ones
    after: sm.Survey
    requirement: sm.Requirement
    radius_m: float  # the common radius
    diffs: dict[str, DiffGrid]
    shares: tuple[ShareRow, ...]
    note: str  # something the reader should know (blank grids), or ""

    def coverage_survey(self) -> sm.Survey:
        """A survey of both walks' points at the common radius, for the coverage mask."""
        return sm.Survey(
            self.after.plan,
            self.after.scale,
            [*self.before.points, *self.after.points],
            radius_m=self.radius_m,
        )


def _best_by_cell(
    grid: hm.HeatGrid, points: list[sm.Point], spec: hm.LayerSpec
) -> dict[int, float]:
    """The STRONGEST value among the points each cell holds (signal layers: higher is better)."""
    out: dict[int, float] = {}
    for p in points:
        i = hm.cell_index(p.x, p.y, grid.cell_px, grid.cols, grid.rows)
        if i is None:
            continue
        v = hm.point_value(spec, p)
        out[i] = v if i not in out else max(out[i], v)
    return out


def _diff_grid(
    kind: str, gb: hm.HeatGrid, ga: hm.HeatGrid, before: sm.Survey, after: sm.Survey
) -> DiffGrid:
    spec = hm.LayerSpec(kind)
    best_b = _best_by_cell(gb, before.points, spec)
    best_a = _best_by_cell(ga, after.points, spec)
    classes: list[int] = []
    delta: list[float | None] = []
    for i, (b, a) in enumerate(zip(gb.values, ga.values, strict=True)):
        if b is None and a is None:
            classes.append(C_UNMEASURED)
            delta.append(None)
        elif b is None or a is None:
            classes.append(C_NOT_COMPARABLE)
            delta.append(None)
        else:
            d = cell_delta(b, a, best_b.get(i, b), best_a.get(i, a))
            classes.append(classify(d))
            delta.append(d)
    return DiffGrid(
        kind,
        gb.cols,
        gb.rows,
        gb.cell_px,
        classes,
        delta,
        list(gb.values),
        list(ga.values),
        dict(gb.held),
        dict(ga.held),
    )


def _share(
    gb: hm.HeatGrid,
    ga: hm.HeatGrid,
    plan: sm.Plan,
    ok_b: Callable[[float], bool],
    ok_a: Callable[[float], bool],
) -> tuple[float, float, float] | None:
    """(common cells' area weight, before share %, after share %), unrounded, over the cells
    that have a value in both grids; None if there are none."""
    weights = an._cell_weights(gb, plan)
    total = fail_b = fail_a = 0.0
    for b, a, w in zip(gb.values, ga.values, weights, strict=True):
        if b is None or a is None:
            continue
        total += w
        fail_b += 0.0 if ok_b(b) else w
        fail_a += 0.0 if ok_a(a) else w
    if total == 0:
        return None
    return total, 100.0 * (total - fail_b) / total, 100.0 * (total - fail_a) / total


def _pcts(
    gb: hm.HeatGrid,
    ga: hm.HeatGrid,
    plan: sm.Plan,
    ok_b: Callable[[float], bool],
    ok_a: Callable[[float], bool],
) -> tuple[float, float]:
    """Before and after share (unrounded %) of the common area under the given tests."""
    got = _share(gb, ga, plan, ok_b, ok_a)
    assert got is not None  # the caller already found a common area
    return got[1], got[2]


def _row(
    kind: str,
    title: str,
    rule: str,
    gb: hm.HeatGrid | None,
    ga: hm.HeatGrid | None,
    snap: sm.Survey,
    test: Callable[[float], Callable[[float], bool]],
    rated: bool,
    gap: bool,
) -> ShareRow:
    """One requirement. `test(shift)` is its pass test with the level moved `shift` dB
    stricter (positive) or more lenient (negative); `rated` says whether a dB noise band
    applies to it; `gap` says part of the surveys could not be judged for it."""
    if gb is None or ga is None:
        return ShareRow(kind, title, rule, None, None, None, None, NOT_JUDGED)
    plan = snap.plan
    ppm = snap.scale.px_per_m or 1.0
    plain = _share(gb, ga, plan, test(0.0), test(0.0))
    if plain is None:
        return ShareRow(kind, title, rule, None, None, None, None, NOT_JUDGED)
    total, b_exact, a_exact = plain
    b_pct, a_pct = an._floor(b_exact), an._floor(a_exact)
    change = min(round(a_pct - b_pct, 1), math.floor((a_exact - b_exact) * 10 + 1e-9) / 10)
    m2 = total * (gb.cell_px / ppm) ** 2
    if gap:
        verdict = PART_JUDGED
    elif not rated:
        verdict = NOT_RATED
    else:
        n = NOISE_BAND_DB
        # an improvement that survives noise: the before-walk judged leniently, the after
        # strictly; a worsening that survives it: the other way round
        lenient_b, strict_a = _pcts(gb, ga, plan, test(-n), test(n))
        strict_b, lenient_a = _pcts(gb, ga, plan, test(n), test(-n))
        if strict_a - lenient_b >= 0.1:
            verdict = IMPROVED
        elif strict_b - lenient_a >= 0.1:
            verdict = WORSE_VERDICT
        else:
            verdict = NO_CHANGE
    return ShareRow(kind, title, rule, m2, b_pct, a_pct, change, verdict)


def compare(
    before: sm.Survey,
    after: sm.Survey,
    requirement: sm.Requirement,
    ap_names: dict[str, str] | None = None,
    cancel: Callable[[], bool] | None = None,
    token: tuple | None = None,
) -> Comparison:
    """Compare two surveys of one place. `before` and `after` should be frozen copies.
    ap_names is the one names table used to group APs in BOTH walks (so the grouping cannot
    differ between them); default: the after-walk's. Raises CompareError if they cannot be
    aligned, heatmap.Cancelled if cancel() turns true."""
    problem = alignment_problem(before, after)
    if problem:
        raise CompareError(problem)
    ppm = before.scale.px_per_m
    assert ppm is not None
    radius = min(before.radius_m, after.radius_m)
    hm.set_ap_names(after.ap_names if ap_names is None else ap_names)
    plan = after.plan

    def grid(spec: hm.LayerSpec, pts: list[sm.Point]) -> hm.HeatGrid | None:
        if not pts:
            return None
        return hm.compute_grid(plan.width, plan.height, ppm, pts, spec, radius, cancel=cancel)

    diffs: dict[str, DiffGrid] = {}
    grids: dict[str, tuple[hm.HeatGrid, hm.HeatGrid]] = {}
    empty = hm.compute_grid(plan.width, plan.height, ppm, [], hm.LayerSpec(hm.STRONGEST), radius)
    for kind in DIFF_KINDS:
        spec = hm.LayerSpec(kind)
        gb = grid(spec, before.points) or empty
        ga = grid(spec, after.points) or empty
        grids[kind] = (gb, ga)
        diffs[kind] = _diff_grid(kind, gb, ga, before, after)

    req = requirement
    judged_b = [p for p in before.points if an.cochannel_judged(p)]
    judged_a = [p for p in after.points if an.cochannel_judged(p)]
    gap = len(judged_b) < len(before.points) or len(judged_a) < len(after.points)
    spec_co = hm.LayerSpec(hm.OVERLAP, level_dbm=req.cochannel_dbm)

    def signal(level: int) -> Callable[[float], Callable[[float], bool]]:
        return lambda shift: lambda v: an.signal_ok(v, level + shift)

    shares = (
        _row(
            an.KIND_PRIMARY,
            "Primary signal",
            f"The strongest AP is {req.primary_dbm} dBm or stronger",
            *grids[hm.STRONGEST],
            after,
            signal(req.primary_dbm),
            rated=True,
            gap=False,
        ),
        _row(
            an.KIND_SECOND,
            "Second AP",
            f"A second AP is {req.second_dbm} dBm or stronger",
            *grids[hm.SECOND],
            after,
            signal(req.second_dbm),
            rated=True,
            gap=False,
        ),
        _row(
            an.KIND_COCHANNEL,
            "Co-channel APs",
            f"At most {req.cochannel_max} APs (the strongest included) share the strongest "
            f"AP's channel at {req.cochannel_dbm} dBm or stronger",
            grid(spec_co, judged_b),
            grid(spec_co, judged_a),
            after,
            lambda _shift: lambda v: an.cochannel_ok(v, req.cochannel_max),
            rated=False,
            gap=gap,
        ),
    )
    note = ""
    if before.plan.png is None:
        note = (
            "Both surveys are blank grids: they carry no picture, so that they describe "
            "the same place is up to you."
        )
    if token is None:
        token = (an.survey_token(before, req), an.survey_token(after, req))
    return Comparison(token, before, after, req, radius, diffs, shares, note)
