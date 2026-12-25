"""Requirement results, findings and the AP inventory of a walk survey. Pure Python, no Qt.

Method (this project's choices, said again in the report's limits section):

* Area. A "measured area" is the part of the floor plan within the survey radius of at least
  one measured point: exactly the cells of the heatmap grid that have a value (heatmap.py).
  Nothing outside it is judged. The share that meets a requirement is the share of that area.
* Never better than measured. Every check reads the same grid the heatmap paints, in which a
  cell holding measured points shows the WORST of them. A share that is not 100 % is rounded
  DOWN and never shown as 100 %; a requirement passes only when no measured cell fails.
* Three checks per requirement: the strongest AP is at least the primary level; the
  second-strongest AP (another radio, see heatmap.ap_key) is at least the second level, where
  "not heard" always fails; and at most N APs (the strongest included) share the strongest
  AP's channel and band at or above the co-channel level.
* Findings only say what the measurements show, at the numbered points of the plan, and name
  a next step that is a thing to check, not a diagnosis. APs the survey heard are not
  necessarily this site's: it cannot tell.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace

from . import heatmap as hm
from . import parse, survey_active, survey_aps
from . import survey_model as sm
from .survey_aps import ApPosition

EPS = 1e-6  # dB, or a fraction of an AP: float noise in the interpolation, nothing more
KIND_PRIMARY, KIND_SECOND, KIND_COCHANNEL = "primary", "second", "cochannel"
FINDING_WEAK, FINDING_SECOND = "weak_area", "second_ap"
FINDING_COCHANNEL, FINDING_BAND24 = "cochannel", "band24_channel"
FINDING_UNJUDGED = "cochannel_unjudged"
USUAL_24_CHANNELS = (1, 6, 11)
MAX_POINTS_LISTED = 12  # points (or APs) named in one finding; the rest are counted

NO_SCALE_NOTE = "The scale is not set, so no area can be judged. Set the scale first."
NO_POINTS_NOTE = "There are no measured points yet, so no area can be judged."


@dataclass(frozen=True)
class ApEntry:
    """One radio heard in the survey (heatmap.ap_key, split by band and channel)."""

    number: int
    key: str
    name: str  # from the names file; "" if none
    bssids: tuple[str, ...]
    ssids: tuple[str, ...]
    band: str
    channel: int | None
    strongest_dbm: int
    strongest_point: int  # 1-based
    points_heard: int


@dataclass(frozen=True)
class Check:
    kind: str
    title: str
    rule: str
    measured_m2: float | None  # the measured area (None: nothing could be judged)
    failing_m2: float | None
    share_pct: float | None  # rounded down; 100.0 only if nothing fails
    passed: bool | None  # None: not judged
    worst: str  # the worst value in the measured area, in words
    failing_points: tuple[int, ...]  # 1-based numbers of measured points that fail themselves
    unjudged_points: tuple[int, ...] = ()  # points this check could not judge (see below)

    @property
    def verdict(self) -> str:
        """The words every screen and the report use for this check. A check that could not
        judge some points is never PASS: `passed` itself is then None (or False if what could
        be judged fails)."""
        if self.passed is None:
            return "NOT FULLY JUDGED" if self.unjudged_points and self.measured_m2 else "NOT JUDGED"
        return "PASS" if self.passed else "FAIL"


@dataclass(frozen=True)
class Finding:
    kind: str
    title: str
    detail: str
    where: str  # in words, with point numbers a reader finds on the plan
    points: tuple[int, ...]  # 1-based point numbers
    aps: tuple[int, ...]  # inventory numbers
    next_step: str


@dataclass(frozen=True)
class Analysis:
    token: tuple  # what the survey looked like; see survey_token
    snapshot: sm.Survey  # a frozen copy: reports are written from this, never from the live survey
    requirement: sm.Requirement
    note: str  # why nothing could be judged, or ""
    checks: tuple[Check, ...]
    passed: bool | None
    findings: tuple[Finding, ...]
    inventory: tuple[ApEntry, ...]
    specs: dict[str, hm.LayerSpec]
    grids: dict[str, hm.HeatGrid | None]
    values: dict[str, list[float]]  # per point, for the rings on the maps
    positions: tuple[ApPosition, ...] = ()  # estimated or hand-placed AP positions (survey_aps)
    # What the laptop experienced (connection, latency, weaker AP). Kept apart from the checks
    # and findings above: nothing here changes a verdict.
    active: survey_active.ActiveSummary | None = None


def survey_token(survey: sm.Survey, requirement: sm.Requirement | None = None) -> tuple:
    """Everything a result depends on. If it differs later, the result is out of date."""
    req = requirement or survey.requirement
    return (
        id(survey),
        survey.plan,
        survey.scale,
        survey.radius_m,
        tuple(survey.points),
        req,
        tuple(sorted(survey.ap_names.items())),
        tuple(sorted(survey.ap_positions.items())),
        survey.sticky_gap_db,
    )


def snapshot_of(survey: sm.Survey, requirement: sm.Requirement | None = None) -> sm.Survey:
    return sm.Survey(
        survey.plan,
        survey.scale,
        list(survey.points),
        survey.level_dbm,
        survey.radius_m,
        requirement=requirement or survey.requirement,
        ap_names=dict(survey.ap_names),
        ap_positions=dict(survey.ap_positions),
        sticky_gap_db=survey.sticky_gap_db,
    )


# ------------------------------------------------------------------------------ per point
def cochannel_count(point: sm.Point, level_dbm: int) -> int:
    """APs (the strongest included) on the strongest AP's channel and band at or above the
    level. 0 when nothing is heard, the channel is unknown, or the strongest is below it."""
    aps = hm.strongest_per_ap(point)
    if not aps or aps[0].channel is None or aps[0].rssi_dbm < level_dbm:
        return 0
    return 1 + int(hm.point_value(hm.LayerSpec(hm.OVERLAP, level_dbm=level_dbm), point))


def cochannel_judged(point: sm.Point) -> bool:
    """False where the strongest AP's channel is unknown: nothing says which APs share it, so
    the co-channel rule cannot be applied there (and must not pass by default)."""
    aps = hm.strongest_per_ap(point)
    return not aps or aps[0].channel is not None


def signal_ok(value: float, level_dbm: int) -> bool:
    """A signal value meets a level. 'Not heard' never does, whatever the level."""
    return value > sm.NOT_HEARD_DBM and value >= level_dbm - EPS


def cochannel_ok(overlap: float, maximum: int) -> bool:
    """overlap is the heatmap's OVERLAP value (the OTHER APs on the channel)."""
    return overlap + 1 <= maximum + EPS


def _specs(req: sm.Requirement) -> dict[str, hm.LayerSpec]:
    return {
        KIND_PRIMARY: hm.LayerSpec(hm.STRONGEST, level_dbm=req.primary_dbm),
        KIND_SECOND: hm.LayerSpec(hm.SECOND, level_dbm=req.second_dbm),
        KIND_COCHANNEL: hm.LayerSpec(hm.OVERLAP, level_dbm=req.cochannel_dbm),
    }


def _of(k: int, total: int) -> str:
    """'1 of 51 measured points', 'every' cases left to the caller."""
    return f"{k} of {total} measured point" + ("" if total == 1 else "s")


def _floor(pct: float) -> float:
    return math.floor(pct * 10 + 1e-9) / 10


def _cell_weights(grid: hm.HeatGrid, plan: sm.Plan) -> list[float]:
    """Each cell's share of a full cell that lies on the plan (edge cells stick out)."""
    c = grid.cell_px
    cols = [min(c, plan.width - i * c) / c for i in range(grid.cols)]
    rows = [min(c, plan.height - j * c) / c for j in range(grid.rows)]
    return [rw * cw for rw in rows for cw in cols]


def _fmt_dbm(value: float) -> str:
    return "not heard" if value <= sm.NOT_HEARD_DBM else f"{value:.0f} dBm"


def _fmt_aps(n: float) -> str:
    if abs(n - round(n)) < 0.05:
        n = round(n)
        return f"{n} AP" if n == 1 else f"{n} APs"
    return f"{n:.1f} APs"


def _check(
    kind: str,
    grid: hm.HeatGrid | None,
    snap: sm.Survey,
    ok: Callable[[float], bool],
    worst_of: Callable[[list[float]], str],
    title: str,
    rule: str,
    failing_points: tuple[int, ...],
) -> Check:
    if grid is None:
        return Check(kind, title, rule, None, None, None, None, "not judged", ())
    ppm = snap.scale.px_per_m or 1.0
    cell_m2 = (grid.cell_px / ppm) ** 2
    weights = _cell_weights(grid, snap.plan)
    total = fail = 0.0
    measured: list[float] = []
    for v, w in zip(grid.values, weights, strict=True):
        if v is None:
            continue
        total += w
        measured.append(v)
        if not ok(v):
            fail += w
    if total == 0:
        return Check(kind, title, rule, None, None, None, None, "nothing measured", ())
    share = _floor(100.0 * (total - fail) / total)  # rounded down: 100.0 only if nothing fails
    return Check(
        kind,
        title,
        rule,
        total * cell_m2,
        fail * cell_m2,
        share,
        fail == 0,
        worst_of(measured),
        failing_points,
    )


# --------------------------------------------------------------------------- the inventory
def build_inventory(snap: sm.Survey) -> tuple[ApEntry, ...]:
    """One entry per radio: heatmap.ap_key, split by band and channel (a name from the names
    file groups a dual-band AP for the heatmap, but each radio still gets its own row)."""
    acc: dict[tuple[str, str, int | None], dict] = {}
    for n, p in enumerate(snap.points, start=1):
        seen_here: set[tuple[str, str, int | None]] = set()
        for r in p.readings:
            k = (hm.ap_key(r), r.band, r.channel)
            e = acc.get(k)
            if e is None:
                e = acc[k] = {
                    "bssids": set(),
                    "ssids": set(),
                    "best": r.rssi_dbm,
                    "at": n,
                    "heard": 0,
                }
            e["bssids"].add(r.bssid)
            e["ssids"].add(r.ssid)
            if r.rssi_dbm > e["best"]:
                e["best"], e["at"] = r.rssi_dbm, n
            if k not in seen_here:
                seen_here.add(k)
                e["heard"] += 1
    order = sorted(acc.items(), key=lambda kv: (-kv[1]["best"], kv[0][0], kv[0][1], kv[0][2] or 0))
    out = []
    for number, ((key, band, channel), e) in enumerate(order, start=1):
        bssids = tuple(sorted(e["bssids"]))
        name = next((snap.ap_names[b] for b in bssids if b in snap.ap_names), "")
        out.append(
            ApEntry(
                number,
                key,
                name,
                bssids,
                tuple(sorted(e["ssids"], key=lambda s: (s.casefold(), s))),
                band,
                channel,
                e["best"],
                e["at"],
                e["heard"],
            )
        )
    return tuple(out)


# ----------------------------------------------------------------------------- findings
def _where(snap: sm.Survey, numbers: tuple[int, ...]) -> str:
    """'point 3 (12.0 m, 4.5 m from the plan's top left)'; long lists are cut and counted."""
    ppm = snap.scale.px_per_m
    shown = numbers[:MAX_POINTS_LISTED]
    parts = []
    for n in shown:
        p = snap.points[n - 1]
        if ppm:
            x, y = snap.scale.format_length(p.x / ppm), snap.scale.format_length(p.y / ppm)
            parts.append(f"{n} ({x}, {y})")
        else:
            parts.append(str(n))
    more = len(numbers) - len(shown)
    word = "point" if len(numbers) == 1 else "points"
    text = f"{word} " + "; ".join(parts)
    if more > 0:
        text += f"; and {more} more (the maps in the report and the points CSV show them all)"
    if ppm:
        text += " (distances from the plan's top left corner)"
    return text


def _ap_numbers(inv: tuple[ApEntry, ...]) -> dict[tuple[str, str, int | None], int]:
    return {(e.key, e.band, e.channel): e.number for e in inv}


def build_findings(
    snap: sm.Survey, checks: tuple[Check, ...], inv: tuple[ApEntry, ...]
) -> tuple[Finding, ...]:
    req = snap.requirement
    out: list[Finding] = []
    if not snap.points:
        return ()
    weak = tuple(
        n
        for n, p in enumerate(snap.points, start=1)
        if not signal_ok(hm.point_value(hm.LayerSpec(hm.STRONGEST), p), req.primary_dbm)
    )
    if weak:
        silent = [n for n in weak if not snap.points[n - 1].readings]
        out.append(
            Finding(
                FINDING_WEAK,
                "Weak coverage",
                f"At {_of(len(weak), len(snap.points))} the strongest AP was "
                f"below {req.primary_dbm} dBm"
                + (f"; at {len(silent)} of them no AP was heard at all." if silent else "."),
                _where(snap, weak),
                weak,
                (),
                "Check these places on site (walls, doors, equipment, distance to the nearest "
                "AP). If the weak signal is real, consider moving or adding an AP nearby, "
                "then walk the area again.",
            )
        )
    poor = tuple(
        n
        for n, p in enumerate(snap.points, start=1)
        if not signal_ok(hm.point_value(hm.LayerSpec(hm.SECOND), p), req.second_dbm)
    )
    if poor:
        out.append(
            Finding(
                FINDING_SECOND,
                "Poor second-AP coverage",
                f"At {_of(len(poor), len(snap.points))} no second AP (another "
                f"radio, not another network name) was heard at {req.second_dbm} dBm or "
                "stronger. A device there has nothing to roam to if its AP fails or is busy.",
                _where(snap, poor),
                poor,
                (),
                "Decide whether a second AP should reach these places. If so, consider adding "
                "or re-aiming an AP, then walk the area again.",
            )
        )
    numbers = _ap_numbers(inv)
    crowded: dict[tuple[str, int], list[int]] = {}
    for n, p in enumerate(snap.points, start=1):
        if cochannel_count(p, req.cochannel_dbm) > req.cochannel_max:
            top = hm.strongest_per_ap(p)[0]
            assert top.channel is not None
            crowded.setdefault((top.band, top.channel), []).append(n)
    for (band, channel), pts in sorted(crowded.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        aps: set[int] = set()
        peak = 0
        for n in pts:
            p = snap.points[n - 1]
            peak = max(peak, cochannel_count(p, req.cochannel_dbm))
            for r in hm.strongest_per_ap(p):
                if (r.band, r.channel) == (band, channel) and r.rssi_dbm >= req.cochannel_dbm:
                    aps.add(numbers[(hm.ap_key(r), r.band, r.channel)])
        ap_list = tuple(sorted(aps))
        out.append(
            Finding(
                FINDING_COCHANNEL,
                f"Crowded channel {channel} ({band})",
                f"At {len(pts)} measured point{'' if len(pts) == 1 else 's'} up to {peak} APs on "
                f"channel {channel} were at "
                f"{req.cochannel_dbm} dBm or stronger; the requirement allows "
                f"{req.cochannel_max}. APs on one channel share its airtime. "
                "The survey cannot tell which of them belong to this site.",
                _where(snap, tuple(pts)),
                tuple(pts),
                ap_list,
                "Look at the APs listed in the inventory. If they are yours, give neighbouring "
                "APs different channels or lower their transmit power, then walk again.",
            )
        )
    unjudged = tuple(n for n, p in enumerate(snap.points, start=1) if not cochannel_judged(p))
    if unjudged:
        out.append(
            Finding(
                FINDING_UNJUDGED,
                "Co-channel crowding not judged at some points",
                f"At {_of(len(unjudged), len(snap.points))} the adapter did not report the "
                "channel of the strongest AP, so the co-channel rule could not be applied "
                "there. This is not a pass.",
                _where(snap, unjudged),
                unjudged,
                (),
                "Measure these places again. If the channel is still unknown, check the APs "
                "in the AP inventory (channel shown as ?).",
            )
        )
    nonstd = [
        e
        for e in inv
        if e.band == parse.BAND_24 and e.channel is not None and e.channel not in USUAL_24_CHANNELS
    ]
    if nonstd:
        listed = "; ".join(
            f"AP {e.number} on channel {e.channel} (strongest {e.strongest_dbm} dBm, "
            f"heard at {e.points_heard} of {len(snap.points)} points)"
            for e in nonstd[:MAX_POINTS_LISTED]
        )
        if len(nonstd) > MAX_POINTS_LISTED:
            listed += f"; and {len(nonstd) - MAX_POINTS_LISTED} more (see the AP inventory)"
        out.append(
            Finding(
                FINDING_BAND24,
                "2.4 GHz APs on channels other than 1, 6 and 11",
                f"{listed}. Channels 1, 6 and 11 are the usual non-overlapping plan for 2.4 GHz "
                "where local rules allow those channels; this program does not know your "
                "country's rules or your design, so treat this as something to check.",
                "strongest at "
                + ", ".join(
                    f"point {e.strongest_point} (AP {e.number})" for e in nonstd[:MAX_POINTS_LISTED]
                )
                + (
                    f"; and {len(nonstd) - MAX_POINTS_LISTED} more (see the AP inventory)"
                    if len(nonstd) > MAX_POINTS_LISTED
                    else ""
                ),
                tuple(sorted({e.strongest_point for e in nonstd})),
                tuple(e.number for e in nonstd),
                "If these APs are yours, consider moving them to channel 1, 6 or 11. APs that "
                "belong to other networks are outside your control.",
            )
        )
    return tuple(out)


# ------------------------------------------------------------------------------ the whole
def analyse(
    survey: sm.Survey,
    requirement: sm.Requirement | None = None,
    cancel: Callable[[], bool] | None = None,
    token: tuple | None = None,
) -> Analysis:
    """Judge the survey against a requirement. May take seconds on a big survey (the maps are
    exact), so the Survey tab runs it on a worker thread; `cancel` is checked once per grid
    row and raises heatmap.Cancelled. Uses the survey's AP names through the heatmap's
    override hook. `token` is survey_token of the LIVE survey, taken by the caller when it
    froze `survey` (default: of `survey` itself)."""
    req = requirement or survey.requirement
    snap = snapshot_of(survey, req)
    token = token if token is not None else survey_token(survey, req)
    hm.set_ap_names(snap.ap_names)
    specs = _specs(req)
    values = {k: [hm.point_value(s, p) for p in snap.points] for k, s in specs.items()}
    inv = build_inventory(snap)
    ppm = snap.scale.px_per_m
    grids: dict[str, hm.HeatGrid | None] = dict.fromkeys(specs)
    note = ""
    if not ppm:
        note = NO_SCALE_NOTE
    elif not snap.points:
        note = NO_POINTS_NOTE
    checks: tuple[Check, ...] = ()
    if not note:
        assert ppm is not None
        judged = [p for p in snap.points if cochannel_judged(p)]
        for k, spec in specs.items():
            used = judged if k == KIND_COCHANNEL else snap.points
            if not used:
                continue  # nothing to map: the check says "not judged"
            grids[k] = hm.compute_grid(
                snap.plan.width,
                snap.plan.height,
                ppm,
                used,
                spec,
                snap.radius_m,
                cancel=cancel,
            )
        pr, sc, co = grids[KIND_PRIMARY], grids[KIND_SECOND], grids[KIND_COCHANNEL]
        assert pr is not None and sc is not None
        unjudged = tuple(n for n, p in enumerate(snap.points, start=1) if not cochannel_judged(p))

        def fails(kind: str, ok: Callable[[float], bool]) -> tuple[int, ...]:
            return tuple(n for n, v in enumerate(values[kind], start=1) if not ok(v))

        checks = (
            _check(
                KIND_PRIMARY,
                pr,
                snap,
                lambda v: signal_ok(v, req.primary_dbm),
                lambda vs: _fmt_dbm(min(vs)),
                "Primary signal",
                f"The strongest AP is {req.primary_dbm} dBm or stronger",
                fails(KIND_PRIMARY, lambda v: signal_ok(v, req.primary_dbm)),
            ),
            _check(
                KIND_SECOND,
                sc,
                snap,
                lambda v: signal_ok(v, req.second_dbm),
                lambda vs: _fmt_dbm(min(vs)),
                "Second AP",
                f"A second AP is {req.second_dbm} dBm or stronger",
                fails(KIND_SECOND, lambda v: signal_ok(v, req.second_dbm)),
            ),
            _check(
                KIND_COCHANNEL,
                co,
                snap,
                lambda v: cochannel_ok(v, req.cochannel_max),
                lambda vs: _fmt_aps(max(vs) + 1) + " on one channel",
                "Co-channel APs",
                f"At most {req.cochannel_max} APs (the strongest included) share the "
                f"strongest AP's channel at {req.cochannel_dbm} dBm or stronger",
                tuple(
                    n
                    for n, v in enumerate(values[KIND_COCHANNEL], start=1)
                    if n not in unjudged and not cochannel_ok(v, req.cochannel_max)
                ),
            ),
        )
        if unjudged:
            c = checks[2]
            checks = (
                *checks[:2],
                replace(
                    c,
                    passed=False if c.passed is False else None,  # never a pass with a gap
                    worst=f"{c.worst}; not judged at {len(unjudged)} point"
                    f"{'' if len(unjudged) == 1 else 's'} (the strongest AP's channel is unknown)",
                    unjudged_points=unjudged,
                ),
            )
    if not checks:
        passed = None
    elif any(c.passed is False for c in checks):
        passed = False
    elif any(c.passed is None for c in checks):
        passed = None  # nothing failed, but not everything could be judged: not a pass
        note = (
            "Not fully judged: nothing that could be judged failed, but the co-channel rule "
            "could not be applied at some points (the strongest AP's channel is unknown)."
        )
    else:
        passed = True
    return Analysis(
        token=token,
        snapshot=snap,
        requirement=req,
        note=note,
        checks=checks,
        passed=passed,
        findings=build_findings(snap, checks, inv),
        inventory=inv,
        specs=specs,
        grids=grids,
        values=values,
        positions=survey_aps.positions(snap, inv),
        active=survey_active.summarize(snap),
    )
