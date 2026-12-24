"""Save and open .wfsurvey files: JSON, versioned, strictly validated. No Qt.

A survey file is untrusted input. It is only ever parsed with json (nothing in it is ever
executed), its size is limited before and after reading, every field is checked
for type, range and finiteness, and unknown keys are refused. The floor plan is an embedded PNG;
its header is checked here and the pixels are decoded by the UI layer, which re-checks the size.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import struct
import tempfile
from pathlib import Path
from typing import Any, NoReturn

from . import parse
from . import survey_model as sm

FORMAT = "wfsurvey"
SCHEMA = 3  # 2 (0.4.0) adds "requirement", "ap_names"; 3 (0.5.0) adds "ap_positions"; older open
EXTENSION = ".wfsurvey"

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PNG_BYTES = 24 * 1024 * 1024
MAX_POINTS = 5000
MAX_READINGS_PER_POINT = 512
MAX_TOTAL_READINGS = 400_000
MAX_EPOCH = 4_102_444_800.0  # year 2100

_BSSID = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class SurveyFileError(Exception):
    """The file cannot be used. The message is plain wording that is safe to show."""


def _fail(message: str) -> NoReturn:
    raise SurveyFileError(message)


def png_size(data: bytes) -> tuple[int, int]:
    """Width and height from a PNG header, or SurveyFileError."""
    if len(data) < 33 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        _fail("The floor plan inside the file is not a PNG image.")
    width, height = struct.unpack(">II", data[16:24])
    return width, height


# ------------------------------------------------------------------------------ checks
def _obj(value: Any, what: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    if not isinstance(value, dict):
        _fail(f"{what} must be an object.")
    keys = set(value)
    missing = [k for k in required if k not in keys]
    if missing:
        _fail(f"{what} is missing {missing[0]!r}.")
    extra = keys - set(required) - set(optional)
    if extra:
        _fail(f"{what} has an unexpected field.")
    return value


def _int(value: Any, what: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        _fail(f"{what} must be a whole number from {lo} to {hi}.")
    return value


def _num(value: Any, what: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        _fail(f"{what} must be a number.")
    try:
        value = float(value)
    except OverflowError:  # an integer too big for a float
        _fail(f"{what} must be a finite number from {lo:g} to {hi:g}.")
    if not math.isfinite(value) or not lo <= value <= hi:
        _fail(f"{what} must be a finite number from {lo:g} to {hi:g}.")
    return value


def _text(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        _fail(f"{what} must be text of at most {limit} characters.")
    return parse.sanitize_text(value)


def _plan(raw: Any) -> sm.Plan:
    doc = _obj(raw, "The floor plan", ("kind", "width", "height"), ("png_base64",))
    width = _int(doc["width"], "The plan width", 1, sm.MAX_PLAN_SIDE)
    height = _int(doc["height"], "The plan height", 1, sm.MAX_PLAN_SIDE)
    if width * height > sm.MAX_PLAN_PIXELS:
        _fail("The floor plan is too large.")
    if doc["kind"] == "grid":
        if "png_base64" in doc:
            _fail("A blank grid cannot carry an image.")
        return sm.Plan(width, height, None)
    if doc["kind"] != "image" or "png_base64" not in doc:
        _fail("The floor plan kind must be 'grid' or 'image'.")
    encoded = doc["png_base64"]
    if not isinstance(encoded, str) or len(encoded) > MAX_PNG_BYTES * 4 // 3 + 8:
        _fail("The floor plan image is missing or too large.")
    try:
        png = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        _fail("The floor plan image is not valid base64.")
    if len(png) > MAX_PNG_BYTES:
        _fail("The floor plan image is too large.")
    if png_size(png) != (width, height):
        _fail("The floor plan image does not match its stated size.")
    return sm.Plan(width, height, png)


def _scale(raw: Any) -> sm.Scale:
    doc = _obj(raw, "The scale", ("px_per_m", "unit"))
    unit = doc["unit"]
    if unit not in sm.UNITS:
        _fail("The scale unit must be 'm' or 'ft'.")
    if doc["px_per_m"] is None:
        return sm.Scale(None, unit)
    return sm.Scale(_num(doc["px_per_m"], "The scale", 1e-6, 1e6), unit)


def _reading(raw: Any) -> sm.Reading:
    doc = _obj(raw, "A reading", ("bssid", "ssid", "rssi_dbm", "channel", "band"))
    bssid = doc["bssid"]
    if not isinstance(bssid, str) or not _BSSID.fullmatch(bssid):
        _fail("A BSSID must look like 02:00:00:00:00:0a.")
    channel = doc["channel"]
    if channel is not None:
        channel = _int(channel, "A channel", 1, 233)
    if doc["band"] not in sm.BAND_CHOICES:
        _fail("A band must be 2.4 GHz, 5 GHz, 6 GHz or unknown.")
    return sm.Reading(
        bssid=bssid,
        ssid=_text(doc["ssid"], "A network name", sm.MAX_SSID_CHARS),
        rssi_dbm=_int(doc["rssi_dbm"], "A signal level", sm.MIN_RSSI, sm.MAX_RSSI),
        channel=channel,
        band=doc["band"],
    )


def _point(raw: Any, plan: sm.Plan) -> sm.Point:
    doc = _obj(raw, "A point", ("x", "y", "time", "readings"), ("ignored_old", "age_unknown"))
    readings = doc["readings"]
    if not isinstance(readings, list) or len(readings) > MAX_READINGS_PER_POINT:
        _fail(f"A point can hold at most {MAX_READINGS_PER_POINT} readings.")
    return sm.Point(
        x=_num(doc["x"], "A point's x", 0.0, float(plan.width)),
        y=_num(doc["y"], "A point's y", 0.0, float(plan.height)),
        time=_num(doc["time"], "A point's time", 0.0, MAX_EPOCH),
        readings=tuple(_reading(r) for r in readings),
        ignored_old=_int(doc.get("ignored_old", 0), "An ignored-entry count", 0, 100_000),
        age_unknown=_int(doc.get("age_unknown", 0), "An unknown-age count", 0, 100_000),
    )


def _requirement(raw: Any) -> sm.Requirement:
    doc = _obj(
        raw,
        "The requirement",
        ("profile", "primary_dbm", "second_dbm", "cochannel_max", "cochannel_dbm"),
    )
    if doc["profile"] not in sm.PROFILES:
        _fail("The requirement profile is not one this program knows.")
    return sm.Requirement(
        profile=doc["profile"],
        primary_dbm=_int(doc["primary_dbm"], "The primary signal", sm.MIN_DBM, sm.MAX_DBM),
        second_dbm=_int(doc["second_dbm"], "The second-AP signal", sm.MIN_DBM, sm.MAX_DBM),
        cochannel_max=_int(
            doc["cochannel_max"],
            "The co-channel maximum",
            sm.MIN_COCHANNEL,
            sm.MAX_COCHANNEL,
        ),
        cochannel_dbm=_int(doc["cochannel_dbm"], "The co-channel level", sm.MIN_DBM, sm.MAX_DBM),
    )


def clean_ap_name(value: Any, what: str = "An AP name") -> str:
    """A usable AP name (text, at most MAX_AP_NAME_CHARS after cleaning, not empty)."""
    if not isinstance(value, str) or len(value) > 4 * sm.MAX_AP_NAME_CHARS:
        _fail(f"{what} must be text of at most {sm.MAX_AP_NAME_CHARS} characters.")
    # a line break inside a quoted CSV cell is a space, not nothing ("a\nb" is not "ab")
    name = parse.sanitize_text(re.sub(r"[\r\n\t\v\f]+", " ", value)).strip()
    if not name or len(name) > sm.MAX_AP_NAME_CHARS:
        _fail(f"{what} must be text of 1 to {sm.MAX_AP_NAME_CHARS} characters.")
    return name


def _ap_names(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or len(raw) > sm.MAX_AP_NAMES:
        _fail(f"The AP names must be an object of at most {sm.MAX_AP_NAMES} entries.")
    out: dict[str, str] = {}
    for bssid, name in raw.items():
        if not isinstance(bssid, str) or not _BSSID.fullmatch(bssid):
            _fail("An AP name needs a BSSID that looks like 02:00:00:00:00:0a.")
        out[bssid] = clean_ap_name(name)
    return out


def _ap_positions(raw: Any, plan: sm.Plan) -> dict[str, tuple[float, float]]:
    if not isinstance(raw, dict) or len(raw) > sm.MAX_AP_POSITIONS:
        _fail(f"The AP positions must be an object of at most {sm.MAX_AP_POSITIONS} entries.")
    out: dict[str, tuple[float, float]] = {}
    for bssid, pos in raw.items():
        if not isinstance(bssid, str) or not _BSSID.fullmatch(bssid):
            _fail("An AP position needs a BSSID that looks like 02:00:00:00:00:0a.")
        doc = _obj(pos, "An AP position", ("x", "y"))
        out[bssid] = (
            _num(doc["x"], "An AP position's x", 0.0, float(plan.width)),
            _num(doc["y"], "An AP position's y", 0.0, float(plan.height)),
        )
    return out


def survey_from_doc(doc: Any) -> sm.Survey:
    root = _obj(
        doc,
        "The file",
        ("format", "schema", "plan", "scale", "points"),
        ("level_dbm", "radius_m", "requirement", "ap_names", "ap_positions"),
    )
    if root["format"] != FORMAT:
        _fail("This is not a Wi-Fi Analyzer survey file.")
    schema = root["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int):
        _fail("The file's schema version is not a number.")
    if schema > SCHEMA:
        _fail(
            f"This survey was saved by a newer version of the program (schema {schema}); "
            "update the program to open it."
        )
    if schema < 1:
        _fail("The file's schema version is not valid.")
    if schema < 2 and ("requirement" in root or "ap_names" in root):
        _fail("The file has fields that its schema version does not have.")
    if schema < 3 and "ap_positions" in root:
        _fail("The file has fields that its schema version does not have.")
    plan = _plan(root["plan"])
    points_raw = root["points"]
    if not isinstance(points_raw, list) or len(points_raw) > MAX_POINTS:
        _fail(f"A survey can hold at most {MAX_POINTS} points.")
    points = [_point(p, plan) for p in points_raw]
    if sum(len(p.readings) for p in points) > MAX_TOTAL_READINGS:
        _fail("The survey holds too many readings.")
    level = _int(
        root.get("level_dbm", sm.DEFAULT_LEVEL_DBM),
        "The pass level",
        sm.MIN_LEVEL_DBM,
        sm.MAX_LEVEL_DBM,
    )
    if "requirement" in root:
        requirement = _requirement(root["requirement"])
    else:  # a schema 1 file: keep its pass level as the primary signal, the rest is the default
        d = sm.DEFAULT_REQUIREMENT
        requirement = sm.Requirement(
            sm.PROFILE_CUSTOM, level, d.second_dbm, d.cochannel_max, d.cochannel_dbm
        )
    survey = sm.Survey(
        plan=plan,
        scale=_scale(root["scale"]),
        points=points,
        level_dbm=level,
        radius_m=_num(
            root.get("radius_m", sm.DEFAULT_RADIUS_M),
            "The radius",
            sm.MIN_RADIUS_M,
            sm.MAX_RADIUS_M,
        ),
        requirement=requirement,
        ap_names=_ap_names(root.get("ap_names", {})),
        ap_positions=_ap_positions(root.get("ap_positions", {}), plan),
    )
    survey.mark_clean()
    return survey


# --------------------------------------------------------------------------- text and files
def _no_constants(name: str) -> NoReturn:
    raise ValueError(f"{name} is not allowed")


def loads(text: str) -> sm.Survey:
    """Parse and validate survey text. Raises SurveyFileError, never anything else."""
    try:
        doc = json.loads(text, parse_constant=_no_constants)
    except RecursionError:
        _fail("The file is nested too deeply to be a survey.")
    except ValueError:
        _fail("The file is not valid JSON, so it is not a survey file.")
    try:
        return survey_from_doc(doc)
    except SurveyFileError:
        raise
    except (OverflowError, ValueError, TypeError, KeyError, RecursionError, MemoryError):
        # Safety net: whatever a hostile file provokes, the caller only ever sees one type.
        _fail("The file holds values this program cannot use, so it is not a valid survey.")


def survey_to_doc(survey: sm.Survey) -> dict[str, Any]:
    plan = survey.plan
    plan_doc: dict[str, Any] = {
        "kind": "grid" if plan.png is None else "image",
        "width": plan.width,
        "height": plan.height,
    }
    if plan.png is not None:
        plan_doc["png_base64"] = base64.b64encode(plan.png).decode("ascii")
    return {
        "format": FORMAT,
        "schema": SCHEMA,
        "plan": plan_doc,
        "scale": {"px_per_m": survey.scale.px_per_m, "unit": survey.scale.unit},
        "level_dbm": survey.level_dbm,
        "radius_m": survey.radius_m,
        "requirement": {
            "profile": survey.requirement.profile,
            "primary_dbm": survey.requirement.primary_dbm,
            "second_dbm": survey.requirement.second_dbm,
            "cochannel_max": survey.requirement.cochannel_max,
            "cochannel_dbm": survey.requirement.cochannel_dbm,
        },
        "ap_names": dict(survey.ap_names),
        "ap_positions": {b: {"x": x, "y": y} for b, (x, y) in survey.ap_positions.items()},
        "points": [
            {
                "x": p.x,
                "y": p.y,
                "time": p.time,
                "ignored_old": p.ignored_old,
                "age_unknown": p.age_unknown,
                "readings": [
                    {
                        "bssid": r.bssid,
                        "ssid": r.ssid,
                        "rssi_dbm": r.rssi_dbm,
                        "channel": r.channel,
                        "band": r.band,
                    }
                    for r in p.readings
                ],
            }
            for p in survey.points
        ],
    }


def dumps(survey: sm.Survey) -> str:
    return json.dumps(survey_to_doc(survey), allow_nan=False, sort_keys=True, separators=(",", ":"))


def save_survey(path: Path | str, survey: sm.Survey) -> None:
    """Write atomically: a temporary file in the same folder, then os.replace."""
    target = Path(path)
    data = dumps(survey).encode("utf-8")
    tmp: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
        tmp = Path(tmp_name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
    except OSError as exc:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        _fail(f"Could not save the survey: {exc.strerror or exc}")


def load_survey(path: Path | str) -> sm.Survey:
    target = Path(path)
    try:
        if not target.is_file():
            _fail("That is not a file.")
        if target.stat().st_size > MAX_FILE_BYTES:
            _fail(f"The file is too large to be a survey (over {MAX_FILE_BYTES // 2**20} MB).")
        with target.open("rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        _fail(f"Could not read the file: {exc.strerror or exc}")
    if len(raw) > MAX_FILE_BYTES:
        _fail(f"The file is too large to be a survey (over {MAX_FILE_BYTES // 2**20} MB).")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        _fail("The file is not text, so it is not a survey file.")
    return loads(text)
