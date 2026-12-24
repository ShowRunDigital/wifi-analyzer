"""Save the four controller responses with everything identifying replaced; load them back. No Qt.

The point is to let the owner send real response SHAPES back (so the parser can be checked
against a real controller) without sending names or addresses. What is replaced:

* AP names ("wtp-name", "name") -> AP-0001, AP-0002 ...; SSIDs ("ssid") -> SSID-001 ...
* any MAC address anywhere (also written with dashes, dots or upper case) -> 00:00:5e:00:53:NN,
  the documentation range (RFC 7042), in the style it was written in
* any IP address -> 192.0.2.N, 198.51.100.N, 203.0.113.N, 198.18.x.y; IPv6 -> 2001:db8::N
* EVERY other text value that is not on the short allow-list below -> text-001 ...
The same real value always becomes the same replacement, in every list, so the lists still join.

Allowed through unchanged: numbers, true/false/null, text that is only digits, the enumeration
fields (admin-state, oper-state, radio-mode, radio-type, current-active-band, band-id) when the
value looks like an enumeration name, and "model" when it looks like a model number. Object keys
are the model's own names and are kept, unless they contain anything but letters, digits and
_ . : -, in which case they are replaced too.
The capture holds no host name, user name or password: the client never passes them here.
"""

from __future__ import annotations

import ipaddress
import json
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
_NAME_KEYS = frozenset({"wtp-name", "name"})
_ENUM_KEYS = frozenset(
    {"admin-state", "oper-state", "radio-mode", "radio-type", "current-active-band", "band-id"}
)
_ENUM = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}")
_DIGITS = re.compile(r"-?[0-9]{1,20}")
_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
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

    def string(self, key: str, value: str) -> str:
        if key in _NAME_KEYS:
            return f"AP-{self._number('name', value):04d}"
        if key == "ssid":
            return f"SSID-{self._number('ssid', value):03d}"
        mac = cm.normalise_mac(value)
        if mac is not None:
            return self.mac(value.strip(), mac)
        try:
            return self.ip(ipaddress.ip_address(value.strip()))
        except ValueError:
            pass
        if _DIGITS.fullmatch(value):
            return value
        if key in _ENUM_KEYS and _ENUM.fullmatch(value):
            return value
        if key == "model" and _MODEL.fullmatch(value):
            return value
        return f"text-{self._number('text', value):03d}"

    def walk(self, value: Any, key: str, depth: int) -> Any:
        if depth > MAX_DEPTH:
            return None
        if isinstance(value, str):
            return self.string(key, value)
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                name = k if isinstance(k, str) and _KEY.fullmatch(k) else None
                if name is None:
                    name = f"key-{self._number('key', str(k)):03d}"
                out[name] = self.walk(v, name.rsplit(":", 1)[-1], depth + 1)
            return out
        if isinstance(value, list):
            return [self.walk(v, key, depth + 1) for v in value]
        return value  # numbers, true, false, null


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
            "every other text value was replaced. The shapes are real."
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
