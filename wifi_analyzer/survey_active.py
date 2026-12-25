"""Active survey logic: what the laptop was connected to and where it stayed on a weak AP.
Pure Python, no Qt. Kept apart from the passive requirement results (analysis.py): nothing
here changes a PASS or a FAIL.

The weaker-AP rule (this project's choice, not a standard or a vendor figure): at one point,
the strongest radio of the SAME network name in the same scan is compared with the radio the
laptop was connected to, using that radio's signal from THAT SAME SCAN. If the strongest
radio beats it by at least the threshold (default 10 dB, editable), the point is flagged.
The point is NOT judged, never flagged, whenever the comparison would rest on uncertain data:

* the connected radio was not heard in the scan (its signal could only come from the
  connection query, a different source and a different moment);
* the connection roamed, dropped or came up between the start and the end of the point (which
  radio was connected at scan time is unknown);
* the network name is hidden or unknown (radios of the same network cannot be told apart);
* the connected radio's band is unknown.

Radios are compared on the SAME band only: a 2.4 GHz radio is normally heard stronger than a
5 GHz one, so comparing across bands would flag healthy clients. A stronger radio of the same
network on another band is not flagged; it is only noted (`Sticky.other_band_dbm`).

The signals compared are both read from the scan, never from the connection query, so a signal
that Windows estimated from the link quality (`Link.rssi_estimated`) is never what flags a point.

Only two instants are known per point (just before the scan and just after everything ended),
so a drop and a return between them is not seen.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass

from . import parse
from . import survey_model as sm

FLAGGED = "flagged"
OK = "ok"
UNCERTAIN = "uncertain"
NOT_CONNECTED = "not_connected"
NONE = "none"  # no active measurement at this point

MAX_LISTED = 12  # points named in one line; the rest are counted

SEPARATE_NOTE = (
    "Active measurements show what the laptop experienced. They are separate from the "
    "requirement results and are not part of the requirement verdict (PASS or FAIL)."
)
LIMITS_NOTE = (
    "Only the start and the end of each point are checked, so a drop and a return in between "
    "is not seen. Link rates are shown as Windows reports them; their unit is not verified."
)


@dataclass(frozen=True)
class Sticky:
    state: str
    gap_db: float | None = None  # strongest same-network radio minus the connected one (>= 0)
    connected_dbm: int | None = None
    best_dbm: int | None = None
    best_bssid: str | None = None
    connected_bssid: str | None = None
    ssid: str = ""
    reason: str = ""
    other_band_dbm: int | None = (
        None  # a stronger radio of the network on another band (not compared)
    )


def connected_dbm(point: sm.Point) -> int | None:
    """The connected signal at a point: the weaker of the start and the end, and only when
    the laptop was connected at both. None otherwise (never a made-up value)."""
    a = point.active
    if a is None or not a.connected:
        return None
    got = [r for r in (a.start.rssi_dbm, a.end.rssi_dbm) if r is not None]
    return min(got) if len(got) == 2 else None


def sticky_at(point: sm.Point, gap_db: float) -> Sticky:
    """Judge one point against the weaker-AP rule. See the module docstring."""
    a = point.active
    if a is None:
        return Sticky(NONE, reason="no active measurement here")
    if not a.start.connected and not a.end.connected:
        return Sticky(NOT_CONNECTED, reason="not connected")
    if a.dropped:
        return Sticky(UNCERTAIN, reason="the connection dropped or came up during the point")
    if a.roamed:
        return Sticky(
            UNCERTAIN,
            reason="roamed during the point, so which AP was used at scan time is unknown",
        )
    cur = a.start
    if not cur.ssid or cur.bssid is None:
        return Sticky(
            UNCERTAIN, reason="the network name or the address of the connected AP is unknown"
        )
    best: dict[str, sm.Reading] = {}
    for r in point.readings:
        old = best.get(r.bssid)
        if old is None or r.rssi_dbm > old.rssi_dbm:
            best[r.bssid] = r
    mine = best.get(cur.bssid)
    if mine is None:
        return Sticky(
            UNCERTAIN,
            ssid=cur.ssid,
            connected_bssid=cur.bssid,
            reason=(
                "the connected AP was not heard in the scan; its signal from the connection "
                "query comes from a different source and time, so it is not compared"
            ),
        )
    if mine.band == parse.BAND_UNKNOWN:
        return Sticky(
            UNCERTAIN,
            ssid=cur.ssid,
            connected_bssid=cur.bssid,
            reason="the band of the connected AP is unknown, so radios cannot be compared",
        )
    network = [r for r in best.values() if r.ssid == cur.ssid]
    same = [r for r in network if r.band == mine.band]
    top = max([*same, mine], key=lambda r: (r.rssi_dbm, r.bssid))
    gap = float(top.rssi_dbm - mine.rssi_dbm)
    elsewhere = [r.rssi_dbm for r in network if r.band != mine.band and r.rssi_dbm > mine.rssi_dbm]
    return Sticky(
        FLAGGED if gap >= gap_db else OK,
        gap_db=gap,
        connected_dbm=mine.rssi_dbm,
        best_dbm=top.rssi_dbm,
        best_bssid=top.bssid,
        connected_bssid=cur.bssid,
        ssid=cur.ssid,
        other_band_dbm=max(elsewhere) if elsewhere else None,
    )


@dataclass(frozen=True)
class StickyPoint:
    number: int  # 1-based
    ssid: str
    connected_bssid: str
    connected_dbm: int
    best_bssid: str
    best_dbm: int
    gap_db: float


@dataclass(frozen=True)
class ActiveSummary:
    gap_db: float
    points: int
    measured: int
    unmeasured: tuple[int, ...]
    not_connected: tuple[int, ...]
    dropped: tuple[int, ...]
    roamed: tuple[int, ...]
    connected_points: int
    connected_worst: tuple[int, int] | None  # (dBm, point number)
    connected_median: float | None
    sticky: tuple[StickyPoint, ...]
    sticky_ok: int
    sticky_uncertain: tuple[int, ...]
    other_band: tuple[int, ...]  # a stronger radio of the network exists, but on another band
    connected_estimated: tuple[int, ...]  # connected signal estimated from the link quality
    networks: tuple[tuple[str, int], ...]  # (network name, points connected to it at the start)
    latency_points: int
    latency_slowest: tuple[float, int] | None  # (median ms, point number)
    latency_partial: tuple[int, ...]  # some connects failed
    latency_dead: tuple[int, ...]  # every connect failed
    ssids: tuple[str, ...]  # every network name that can appear in the text (for masking)

    @property
    def has_data(self) -> bool:
        return self.measured > 0

    @property
    def sections(self) -> tuple[str, ...]:
        if not self.has_data:
            return ()
        out = ["connection"]
        if self.latency_points:
            out.append("latency")
        out.append("weaker AP")
        return tuple(out)


def summarize(survey: sm.Survey) -> ActiveSummary:
    unmeasured: list[int] = []
    not_conn: list[int] = []
    dropped: list[int] = []
    roamed: list[int] = []
    sticky: list[StickyPoint] = []
    uncertain: list[int] = []
    ok = 0
    conn_values: list[tuple[int, int]] = []
    lat: list[tuple[float, int]] = []
    partial: list[int] = []
    dead: list[int] = []
    ssids: set[str] = set()
    on_network: dict[str, int] = {}
    other_band: list[int] = []
    estimated: list[int] = []
    measured = 0
    for n, p in enumerate(survey.points, start=1):
        a = p.active
        if a is None:
            unmeasured.append(n)
            continue
        measured += 1
        for link in (a.start, a.end):
            if link.ssid:
                ssids.add(link.ssid)
        if a.start.connected:
            on_network[a.start.ssid] = on_network.get(a.start.ssid, 0) + 1
        if not a.start.connected and not a.end.connected:
            not_conn.append(n)
        if a.dropped:
            dropped.append(n)
        if a.roamed:
            roamed.append(n)
        c = connected_dbm(p)
        if c is not None:
            conn_values.append((c, n))
            if a.start.rssi_estimated or a.end.rssi_estimated:
                estimated.append(n)
        if a.latency is not None:
            if a.latency.median_ms is None:
                dead.append(n)
            else:
                lat.append((a.latency.median_ms, n))
                if a.latency.failed:
                    partial.append(n)
        s = sticky_at(p, survey.sticky_gap_db)
        if s.state == FLAGGED:
            assert s.connected_bssid and s.best_bssid
            assert s.connected_dbm is not None and s.best_dbm is not None
            assert s.gap_db is not None
            sticky.append(
                StickyPoint(
                    n, s.ssid, s.connected_bssid, s.connected_dbm, s.best_bssid, s.best_dbm,
                    s.gap_db,
                )
            )  # fmt: skip
            ssids.add(s.ssid)
        elif s.state == OK:
            ok += 1
            if s.other_band_dbm is not None:
                other_band.append(n)
        elif s.state == UNCERTAIN:
            uncertain.append(n)
    worst = min(conn_values) if conn_values else None
    slow = max(lat) if lat else None
    return ActiveSummary(
        gap_db=survey.sticky_gap_db,
        points=len(survey.points),
        measured=measured,
        unmeasured=tuple(unmeasured),
        not_connected=tuple(not_conn),
        dropped=tuple(dropped),
        roamed=tuple(roamed),
        connected_points=len(conn_values),
        connected_worst=worst,
        connected_median=statistics.median(v for v, _ in conn_values) if conn_values else None,
        sticky=tuple(sticky),
        sticky_ok=ok,
        sticky_uncertain=tuple(uncertain),
        other_band=tuple(other_band),
        connected_estimated=tuple(estimated),
        networks=tuple(sorted(on_network.items(), key=lambda kv: (-kv[1], kv[0]))),
        latency_points=len(lat) + len(dead),
        latency_slowest=slow,
        latency_partial=tuple(partial),
        latency_dead=tuple(dead),
        ssids=tuple(sorted(ssids)),
    )


def _list(numbers: tuple[int, ...]) -> str:
    shown = ", ".join(str(n) for n in numbers[:MAX_LISTED])
    more = len(numbers) - MAX_LISTED
    return shown + (f" and {more} more" if more > 0 else "")


def _points(n: int) -> str:
    return f"{n} point" + ("" if n == 1 else "s")


def describe(
    s: ActiveSummary, ssid: Callable[[str], str], bssid: Callable[[str], str]
) -> list[str]:
    """The active results in words, one line per entry. `ssid` and `bssid` turn a network
    name or an address into what may be shown (the report masks them; the screen does not).
    Nothing else in the text is a name or an address."""
    if not s.has_data:
        return []
    lines = [SEPARATE_NOTE, ""]
    lines.append(f"Connection ({s.measured} of {s.points} points have active data)")
    if s.connected_worst is not None and s.connected_median is not None:
        dbm, n = s.connected_worst
        lines.append(
            f"  Connected signal: weakest {dbm} dBm at point {n}, median "
            f"{s.connected_median:g} dBm over {_points(s.connected_points)}."
        )
        if s.connected_estimated:
            lines.append(
                "  Estimated by Windows from the link quality, not measured, at: "
                f"{_list(s.connected_estimated)}."
            )
    else:
        lines.append("  No point was connected at both its start and its end.")
    if s.networks:
        shown = ", ".join(
            f"{ssid(name) if name else '(hidden or unknown)'} ({_points(n)})"
            for name, n in s.networks[:MAX_LISTED]
        )
        more = len(s.networks) - MAX_LISTED
        lines.append(f"  Connected to: {shown}{f' and {more} more' if more > 0 else ''}.")
    if s.not_connected:
        lines.append(f"  Not connected at: {_list(s.not_connected)}.")
    if s.dropped:
        lines.append(f"  The connection dropped or came up during: {_list(s.dropped)}.")
    if s.roamed:
        lines.append(f"  Roamed to another AP during: {_list(s.roamed)}.")
    if s.unmeasured:
        lines.append(f"  No active data (not measured): {_list(s.unmeasured)}.")
    if s.latency_points:
        lines.append("")
        lines.append(f"Latency ({_points(s.latency_points)} tested)")
        if s.latency_slowest is not None:
            ms, n = s.latency_slowest
            lines.append(f"  Slowest median {ms:.0f} ms at point {n}.")
        if s.latency_partial:
            lines.append(f"  Some connects failed at: {_list(s.latency_partial)}.")
        if s.latency_dead:
            lines.append(f"  No connect succeeded at: {_list(s.latency_dead)}.")
        if not (s.latency_partial or s.latency_dead):
            lines.append("  Every connect succeeded.")
    lines.append("")
    lines.append("Stayed on a weaker AP")
    lines.append(
        f"  Rule (this project's choice, not a standard): flagged when the strongest radio of "
        f"the same network and the same band in the same scan is at least {s.gap_db:g} dB "
        "stronger than the connected one (both signals are read from that scan)."
    )
    if s.sticky:
        lines.append(f"  Flagged at {_points(len(s.sticky))}:")
        for p in s.sticky[:MAX_LISTED]:
            lines.append(
                f"  - Point {p.number}: connected to {bssid(p.connected_bssid)} at "
                f"{p.connected_dbm} dBm; {bssid(p.best_bssid)} of {ssid(p.ssid)} was "
                f"{p.best_dbm} dBm ({p.gap_db:g} dB stronger)."
            )
        if len(s.sticky) > MAX_LISTED:
            lines.append(f"  - and {len(s.sticky) - MAX_LISTED} more (see the points CSV).")
    else:
        lines.append("  No point was flagged.")
    if s.sticky_uncertain:
        lines.append(f"  Not judged (uncertain data, never flagged): {_list(s.sticky_uncertain)}.")
    if s.other_band:
        lines.append(
            "  A stronger radio of the same network was heard on another band, which is not "
            f"compared (bands differ), at: {_list(s.other_band)}."
        )
    lines.append(f"  Not flagged: {s.sticky_ok} point{'' if s.sticky_ok == 1 else 's'} judged.")
    lines.append("")
    lines.append(LIMITS_NOTE)
    return lines
