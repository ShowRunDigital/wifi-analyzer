"""What a Cisco 9800 controller says about access point radios, read tolerantly. No Qt.

Input is the JSON of four RESTCONF lists (see controller_client.LIST_PATHS). It is untrusted and
its real shape has NOT been verified against a controller, so every field is optional and every
value is checked: a missing, unknown or wrong-typed field becomes "unknown" and is never guessed.
Text is cleaned of control and bidi characters and cut to MAX_TEXT. Counts are capped.

Join keys: the AP's MAC ("wtp-mac") ties the four lists together; a radio is (wtp-mac, slot).
A scanned BSSID matches a controller radio only when it is exactly one of that radio's
"bssid-mac" values (case and separator are not part of the match). No prefix, no "nearby" rule.

Unit rule: "chan-width" has no stated unit in the model, so it is shown as MHz only for the
values 20, 40, 80, 160 and 320; anything else is shown as the raw value marked "unit unverified".
"""

from __future__ import annotations

import ipaddress
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from . import apnames, parse, survey_file

LIST_NAMES = ("ap-name-mac-map", "capwap-data", "radio-oper-data", "rrm-measurement")
UNKNOWN = "unknown"
MAX_TEXT = 64
MAX_ENTRIES = 20000  # per list
MAX_VAPS = 64  # BSSIDs kept per radio
MAX_NOTES = 8
KNOWN_WIDTHS_MHZ = (20, 40, 80, 160, 320)
_BANDS = {
    "dot11-2-dot-4-ghz-band": "2.4 GHz",
    "dot11-5-ghz-band": "5 GHz",
    "dot11-6-ghz-band": "6 GHz",
}
_DOTTED = re.compile(r"[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}")
_SPACE = re.compile(r"[\r\n\t\v\f]+")

# (id, heading, numeric)
COLUMNS: tuple[tuple[str, str, bool], ...] = (
    ("ap_name", "AP name", False),
    ("model", "Model", False),
    ("band", "Band", False),
    ("channel", "Channel", True),
    ("width", "Width", True),
    ("power", "Power (dBm)", True),
    ("util", "Util %", True),
    ("clients", "Clients", True),
    ("state", "State", False),
    ("ssids", "SSIDs", False),
    ("heard", "Heard (dBm)", True),
)


@dataclass(frozen=True)
class Radio:
    key: str  # "mac/slot"
    ap_mac: str
    slot: int
    ap_name: str | None = None
    ap_ip: str | None = None
    model: str | None = None
    band: str | None = None
    channel: int | None = None
    width_mhz: int | None = None
    width_raw: str | None = None  # a width that is not 20/40/80/160/320, as sent
    power_dbm: float | None = None
    power_level: int | None = None
    util_pct: int | None = None
    rx_util_pct: int | None = None
    tx_util_pct: int | None = None
    clients: int | None = None
    state: str | None = None
    bssids: tuple[tuple[str, str | None], ...] = ()  # (bssid, ssid)
    ssids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    radios: tuple[Radio, ...]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class HeardRadio:
    bssids: tuple[str, ...]
    rssi_dbm: int | None


NOT_HEARD = HeardRadio((), None)  # a scan was made and this radio was not in it


# ------------------------------------------------------------------------ small readers
def clean_text(value: Any, limit: int = MAX_TEXT) -> str | None:
    if not isinstance(value, str):
        return None
    text = parse.sanitize_text(_SPACE.sub(" ", value[: 4 * limit])).strip()
    return text[:limit].strip() or None


def normalise_mac(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    found = apnames.normalise_bssid(value)
    if found:
        return found
    text = value.strip()
    if _DOTTED.fullmatch(text):
        flat = text.replace(".", "").lower()
        return ":".join(flat[i : i + 2] for i in range(0, 12, 2))
    return None


def _int(value: Any, lo: int, hi: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"-?[0-9]{1,12}", text):
            return None
        value = int(text)
    elif isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            return None
        value = int(value)
    if not isinstance(value, int) or not lo <= value <= hi:
        return None
    return value


def _number(value: Any, lo: float, hi: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value) if not isinstance(value, str) else float(value.strip())
    except ValueError:
        return None
    if not math.isfinite(number) or not lo <= number <= hi:
        return None
    return int(number) if number == int(number) else round(number, 1)


def _get(entry: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(entry, dict):
            return None
        entry = entry.get(key)
    return entry


def _dicts(value: Any) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def _find_list(doc: Any, name: str, depth: int = 0) -> Any:
    """The value of the list called `name` in a RESTCONF document (module-qualified or not),
    also when it is inside its container."""
    if not isinstance(doc, dict):
        return None
    for key, value in doc.items():
        if isinstance(key, str) and (key == name or key.endswith(":" + name)):
            return value
    if depth < 2:
        for value in doc.values():
            if isinstance(value, dict):
                found = _find_list(value, name, depth + 1)
                if found is not None:
                    return found
    return None


def _entries(docs: dict[str, Any], name: str, notes: list[str]) -> list[dict]:
    items = _dicts(_find_list(docs.get(name), name))
    if len(items) > MAX_ENTRIES:
        notes.append(f"{name}: only the first {MAX_ENTRIES} entries were read (limit).")
        items = items[:MAX_ENTRIES]
    return items


def _keys(entry: dict) -> tuple[str, int] | None:
    mac = normalise_mac(entry.get("wtp-mac"))
    slot = _int(entry.get("radio-slot-id"), 0, 15)
    if mac is None or slot is None:
        return None
    return mac, slot


# Integer state codes are the YANG enum values of the IOS XE 17.12.1 models: admin-state
# enabled=1, disabled=2; oper-state radio-up=0, radio-down=1. Any other value is unknown.
_ADMIN = {"enabled": "enabled", "disabled": "disabled", 1: "enabled", 2: "disabled"}
_OPER = {"radio-up": "up", "radio-down": "down", 0: "up", 1: "down"}


def _lookup(table: dict, value: Any) -> str | None:
    """Table lookup that accepts any JSON value (a list or object is simply unknown)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return table.get(value.lower())
    if isinstance(value, int):
        return table.get(value)
    return None


def _state(entry: dict) -> str | None:
    admin_raw = entry.get("admin-state")
    admin = _lookup(_ADMIN, admin_raw)
    if admin is None and admin_raw is not None:
        return None  # a value that is not one of the enum values: the state is unknown
    oper = _lookup(_OPER, entry.get("oper-state"))
    mode = entry.get("radio-mode")
    if admin == "disabled":
        state = "disabled"
    elif admin in ("enabled", None) and oper in ("up", "down"):
        state = oper
    else:
        return None
    if state != "disabled" and isinstance(mode, str):
        for word in ("monitor", "sniffer"):
            if word in mode.lower():
                return f"{state} ({word})"
    return state


def _power(entry: dict, band_raw: Any) -> tuple[float | None, int | None]:
    infos = _dicts(entry.get("radio-band-info"))
    rows = []
    for info in infos:
        dbm = _number(_get(info, "phy-tx-pwr-lvl-cfg", "cfg-data", "curr-tx-power-in-dbm"), -30, 60)
        level = _int(_get(info, "phy-tx-pwr-cfg", "cfg-data", "current-tx-power-level"), 0, 255)
        if dbm is not None or level is not None:
            rows.append((info.get("band-id"), dbm, level))
    if len(rows) > 1 and isinstance(band_raw, str):
        rows = [r for r in rows if r[0] == band_raw]
    if len(rows) != 1:
        return None, None
    return rows[0][1], rows[0][2]


def _width(entry: dict) -> tuple[int | None, str | None]:
    raw = _get(entry, "phy-ht-cfg", "cfg-data", "chan-width")
    number = _int(raw, 0, 10**6)
    if number is not None:
        return (number, None) if number in KNOWN_WIDTHS_MHZ else (None, str(number))
    return None, clean_text(raw, 16)


def _vaps(entry: dict) -> tuple[tuple[tuple[str, str | None], ...], tuple[str, ...]]:
    seen: dict[str, str | None] = {}
    for vap in _dicts(entry.get("vap-oper-config")):
        bssid = normalise_mac(vap.get("bssid-mac"))
        if bssid is None or bssid in seen:
            continue
        if len(seen) >= MAX_VAPS:
            break
        seen[bssid] = clean_text(vap.get("ssid"))
    ssids = tuple(sorted({s for s in seen.values() if s}, key=lambda s: (s.casefold(), s)))
    return tuple(seen.items()), ssids


# ----------------------------------------------------------------------------- parse
def parse_all(docs: dict[str, Any]) -> Snapshot:
    """The four documents (any may be None or malformed) -> radios, plus notes in plain words."""
    notes: list[str] = []
    names: dict[str, str] = {}
    for e in _entries(docs, "ap-name-mac-map", notes):
        mac, name = normalise_mac(e.get("wtp-mac")), clean_text(e.get("wtp-name"))
        if mac and name:
            names.setdefault(mac, name)
    capwap: dict[str, dict] = {}
    for e in _entries(docs, "capwap-data", notes):
        mac = normalise_mac(e.get("wtp-mac"))
        if mac:
            capwap.setdefault(mac, e)

    oper: dict[tuple[str, int], dict] = {}
    skipped = twice = 0
    for e in _entries(docs, "radio-oper-data", notes):
        k = _keys(e)
        if k is None:
            skipped += 1
        elif k in oper:
            twice += 1
        else:
            oper[k] = e
    load: dict[tuple[str, int], dict] = {}
    for e in _entries(docs, "rrm-measurement", notes):
        k = _keys(e)
        if k is None:
            skipped += 1
        elif k in load:
            twice += 1
        else:
            load[k] = e
    if skipped:
        notes.append(f"{skipped} entries had no usable AP MAC or radio slot and were skipped.")
    if twice:
        notes.append(f"{twice} radios were listed twice; the first entry was used.")

    radios = []
    for mac, slot in oper.keys() | load.keys():
        entry = oper.get((mac, slot), {})
        meas = _get(load.get((mac, slot), {}), "load")
        meas = meas if isinstance(meas, dict) else {}
        cap = capwap.get(mac, {})
        band_raw = entry.get("current-active-band")
        band = _BANDS.get(band_raw) if isinstance(band_raw, str) else None
        width_mhz, width_raw = _width(entry)
        dbm, level = _power(entry, band_raw)
        ip = clean_text(cap.get("ip-addr"), 45)
        try:
            ip = str(ipaddress.ip_address(ip)) if ip else None
        except ValueError:
            ip = None
        bssids, ssids = _vaps(entry)
        radios.append(
            Radio(
                key=f"{mac}/{slot}",
                ap_mac=mac,
                slot=slot,
                ap_name=names.get(mac) or clean_text(cap.get("name")),
                ap_ip=ip,
                model=clean_text(
                    _get(cap, "device-detail", "static-info", "ap-models", "model"), 32
                ),
                band=band,
                channel=_int(_get(entry, "phy-ht-cfg", "cfg-data", "curr-freq"), 1, 233),
                width_mhz=width_mhz,
                width_raw=width_raw,
                power_dbm=dbm,
                power_level=level,
                util_pct=_int(meas.get("cca-util-percentage"), 0, 100),
                rx_util_pct=_int(meas.get("rx-util-percentage"), 0, 100),
                tx_util_pct=_int(meas.get("tx-util-percentage"), 0, 100),
                clients=_int(meas.get("stations"), 0, 65535),
                state=_state(entry),
                bssids=bssids,
                ssids=ssids,
            )
        )
    radios.sort(key=lambda r: ((r.ap_name or "\uffff").casefold(), r.ap_mac, r.slot))
    return Snapshot(tuple(radios), tuple(notes[:MAX_NOTES]))


# --------------------------------------------------------------------------- matching
def match_scan(radios: Iterable[Radio], records: Iterable[Any]) -> dict[str, HeardRadio]:
    """Radio key -> what the laptop hears of it, for the radios it hears. Exact BSSIDs only."""
    heard: dict[str, int] = {}
    for rec in records:
        bssid = normalise_mac(rec.bssid)
        if bssid is not None:
            heard[bssid] = max(heard.get(bssid, rec.rssi_dbm), rec.rssi_dbm)
    out: dict[str, HeardRadio] = {}
    for radio in radios:
        mine = tuple(sorted(b for b, _ in radio.bssids if b in heard))
        if mine:
            out[radio.key] = HeardRadio(mine, max(heard[b] for b in mine))
    return out


def scan_only_count(radios: Iterable[Radio], records: Iterable[Any]) -> int:
    """Scanned BSSIDs that are on no controller radio (neighbours, or radios not listed)."""
    known = {b for r in radios for b, _ in r.bssids}
    seen = {normalise_mac(r.bssid) for r in records}
    return len({s for s in seen if s and s not in known})


def heard_for(radio: Radio, matches: dict[str, HeardRadio] | None) -> HeardRadio | None:
    """None when no scan has been made; NOT_HEARD when one was and the radio is not in it."""
    if matches is None:
        return None
    return matches.get(radio.key, NOT_HEARD)


# ----------------------------------------------------------------------------- text
def cell_texts(radio: Radio, heard: HeardRadio | None) -> dict[str, str]:
    def num(value: Any) -> str:
        return (
            UNKNOWN if value is None else f"{value:g}" if isinstance(value, float) else str(value)
        )

    if radio.width_mhz is not None:
        width = f"{radio.width_mhz} MHz"
    elif radio.width_raw is not None:
        width = f"{radio.width_raw} (unit unverified)"
    else:
        width = UNKNOWN
    if heard is None:
        heard_text = "-"
    elif heard is NOT_HEARD or heard.rssi_dbm is None:
        heard_text = "not heard"
    else:
        heard_text = str(heard.rssi_dbm)
    return {
        "ap_name": radio.ap_name or UNKNOWN,
        "model": radio.model or UNKNOWN,
        "band": radio.band or UNKNOWN,
        "channel": num(radio.channel),
        "width": width,
        "power": num(radio.power_dbm),
        "util": num(radio.util_pct),
        "clients": num(radio.clients),
        "state": radio.state or UNKNOWN,
        "ssids": ", ".join(radio.ssids) if radio.ssids else UNKNOWN,
        "heard": heard_text,
    }


def sort_value(radio: Radio, column: str, heard: HeardRadio | None) -> Any:
    """What a column sorts by: numbers as numbers, None (sorted last) when unknown."""
    if column == "ap_name":
        return radio.ap_name.casefold() if radio.ap_name else None
    if column == "width":
        return radio.width_mhz
    if column == "heard":
        return heard.rssi_dbm if heard is not None and heard is not NOT_HEARD else None
    if column == "ssids":
        return radio.ssids[0].casefold() if radio.ssids else None
    field = {"util": "util_pct", "power": "power_dbm"}.get(column, column)
    return getattr(radio, field)


def filter_matches(radio: Radio, heard: HeardRadio | None, needle: str) -> bool:
    needle = needle.strip().casefold()
    if not needle:
        return True
    hay = list(cell_texts(radio, heard).values()) + [b for b, _ in radio.bssids] + [radio.ap_mac]
    return any(needle in h.casefold() for h in hay)


CSV_EXTRA = (
    "ap_mac",
    "ap_ip",
    "radio_slot",
    "tx_power_level",
    "rx_util_pct",
    "tx_util_pct",
    "width_raw",
    "bssids",
)


def csv_table(
    radios: Sequence[Radio], matches: dict[str, HeardRadio] | None
) -> tuple[list[str], list[list[str]]]:
    header = [c[0] for c in COLUMNS] + list(CSV_EXTRA)
    rows = []
    for r in radios:
        t = cell_texts(r, heard_for(r, matches))
        rows.append(
            [t[c[0]] for c in COLUMNS]
            + [
                r.ap_mac,
                r.ap_ip or "",
                str(r.slot),
                "" if r.power_level is None else str(r.power_level),
                "" if r.rx_util_pct is None else str(r.rx_util_pct),
                "" if r.tx_util_pct is None else str(r.tx_util_pct),
                r.width_raw or "",
                " ".join(b for b, _ in r.bssids),
            ]
        )
    return header, rows


# -------------------------------------------------------------------------- survey names
def survey_names(radios: Iterable[Radio]) -> tuple[dict[str, str], int]:
    """BSSID -> AP name for every BSSID of every radio with a known, usable name. A BSSID that
    two different names claim is left out (no guessing). Returns (names, bssids left out)."""
    claims: dict[str, set[str]] = {}
    left_out = 0
    for r in radios:
        if not r.ap_name:
            continue
        try:
            name = survey_file.clean_ap_name(r.ap_name)
        except survey_file.SurveyFileError:
            left_out += len(r.bssids)
            continue
        for bssid, _ in r.bssids:
            claims.setdefault(bssid, set()).add(name)
    names = {}
    for bssid, found in claims.items():
        if len(found) == 1:
            names[bssid] = next(iter(found))
        else:
            left_out += 1
    return dict(sorted(names.items())), left_out
