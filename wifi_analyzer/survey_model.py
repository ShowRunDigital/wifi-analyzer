"""The walk-survey data model. Pure Python: no Qt, no Windows.

A survey is a floor plan (an embedded PNG, or a blank grid), a scale, and the points the user
measured. Point positions are stored in floor-plan pixels, so changing the scale later moves
nothing. Every default value here is this project's own choice, not a standard.

Later layers (requirement profiles, reports, AP positions, predictive planning, controller
data) should extend this model and heatmap.py rather than the Qt code.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import parse

UNIT_M = "m"
UNIT_FT = "ft"
UNITS = (UNIT_M, UNIT_FT)
M_PER_FT = 0.3048

# What a network that was not heard at a point is worth. It is a stand-in for "below what the
# adapter reports", used so that "not heard" is a real value to interpolate, not a hole.
# Project choice.
NOT_HEARD_DBM = -100
DEFAULT_LEVEL_DBM = -67  # pass level; the same -67 dBm edge the main window already uses
DEFAULT_RADIUS_M = 8.0  # no coverage is painted farther than this from a measured point
MIN_LEVEL_DBM, MAX_LEVEL_DBM = -100, -20
MIN_RADIUS_M, MAX_RADIUS_M = 1.0, 50.0

BLANK_WIDTH, BLANK_HEIGHT = 1600, 1000  # px
BLANK_PX_PER_M = 40.0  # so a blank grid is 40 m by 25 m until the user sets a scale
MAX_PLAN_SIDE = 8192
MAX_PLAN_PIXELS = 25_000_000
MAX_SSID_CHARS = 64
MIN_RSSI, MAX_RSSI = -130, 0
BAND_CHOICES = (*parse.BANDS, parse.BAND_UNKNOWN)


@dataclass(frozen=True)
class Reading:
    """One access point heard at one point."""

    bssid: str
    ssid: str
    rssi_dbm: int
    channel: int | None
    band: str


@dataclass(frozen=True)
class Point:
    x: float  # floor-plan pixels
    y: float
    time: float  # epoch seconds when the measurement was requested
    readings: tuple[Reading, ...]
    ignored_old: int = 0  # entries dropped because they predate the scan
    age_unknown: int = 0  # entries kept whose age Windows did not give


@dataclass(frozen=True)
class Plan:
    width: int
    height: int
    png: bytes | None  # None: a blank grid


@dataclass(frozen=True)
class Scale:
    px_per_m: float | None  # None until the user sets it
    unit: str = UNIT_M  # the unit the user thinks in; positions are always kept in px

    def metres(self, px: float) -> float:
        if self.px_per_m is None:
            raise ValueError("the scale is not set")
        return px / self.px_per_m

    def format_length(self, metres: float) -> str:
        if self.unit == UNIT_FT:
            return f"{metres / M_PER_FT:.1f} ft"
        return f"{metres:.1f} m"

    @classmethod
    def from_points(
        cls, p1: tuple[float, float], p2: tuple[float, float], distance: float, unit: str
    ) -> Scale:
        if unit not in UNITS:
            raise ValueError(f"unit must be one of {UNITS}")
        if not all(math.isfinite(v) for v in (*p1, *p2, distance)):
            raise ValueError("the distance and the points must be finite numbers")
        if not 0 < distance <= 100_000:
            raise ValueError("the distance must be more than 0 and at most 100000")
        px = math.dist(p1, p2)
        if px < 2:
            raise ValueError("the two points are too close together")
        metres = distance * (M_PER_FT if unit == UNIT_FT else 1.0)
        return cls(px / metres, unit)


@dataclass
class Survey:
    plan: Plan
    scale: Scale
    points: list[Point] = field(default_factory=list)
    level_dbm: int = DEFAULT_LEVEL_DBM
    radius_m: float = DEFAULT_RADIUS_M
    dirty: bool = field(default=False, compare=False)
    _undo: list[tuple[str, int, Point | None]] = field(
        default_factory=list, compare=False, repr=False
    )

    def add_point(self, point: Point) -> None:
        self.points.append(point)
        self._undo.append(("add", len(self.points) - 1, None))
        self.dirty = True

    def remove_point(self, index: int) -> Point:
        point = self.points.pop(index)
        self._undo.append(("delete", index, point))
        self.dirty = True
        return point

    def undo(self) -> str | None:
        """Undo the last add or delete. Returns what was undone, or None if nothing was."""
        if not self._undo:
            return None
        what, index, point = self._undo.pop()
        if what == "add":
            self.points.pop(index)
        else:
            assert point is not None
            self.points.insert(index, point)
        self.dirty = True
        return what

    def set_scale(self, scale: Scale) -> None:
        self.scale = scale
        self.dirty = True

    def set_level(self, level_dbm: int) -> None:
        if level_dbm != self.level_dbm:
            self.level_dbm = level_dbm
            self.dirty = True

    def set_radius(self, radius_m: float) -> None:
        if radius_m != self.radius_m:
            self.radius_m = radius_m
            self.dirty = True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    def mark_clean(self) -> None:
        self.dirty = False


def blank_survey() -> Survey:
    return Survey(Plan(BLANK_WIDTH, BLANK_HEIGHT, None), Scale(BLANK_PX_PER_M, UNIT_M))
