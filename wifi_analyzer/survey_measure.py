"""Turn one scan into the readings of one survey point. Pure logic, no Qt.

Windows keeps a cache of networks and WlanGetNetworkBssList can return entries from before the
scan that was just requested. A point must only hold what was heard after the click, so:

* the scan is requested after the click (the caller passes the click time as `request_epoch`);
* if Windows did not start a scan at all (`fresh` is False) nothing is recorded;
* entries whose host timestamp is older than the request are dropped and counted;
* entries with no usable timestamp are kept but counted as `age_unknown`, because dropping
  them would delete real data whenever the field means something other than assumed.

UNVERIFIED on Windows: that ullHostTimestamp is a FILETIME (100 ns ticks since 1601-01-01 UTC).
The conversion is checked for plausibility, so a different meaning ends up as 'age unknown'
and not as wrongly dropped data.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from . import parse
from .monitor import ConnectionSample
from .survey_model import _BSSID_RE, MAX_RSSI, MAX_SSID_CHARS, MIN_RSSI, Link, Reading
from .wlan_api import WlanError

FILETIME_EPOCH_OFFSET = 116_444_736_000_000_000  # 100 ns ticks from 1601 to 1970
# Tolerated difference between the click time (Python's clock) and an entry's host timestamp.
# Both come from the same machine's clock, and the click is taken before the scan is requested,
# so an entry refreshed by this scan is stamped at or after the click. The slack only covers
# clock granularity: the Windows system clock ticks about every 15.6 ms, so 0.1 s is a few
# ticks. Anything stamped earlier than that predates the click and is dropped. (The 15.6 ms
# tick is from general Windows knowledge, not measured here.)
SLACK_S = 0.1
PLAUSIBLE_PAST_S = 7 * 24 * 3600.0
PLAUSIBLE_FUTURE_S = 300.0
MAX_WAIT_S = 30.0  # longest wait for the scan rate limit before giving up
RETRY_S = 1.0


class MeasureError(Exception):
    """A measurement could not be recorded. The message is safe to show."""


@dataclass(frozen=True)
class Measurement:
    readings: tuple[Reading, ...]
    ignored_old: int
    age_unknown: int
    truncated: bool = False


def host_epoch(host_timestamp: int) -> float | None:
    """Seconds since 1970 for an entry's host timestamp, or None if it is not usable."""
    if host_timestamp <= 0:
        return None
    return (host_timestamp - FILETIME_EPOCH_OFFSET) / 1e7


def readings_from_records(
    records: list[parse.BssRecord], request_epoch: float, now_epoch: float
) -> Measurement:
    ignored = unknown = 0
    best: dict[str, Reading] = {}
    for rec in records:
        stamp = host_epoch(rec.host_timestamp)
        if stamp is None or not (
            now_epoch - PLAUSIBLE_PAST_S <= stamp <= now_epoch + PLAUSIBLE_FUTURE_S
        ):
            unknown += 1
        elif stamp < request_epoch - SLACK_S:
            ignored += 1
            continue
        reading = Reading(
            bssid=rec.bssid,
            ssid=parse.sanitize_text(rec.ssid)[:MAX_SSID_CHARS],
            rssi_dbm=rec.rssi_dbm,
            channel=rec.channel,
            band=rec.band,
        )
        old = best.get(rec.bssid)
        if old is None or reading.rssi_dbm > old.rssi_dbm:
            best[rec.bssid] = reading
    readings = tuple(sorted(best.values(), key=lambda r: (-r.rssi_dbm, r.bssid)))
    return Measurement(readings, ignored, unknown)


def link_from_sample(sample: ConnectionSample) -> Link:
    """The connection at one instant, as a survey Link. Not connected carries nothing else.
    The link rates keep Windows' own numbers (their unit is UNVERIFIED, assumed kbps).
    Raises ValueError if the sample cannot be kept as a valid record (no usable address or
    time); the caller then records no active data for the point, not a guess."""
    if not 0.0 <= sample.time <= 4_102_444_800.0:
        raise ValueError("the connection sample has no usable time")
    if not sample.connected:
        return Link(sample.time, False)
    if sample.bssid is None or not _BSSID_RE.fullmatch(sample.bssid):
        raise ValueError("the connected AP has no usable address")
    rssi = sample.rssi_dbm
    if rssi is not None and not MIN_RSSI <= rssi <= MAX_RSSI:
        rssi = None  # never keep a value the file would refuse
    rx, tx = (
        v if v is not None and 0 <= v <= 2**32 - 1 else None
        for v in (sample.rx_kbps, sample.tx_kbps)
    )
    return Link(
        time=sample.time,
        connected=True,
        ssid=parse.sanitize_text(sample.ssid)[:MAX_SSID_CHARS],
        bssid=sample.bssid,
        rssi_dbm=rssi,
        rssi_estimated=sample.rssi_estimated,
        rx_kbps=rx,
        tx_kbps=tx,
    )


def measure(
    scan: Callable[[], parse.ScanResult],
    request_epoch: float,
    *,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    max_wait_s: float = MAX_WAIT_S,
    should_stop: Callable[[], bool] = lambda: False,
) -> Measurement:
    """Run one scan (waiting out the scan rate limit) and return its fresh readings."""
    started = monotonic()
    while True:
        if should_stop():
            raise MeasureError("The measurement was stopped.")
        try:
            result = scan()
        except WlanError as exc:
            if exc.kind != "too_soon":
                raise
            if monotonic() - started >= max_wait_s:
                raise
            sleep(RETRY_S)
            continue
        break
    if not result.fresh:
        raise MeasureError(
            "Windows did not start a fresh scan, so only its cached list was available. "
            "Nothing was recorded; try again."
        )
    got = readings_from_records(result.records, request_epoch, now())
    if got.ignored_old and not got.readings:
        raise MeasureError(
            f"Only older cached entries came back ({got.ignored_old}), none from after the "
            "click. Nothing was recorded; try again."
        )
    return Measurement(got.readings, got.ignored_old, got.age_unknown, result.truncated)
