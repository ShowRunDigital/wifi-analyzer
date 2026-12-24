"""Synthetic data: byte-buffer builders (for tests and --self-test) and the demo source.

The demo source builds real WLAN_BSS_LIST bytes and runs them through the
normal parser, so --demo exercises the same code path as a live scan.
"""

from __future__ import annotations

import math
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import parse
from . import wlan_structs as S
from .monitor import ConnectionSample


def ie(eid: int, data: bytes) -> bytes:
    return bytes([eid, len(data)]) + data


def bss_load_ie(stations: int, utilisation: int) -> bytes:
    return ie(11, struct.pack("<HBH", stations, utilisation, 0))


def ht_op_ie(primary: int, ht_param: int) -> bytes:
    return ie(61, bytes([primary, ht_param]) + bytes(3) + bytes(16))


def vht_op_ie(chan_width: int, seg0: int, seg1: int) -> bytes:
    return ie(192, bytes([chan_width, seg0, seg1]) + bytes(2))


@dataclass
class SynthBss:
    ssid: bytes = b"TestNet"
    ssid_len: int | None = None  # override the length field
    bssid: bytes = b"\x02\x00\x00\x00\x00\x01"
    phy: int = 8
    rssi: int = -60
    quality: int = 80
    freq_khz: int = 5180000
    ies: bytes = b""
    ie_offset: int | None = None  # override
    ie_size: int | None = None  # override
    extra: dict = field(default_factory=dict)


def _entry_bytes(item: SynthBss, ie_offset: int) -> bytes:
    e = S.WLAN_BSS_ENTRY()
    length = len(item.ssid) if item.ssid_len is None else item.ssid_len
    e.dot11Ssid.uSSIDLength = length
    raw = item.ssid[: S.SSID_MAX]
    for i, b in enumerate(raw):
        e.dot11Ssid.ucSSID[i] = b
    for i, b in enumerate(item.bssid[:6]):
        e.dot11Bssid[i] = b
    e.dot11BssType = 1
    e.dot11BssPhyType = item.phy
    e.lRssi = item.rssi
    e.uLinkQuality = item.quality
    e.ulChCenterFrequency = item.freq_khz
    e.ulIeOffset = item.ie_offset if item.ie_offset is not None else ie_offset
    e.ulIeSize = item.ie_size if item.ie_size is not None else len(item.ies)
    return bytes(e)


def build_bss_list(
    items: list[SynthBss], total_size: int | None = None, count: int | None = None
) -> bytes:
    n = len(items)
    entries = b""
    blobs = b""
    blob_base = S.BSS_LIST_HEADER_SIZE + n * S.ENTRY_SIZE
    for i, item in enumerate(items):
        entry_start = S.BSS_LIST_HEADER_SIZE + i * S.ENTRY_SIZE
        entries += _entry_bytes(item, blob_base + len(blobs) - entry_start)
        blobs += item.ies
    body = entries + blobs
    total = S.BSS_LIST_HEADER_SIZE + len(body) if total_size is None else total_size
    declared = n if count is None else count
    return struct.pack("<II", total, declared) + body


def build_interface_list(ifaces: list[tuple[bytes, str, int]], count: int | None = None) -> bytes:
    out = b""
    for guid, desc, state in ifaces:
        info = S.WLAN_INTERFACE_INFO()
        ctypes_guid = S.GUID.from_buffer_copy(guid)
        info.InterfaceGuid = ctypes_guid
        for i, ch in enumerate(desc[: S.NAME_LEN - 1]):
            info.strInterfaceDescription[i] = ord(ch)
        info.isState = state
        out += bytes(info)
    declared = len(ifaces) if count is None else count
    return struct.pack("<II", declared, 0) + out


def build_connection_attrs(
    state: int = 1,
    ssid: bytes = b"Corp",
    bssid: bytes = b"\x02\x00\x00\x00\x00\x01",
    quality: int = 80,
    rx: int = 300000,
    tx: int = 240000,
) -> bytes:
    c = S.WLAN_CONNECTION_ATTRIBUTES()
    c.isState = state
    c.ssidLength = len(ssid)
    for i, b in enumerate(ssid[: S.SSID_MAX]):
        c.ssid[i] = b
    for i, b in enumerate(bssid[:6]):
        c.bssid[i] = b
    c.signalQuality = quality
    c.rxRate = rx
    c.txRate = tx
    return bytes(c)


# --- demo data -------------------------------------------------------------

_DEMO_APS = [
    # ssid, last bssid byte, freq kHz, rssi, phy, ies
    (
        b"Corp-Staff",
        0x10,
        5180000,
        -48,
        10,
        ht_op_ie(36, 0b101) + vht_op_ie(1, 42, 0) + bss_load_ie(23, 90),
    ),
    (
        b"Corp-Staff",
        0x11,
        5260000,
        -63,
        10,
        ht_op_ie(52, 0b101) + vht_op_ie(1, 58, 0) + bss_load_ie(8, 40),
    ),
    (b"Corp-Staff", 0x12, 2437000, -55, 7, ht_op_ie(6, 0) + bss_load_ie(31, 200)),
    (b"Corp-Guest", 0x13, 2412000, -70, 7, ht_op_ie(1, 0b101) + bss_load_ie(12, 130)),
    (b"Corp-Guest", 0x14, 5745000, -72, 8, ht_op_ie(149, 0b101) + vht_op_ie(1, 155, 0)),
    (b"", 0x15, 2462000, -81, 7, ht_op_ie(11, 0)),
    (b"Printer-Direct", 0x16, 2437000, -77, 6, b""),
    (b"Neighbour 5G", 0x17, 5500000, -85, 8, ht_op_ie(100, 0b101) + vht_op_ie(2, 114, 0)),
    (b"Corp-Staff", 0x18, 5955000, -58, 11, bss_load_ie(5, 25)),
    (b"Corp-Staff", 0x19, 6415000, -69, 11, b""),
    (b"Lab \xe2\x9c\x93", 0x1A, 2462000, -66, 7, ht_op_ie(11, 0b111) + bss_load_ie(2, 12)),
]

_BSSID_PREFIX = b"\x02\x00\x5e\x00\x53"


class DemoSource:
    """Same interface as wlan_api.WlanSource, driven by synthetic data."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._scan_n = 0
        self._tick = 0

    def scan(self) -> parse.ScanResult:
        self._scan_n += 1
        items = []
        for i, (ssid, last, khz, rssi, phy, ies) in enumerate(_DEMO_APS):
            wobble = round(4 * math.sin(self._scan_n * 0.7 + i))
            items.append(
                SynthBss(
                    ssid=ssid,
                    bssid=_BSSID_PREFIX + bytes([last]),
                    phy=phy,
                    rssi=rssi + wobble,
                    quality=max(0, min(100, 2 * (rssi + wobble + 100))),
                    freq_khz=khz,
                    ies=ies,
                )
            )
        res = parse.parse_bss_list(build_bss_list(items))
        return parse.ScanResult(res.records, "Demo data (synthetic)", res.truncated)

    def connection(self) -> ConnectionSample:
        n = self._tick
        self._tick += 1
        now = self._clock()
        if 60 <= n < 64:
            return ConnectionSample(time=now, connected=False, note="Demo: dropped")
        # Roam to the second AP at tick 20, back at tick 45 (and after the drop).
        on_second = 20 <= n < 45
        rssi = round(-62 + 12 * math.sin(n / 5) - (8 if on_second else 0))
        bssid = _BSSID_PREFIX + bytes([0x11 if on_second else 0x10])
        return ConnectionSample(
            time=now,
            connected=True,
            ssid="Corp-Staff",
            bssid=parse.format_bssid(bssid),
            rssi_dbm=rssi,
            quality=max(0, min(100, 2 * (rssi + 100))),
            channel=52 if on_second else 36,
            rx_kbps=866000 - 3000 * (n % 7),
            tx_kbps=720000 - 2000 * (n % 5),
        )
