"""Runs one controller fetch at a time on a worker thread. No Qt.

A run has a number. A result whose number is no longer the latest (the user started another run
or cancelled) is stale: the caller drops it. At most one run is in progress; a start while one is
running is refused, not queued, so a click storm cannot make a request storm. Automatic runs are
at least cc.MIN_AUTO_REFRESH_S apart, manual ones at least MIN_MANUAL_GAP_S. A failure comes
back as plain words; an unexpected one as its type only (never its text).
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import controller_client as cc

MIN_MANUAL_GAP_S = 2.0


@dataclass(frozen=True)
class RunResult:
    gen: int
    token: Any  # what the run was started for (host and user); compared by the caller
    fetch: cc.RawFetch | None
    error: tuple[str, str] | None  # (kind, words)


class ControllerRunner:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._gen = 0
        self._last_start: float | None = None
        self._results: queue.Queue[RunResult] = queue.Queue()
        self._running = False
        self._running_gen = 0

    @property
    def generation(self) -> int:
        return self._gen

    def busy(self) -> bool:
        """A run has started and its result has not been taken by poll() yet. Ending the run in
        poll() (not in the worker) means a result can never be missed: while the worker is
        still going, or its result is waiting in the queue, this is True."""
        return self._running

    def is_current(self, result: RunResult) -> bool:
        return result.gen == self._gen

    def cancel(self) -> None:
        """Forget the run in progress: its result will be stale."""
        self._gen += 1

    def start(
        self, source: Callable[[], cc.RawFetch], token: Any, auto: bool = False
    ) -> int | None:
        """Start a run. Returns its number, or None when one is running or it is too soon."""
        if self.busy():
            return None
        now = self._clock()
        gap = cc.MIN_AUTO_REFRESH_S if auto else MIN_MANUAL_GAP_S
        if self._last_start is not None and now - self._last_start < gap:
            return None
        self._last_start = now
        self._gen += 1
        gen = self._gen
        self._running = True
        self._running_gen = gen
        threading.Thread(target=self._work, args=(gen, source, token), daemon=True).start()
        return gen

    def _work(self, gen: int, source: Callable[[], cc.RawFetch], token: Any) -> None:
        try:
            result = RunResult(gen, token, source(), None)
        except cc.ControllerError as exc:
            result = RunResult(gen, token, None, (exc.kind, exc.message))
        except Exception as exc:  # the worker must report back; the type only, never the text
            result = RunResult(
                gen, token, None, ("internal", f"Unexpected error ({type(exc).__name__}).")
            )
        self._results.put(result)  # queued first; poll() is what ends the run (see busy)

    def poll(self) -> list[RunResult]:
        out = []
        while True:
            try:
                res = self._results.get_nowait()
            except queue.Empty:
                return out
            if res.gen == self._running_gen:
                self._running = False  # the run that is in progress has delivered
            out.append(res)
