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
SCHEMA = 5  # 2 (0.4.0) adds "requirement", "ap_names"; 3 (0.5.0) adds "ap_positions";
# 4 (0.6.0) adds the planning fields "walls", "virtual_aps", "wall_losses", "exponent_n";
# 5 (0.8.0) adds each point's "active" (connection and latency) and "sticky_gap_db"; older open
EXTENSION = ".wfsurvey"

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PNG_BYTES = 24 * 1024 * 1024
MAX_POINTS = 5000
MAX_READINGS_PER_POINT = 512
MAX_TOTAL_READINGS = 400_000
MAX_EPOCH = 4_102_444_800.0  # year 2100
MAX_RATE_KBPS = 2**32 - 1  # Windows keeps a link rate in 32 bits (its unit is not verified)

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


def _bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        _fail(f"{what} must be true or false.")
    return value


def _link(raw: Any) -> sm.Link:
    if not isinstance(raw, dict):
        _fail("A connection record must be an object.")
    connected = _bool(raw.get("connected"), "A connection's state")
    if not connected:  # not connected is recorded as such: no name, address or value
        doc = _obj(raw, "A connection record", ("time", "connected"))
        return sm.Link(_num(doc["time"], "A connection's time", 0.0, MAX_EPOCH), False)
    doc = _obj(
        raw,
        "A connection record",
        ("time", "connected", "ssid", "bssid", "rssi_dbm", "rssi_estimated"),
        ("rx_kbps", "tx_kbps"),
    )
    bssid = doc["bssid"]
    if not isinstance(bssid, str) or not _BSSID.fullmatch(bssid):
        _fail("A connected BSSID must look like 02:00:00:00:00:0a.")
    rssi = doc["rssi_dbm"]
    if rssi is not None:
        rssi = _int(rssi, "A connected signal", sm.MIN_RSSI, sm.MAX_RSSI)
    rates = []
    for key in ("rx_kbps", "tx_kbps"):
        v = doc.get(key)
        rates.append(None if v is None else _int(v, "A link rate", 0, MAX_RATE_KBPS))
    return sm.Link(
        time=_num(doc["time"], "A connection's time", 0.0, MAX_EPOCH),
        connected=True,
        ssid=_text(doc["ssid"], "A connected network name", sm.MAX_SSID_CHARS),
        bssid=bssid,
        rssi_dbm=rssi,
        rssi_estimated=_bool(doc["rssi_estimated"], "The estimated-signal flag"),
        rx_kbps=rates[0],
        tx_kbps=rates[1],
    )


def _latency(raw: Any) -> sm.Latency:
    doc = _obj(raw, "A latency result", ("attempts", "failed", "median_ms", "worst_ms"))
    attempts = _int(doc["attempts"], "The latency attempts", 1, sm.MAX_LATENCY_ATTEMPTS)
    failed = _int(doc["failed"], "The failed attempts", 0, attempts)
    if failed == attempts:
        if doc["median_ms"] is not None or doc["worst_ms"] is not None:
            _fail("A latency result where every attempt failed has no times.")
        return sm.Latency(attempts, failed, None, None)
    if doc["median_ms"] is None or doc["worst_ms"] is None:
        _fail("A latency result with a success needs its times.")
    median = _num(doc["median_ms"], "A median latency", 0.0, sm.MAX_LATENCY_MS)
    worst = _num(doc["worst_ms"], "A worst latency", 0.0, sm.MAX_LATENCY_MS)
    if worst < median:
        _fail("A worst latency cannot be below the median.")
    return sm.Latency(attempts, failed, median, worst)


def _active(raw: Any) -> sm.Active:
    doc = _obj(raw, "The active data of a point", ("start", "end"), ("latency",))
    latency = doc.get("latency")
    return sm.Active(
        _link(doc["start"]), _link(doc["end"]), None if latency is None else _latency(latency)
    )


def _point(raw: Any, plan: sm.Plan, schema: int) -> sm.Point:
    doc = _obj(
        raw, "A point", ("x", "y", "time", "readings"), ("ignored_old", "age_unknown", "active")
    )
    if schema < 5 and "active" in doc:
        _fail("The file has fields that its schema version does not have.")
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
        active=_active(doc["active"]) if "active" in doc else None,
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


def _exponent(raw: Any) -> float:
    return _num(raw, "The model exponent", sm.MIN_EXPONENT, sm.MAX_EXPONENT)


def _wall_losses(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict) or len(raw) > len(sm.MATERIALS):
        _fail("The wall losses must be an object with one entry per material.")
    out = dict(sm.DEFAULT_WALL_LOSS_DB)
    for material, db in raw.items():
        if material not in sm.MATERIALS:
            _fail("A wall loss names a material this program does not know.")
        out[material] = _num(db, f"The {material} loss", sm.MIN_WALL_DB, sm.MAX_WALL_DB)
    return out


def _wall(raw: Any, plan: sm.Plan) -> sm.Wall:
    doc = _obj(raw, "A wall", ("x1", "y1", "x2", "y2", "material"), ("loss_db",))
    material = doc["material"]
    if material not in sm.MATERIALS:
        _fail("A wall's material is not one this program knows.")
    if (material == sm.MATERIAL_CUSTOM) != ("loss_db" in doc):
        _fail("Only a custom wall has its own loss, and a custom wall must have one.")
    w, h = float(plan.width), float(plan.height)
    loss = (
        _num(doc["loss_db"], "A custom wall's loss", sm.MIN_WALL_DB, sm.MAX_WALL_DB)
        if material == sm.MATERIAL_CUSTOM
        else None
    )
    try:
        return sm.Wall(
            _num(doc["x1"], "A wall's x", 0.0, w),
            _num(doc["y1"], "A wall's y", 0.0, h),
            _num(doc["x2"], "A wall's x", 0.0, w),
            _num(doc["y2"], "A wall's y", 0.0, h),
            material,
            loss,
        )
    except ValueError:
        _fail("A wall must have some length.")


def _walls(raw: Any, plan: sm.Plan) -> list[sm.Wall]:
    if not isinstance(raw, list) or len(raw) > sm.MAX_WALLS:
        _fail(f"A survey can hold at most {sm.MAX_WALLS} walls.")
    return [_wall(w, plan) for w in raw]


def _virtual_ap(raw: Any, plan: sm.Plan) -> sm.VirtualAp:
    doc = _obj(raw, "A virtual AP", ("name", "x", "y", "band", "eirp_dbm"), ("match_bssid",))
    if doc["band"] not in parse.BANDS:
        _fail("A virtual AP's band must be 2.4 GHz, 5 GHz or 6 GHz.")
    match = doc.get("match_bssid")
    if match is not None and (not isinstance(match, str) or not _BSSID.fullmatch(match)):
        _fail("A matched radio needs a BSSID that looks like 02:00:00:00:00:0a.")
    return sm.VirtualAp(
        name=clean_ap_name(doc["name"], "A virtual AP's name"),
        x=_num(doc["x"], "A virtual AP's x", 0.0, float(plan.width)),
        y=_num(doc["y"], "A virtual AP's y", 0.0, float(plan.height)),
        band=doc["band"],
        eirp_dbm=_num(doc["eirp_dbm"], "A virtual AP's EIRP", sm.MIN_EIRP_DBM, sm.MAX_EIRP_DBM),
        match_bssid=match,
    )


def _virtual_aps(raw: Any, plan: sm.Plan) -> list[sm.VirtualAp]:
    if not isinstance(raw, list) or len(raw) > sm.MAX_VIRTUAL_APS:
        _fail(f"A survey can hold at most {sm.MAX_VIRTUAL_APS} virtual APs.")
    return [_virtual_ap(a, plan) for a in raw]


def survey_from_doc(doc: Any) -> sm.Survey:
    root = _obj(
        doc,
        "The file",
        ("format", "schema", "plan", "scale", "points"),
        (
            "level_dbm",
            "radius_m",
            "requirement",
            "ap_names",
            "ap_positions",
            "walls",
            "virtual_aps",
            "wall_losses",
            "exponent_n",
            "sticky_gap_db",
        ),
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
    if schema < 4 and any(k in root for k in ("walls", "virtual_aps", "wall_losses", "exponent_n")):
        _fail("The file has fields that its schema version does not have.")
    if schema < 5 and "sticky_gap_db" in root:
        _fail("The file has fields that its schema version does not have.")
    plan = _plan(root["plan"])
    points_raw = root["points"]
    if not isinstance(points_raw, list) or len(points_raw) > MAX_POINTS:
        _fail(f"A survey can hold at most {MAX_POINTS} points.")
    points = [_point(p, plan, schema) for p in points_raw]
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
        walls=_walls(root.get("walls", []), plan),
        virtual_aps=_virtual_aps(root.get("virtual_aps", []), plan),
        wall_losses=_wall_losses(root.get("wall_losses", {})),
        exponent_n=_exponent(root.get("exponent_n", sm.PREDICT_N_DEFAULT)),
        sticky_gap_db=_num(
            root.get("sticky_gap_db", sm.STICKY_DEFAULT_GAP_DB),
            "The weaker-AP threshold",
            sm.MIN_STICKY_GAP_DB,
            sm.MAX_STICKY_GAP_DB,
        ),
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


def _wall_doc(w: sm.Wall) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "x1": w.x1,
        "y1": w.y1,
        "x2": w.x2,
        "y2": w.y2,
        "material": w.material,
    }
    if w.material == sm.MATERIAL_CUSTOM:
        doc["loss_db"] = w.loss_db
    return doc


def _link_doc(k: sm.Link) -> dict[str, Any]:
    if not k.connected:
        return {"time": k.time, "connected": False}
    doc: dict[str, Any] = {
        "time": k.time,
        "connected": True,
        "ssid": k.ssid,
        "bssid": k.bssid,
        "rssi_dbm": k.rssi_dbm,
        "rssi_estimated": k.rssi_estimated,
    }
    if k.rx_kbps is not None:
        doc["rx_kbps"] = k.rx_kbps
    if k.tx_kbps is not None:
        doc["tx_kbps"] = k.tx_kbps
    return doc


def _point_doc(p: sm.Point) -> dict[str, Any]:
    doc: dict[str, Any] = {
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
    a = p.active
    if a is not None:
        active: dict[str, Any] = {"start": _link_doc(a.start), "end": _link_doc(a.end)}
        if a.latency is not None:
            lat = a.latency
            active["latency"] = {
                "attempts": lat.attempts,
                "failed": lat.failed,
                "median_ms": lat.median_ms,
                "worst_ms": lat.worst_ms,
            }
        doc["active"] = active
    return doc


def _ap_doc(a: sm.VirtualAp) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "name": a.name,
        "x": a.x,
        "y": a.y,
        "band": a.band,
        "eirp_dbm": a.eirp_dbm,
    }
    if a.match_bssid is not None:
        doc["match_bssid"] = a.match_bssid
    return doc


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
        "walls": [_wall_doc(w) for w in survey.walls],
        "virtual_aps": [_ap_doc(a) for a in survey.virtual_aps],
        "wall_losses": dict(survey.wall_losses),
        "exponent_n": survey.exponent_n,
        "sticky_gap_db": survey.sticky_gap_db,
        "points": [_point_doc(p) for p in survey.points],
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
