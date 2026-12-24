"""Windows WLAN API access through ctypes (read-only: scan and query).

The app never connects, disconnects or changes profiles. The DLL object is
injectable so tests can use a fake on any OS; only ``load_wlanapi`` touches
the real wlanapi.dll.

Items marked UNVERIFIED in comments were not confirmed from Microsoft
documentation (see the README, "What is unverified").
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import parse
from . import wlan_structs as S
from .monitor import ConnectionSample, ScanGate

CLIENT_VERSION = 2
BSS_TYPE_ANY = 3
SCAN_WAIT_S = 4.0  # WlanScan returns at once; no notification callback is registered

ERROR_ACCESS_DENIED = 5
ERROR_INVALID_STATE = 5023  # UNVERIFIED number (the name is documented, the value is not)

OPCODE_CURRENT_CONNECTION = 7  # INFERRED from enum order
OPCODE_CHANNEL_NUMBER = 8  # INFERRED from enum order
OPCODE_RSSI = 0x10000102  # INFERRED

MAX_INTERFACES = 64
MAX_QUERY_BYTES = 4096

ERROR_HELP = {
    "access_denied": (
        "Windows blocked Wi-Fi access (error 5). Turn on Location: Settings > Privacy & "
        "security > Location, switch on Location services and 'Let desktop apps access "
        "your location', then try again."
    ),
    "service_unavailable": (
        "The Windows WLAN service could not be opened. Check that the 'WLAN AutoConfig' "
        "service is running and that this PC has a Wi-Fi adapter."
    ),
    "no_adapter": "No Wi-Fi adapter was found on this PC.",
    "radio_off": (
        "The Wi-Fi adapter is not ready. The Wi-Fi radio may be switched off "
        "(airplane mode or a hardware switch), or the adapter is still starting."
    ),
    "api_missing": (
        "wlanapi.dll could not be loaded, so Windows Wi-Fi access is not available here. "
        "Windows Server needs the 'Wireless LAN Service' feature installed."
    ),
    "unsupported_os": (
        "Live Wi-Fi scanning needs Windows. Run with --demo to see the app with sample data."
    ),
    "bad_data": "Windows returned data this program could not understand, so it was ignored.",
    "too_soon": "Scans are limited to one every 10 seconds.",
    "windows_error": (
        "Windows reported an error. The Wi-Fi radio may be off or the adapter may be unavailable."
    ),
}


class WlanError(Exception):
    """A problem with plain wording that is safe to show to the user."""

    def __init__(self, kind: str, message: str | None = None, code: int | None = None) -> None:
        self.kind = kind
        self.code = code
        super().__init__(message or ERROR_HELP[kind])


def _error_for(code: int, doing: str) -> WlanError:
    if code == ERROR_ACCESS_DENIED:
        return WlanError("access_denied", code=code)
    return WlanError(
        "windows_error",
        f"Windows returned error {code} while {doing}. {ERROR_HELP['windows_error']}",
        code,
    )


@dataclass(frozen=True)
class InterfaceInfo:
    guid: bytes
    description: str
    state: int


def _declare(dll: Any) -> None:
    c = ctypes
    guid_p = c.POINTER(S.GUID)
    dll.WlanOpenHandle.argtypes = [
        c.c_uint32,
        c.c_void_p,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_void_p),
    ]
    dll.WlanOpenHandle.restype = c.c_uint32
    dll.WlanCloseHandle.argtypes = [c.c_void_p, c.c_void_p]
    dll.WlanCloseHandle.restype = c.c_uint32
    dll.WlanEnumInterfaces.argtypes = [c.c_void_p, c.c_void_p, c.POINTER(c.c_void_p)]
    dll.WlanEnumInterfaces.restype = c.c_uint32
    dll.WlanScan.argtypes = [c.c_void_p, guid_p, c.c_void_p, c.c_void_p, c.c_void_p]
    dll.WlanScan.restype = c.c_uint32
    dll.WlanGetNetworkBssList.argtypes = [
        c.c_void_p,
        guid_p,
        c.c_void_p,
        c.c_uint32,
        c.c_int32,
        c.c_void_p,
        c.POINTER(c.c_void_p),
    ]
    dll.WlanGetNetworkBssList.restype = c.c_uint32
    dll.WlanQueryInterface.argtypes = [
        c.c_void_p,
        guid_p,
        c.c_uint32,
        c.c_void_p,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_void_p),
        c.c_void_p,
    ]
    dll.WlanQueryInterface.restype = c.c_uint32
    dll.WlanFreeMemory.argtypes = [c.c_void_p]
    dll.WlanFreeMemory.restype = None


def load_wlanapi() -> Any:
    if not sys.platform.startswith("win"):
        raise WlanError("unsupported_os")
    try:
        dll = ctypes.WinDLL("wlanapi.dll")
    except OSError as exc:
        raise WlanError("api_missing") from exc
    _declare(dll)
    return dll


def open_location_settings() -> bool:
    """Open the Windows Location privacy page. Returns False if that was not possible."""
    opener = getattr(os, "startfile", None)
    if opener is None:
        return False
    try:
        opener("ms-settings:privacy-location")
    except OSError:
        return False
    return True


def _wstr(units: Any) -> str:
    chars = []
    for u in units:
        if u == 0:
            break
        chars.append(chr(u))
    return parse.sanitize_text("".join(chars))


class WlanSession:
    """Opens a WLAN handle on entry and always closes it on exit."""

    def __init__(self, dll: Any) -> None:
        self._dll = dll
        self._handle: ctypes.c_void_p | None = None

    def __enter__(self) -> WlanSession:
        negotiated = ctypes.c_uint32(0)
        handle = ctypes.c_void_p()
        code = self._dll.WlanOpenHandle(
            CLIENT_VERSION,
            None,
            ctypes.pointer(negotiated),
            ctypes.pointer(handle),
        )
        if code == ERROR_ACCESS_DENIED:
            raise WlanError("access_denied", code=code)
        if code:
            raise WlanError(
                "service_unavailable", f"{ERROR_HELP['service_unavailable']} (error {code})", code
            )
        self._handle = handle
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._handle is not None:
            self._dll.WlanCloseHandle(self._handle, None)
            self._handle = None

    # -- helpers
    def _take(
        self, out: ctypes.c_void_p, header_len: int, size_of: Callable[[bytes], int]
    ) -> bytes:
        """Copy a WLAN-allocated block out, then free it, whatever happens."""
        addr = out.value
        if not addr:
            raise WlanError("bad_data")
        try:
            size = size_of(ctypes.string_at(addr, header_len))
            return ctypes.string_at(addr, size)
        finally:
            self._dll.WlanFreeMemory(ctypes.c_void_p(addr))

    @staticmethod
    def _guid(guid: bytes) -> Any:
        return ctypes.pointer(S.GUID.from_buffer_copy(guid))

    # -- calls
    def interfaces(self) -> list[InterfaceInfo]:
        out = ctypes.c_void_p()
        code = self._dll.WlanEnumInterfaces(self._handle, None, ctypes.pointer(out))
        if code:
            raise _error_for(code, "listing Wi-Fi adapters")

        def size_of(head: bytes) -> int:
            n = int.from_bytes(head[0:4], "little")
            if n > MAX_INTERFACES:
                raise WlanError("bad_data")
            return S.INTERFACE_LIST_HEADER_SIZE + n * S.INTERFACE_INFO_SIZE

        data = self._take(out, S.INTERFACE_LIST_HEADER_SIZE, size_of)
        n = int.from_bytes(data[0:4], "little")
        result = []
        for i in range(n):
            start = S.INTERFACE_LIST_HEADER_SIZE + i * S.INTERFACE_INFO_SIZE
            info = S.WLAN_INTERFACE_INFO.from_buffer_copy(data, start)
            result.append(
                InterfaceInfo(
                    bytes(info.InterfaceGuid), _wstr(info.strInterfaceDescription), info.isState
                )
            )
        return result

    def scan(self, guid: bytes) -> None:
        code = self._dll.WlanScan(self._handle, self._guid(guid), None, None, None)
        if code:
            raise _error_for(code, "starting a scan")

    def bss_list(self, guid: bytes) -> bytes:
        out = ctypes.c_void_p()
        code = self._dll.WlanGetNetworkBssList(
            self._handle,
            self._guid(guid),
            None,
            BSS_TYPE_ANY,
            0,
            None,
            ctypes.pointer(out),
        )
        if code:
            raise _error_for(code, "reading the network list")

        def size_of(head: bytes) -> int:
            total = int.from_bytes(head[0:4], "little")
            if total < S.BSS_LIST_HEADER_SIZE or total > parse.MAX_LIST_BYTES:
                raise WlanError("bad_data")
            return total

        return self._take(out, S.BSS_LIST_HEADER_SIZE, size_of)

    def query(self, guid: bytes, opcode: int) -> bytes:
        size = ctypes.c_uint32(0)
        out = ctypes.c_void_p()
        code = self._dll.WlanQueryInterface(
            self._handle,
            self._guid(guid),
            opcode,
            None,
            ctypes.pointer(size),
            ctypes.pointer(out),
            None,
        )
        if code:
            raise _error_for(code, "reading the connection")
        n = size.value
        if n > MAX_QUERY_BYTES:
            # still free the block, then refuse it
            if out.value:
                self._dll.WlanFreeMemory(ctypes.c_void_p(out.value))
            raise WlanError("bad_data")
        return self._take(out, 0, lambda _head: n)


def _pick(ifaces: list[InterfaceInfo]) -> InterfaceInfo:
    if not ifaces:
        raise WlanError("no_adapter")
    for want in (lambda i: i.state == S.STATE_CONNECTED, lambda i: i.state != S.STATE_NOT_READY):
        for i in ifaces:
            if want(i):
                return i
    raise WlanError("radio_off")


class WlanSource:
    """Live data source. Same interface as synthetic.DemoSource."""

    def __init__(
        self,
        dll: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        scan_wait: float = SCAN_WAIT_S,
    ) -> None:
        self._dll = dll
        self._sleep = sleep
        self._scan_wait = scan_wait
        self._gate = ScanGate(clock=clock)

    def _get_dll(self) -> Any:
        if self._dll is None:
            self._dll = load_wlanapi()
        return self._dll

    def scan(self) -> parse.ScanResult:
        remaining = self._gate.remaining()
        if remaining > 0:
            raise WlanError("too_soon", f"{ERROR_HELP['too_soon']} Try again in {remaining:.0f} s.")
        self._gate.mark()
        note = ""
        fresh = True
        with WlanSession(self._get_dll()) as session:
            iface = _pick(session.interfaces())
            try:
                session.scan(iface.guid)
            except WlanError as exc:
                if exc.kind == "access_denied":
                    raise
                fresh = False
                note = (
                    f"Windows did not start a fresh scan (error {exc.code}); "
                    "showing the adapter's cached list."
                )
            else:
                self._sleep(self._scan_wait)
            data = session.bss_list(iface.guid)
        result = parse.parse_bss_list(data)
        return parse.ScanResult(result.records, note, result.truncated, fresh)

    def connection(self) -> ConnectionSample:
        now = time.time()
        with WlanSession(self._get_dll()) as session:
            iface = _pick(session.interfaces())
            if iface.state != S.STATE_CONNECTED:
                state = S.STATE_NAMES.get(iface.state, str(iface.state))
                return ConnectionSample(time=now, connected=False, note=f"Adapter {state}")
            try:
                raw = session.query(iface.guid, OPCODE_CURRENT_CONNECTION)
            except WlanError as exc:
                if exc.code == ERROR_INVALID_STATE:
                    return ConnectionSample(time=now, connected=False, note="Not connected")
                raise
            if len(raw) < S.CONNECTION_ATTRS_SIZE:
                raise WlanError("bad_data")
            attrs = S.WLAN_CONNECTION_ATTRIBUTES.from_buffer_copy(raw)
            channel = self._optional_int(session, iface.guid, OPCODE_CHANNEL_NUMBER, False)
            rssi = self._optional_int(session, iface.guid, OPCODE_RSSI, True)
        ssid, _ = parse.decode_ssid(bytes(attrs.ssid)[: attrs.ssidLength])
        quality = min(attrs.signalQuality, 100)
        estimated = False
        if rssi is None or not -120 <= rssi <= 0:
            rssi = round(-100 + quality / 2)  # documented linear map: 0..100 -> -100..-50 dBm
            estimated = True
        if channel is not None and not 1 <= channel <= 233:
            channel = None
        return ConnectionSample(
            time=now,
            connected=True,
            ssid=ssid,
            bssid=parse.format_bssid(bytes(attrs.bssid)),
            rssi_dbm=rssi,
            rssi_estimated=estimated,
            quality=quality,
            channel=channel,
            rx_kbps=attrs.rxRate,
            tx_kbps=attrs.txRate,
        )

    @staticmethod
    def _optional_int(session: WlanSession, guid: bytes, opcode: int, signed: bool) -> int | None:
        try:
            raw = session.query(guid, opcode)
        except WlanError as exc:
            if exc.kind == "access_denied":
                raise
            return None
        if len(raw) < 4:
            return None
        return int.from_bytes(raw[:4], "little", signed=signed)
