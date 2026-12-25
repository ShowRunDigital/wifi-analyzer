"""Synthetic data: byte-buffer builders (for tests and --self-test) and the demo source.

The demo source builds real WLAN_BSS_LIST bytes and runs them through the
normal parser, so --demo exercises the same code path as a live scan.
"""

from __future__ import annotations

import math
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field

from . import parse, survey_measure
from . import survey_model as sm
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
    host_timestamp: int = 0  # ullHostTimestamp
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
    e.ullHostTimestamp = item.host_timestamp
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
        self._survey_bssid: str | None = None  # the radio the demo laptop is on while surveying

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

    def scan_at(self, x_m: float, y_m: float) -> parse.ScanResult:
        """A scan as if standing at (x_m, y_m) on the demo floor plan (see demo_scan_at)."""
        return demo_scan_at(x_m, y_m, self._clock())

    def connection_at(self, x_m: float, y_m: float) -> ConnectionSample:
        """The connection as if standing at (x_m, y_m) on the demo plan: it follows the
        strongest radio of the demo network only when that is far stronger (see _demo_active),
        so the demo laptop sometimes stays on a weaker AP."""
        now = self._clock()
        recs = demo_scan_at(x_m, y_m, now).records
        mine = {r.bssid: r for r in recs if r.ssid == _DEMO_SSID}
        best = max(mine.values(), key=lambda r: (r.rssi_dbm, r.bssid), default=None)
        cur = mine.get(self._survey_bssid or "")
        if best is not None and (cur is None or best.rssi_dbm - cur.rssi_dbm >= _DEMO_ROAM_GAP_DB):
            cur, self._survey_bssid = best, best.bssid
        if cur is None:
            return ConnectionSample(time=now, connected=False, note="Demo: out of range")
        return ConnectionSample(
            time=now,
            connected=True,
            ssid=cur.ssid,
            bssid=cur.bssid,
            rssi_dbm=cur.rssi_dbm,
            quality=max(0, min(100, 2 * (cur.rssi_dbm + 100))),
            channel=cur.channel,
            rx_kbps=866_000,
            tx_kbps=720_000,
        )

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


DEMO_CONNECT_S = 0.02  # how long a simulated connect takes, so the demo shows progress


class _DemoConnection:
    def close(self) -> None:
        pass


def demo_connector(_address: tuple[str, int], _timeout: float) -> _DemoConnection:
    """The demo's stand-in for socket.create_connection: no network is ever touched."""
    time.sleep(DEMO_CONNECT_S)
    return _DemoConnection()


# ------------------------------------------------------------------ demo survey (synthetic)
DEMO_PLAN_W, DEMO_PLAN_H = 1200, 720  # px; 30 m by 18 m at DEMO_PX_PER_M
DEMO_PX_PER_M = 40.0
_FILETIME_OFFSET = survey_measure.FILETIME_EPOCH_OFFSET

# ssid, bssid last byte, centre kHz, signal at 1 m (dBm), x and y in metres
_SURVEY_APS: list[tuple[bytes, int, int, int, float, float]] = [
    (b"Corp-Staff", 0x10, 5180000, -44, 5.0, 5.0),
    (b"Corp-Staff", 0x11, 5180000, -44, 15.0, 14.0),  # same channel as 0x10: shows overlap
    (b"Corp-Staff", 0x12, 5745000, -44, 25.0, 5.0),
    (b"Corp-Guest", 0x13, 2437000, -34, 15.0, 3.0),
    (b"Lab \xe2\x9c\x93", 0x14, 2462000, -44, 27.0, 15.0),
]
_WALLS_X = (10.0, 20.0)  # internal walls, metres
_WALL_LOSS_DB = 6
_PATH_LOSS_EXPONENT = 2.8
_NOT_HEARD_BELOW_DBM = -92


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))


def _png_gray(width: int, height: int, rows: list[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def simple_png(width: int, height: int, gray: int = 235) -> bytes:
    """A plain grey PNG, made without any image library (for tests and the demo)."""
    return _png_gray(width, height, [bytearray([gray]) * width for _ in range(height)])


def demo_plan_png() -> bytes:
    """A synthetic floor plan: an outer wall and two internal walls with door gaps."""
    w, h = DEMO_PLAN_W, DEMO_PLAN_H
    rows = [bytearray([246]) * w for _ in range(h)]

    def box(x0: int, y0: int, x1: int, y1: int, value: int = 70) -> None:
        for y in range(max(y0, 0), min(y1, h)):
            rows[y][max(x0, 0) : min(x1, w)] = bytes([value]) * (min(x1, w) - max(x0, 0))

    t = 6
    box(0, 0, w, t)
    box(0, h - t, w, h)
    box(0, 0, t, h)
    box(w - t, 0, w, h)
    for x in (400, 800):
        for y0, y1 in ((0, 180), (240, 470), (530, h)):  # door gaps at 180-240 and 470-530
            box(x - t // 2, y0, x + t // 2, y1)
    box(0, 360 - t // 2, 400, 360 + t // 2)
    box(800, 360 - t // 2, w, 360 + t // 2)
    return _png_gray(w, h, rows)


def _wall_crossings(x0: float, x1: float) -> int:
    lo, hi = sorted((x0, x1))
    return sum(1 for wall in _WALLS_X if lo < wall < hi)


def demo_scan_at(
    x_m: float,
    y_m: float,
    epoch: float,
    aps: list[tuple[bytes, int, int, int, float, float]] | None = None,
) -> parse.ScanResult:
    """Synthetic scan for a spot on the demo plan: log-distance loss plus a loss per wall."""
    items = []
    stamp = int(epoch * 1e7) + _FILETIME_OFFSET
    for i, (ssid, last, khz, ref, ax, ay) in enumerate(_SURVEY_APS if aps is None else aps):
        d = max(math.hypot(x_m - ax, y_m - ay), 1.0)
        rssi = (
            ref
            - 10 * _PATH_LOSS_EXPONENT * math.log10(d)
            - _WALL_LOSS_DB * _wall_crossings(ax, x_m)
        )
        rssi = round(rssi + 2 * math.sin(x_m * 1.3 + y_m * 0.7 + i))
        if rssi < _NOT_HEARD_BELOW_DBM:
            continue
        items.append(
            SynthBss(
                ssid=ssid,
                bssid=_BSSID_PREFIX + bytes([last]),
                phy=8,
                rssi=rssi,
                quality=max(0, min(100, 2 * (rssi + 100))),
                freq_khz=khz,
                host_timestamp=stamp,
            )
        )
    res = parse.parse_bss_list(build_bss_list(items))
    return parse.ScanResult(res.records, "Demo data (synthetic)", res.truncated)


_DEMO_SSID = "Corp-Staff"  # the network the demo laptop is connected to
_DEMO_ROAM_GAP_DB = 14  # the demo laptop only roams when another radio is this much stronger,
# so between 10 and 14 dB it "stays on a weaker AP" (all of this is made up)
_DEMO_SERVER_M = (15.0, 3.0)  # where the synthetic test server "is" on the plan


def _demo_link(at: float, r: sm.Reading | None) -> sm.Link:
    if r is None:
        return sm.Link(at, False)
    return sm.Link(
        at, True, r.ssid, r.bssid, r.rssi_dbm, False, 866_000 - 3_000 * (-r.rssi_dbm % 7),
        720_000 - 2_000 * (-r.rssi_dbm % 5),
    )  # fmt: skip


def _demo_active(
    n: int, xm: float, ym: float, readings: tuple[sm.Reading, ...], at: float, current: list[str]
) -> sm.Active:
    """Synthetic connection and latency for walk point `n`. `current` holds the BSSID the demo
    laptop is on (a one-item list, so the walk can carry it from point to point)."""
    mine = {r.bssid: r for r in readings if r.ssid == _DEMO_SSID}
    best = max(mine.values(), key=lambda r: (r.rssi_dbm, r.bssid), default=None)
    now = mine.get(current[0]) if current else None
    if best is not None and (now is None or best.rssi_dbm - now.rssi_dbm >= _DEMO_ROAM_GAP_DB):
        current[:] = [best.bssid]
        now = best
    if now is None or n % 17 == 5:
        link = sm.Link(at, False)
        return sm.Active(link, link)
    start = _demo_link(at, now)
    if n % 23 == 9:  # the connection drops during this point
        return sm.Active(start, sm.Link(at + 4, False))
    if n % 19 == 11 and best is not None and best.bssid != now.bssid:  # roams during this point
        current[:] = [best.bssid]
        return sm.Active(start, _demo_link(at + 4, best))
    dist = math.hypot(xm - _DEMO_SERVER_M[0], ym - _DEMO_SERVER_M[1])
    median = round(8.0 + 2.5 * dist + 6.0 * _wall_crossings(_DEMO_SERVER_M[0], xm), 1)
    latency = sm.Latency(5, 0, median, round(median * 1.6, 1))
    if n % 29 == 3:
        latency = sm.Latency(5, 5, None, None)
    elif n % 13 == 4:
        latency = sm.Latency(5, 2, median, round(median * 2.4, 1))
    return sm.Active(start, _demo_link(at + 4, now), latency)


def _walk(
    aps: list[tuple[bytes, int, int, int, float, float]],
    epoch: float,
    skip: Callable[[float, float], bool],
    extra: list[tuple[float, float]],
    radius_m: float,
) -> sm.Survey:
    """A serpentine walk of the demo plan (3 m between points), then `extra` points."""
    points: list[sm.Point] = []
    n = 0
    current: list[str] = []

    def measure(xm: float, ym: float) -> None:
        nonlocal n
        res = demo_scan_at(xm, ym, epoch + 10 * n, aps)
        got = survey_measure.readings_from_records(res.records, epoch + 10 * n, epoch + 10 * n)
        points.append(
            sm.Point(
                xm * DEMO_PX_PER_M,
                ym * DEMO_PX_PER_M,
                epoch + 10 * n,
                got.readings,
                got.ignored_old,
                got.age_unknown,
                _demo_active(n, xm, ym, got.readings, epoch + 10 * n, current),
            )
        )
        n += 1

    for row, y in enumerate(range(0, 6)):
        ym = 1.5 + 3.0 * y
        xs = [1.5 + 3.0 * x for x in range(10)]
        for xm in xs if row % 2 == 0 else reversed(xs):
            if not skip(xm, ym):
                measure(xm, ym)
    for xm, ym in extra:
        measure(xm, ym)
    return sm.Survey(
        plan=sm.Plan(DEMO_PLAN_W, DEMO_PLAN_H, demo_plan_png()),
        scale=sm.Scale(DEMO_PX_PER_M, sm.UNIT_M),
        points=points,
        radius_m=radius_m,
    )


def _demo_planning(survey: sm.Survey) -> None:
    """Walls and virtual APs for the demo plan (for --demo and the screenshots). The walls are
    those of the plan picture, with its door gaps; the first four virtual APs sit where the
    synthetic walk's radios are, with the demo's own synthetic exponent and transmit powers,
    and two of them are matched to their radio so the prediction can be compared with the
    walk. (The first two radios share a channel and differ only in the last BSSID digit, so
    the AP grouping assumption counts them as one radio: they are left unmatched.) The last
    virtual AP is a planned one that nobody has installed. All of it is made up."""
    spans = ((0, 180), (240, 470), (530, DEMO_PLAN_H))  # the door gaps of demo_plan_png
    for x in (400.0, 800.0):
        for y0, y1 in spans:
            survey.walls.append(sm.Wall(x, float(y0), x, float(y1), sm.MATERIAL_DRYWALL, None))
    survey.walls.append(sm.Wall(0.0, 360.0, 400.0, 360.0, sm.MATERIAL_DRYWALL, None))
    survey.walls.append(sm.Wall(800.0, 360.0, 1200.0, 360.0, sm.MATERIAL_DRYWALL, None))
    survey.wall_losses[sm.MATERIAL_DRYWALL] = float(_WALL_LOSS_DB)
    survey.exponent_n = 10 * _PATH_LOSS_EXPONENT
    for last, name, band, ref, ax, ay, matched in (
        (0x10, "Demo AP A", parse.BAND_5, 5200.0, 5.0, 5.0, False),
        (0x11, "Demo AP B", parse.BAND_5, 5200.0, 15.0, 14.0, False),
        (0x12, "Demo AP C", parse.BAND_5, 5200.0, 25.0, 5.0, True),
        (0x13, "Demo AP D", parse.BAND_24, 2437.0, 15.0, 3.0, True),
    ):
        # the transmit power that gives the walk's level at 1 m: EIRP = level(1 m) + L(1 m)
        level_1m = {0x13: -34}.get(last, -44)
        eirp = round(level_1m + 20 * math.log10(ref) - 28, 1)
        survey.virtual_aps.append(
            sm.VirtualAp(
                name, ax * DEMO_PX_PER_M, ay * DEMO_PX_PER_M, band, eirp,
                (_BSSID_PREFIX + bytes([last])).hex(":") if matched else None,
            )
        )  # fmt: skip
    survey.virtual_aps.append(
        sm.VirtualAp("Planned AP", 15.0 * DEMO_PX_PER_M, 8.0 * DEMO_PX_PER_M, parse.BAND_5, 17.0)
    )
    survey._plan_undo.clear()
    survey.mark_clean()


def demo_survey() -> sm.Survey:
    """A finished synthetic survey on the demo plan, as if someone had walked it."""
    # nobody walked into the far corner: it stays unpainted
    survey = _walk(_SURVEY_APS, 1_750_000_000.0, lambda xm, ym: xm >= 21 and ym >= 10.5, [], 5.0)
    _demo_planning(survey)
    return survey


def demo_survey_after() -> sm.Survey:
    """The same plan walked again after settings changed (synthetic, for --demo): the AP at
    (5, 5) m was turned up 8 dB, the one at (25, 5) m down 8 dB, and the walk differs a little:
    the far left corner was skipped (so it is 'not comparable') and the far right corner,
    unwalked before, was measured."""
    aps = list(_SURVEY_APS)
    for i, (ssid, last, khz, ref, ax, ay) in enumerate(aps):
        if last == 0x10:
            aps[i] = (ssid, last, khz, ref + 8, ax, ay)
        elif last == 0x12:
            aps[i] = (ssid, last, khz, ref - 8, ax, ay)
    return _walk(
        aps,
        1_750_000_000.0 + 14 * 86400,
        lambda xm, ym: xm <= 4.5 and ym >= 13.5,
        [(22.5, 13.5), (25.5, 13.5), (28.5, 13.5), (22.5, 16.5), (25.5, 16.5)],
        5.0,
    )


# --------------------------------------------------------- demo controller data (synthetic)
_CTRL_AP = "Cisco-IOS-XE-wireless-access-point-oper:"
_CTRL_RRM = "Cisco-IOS-XE-wireless-rrm-oper:"
_CTRL_BAND = {
    "2.4": "dot11-2-dot-4-ghz-band",
    "5": "dot11-5-ghz-band",
    "6": "dot11-6-ghz-band",
}
# name, AP MAC, model, address, then radios:
# (slot, band, channel, width, dBm, admin, oper, mode, [(bssid last byte, ssid)], util %, clients)
# fmt: off
_CTRL_APS: list[tuple] = [
    (
        "AP-Lobby",
        "00:00:5e:00:53:a0",
        "C9120AXI-B",
        "192.0.2.21",
        [
            (0, "2.4", 6, 20, 9, "enabled", "radio-up", "radio-mode-local",
             [(0x12, "Corp-Staff")], 62, 14),
            (1, "5", 36, 80, 15, "enabled", "radio-up", "radio-mode-local",
             [(0x10, "Corp-Staff")], 35, 23),
        ],
    ),
    (
        "AP-Warehouse",
        "00:00:5e:00:53:a1",
        "C9130AXI-B",
        "192.0.2.22",
        [
            (0, "2.4", 1, 20, 6, "enabled", "radio-up", "radio-mode-local",
             [(0x13, "Corp-Guest")], 21, 6),
            (1, "5", 52, 40, 12, "enabled", "radio-up", "radio-mode-local",
             [(0x11, "Corp-Staff")], 18, 8),
        ],
    ),
    (
        "AP-Roof",
        "00:00:5e:00:53:a2",
        "C9136I",
        "192.0.2.23",
        [
            (1, "5", 149, 80, 17, "enabled", "radio-up", "radio-mode-local",
             [(0x14, "Corp-Guest")], 44, 11),
            (2, "6", 1, 160, 12, "enabled", "radio-up", "radio-mode-local",
             [(0x18, "Corp-Staff")], 9, 3),
        ],
    ),
    (
        "AP-Lab",
        "00:00:5e:00:53:a3",
        "C9115AXI-B",
        "192.0.2.24",
        [
            (0, "2.4", 11, 20, 8, "enabled", "radio-up", "radio-mode-local",
             [(0x1A, "Lab \u2713")], 12, 2),
            (1, "5", 100, 80, 14, "enabled", "radio-up", "radio-mode-local",
             [(0x30, "Lab \u2713")], 5, 1),
        ],
    ),
    (
        "AP-Annex",
        "00:00:5e:00:53:a4",
        "CW9166I",
        "192.0.2.25",
        [
            (0, "2.4", 3, 20, 5, "enabled", "radio-up", "radio-mode-monitor", [], 30, 0),
            (1, "5", 44, 80, 11, "disabled", "radio-down", "radio-mode-local", [], 0, 0),
            (2, "6", 5, 7, 10, "enabled", "radio-down", "radio-mode-local", [], 0, 0),
        ],
    ),
]
# fmt: on


def demo_controller_docs(refresh: int = 0) -> dict[str, object]:
    """The four controller lists as a controller would send them (RFC 7951 JSON), synthetic.
    `refresh` moves the utilisation a little, so a second refresh visibly changes."""
    names, capwap, radios, loads = [], [], [], []
    for a, (name, mac, model, ip, rr) in enumerate(_CTRL_APS):
        eth = mac[:-2] + f"{0xB0 + a:02x}"
        names.append({"wtp-name": name, "wtp-mac": mac, "eth-mac": eth})
        capwap.append(
            {
                "wtp-mac": mac,
                "name": name,
                "ip-addr": ip,
                "device-detail": {"static-info": {"ap-models": {"model": model}}},
            }
        )
        for r, (slot, band, ch, width, dbm, admin, oper, mode, vaps, util, sta) in enumerate(rr):
            radios.append(
                {
                    "wtp-mac": mac,
                    "radio-slot-id": slot,
                    "admin-state": admin,
                    "oper-state": oper,
                    "radio-mode": mode,
                    "current-active-band": _CTRL_BAND[band],
                    "phy-ht-cfg": {"cfg-data": {"curr-freq": ch, "chan-width": width}},
                    "radio-band-info": [
                        {
                            "band-id": _CTRL_BAND[band],
                            "phy-tx-pwr-lvl-cfg": {"cfg-data": {"curr-tx-power-in-dbm": dbm}},
                        }
                    ],
                    "vap-oper-config": [
                        {
                            "ap-vap-id": v,
                            "wlan-id": v + 1,
                            "bssid-mac": ":".join(
                                f"{b:02x}" for b in _BSSID_PREFIX + bytes([last])
                            ),
                            "ssid": ssid,
                        }
                        for v, (last, ssid) in enumerate(vaps)
                    ],
                }
            )
            wobble = ((refresh * 7 + 3 * a + r) % 5) - 2 if util else 0
            loads.append(
                {
                    "wtp-mac": mac,
                    "radio-slot-id": slot,
                    "load": {
                        "cca-util-percentage": max(0, min(100, util + wobble)),
                        "rx-util-percentage": util // 3,
                        "tx-util-percentage": util // 5,
                        "stations": sta,
                    },
                }
            )
    return {
        "ap-name-mac-map": {_CTRL_AP + "ap-name-mac-map": names},
        "capwap-data": {_CTRL_AP + "capwap-data": capwap},
        "radio-oper-data": {_CTRL_AP + "radio-oper-data": radios},
        "rrm-measurement": {_CTRL_RRM + "rrm-measurement": loads},
    }
