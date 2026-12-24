"""CSV export with formula-injection protection and atomic writes."""

from __future__ import annotations

import csv
import os
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from .monitor import ConnectionSample
from .parse import BssRecord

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
