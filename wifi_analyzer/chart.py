"""Pure chart geometry. ui.py only draws what this module computes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from . import parse
from .monitor import ConnectionSample

RSSI_MIN = -100
RSSI_MAX = -30
NOMINAL_WIDTH_MHZ = 20  # drawn when the beacon did not say

_RANGES = {
    parse.BAND_24: (2400, 2500),
    parse.BAND_5: (5150, 5895),
    parse.BAND_6: (5925, 7125),
}


@dataclass(frozen=True)
class Shape:
    points: list[float]  # x0, y0, x1, y1, ...
    label: str
    bssid: str
    rssi_dbm: int
    nominal: bool  # width was not known, 20 MHz drawn


def band_range(band: str) -> tuple[int, int]:
    if band not in _RANGES:
        raise ValueError(f"unknown band: {band}")
    return _RANGES[band]


def axis_ticks(band: str) -> list[tuple[int, str]]:
    """(frequency MHz, label) pairs for the channel axis."""
    lo, hi = band_range(band)
    ticks: list[tuple[int, str]] = []
    if band == parse.BAND_24:
        ticks = [(2407 + 5 * n, str(n)) for n in range(1, 14)]
    elif band == parse.BAND_5:
        ticks = [(5000 + 5 * n, str(n)) for n in range(36, 178, 4)]
    else:
        ticks = [(5950 + 5 * n, str(n)) for n in range(1, 234, 16)]
    return [(mhz, label) for mhz, label in ticks if lo <= mhz <= hi]


def _frac(rssi: float) -> float:
    return min(1.0, max(0.0, (rssi - RSSI_MIN) / (RSSI_MAX - RSSI_MIN)))


def channel_shapes(
    records: Sequence[parse.BssRecord], band: str, width: float, height: float
) -> list[Shape]:
    lo, hi = band_range(band)
    span = hi - lo

    def x_of(mhz: float) -> float:
        return min(float(width), max(0.0, (mhz - lo) / span * width))

    shapes = []
    for r in records:
        if r.band != band or r.freq_mhz is None:
            continue
        center = r.center_mhz if r.center_mhz is not None else r.freq_mhz
        w = r.width_mhz or NOMINAL_WIDTH_MHZ
        half = w / 2
        edge = min(3.0, w / 4)
        top = height - _frac(r.rssi_dbm) * height
        pts = [
            x_of(center - half),
            float(height),
            x_of(center - half + edge),
            top,
            x_of(center + half - edge),
            top,
            x_of(center + half),
            float(height),
        ]
        shapes.append(Shape(pts, r.ssid, r.bssid, r.rssi_dbm, r.width_mhz is None))
    return shapes


def signal_segments(
    samples: Sequence[ConnectionSample],
    width: float,
    height: float,
    window_s: float,
    now: float,
) -> tuple[list[list[tuple[float, float]]], list[float]]:
    """Polyline segments (broken at disconnects) and x positions of roam markers."""
    start = now - window_s
    segments: list[list[tuple[float, float]]] = []
    roams: list[float] = []
    current: list[tuple[float, float]] = []
    prev_bssid: str | None = None
    for s in samples:
        if s.time < start:
            continue
        x = min(float(width), max(0.0, (s.time - start) / window_s * width))
        if not s.connected or s.rssi_dbm is None:
            if current:
                segments.append(current)
                current = []
            prev_bssid = None
            continue
        y = height - _frac(s.rssi_dbm) * height
        current.append((x, y))
        if prev_bssid and s.bssid and prev_bssid != s.bssid:
            roams.append(x)
        prev_bssid = s.bssid or prev_bssid
    if current:
        segments.append(current)
    return segments, roams
