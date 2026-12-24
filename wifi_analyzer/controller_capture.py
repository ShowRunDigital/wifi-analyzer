"""Save the four controller responses with everything identifying replaced; load them back. No Qt.

The point is to let the owner send real response SHAPES back (so the parser can be checked
against a real controller) without sending names or addresses. The rule is an allow-list, so
anything the program does not know is replaced, not passed through:

* OBJECT KEYS: only the fixed field names of the four lists (and the module-qualified list names)
  are kept. Any other key is replaced by key-001 ... (a key can carry an identifier too).
* VALUES of a known field are checked against what that field can hold; anything else is
  replaced. AP names ("wtp-name", "name") -> AP-0001 ...; "ssid" -> SSID-001 ...; MAC fields
  -> 00:00:5e:00:53:NN (the RFC 7042 documentation range, in the style written); "ip-addr" ->
  192.0.2.N, 198.51.100.N, 203.0.113.N, 198.18.x.y or 2001:db8::N; numeric fields keep a number
  only inside their range (else null); enumeration fields keep only the values in a fixed set
  (else text-001 ...); "model" keeps only a Cisco AP model number shape (C9120AXI-B, CW9166I,
  AIR-AP3802I-B-K9), so a serial number there is replaced.
* Under an unknown or container key every string becomes text-001 ... and every number 0.
  true, false and null are kept (they carry no identifier).
The same real value always gets the same replacement, in every list, so the lists still join.
The capture holds no host name, user name or password: the client never passes them here.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from . import controller_model as cm

FORMAT = "wifi-analyzer-controller-capture"
VERSION = 1
LIST_NAMES = cm.LIST_NAMES
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 40
_AP_MOD = "Cisco-IOS-XE-wireless-access-point-oper:"
_RRM_MOD = "Cisco-IOS-XE-wireless-rrm-oper:"
_CONTAINERS = frozenset(
    {
        "ap-name-mac-map", "capwap-data", "radio-oper-data", "rrm-measurement",
        "access-point-oper-data", "rrm-oper-data", "device-detail", "static-info", "ap-models",
        "phy-ht-cfg", "cfg-data", "radio-band-info", "phy-tx-pwr-lvl-cfg", "phy-tx-pwr-cfg",
        "vap-oper-config", "load",
    }
)  # fmt: skip
_QUALIFIED = frozenset(
    prefix + name
    for prefix in (_AP_MOD, _RRM_MOD)
    for name in ("ap-name-mac-map", "capwap-data", "radio-oper-data", "rrm-measurement",
                 "access-point-oper-data", "rrm-oper-data")
)  # fmt: skip
_NAME_KEYS = frozenset({"wtp-name", "name"})
_MAC_KEYS = frozenset({"wtp-mac", "eth-mac", "bssid-mac"})
# numeric fields and the range each can legitimately hold
_RANGES: dict[str, tuple[int, int]] = {
    "radio-slot-id": (0, 15),
    "ap-vap-id": (0, 255),
    "wlan-id": (0, 4096),
    "curr-freq": (0, 233),
    "chan-width": (0, 1000),
    "ext-chan": (0, 16),
    "curr-tx-power-in-dbm": (-30, 60),
    "current-tx-power-level": (0, 255),
    "cca-util-percentage": (0, 100),
    "rx-util-percentage": (0, 100),
    "tx-util-percentage": (0, 100),
    "stations": (0, 65535),
}
# enumeration fields and the only values they keep (the numbers are the YANG enum values of
# IOS XE 17.12.1: admin enabled=1 disabled=2; oper radio-up=0 radio-down=1)
_ENUMS: dict[str, frozenset] = {
    "admin-state": frozenset({"enabled", "disabled", 1, 2}),
    "oper-state": frozenset({"radio-up", "radio-down", 0, 1}),
    "radio-mode": frozenset(
        {
            "radio-mode-local",
            "radio-mode-monitor",
            "radio-mode-sniffer",
            "radio-mode-flex",
            "radio-mode-bridge",
            "radio-mode-se-connect",
        }
    ),  # fmt: skip
    "current-active-band": frozenset(
        {"dot11-2-dot-4-ghz-band", "dot11-5-ghz-band", "dot11-6-ghz-band", "dot11-invalid-band"}
    ),
    "band-id": frozenset(
        {"dot11-2-dot-4-ghz-band", "dot11-5-ghz-band", "dot11-6-ghz-band", "dot11-invalid-band"}
    ),
}
_KNOWN_KEYS = (
    _CONTAINERS
    | _QUALIFIED
    | _NAME_KEYS
    | _MAC_KEYS
    | set(_RANGES)
    | set(_ENUMS)
    | {"ssid", "ip-addr", "model"}
)
_MODEL = re.compile(
    r"(?:CW?9[0-9]{3}[A-Z]{0,4}(?:-[A-Z0-9]{1,3})?"
    r"|AIR-(?:CAP|AP)[0-9]{4}[A-Z]{0,3}(?:-[A-Z0-9]{1,3}){0,2})"
)
_DIGITS = re.compile(r"-?[0-9]{1,12}")
_V4_POOLS = ("192.0.2.", "198.51.100.", "203.0.113.")


class CaptureError(Exception):
    """A capture file cannot be written or used. The message is plain words."""


class _Sanitiser:
    def __init__(self) -> None:
        self.maps: dict[str, dict[str, str]] = {
            k: {} for k in ("mac", "ip", "name", "ssid", "text", "key")
        }

    def _number(self, kind: str, real: str) -> int:
        table = self.maps[kind]
        if real not in table:
            table[real] = ""  # reserve, so the count is stable
            table[real] = str(len(table))
        return int(table[real])

    def mac(self, original: str, normal: str) -> str:
        n = self._number("mac", normal)
        flat = "00005e" + f"{0x005300 + n:06x}"  # 00:00:5e:00:53:00 up, then carrying on
        if "." in original:
            out = ".".join(flat[i : i + 4] for i in range(0, 12, 4))
        else:
            sep = "-" if "-" in original else ":"
            out = sep.join(flat[i : i + 2] for i in range(0, 12, 2))
        return out.upper() if any(c in "ABCDEF" for c in original) else out

    def ip(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
        n = self._number("ip", str(address))
        if address.version == 6:
            return f"2001:db8::{n:x}"
        index = n - 1
        if index < 3 * 254:
            return f"{_V4_POOLS[index // 254]}{index % 254 + 1}"
        index -= 3 * 254
        return f"198.18.{(index // 254) % 256}.{index % 254 + 1}"

    def _text(self, value: str) -> str:
        return f"text-{self._number('text', value):03d}"

    def string(self, key: str, value: str) -> str:
        if key in _NAME_KEYS:
            return f"AP-{self._number('name', value):04d}"
        if key == "ssid":
            return f"SSID-{self._number('ssid', value):03d}"
        if key in _MAC_KEYS:
            mac = cm.normalise_mac(value)
            return self.mac(value.strip(), mac) if mac is not None else self._text(value)
        if key == "ip-addr":
            try:
                return self.ip(ipaddress.ip_address(value.strip()))
            except ValueError:
                return self._text(value)
        if key in _RANGES:
            lo, hi = _RANGES[key]
            if _DIGITS.fullmatch(value) and lo <= int(value) <= hi:
                return value
            return self._text(value)
        if key in _ENUMS and value in _ENUMS[key]:
            return value
        if key == "model" and _MODEL.fullmatch(value):
            return value
        return self._text(value)

    def number(self, key: str, value: int | float) -> int | float | None:
        if key in _RANGES:
            lo, hi = _RANGES[key]
            ok = isinstance(value, int) or (math.isfinite(value) and value == int(value))
            return value if ok and lo <= value <= hi else None
        if key in _ENUMS:
            return value if value in _ENUMS[key] else None
        return 0  # a number in a place the program does not know: shape only

    def walk(self, value: Any, key: str, depth: int) -> Any:
        if depth > MAX_DEPTH:
            return None
        if isinstance(value, bool) or value is None:
            return value
        known_leaf = key in _KNOWN_KEYS and key not in _CONTAINERS
        if isinstance(value, str):
            return self.string(key if known_leaf else "", value)
        if isinstance(value, int | float):
            return self.number(key if known_leaf else "", value)
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                name = k if isinstance(k, str) and k in _KNOWN_KEYS else None
                if name is None:
                    name = f"key-{self._number('key', str(k)):03d}"
                out[name] = self.walk(v, name.rsplit(":", 1)[-1], depth + 1)
            return out
        if isinstance(value, list):
            return [self.walk(v, key, depth + 1) for v in value]
        return None


def sanitise(docs: dict[str, Any]) -> dict[str, Any]:
    """A copy of the four responses with every identifying value replaced (see the module
    docstring). The input is not changed."""
    san = _Sanitiser()
    return {name: san.walk(docs.get(name), name, 0) for name in docs}


def _no_constant(_name: str) -> Any:
    raise ValueError("not JSON")


def save_capture(path: Path | str, docs: dict[str, Any]) -> None:
    """Write the sanitised responses to `path` (atomically). Raises OSError."""
    body = {
        "format": FORMAT,
        "version": VERSION,
        "sanitised": True,
        "app_version": __version__,
        "note": (
            "Names, MAC addresses, IP addresses and SSIDs were replaced consistently and "
            "every other text value was replaced. Fields the program does not know keep only "
            "their structure."
        ),
        "responses": sanitise({name: docs.get(name) for name in LIST_NAMES}),
    }
    text = json.dumps(body, indent=1, ensure_ascii=False) + "\n"
    target = Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_capture(path: Path | str) -> dict[str, Any]:
    """The four responses from a capture file. Raises CaptureError, never anything else."""
    target = Path(path)
    try:
        if not target.is_file():
            raise CaptureError("That is not a file.")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise CaptureError("The file is too large to be a capture.")
        raw = target.read_bytes()[: MAX_FILE_BYTES + 1]
    except OSError as exc:
        raise CaptureError(f"Could not read the file: {exc.strerror or exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise CaptureError("The file is too large to be a capture.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"), parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise CaptureError("The file is not a capture (it is not valid JSON text).") from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise CaptureError("The file is not a Wi-Fi Analyzer controller capture.")
    if doc.get("version") != VERSION:
        raise CaptureError("This capture was written by a different version of the program.")
    responses = doc.get("responses")
    if not isinstance(responses, dict) or set(responses) - set(LIST_NAMES):
        raise CaptureError("The capture does not hold the expected controller lists.")
    out: dict[str, Any] = {}
    for name in LIST_NAMES:
        value = responses.get(name)
        if value is not None and not isinstance(value, dict | list):
            raise CaptureError(f"The list {name} in the capture is not usable.")
        out[name] = value
    return out
