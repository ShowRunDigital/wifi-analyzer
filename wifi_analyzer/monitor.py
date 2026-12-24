"""Connection history, roam/disconnect detection and the scan rate limit. Pure logic."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

MIN_SCAN_INTERVAL_S = 10.0  # never scan more often than this


@dataclass(frozen=True)
class ConnectionSample:
    time: float  # epoch seconds
    connected: bool
    ssid: str = ""
    bssid: str | None = None
    rssi_dbm: int | None = None
    rssi_estimated: bool = False
    quality: int | None = None
    channel: int | None = None
    rx_kbps: int | None = None  # unit of the Windows value is UNVERIFIED (assumed kbps)
    tx_kbps: int | None = None
    note: str = ""


@dataclass(frozen=True)
class Event:
    time: float
    kind: str  # roam | disconnect | reconnect
    detail: str


class History:
    def __init__(self, max_samples: int = 7200, max_events: int = 1000) -> None:
        self.samples: deque[ConnectionSample] = deque(maxlen=max_samples)
        self.events: deque[Event] = deque(maxlen=max_events)
        self._event_text: deque[str] = deque(maxlen=max_samples)
        self._prev: ConnectionSample | None = None
        self._last_connected: ConnectionSample | None = None
        self._down_since: float | None = None

    def add(self, s: ConnectionSample) -> list[Event]:
        events: list[Event] = []
        prev = self._prev
        if s.connected:
            last = self._last_connected
            if prev is not None and not prev.connected:
                down_for = s.time - (self._down_since if self._down_since is not None else s.time)
                detail = f"reconnected to {s.ssid} {s.bssid} after {down_for:.0f} s"
                if last is not None and last.bssid and s.bssid and last.bssid != s.bssid:
                    detail += f" (different AP, was {last.bssid})"
                events.append(Event(s.time, "reconnect", detail))
            elif prev is not None and prev.bssid and s.bssid and prev.bssid != s.bssid:
                detail = (
                    f"roam {prev.bssid} -> {s.bssid} (signal {prev.rssi_dbm} -> {s.rssi_dbm} dBm)"
                )
                events.append(Event(s.time, "roam", detail))
            self._last_connected = s
            self._down_since = None
        else:
            if prev is not None and prev.connected:
                events.append(Event(s.time, "disconnect", f"disconnected from {prev.bssid}"))
            if self._down_since is None:
                self._down_since = s.time
        self._prev = s
        self.samples.append(s)
        self._event_text.append("; ".join(f"{e.kind}: {e.detail}" for e in events))
        self.events.extend(events)
        return events

    def rows(self) -> list[tuple[ConnectionSample, str]]:
        return list(zip(self.samples, self._event_text, strict=True))


class ScanGate:
    """Enforces a minimum time between scans. The interval cannot go below the minimum."""

    def __init__(
        self,
        interval: float = MIN_SCAN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval = max(interval, MIN_SCAN_INTERVAL_S)
        self._clock = clock
        self._last: float | None = None

    def remaining(self) -> float:
        if self._last is None:
            return 0.0
        return max(0.0, self.interval - (self._clock() - self._last))

    def ready(self) -> bool:
        return self.remaining() == 0.0

    def mark(self) -> None:
        self._last = self._clock()
