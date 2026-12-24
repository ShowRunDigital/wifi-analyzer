"""Runs a prediction (and its comparison with a walk) on one worker thread. No Qt.

A run is identified by its number. The caller drops any result whose number is no longer the
latest, or whose token is not the token of what is open now, and cancel() stops the worker at
its next grid row. A failure comes back as plain words, never as a traceback.
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass

from . import heatmap as hm
from . import predict as pr
from . import survey_model as sm


@dataclass(frozen=True)
class PredictResult:
    token: tuple  # what this result was computed from (see PredictRunner.make_token)
    prediction: pr.Prediction
    walk: pr.WalkError


class PredictRunner:
    def __init__(self) -> None:
        self._gen = 0
        self._results: queue.Queue[tuple[int, PredictResult | None, str]] = queue.Queue()
        self._thread: threading.Thread | None = None

    @property
    def generation(self) -> int:
        return self._gen

    @staticmethod
    def make_token(inp: pr.PlanInput, points: tuple[sm.Point, ...], names: dict[str, str]) -> tuple:
        """Everything a result depends on: the planning inputs, the measured points the walk
        comparison reads, and the AP names that group BSSIDs into radios."""
        return (inp, points, tuple(sorted(names.items())))

    def cancel(self) -> None:
        """Forget the run in progress: its result will be dropped and its worker stops."""
        self._gen += 1

    def start(
        self,
        inp: pr.PlanInput,
        points: tuple[sm.Point, ...],
        names: dict[str, str],
    ) -> int:
        """Start a run on frozen inputs; returns its number."""
        self._gen += 1
        gen = self._gen
        token = self.make_token(inp, points, names)
        self._thread = threading.Thread(
            target=self._work, args=(gen, inp, points, token), daemon=True
        )
        self._thread.start()
        return gen

    def _work(
        self, gen: int, inp: pr.PlanInput, points: tuple[sm.Point, ...], token: tuple
    ) -> None:
        def stop() -> bool:
            return gen != self._gen

        try:
            prediction = pr.compute(inp, cancel=stop)
            walk = pr.compare_walk(inp, points, cancel=stop)
            self._results.put((gen, PredictResult(token, prediction, walk), ""))
        except hm.Cancelled:
            pass
        except Exception as exc:  # the worker must report back; show the type only
            self._results.put(
                (gen, None, f"The prediction could not be calculated ({type(exc).__name__}).")
            )

    def poll(self) -> list[tuple[int, PredictResult | None, str]]:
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
