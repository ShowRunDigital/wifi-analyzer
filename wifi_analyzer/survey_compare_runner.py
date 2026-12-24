"""Runs survey_compare.compare on one worker thread. No Qt.

The comparison maps both walks exactly (no point is skipped or merged), which takes seconds
on a big survey, so it must not run on the UI thread. A run is identified by its number; the
caller drops any result whose number is no longer the latest, and cancel() stops the worker at
its next grid row. A failure comes back as plain words, never as a traceback.
"""

from __future__ import annotations

import queue
import threading

from . import heatmap as hm
from . import survey_compare as sc
from . import survey_model as sm


class CompareRunner:
    def __init__(self) -> None:
        self._gen = 0
        self._results: queue.Queue[tuple[int, sc.Comparison | None, str]] = queue.Queue()
        self._thread: threading.Thread | None = None

    @property
    def generation(self) -> int:
        return self._gen

    def cancel(self) -> None:
        """Forget the run in progress: its result will be dropped and its worker stops."""
        self._gen += 1

    def start(
        self,
        before: sm.Survey,
        after: sm.Survey,
        requirement: sm.Requirement,
        ap_names: dict[str, str],
        token: tuple,
    ) -> int:
        """Start a run on frozen copies of both surveys; returns its number."""
        self._gen += 1
        gen = self._gen
        self._thread = threading.Thread(
            target=self._work,
            args=(gen, before, after, requirement, dict(ap_names), token),
            daemon=True,
        )
        self._thread.start()
        return gen

    def _work(
        self,
        gen: int,
        before: sm.Survey,
        after: sm.Survey,
        requirement: sm.Requirement,
        names: dict[str, str],
        token: tuple,
    ) -> None:
        try:
            got = sc.compare(
                before, after, requirement, names, cancel=lambda: gen != self._gen, token=token
            )
            self._results.put((gen, got, ""))
        except hm.Cancelled:
            pass
        except sc.CompareError as exc:
            self._results.put((gen, None, str(exc)))
        except Exception as exc:  # the worker must report back; show the type only
            self._results.put(
                (gen, None, f"The comparison could not be calculated ({type(exc).__name__}).")
            )

    def poll(self) -> list[tuple[int, sc.Comparison | None, str]]:
        """Finished runs since the last call, newest last. Stale ones are for the caller to drop."""
        out = []
        while True:
            try:
                out.append(self._results.get_nowait())
            except queue.Empty:
                return out

    def busy(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()
