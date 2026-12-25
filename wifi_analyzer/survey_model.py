"""The walk-survey data model. Pure Python: no Qt, no Windows.

A survey is a floor plan (an embedded PNG, or a blank grid), a scale, and the points the user
measured. Point positions are stored in floor-plan pixels, so changing the scale later moves
nothing. Every default value here is this project's own choice, not a standard.

Later layers (requirement profiles, reports, predictive planning, controller
data) should extend this model and heatmap.py rather than the Qt code.
"""

from __future__ import annotations

import math
import re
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

# Requirement profiles (0.4.0). Every number is this project's own choice, not a standard and
# not a vendor figure; the user can edit all of them and the survey file keeps what was used.
PROFILE_VOICE = "Voice and video"
PROFILE_DATA = "General data"
PROFILE_SCANNERS = "Handheld scanners"
PROFILE_CUSTOM = "Custom"
PROFILES = (PROFILE_VOICE, PROFILE_DATA, PROFILE_SCANNERS, PROFILE_CUSTOM)
MIN_DBM, MAX_DBM = MIN_LEVEL_DBM, MAX_LEVEL_DBM  # one range for every dBm threshold
MIN_COCHANNEL, MAX_COCHANNEL = 1, 20
MAX_AP_NAMES = 5000
MAX_AP_NAME_CHARS = 64
MAX_AP_POSITIONS = 5000

# Predictive planning (0.6.0). A PREDICTION is never a measurement and is kept apart from them.
# Every number below is a planning estimate chosen by this project from published ranges that
# disagree widely (drywall about 3-10 dB, glass 0-8 dB, coated glass 20-40+ dB, brick or
# concrete 10-30 dB at 5 GHz); the user can edit all of them and the survey file keeps what
# was used.
MATERIAL_DRYWALL = "Drywall"
MATERIAL_GLASS = "Glass"
MATERIAL_COATED_GLASS = "Coated glass"
MATERIAL_BRICK = "Brick"
MATERIAL_CONCRETE = "Concrete"
MATERIAL_CUSTOM = "Custom"
MATERIALS = (
    MATERIAL_DRYWALL,
    MATERIAL_GLASS,
    MATERIAL_COATED_GLASS,
    MATERIAL_BRICK,
    MATERIAL_CONCRETE,
    MATERIAL_CUSTOM,
)
# The "Custom" entry is the starting value of a new custom wall; each custom wall keeps its own.
DEFAULT_WALL_LOSS_DB: dict[str, float] = {
    MATERIAL_DRYWALL: 5.0,
    MATERIAL_GLASS: 3.0,
    MATERIAL_COATED_GLASS: 25.0,
    MATERIAL_BRICK: 12.0,
    MATERIAL_CONCRETE: 20.0,
    MATERIAL_CUSTOM: 10.0,
}
WALL_LOSS_NOTE = (
    "Wall losses are planning estimates, not measurements. Published values at 5 GHz disagree "
    "widely (drywall about 3-10 dB, glass 0-8 dB, coated glass 20-40 dB or more, brick or "
    "concrete 10-30 dB); the defaults are this project's picks inside those ranges."
)
MIN_WALL_DB, MAX_WALL_DB = 0.0, 60.0
MAX_WALLS = 400
MAX_VIRTUAL_APS = 32
MIN_WALL_PX = 1.0  # a wall shorter than this is a mistake, not a wall
PREDICT_N_DEFAULT = 20.0  # free-space-like: every obstruction is a drawn wall (see predict.py)
MIN_EXPONENT, MAX_EXPONENT = 15.0, 40.0
DEFAULT_EIRP_DBM = 20.0  # project choice; editable
MIN_EIRP_DBM, MAX_EIRP_DBM = 0.0, 40.0
PLAN_UNDO_LIMIT = 500  # planning edits remembered for undo

# Active survey (0.8.0). What the laptop was actually connected to, how fast a server answered,
# and where it stayed on a weak AP. Every number is this project's own choice, not a standard.
STICKY_DEFAULT_GAP_DB = 10.0  # the strongest radio of the same SSID must beat the connected
MIN_STICKY_GAP_DB, MAX_STICKY_GAP_DB = 1.0, 40.0  # one by at least this many dB to be flagged
MAX_LATENCY_ATTEMPTS = 20
MAX_LATENCY_MS = 10_000.0  # a connect slower than the hard timeout (at most 10 s) is a failure
_BSSID_RE = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


def _finite(*values: float) -> None:
    for v in values:
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
            raise ValueError("a position must be a finite number")


@dataclass(frozen=True)
class Wall:
    """A wall: a line segment in floor-plan pixels with a material. The loss of an ordinary
    material comes from the survey's table (so editing it changes every wall of that material);
    a Custom wall carries its own loss_db."""

    x1: float
    y1: float
    x2: float
    y2: float
    material: str
    loss_db: float | None = None

    def __post_init__(self) -> None:
        _finite(self.x1, self.y1, self.x2, self.y2)
        if self.material not in MATERIALS:
            raise ValueError("unknown wall material")
        if math.hypot(self.x2 - self.x1, self.y2 - self.y1) < MIN_WALL_PX:
            raise ValueError("a wall must have some length")
        if self.material == MATERIAL_CUSTOM:
            check_wall_db(self.loss_db)
        elif self.loss_db is not None:
            raise ValueError("only a custom wall carries its own loss")


def check_wall_db(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not MIN_WALL_DB <= value <= MAX_WALL_DB
    ):
        raise ValueError(f"a wall loss must be from {MIN_WALL_DB:g} to {MAX_WALL_DB:g} dB")
    return float(value)


@dataclass(frozen=True)
class VirtualAp:
    """A planned access point (a prediction input, never a measurement). `match_bssid` names a
    measured radio (any of its BSSIDs) to compare this AP's prediction with."""

    name: str
    x: float
    y: float
    band: str
    eirp_dbm: float
    match_bssid: str | None = None

    def __post_init__(self) -> None:
        _finite(self.x, self.y)
        if not isinstance(self.name, str) or not 1 <= len(self.name) <= MAX_AP_NAME_CHARS:
            raise ValueError(f"a name must be 1 to {MAX_AP_NAME_CHARS} characters")
        if self.band not in parse.BANDS:
            raise ValueError("the band must be 2.4 GHz, 5 GHz or 6 GHz")
        if (
            isinstance(self.eirp_dbm, bool)
            or not isinstance(self.eirp_dbm, int | float)
            or not math.isfinite(self.eirp_dbm)
            or not MIN_EIRP_DBM <= self.eirp_dbm <= MAX_EIRP_DBM
        ):
            raise ValueError(f"EIRP must be from {MIN_EIRP_DBM:g} to {MAX_EIRP_DBM:g} dBm")
        if self.match_bssid is not None and not (
            isinstance(self.match_bssid, str) and _BSSID_RE.fullmatch(self.match_bssid)
        ):
            raise ValueError("a matched radio needs a BSSID like 02:00:00:00:00:0a")


def check_exponent(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not MIN_EXPONENT <= value <= MAX_EXPONENT
    ):
        raise ValueError(f"the exponent must be from {MIN_EXPONENT:g} to {MAX_EXPONENT:g}")
    return float(value)


@dataclass(frozen=True)
class Requirement:
    """What the site has to deliver: the profile name and the four numbers behind it.

    primary_dbm: the strongest AP must be at least this strong.
    second_dbm: the second-strongest AP (one more radio, not another SSID) at least this.
    cochannel_max: at most this many APs (the strongest one included) on the strongest AP's
        channel and band may be at or above cochannel_dbm."""

    profile: str
    primary_dbm: int
    second_dbm: int
    cochannel_max: int
    cochannel_dbm: int

    def __post_init__(self) -> None:
        if self.profile not in PROFILES:
            raise ValueError("unknown requirement profile")
        for name in ("primary_dbm", "second_dbm", "cochannel_dbm"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or not MIN_DBM <= v <= MAX_DBM:
                raise ValueError(f"{name} must be a whole number from {MIN_DBM} to {MAX_DBM}")
        v = self.cochannel_max
        if isinstance(v, bool) or not isinstance(v, int) or not MIN_COCHANNEL <= v <= MAX_COCHANNEL:
            raise ValueError(f"cochannel_max must be from {MIN_COCHANNEL} to {MAX_COCHANNEL}")


PRESETS: dict[str, Requirement] = {
    PROFILE_VOICE: Requirement(PROFILE_VOICE, -67, -72, 2, -80),
    PROFILE_DATA: Requirement(PROFILE_DATA, -70, -75, 3, -80),
    PROFILE_SCANNERS: Requirement(PROFILE_SCANNERS, -72, -77, 3, -80),
    PROFILE_CUSTOM: Requirement(PROFILE_CUSTOM, -70, -75, 3, -80),
}
DEFAULT_REQUIREMENT = PRESETS[PROFILE_VOICE]  # its primary level equals DEFAULT_LEVEL_DBM


@dataclass(frozen=True)
class Reading:
    """One access point heard at one point."""

    bssid: str
    ssid: str
    rssi_dbm: int
    channel: int | None
    band: str


@dataclass(frozen=True)
class Link:
    """What the adapter was connected to at one instant. Not connected is `connected=False`
    with nothing else filled in: it is never a signal value."""

    time: float  # epoch seconds
    connected: bool
    ssid: str = ""
    bssid: str | None = None
    rssi_dbm: int | None = None
    rssi_estimated: bool = False  # derived from the link quality, not reported by Windows
    rx_kbps: int | None = None  # the unit of the Windows value is UNVERIFIED (assumed kbps)
    tx_kbps: int | None = None


@dataclass(frozen=True)
class Latency:
    """The result of a few TCP connects to a server. The server's name and port are never kept."""

    attempts: int
    failed: int
    median_ms: float | None  # None: every attempt failed
    worst_ms: float | None


@dataclass(frozen=True)
class Active:
    """The active measurements of one point: the connection just before the scan and just
    after everything finished (only these two instants are known), and the optional latency."""

    start: Link
    end: Link
    latency: Latency | None = None

    @property
    def dropped(self) -> bool:
        """The connection went away or came up between the two instants."""
        return self.start.connected != self.end.connected

    @property
    def roamed(self) -> bool:
        """Connected at both instants, but to a different AP or network."""
        a, b = self.start, self.end
        return a.connected and b.connected and (a.bssid != b.bssid or a.ssid != b.ssid)

    @property
    def connected(self) -> bool:
        """Connected at both instants (the only case with a connected signal to speak of)."""
        return self.start.connected and self.end.connected


@dataclass(frozen=True)
class Point:
    x: float  # floor-plan pixels
    y: float
    time: float  # epoch seconds when the measurement was requested
    readings: tuple[Reading, ...]
    ignored_old: int = 0  # entries dropped because they predate the scan
    age_unknown: int = 0  # entries kept whose age Windows did not give
    active: Active | None = None  # None: no active measurement (an older file, or it failed)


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
    requirement: Requirement = DEFAULT_REQUIREMENT
    ap_names: dict[str, str] = field(default_factory=dict)  # BSSID -> AP name (see heatmap)
    # BSSID -> (x, y) in plan pixels: where the user put that radio by hand (0.5.0). Keyed by a
    # BSSID of the radio, not by its channel, so it still applies after a channel change.
    ap_positions: dict[str, tuple[float, float]] = field(default_factory=dict)
    # Predictive planning (0.6.0): inputs of a PREDICTION. Nothing here is a measurement and
    # nothing in analysis.py or heatmap.py reads it.
    walls: list[Wall] = field(default_factory=list)
    virtual_aps: list[VirtualAp] = field(default_factory=list)
    wall_losses: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WALL_LOSS_DB))
    exponent_n: float = PREDICT_N_DEFAULT
    sticky_gap_db: float = STICKY_DEFAULT_GAP_DB  # editable; see survey_active
    _plan_undo: list[tuple] = field(default_factory=list, compare=False, repr=False)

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

    def set_requirement(self, requirement: Requirement) -> None:
        if requirement != self.requirement:
            self.requirement = requirement
            self.dirty = True

    def set_sticky_gap(self, gap_db: float) -> None:
        if (
            isinstance(gap_db, bool)
            or not isinstance(gap_db, int | float)
            or not math.isfinite(gap_db)
            or not MIN_STICKY_GAP_DB <= gap_db <= MAX_STICKY_GAP_DB
        ):
            raise ValueError(
                f"the gap must be from {MIN_STICKY_GAP_DB:g} to {MAX_STICKY_GAP_DB:g} dB"
            )
        if float(gap_db) != self.sticky_gap_db:
            self.sticky_gap_db = float(gap_db)
            self.dirty = True

    def set_ap_names(self, names: dict[str, str]) -> None:
        if names != self.ap_names:
            self.ap_names = dict(names)
            self.dirty = True

    def set_ap_position(self, bssid: str, x: float, y: float) -> None:
        if self.ap_positions.get(bssid) != (x, y):
            self.ap_positions[bssid] = (x, y)
            self.dirty = True

    def clear_ap_position(self, bssid: str) -> bool:
        """Forget a hand-placed position. True if there was one."""
        if self.ap_positions.pop(bssid, None) is None:
            return False
        self.dirty = True
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    # ---------------------------------------------------------------- planning edits
    def _plan_edit(self) -> None:
        """Remember the planning state before an edit (the point undo is separate)."""
        self._plan_undo.append(
            (tuple(self.walls), tuple(self.virtual_aps), dict(self.wall_losses), self.exponent_n)
        )
        del self._plan_undo[:-PLAN_UNDO_LIMIT]
        self.dirty = True

    def undo_plan(self) -> bool | None:
        """Undo the last planning edit. Returns True, or None if there was nothing to undo."""
        if not self._plan_undo:
            return None
        walls, aps, losses, n = self._plan_undo.pop()
        self.walls, self.virtual_aps = list(walls), list(aps)
        self.wall_losses, self.exponent_n = losses, n
        self.dirty = True
        return True

    @property
    def can_undo_plan(self) -> bool:
        return bool(self._plan_undo)

    def add_wall(self, wall: Wall) -> int:
        if len(self.walls) >= MAX_WALLS:
            raise ValueError(f"a plan can hold at most {MAX_WALLS} walls")
        self._plan_edit()
        self.walls.append(wall)
        return len(self.walls) - 1

    def replace_wall(self, index: int, wall: Wall) -> None:
        if wall != self.walls[index]:
            self._plan_edit()
            self.walls[index] = wall

    def remove_wall(self, index: int) -> Wall:
        self._plan_edit()
        return self.walls.pop(index)

    def add_virtual_ap(self, ap: VirtualAp) -> int:
        if len(self.virtual_aps) >= MAX_VIRTUAL_APS:
            raise ValueError(f"a plan can hold at most {MAX_VIRTUAL_APS} virtual APs")
        self._plan_edit()
        self.virtual_aps.append(ap)
        return len(self.virtual_aps) - 1

    def replace_virtual_ap(self, index: int, ap: VirtualAp) -> None:
        if ap != self.virtual_aps[index]:
            self._plan_edit()
            self.virtual_aps[index] = ap

    def remove_virtual_ap(self, index: int) -> VirtualAp:
        self._plan_edit()
        return self.virtual_aps.pop(index)

    def set_wall_loss(self, material: str, db: float) -> None:
        if material not in MATERIALS:
            raise ValueError("unknown wall material")
        db = check_wall_db(db)
        if self.wall_losses.get(material) != db:
            self._plan_edit()
            self.wall_losses[material] = db

    def set_exponent(self, n: float) -> None:
        n = check_exponent(n)
        if n != self.exponent_n:
            self._plan_edit()
            self.exponent_n = n

    def mark_clean(self) -> None:
        self.dirty = False


def blank_survey() -> Survey:
    return Survey(Plan(BLANK_WIDTH, BLANK_HEIGHT, None), Scale(BLANK_PX_PER_M, UNIT_M))
