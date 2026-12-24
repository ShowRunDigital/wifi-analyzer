"""Pure parsing: WLAN API byte buffers to plain records.

Nothing here touches Windows, ctypes pointers or the UI toolkit. All input is
treated as hostile: every read is bounded by the lengths given, by
dwTotalSize for the BSS list, and by the buffer actually supplied.

Element layouts (BSS Load, HT Operation, VHT Operation) were taken from the
researched notes in the README, not from the IEEE text.
"""

from __future__ import annotations

import struct
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from . import wlan_structs as S

HIDDEN_LABEL = "<hidden>"
INVALID_LABEL = "<invalid>"
MAX_IE_BYTES = 2324  # documented maximum of ulIeSize
MAX_LIST_BYTES = 16 * 1024 * 1024  # sanity cap on dwTotalSize

BAND_24 = "2.4 GHz"
BAND_5 = "5 GHz"
BAND_6 = "6 GHz"
BAND_UNKNOWN = "unknown"
BANDS = (BAND_24, BAND_5, BAND_6)

_STRIP_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}

_PHY_NAMES = {
    4: "OFDM (802.11a)",
    5: "HR-DSSS (802.11b)",
    6: "ERP (802.11g)",
    7: "HT (802.11n)",
    8: "VHT (802.11ac)",
    9: "DMG (802.11ad)",
    10: "HE (802.11ax)",
    11: "EHT (802.11be)",
}

_EID_BSS_LOAD = 11
_EID_HT_OPERATION = 61
_EID_VHT_OPERATION = 192


@dataclass(frozen=True)
class BssRecord:
    ssid: str
    hidden: bool
    bssid: str
    rssi_dbm: int
    link_quality: int
    freq_mhz: int | None
    channel: int | None
    band: str
    width_mhz: int | None
    width_label: str
    center_mhz: int | None
    station_count: int | None
    utilisation_pct: float | None
    phy_type: str
    # ullHostTimestamp as Windows gives it. Its unit and epoch are UNVERIFIED (assumed a FILETIME:
    # 100 ns since 1601). 0 means not given.
    host_timestamp: int = 0


@dataclass(frozen=True)
class ParseResult:
    records: list[BssRecord]
    declared: int  # how many entries the header claimed
    truncated: bool  # fewer entries were readable than declared


@dataclass(frozen=True)
class ScanResult:
    records: list[BssRecord]
    note: str = ""
    truncated: bool = False
    fresh: bool = True  # False: Windows did not start a scan, so the list is its cached one


@dataclass(frozen=True)
class IeInfo:
    station_count: int | None = None
    utilisation_pct: float | None = None
    width_mhz: int | None = None
    width_label: str = ""
    center_mhz: int | None = None


def sanitize_text(text: str) -> str:
    """Remove control, format (e.g. bidi override) and line-separator characters."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in _STRIP_CATEGORIES)


def decode_ssid(raw: bytes) -> tuple[str, bool]:
    """Return (display text, hidden). Bounded to 32 bytes."""
    raw = bytes(raw[: S.SSID_MAX])
    if not raw or not raw.strip(b"\x00"):
        return HIDDEN_LABEL, True
    text = sanitize_text(raw.decode("utf-8", errors="replace"))
    return (text if text else INVALID_LABEL), False


def format_bssid(raw: bytes) -> str:
    return ":".join(f"{b:02x}" for b in raw[:6])


def phy_name(phy: int) -> str:
    return _PHY_NAMES.get(phy, f"unknown ({phy})")


def channel_from_freq_mhz(mhz: int) -> tuple[str, int | None]:
    """Map a centre frequency to (band, channel). Unknown stays unknown."""
    if 2400 <= mhz <= 2500:
        if mhz == 2484:
            return BAND_24, 14
        n, rem = divmod(mhz - 2407, 5)
        return BAND_24, (n if rem == 0 and 1 <= n <= 13 else None)
    if 5150 <= mhz <= 5895:
        n, rem = divmod(mhz - 5000, 5)
        return BAND_5, (n if rem == 0 else None)
    if 5925 <= mhz <= 7125:
        if mhz == 5935:
            return BAND_6, 2
        n, rem = divmod(mhz - 5950, 5)
        return BAND_6, (n if rem == 0 and 1 <= n <= 233 else None)
    return BAND_UNKNOWN, None


def iter_elements(ie: bytes) -> Iterator[tuple[int, bytes]]:
    """Yield (id, data) for each complete element; stop at the first truncated one."""
    pos = 0
    end = len(ie)
    while pos + 2 <= end:
        eid = ie[pos]
        length = ie[pos + 1]
        if pos + 2 + length > end:
            return
        yield eid, ie[pos + 2 : pos + 2 + length]
        pos += 2 + length


def parse_ies(ie: bytes, band: str, freq_mhz: int | None) -> IeInfo:
    first: dict[int, bytes] = {}
    for eid, data in iter_elements(ie):
        first.setdefault(eid, data)

    station_count = None
    utilisation = None
    load = first.get(_EID_BSS_LOAD)
    if load is not None and len(load) >= 5:
        station_count = int.from_bytes(load[0:2], "little")
        utilisation = round(load[2] / 255 * 100, 1)

    width = None
    label = ""
    center = None
    if freq_mhz is not None and band in (BAND_24, BAND_5):
        ht = first.get(_EID_HT_OPERATION)
        if ht is not None and len(ht) >= 2:
            param = ht[1]
            offset = param & 0b11
            if not param & 0b100:
                width, center = 20, freq_mhz
            elif offset == 1:
                width, center = 40, freq_mhz + 10
            elif offset == 3:
                width, center = 40, freq_mhz - 10
        vht = first.get(_EID_VHT_OPERATION)
        if vht is not None and len(vht) >= 3 and band == BAND_5:
            cw, seg0, seg1 = vht[0], vht[1], vht[2]
            if cw in (1, 2):
                if cw == 1 and seg1 != 0:
                    width, label, center = None, ">=80", None
                else:
                    wide = 80 if cw == 1 else 160
                    c = 5000 + 5 * seg0
                    if seg0 and abs(c - freq_mhz) < wide / 2:
                        width, center = wide, c
                    else:
                        width, center = None, None
            elif cw == 3:
                width, label, center = None, "80+80", None
    return IeInfo(station_count, utilisation, width, str(width) if width else label, center)


def _parse_entry(buf: bytes, start: int, limit: int) -> BssRecord:
    e = S.WLAN_BSS_ENTRY.from_buffer_copy(buf, start)
    ssid, hidden = decode_ssid(bytes(e.dot11Ssid.ucSSID)[: e.dot11Ssid.uSSIDLength])
    khz = e.ulChCenterFrequency
    freq = (khz + 500) // 1000 if khz > 0 else None
    band, channel = channel_from_freq_mhz(freq) if freq is not None else (BAND_UNKNOWN, None)

    info = IeInfo()
    off, size = e.ulIeOffset, e.ulIeSize
    if 0 < size <= MAX_IE_BYTES and off >= S.ENTRY_SIZE and start + off + size <= limit:
        info = parse_ies(buf[start + off : start + off + size], band, freq)

    return BssRecord(
        ssid=ssid,
        hidden=hidden,
        bssid=format_bssid(bytes(e.dot11Bssid)),
        rssi_dbm=e.lRssi,
        link_quality=min(e.uLinkQuality, 100),
        freq_mhz=freq,
        channel=channel,
        band=band,
        width_mhz=info.width_mhz,
        width_label=info.width_label,
        center_mhz=info.center_mhz,
        station_count=info.station_count,
        utilisation_pct=info.utilisation_pct,
        phy_type=phy_name(e.dot11BssPhyType),
        host_timestamp=e.ullHostTimestamp,
    )


def parse_bss_list(buf: bytes) -> ParseResult:
    """Parse a WLAN_BSS_LIST. Never raises on malformed data."""
    if len(buf) < S.BSS_LIST_HEADER_SIZE:
        return ParseResult([], 0, False)
    total, declared = struct.unpack_from("<II", buf, 0)
    if total < S.BSS_LIST_HEADER_SIZE or total > MAX_LIST_BYTES:
        return ParseResult([], declared, True)
    limit = min(len(buf), total)
    fit = (limit - S.BSS_LIST_HEADER_SIZE) // S.ENTRY_SIZE
    count = min(declared, fit)
    records = [
        _parse_entry(buf, S.BSS_LIST_HEADER_SIZE + i * S.ENTRY_SIZE, limit) for i in range(count)
    ]
    return ParseResult(records, declared, count < declared)
