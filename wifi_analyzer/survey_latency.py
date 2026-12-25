"""Optional latency test for the active survey: a few TCP connects to a server the user names.
Pure standard library, no Qt.

What it does and does not do (project choices, not a standard):

* It opens `ATTEMPTS` TCP connections, one after another, and closes each at once. It sends
  nothing and reads nothing. No ICMP, no subprocess.
* Each connect has a hard timeout (`TIMEOUT_S`). A connect that fails, times out or took
  longer than the timeout counts as failed. The result is the median and the worst of the
  successful connects plus the number that failed.
* Name resolution happens inside the connect and the timeout cannot cover it, so the caller
  runs this on a worker thread and gives up on it after its own overall limit.
* The host and the port are only ever held by a `Target` in memory. `Target` has no readable
  repr, the result (`survey_model.Latency`) carries neither, and no error message here quotes
  them: not the survey file, not the report, not an export, not the log.
"""

from __future__ import annotations

import re
import socket
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .survey_model import MAX_LATENCY_ATTEMPTS, Latency

ATTEMPTS = 5
TIMEOUT_S = 2.0
MAX_HOST_CHARS = 253
_HOST = re.compile(r"[\w.:-]+")

NOTICE = (
    f"Opens {ATTEMPTS} short TCP connections to this server at every point, one after another, "
    "and closes each at once. Nothing is sent. The host and port are kept in memory only: "
    "never in the survey file, the report, an export or a log."
)


class TargetError(ValueError):
    """The host or port is not usable. The message never quotes what was typed."""


class LatencyStopped(Exception):
    """The test was cancelled between two connects."""


@dataclass(frozen=True)
class Target:
    host: str = field(repr=False)
    port: int = field(repr=False)

    def __str__(self) -> str:
        return "Target(hidden)"


def parse_target(host: object, port: object) -> Target:
    """A Target from what the user typed, or TargetError."""
    if not isinstance(host, str):
        raise TargetError("Enter a host name or address.")
    host = host.strip()
    if not host or len(host) > MAX_HOST_CHARS or not _HOST.fullmatch(host):
        raise TargetError(
            f"Enter a host name or address (letters, digits, dots, dashes; at most "
            f"{MAX_HOST_CHARS} characters)."
        )
    if isinstance(port, str) and port.strip().isdigit() and port.strip().isascii():
        port = int(port.strip())
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise TargetError("The port must be a whole number from 1 to 65535.")
    return Target(host, port)


def run_latency(
    target: Target,
    *,
    connector: Callable[[tuple[str, int], float], object] = socket.create_connection,
    clock: Callable[[], float] = time.monotonic,
    should_stop: Callable[[], bool] = lambda: False,
    attempts: int = ATTEMPTS,
    timeout: float = TIMEOUT_S,
) -> Latency:
    """Connect `attempts` times and return the median and worst of the ones that worked.
    Raises LatencyStopped if should_stop() turns true between two connects."""
    if not 1 <= attempts <= MAX_LATENCY_ATTEMPTS:
        raise ValueError(f"attempts must be from 1 to {MAX_LATENCY_ATTEMPTS}")
    if not 0 < timeout <= 10:
        raise ValueError("the timeout must be more than 0 and at most 10 seconds")
    times: list[float] = []
    failed = 0
    for _ in range(attempts):
        if should_stop():
            raise LatencyStopped
        started = clock()
        try:
            conn = connector((target.host, target.port), timeout)
        except (OSError, UnicodeError):  # refused, timed out, unreachable, unresolvable
            failed += 1
            continue
        elapsed = clock() - started
        try:
            close = getattr(conn, "close", None)
            if close is not None:
                close()
        except OSError:
            pass  # the connect worked; a failed close changes nothing about the timing
        if elapsed > timeout:  # a connector that ignored the timeout: not a good result
            failed += 1
        else:
            times.append(elapsed * 1000.0)
    if not times:
        return Latency(attempts, failed, None, None)
    return Latency(attempts, failed, statistics.median(times), max(times))
