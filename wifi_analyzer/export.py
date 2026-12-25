"""CSV export with formula-injection protection and atomic writes."""

from __future__ import annotations

import csv
import os
import re
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from . import survey_active
from .analysis import ApEntry
from .monitor import ConnectionSample
from .parse import BssRecord
from .survey_model import Point, Survey

_FORMULA_START = set("=+-@\t\r\n")

SCAN_HEADER = [
    "ssid",
    "bssid",
    "rssi_dbm",
    "link_quality",
    "channel",
    "band",
    "freq_mhz",
    "width_mhz",
    "stations",
    "utilisation_pct",
    "phy_type",
]

HISTORY_HEADER = [
    "time_utc",
    "state",
    "ssid",
    "bssid",
    "rssi_dbm",
    "rssi_estimated",
    "quality",
    "channel",
    "rx_rate_kbps_unit_unverified",
    "tx_rate_kbps_unit_unverified",
    "event",
    "event_detail",
]

POINTS_HEADER = [
    "point",
    "x_px",
    "y_px",
    "x_m",
    "y_m",
    "time_utc",
    "ignored_old_entries",
    "age_unknown_entries",
    "ssid",
    "bssid",
    "rssi_dbm",
    "channel",
    "band",
    "active_measured",
    "link_connected",
    "link_ssid",
    "link_bssid",
    "link_rssi_dbm",
    "link_rssi_estimated",
    "link_rx_rate_kbps_unit_unverified",
    "link_tx_rate_kbps_unit_unverified",
    "roamed",
    "dropped",
    "latency_attempts",
    "latency_failed",
    "latency_median_ms",
    "latency_worst_ms",
    "weaker_ap_state",
    "weaker_ap_gap_db",
]

INVENTORY_HEADER = [
    "ap",
    "name",
    "bssids",
    "ssids",
    "band",
    "channel",
    "strongest_dbm",
    "strongest_at_point",
    "points_heard",
]


def csv_safe(text: str) -> str:
    """Prefix text that a spreadsheet could read as a formula with an apostrophe."""
    if text and (text[0] in _FORMULA_START or text.lstrip()[:1] in _FORMULA_START):
        return "'" + text
    return text


def _num(value: object) -> str:
    return "" if value is None else str(value)


def _write_csv(path: Path | str, header: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    target = Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        # utf-8-sig so Excel opens non-ASCII SSIDs correctly
        with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def scan_to_csv(path: Path | str, records: Iterable[BssRecord]) -> None:
    rows = [
        [
            csv_safe(r.ssid),
            csv_safe(r.bssid),
            _num(r.rssi_dbm),
            _num(r.link_quality),
            _num(r.channel),
            csv_safe(r.band),
            _num(r.freq_mhz),
            _num(r.width_mhz),
            _num(r.station_count),
            _num(r.utilisation_pct),
            csv_safe(r.phy_type),
        ]
        for r in records
    ]
    _write_csv(path, SCAN_HEADER, rows)


_PLAIN_NUMBER = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,6})?")


def _safe_cell(text: str) -> str:
    """Formula protection for text. A plain number such as -45 is data, not text, and stays."""
    return text if _PLAIN_NUMBER.fullmatch(text) else csv_safe(text)


def controller_to_csv(
    path: Path | str, header: Sequence[str], rows: Iterable[Sequence[str]]
) -> None:
    """The controller's radio table. Every cell came from a controller, so every cell is made
    safe for a spreadsheet."""
    _write_csv(path, header, [[_safe_cell(cell) for cell in row] for row in rows])


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def history_to_csv(path: Path | str, rows: Iterable[tuple[ConnectionSample, str]]) -> None:
    out = []
    for s, text in rows:
        kind, _, detail = text.partition(": ")
        out.append(
            [
                _iso(s.time),
                "connected" if s.connected else "disconnected",
                csv_safe(s.ssid),
                csv_safe(s.bssid or ""),
                _num(s.rssi_dbm),
                "yes" if s.rssi_estimated else "",
                _num(s.quality),
                _num(s.channel),
                _num(s.rx_kbps),
                _num(s.tx_kbps),
                csv_safe(kind),
                csv_safe(detail),
            ]
        )
    _write_csv(path, HISTORY_HEADER, out)


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def _active_cells(point: Point, gap_db: float) -> list[str]:
    """The active columns of a point. A point without active data has "no" in the first column
    and blanks after it: not measured is blank, never a value. A target is never exported."""
    a = point.active
    if a is None:
        return ["no", *[""] * 14]
    # the link at the start of the point; not connected leaves the name, address and signal blank
    k = a.start
    lat = a.latency
    st = survey_active.sticky_at(point, gap_db)
    return [
        "yes",
        _yes(k.connected),
        csv_safe(k.ssid),
        csv_safe(k.bssid or ""),
        _num(k.rssi_dbm),
        "" if not k.connected else _yes(k.rssi_estimated),
        _num(k.rx_kbps),
        _num(k.tx_kbps),
        _yes(a.roamed),
        _yes(a.dropped),
        "" if lat is None else str(lat.attempts),
        "" if lat is None else str(lat.failed),
        "" if lat is None or lat.median_ms is None else f"{lat.median_ms:g}",
        "" if lat is None or lat.worst_ms is None else f"{lat.worst_ms:g}",
        st.state,
        "" if st.gap_db is None else f"{st.gap_db:g}",
    ]


def points_to_csv(path: Path | str, survey: Survey) -> None:
    """One row per access point heard at each survey point; a point that heard nothing keeps
    one row with the network columns blank. Positions in metres are blank without a scale.
    The active columns repeat on every row of a point (see _active_cells)."""
    ppm = survey.scale.px_per_m
    rows: list[list[str]] = []
    for n, p in enumerate(survey.points, start=1):
        head = [
            str(n),
            f"{p.x:.1f}",
            f"{p.y:.1f}",
            "" if ppm is None else f"{p.x / ppm:.2f}",
            "" if ppm is None else f"{p.y / ppm:.2f}",
            _iso(p.time),
            str(p.ignored_old),
            str(p.age_unknown),
        ]
        tail = _active_cells(p, survey.sticky_gap_db)
        if not p.readings:
            rows.append([*head, "", "", "", "", "", *tail])
        for r in p.readings:
            rows.append(
                [*head, csv_safe(r.ssid), csv_safe(r.bssid), str(r.rssi_dbm), _num(r.channel)]
                + [csv_safe(r.band), *tail]
            )
    _write_csv(path, POINTS_HEADER, rows)


def inventory_to_csv(path: Path | str, inventory: Iterable[ApEntry]) -> None:
    """The AP inventory, one row per radio. Names and SSIDs come from outside, so every text
    cell is formula-protected (several values in one cell are separated by ' | ')."""
    rows = [
        [
            str(e.number),
            csv_safe(e.name),
            csv_safe(" | ".join(e.bssids)),
            csv_safe(" | ".join(e.ssids)),
            csv_safe(e.band),
            _num(e.channel),
            str(e.strongest_dbm),
            str(e.strongest_point),
            str(e.points_heard),
        ]
        for e in inventory
    ]
    _write_csv(path, INVENTORY_HEADER, rows)
