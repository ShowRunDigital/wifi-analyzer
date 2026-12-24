"""--self-test: exercise parsing, export, monitoring and the window on synthetic data.

The window check builds the main window without showing it. Everything else needs neither Qt
nor Windows."""

from __future__ import annotations

import csv
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import export, monitor, parse, survey_file
from . import heatmap as hm
from . import survey_model as sm
from . import synthetic as syn
from . import wlan_structs as S

_BSSID = bytes.fromhex("02aabbccdd01")


def _check_layouts() -> None:
    assert S.ENTRY_SIZE == 360, S.ENTRY_SIZE
    assert S.CONNECTION_ATTRS_SIZE == 604, S.CONNECTION_ATTRS_SIZE
    assert S.INTERFACE_INFO_SIZE == 532, S.INTERFACE_INFO_SIZE


def _check_parse_records() -> None:
    items = [
        syn.SynthBss(
            ssid=b"Corp",
            bssid=_BSSID,
            freq_khz=5180000,
            rssi=-52,
            ies=syn.bss_load_ie(10, 128) + syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(1, 42, 0),
        ),
        syn.SynthBss(ssid=b"", freq_khz=2437000),
        syn.SynthBss(ssid=b"x\x1b[2J\xff", freq_khz=5955000),
    ]
    res = parse.parse_bss_list(syn.build_bss_list(items))
    assert len(res.records) == 3 and not res.truncated, res
    first, hidden, hostile = res.records
    assert (first.ssid, first.channel, first.band) == ("Corp", 36, "5 GHz"), first
    assert (first.width_mhz, first.station_count) == (80, 10), first
    assert hidden.ssid == "<hidden>" and hidden.channel == 6, hidden
    assert hostile.ssid.isprintable() and hostile.band == "6 GHz", hostile


def _check_hostile_buffers() -> None:
    good = syn.build_bss_list([syn.SynthBss(), syn.SynthBss()])
    for cut in range(0, len(good), 37):
        parse.parse_bss_list(good[:cut])  # must not raise
    bad = syn.build_bss_list([syn.SynthBss(ies=b"\x0b\xff")], count=0xFFFFFFFF)
    assert len(parse.parse_bss_list(bad).records) == 1


def _check_channels() -> None:
    expected = {2412: 1, 2484: 14, 5180: 36, 5935: 2, 5955: 1}
    for mhz, ch in expected.items():
        assert parse.channel_from_freq_mhz(mhz)[1] == ch, mhz
    assert parse.channel_from_freq_mhz(1234) == ("unknown", None)


def _check_export() -> None:
    items = [syn.SynthBss(ssid=b"=cmd|' /C calc'!A0"), syn.SynthBss(ssid=b"Caf\xc3\xa9")]
    recs = parse.parse_bss_list(syn.build_bss_list(items)).records
    with tempfile.TemporaryDirectory(prefix="wifi-selftest-") as d:
        path = Path(d) / "scan.csv"
        export.scan_to_csv(path, recs)
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    assert len(rows) == 3 and rows[0][0] == "ssid", rows
    assert rows[1][0].startswith("'="), rows[1]
    assert rows[2][0] == "Café", rows[2]


def _check_monitor() -> None:
    a, b = "02:00:00:00:00:0a", "02:00:00:00:00:0b"

    def up(t: float, bssid: str) -> monitor.ConnectionSample:
        return monitor.ConnectionSample(time=t, connected=True, ssid="s", bssid=bssid, rssi_dbm=-60)

    h = monitor.History()
    seen: list[str] = []
    for s in (
        up(0, a),
        up(2, b),
        monitor.ConnectionSample(time=4, connected=False),
        up(9, b),
    ):
        seen += [e.kind for e in h.add(s)]
    assert seen == ["roam", "disconnect", "reconnect"], seen


def _check_demo() -> None:
    src = syn.DemoSource()
    scan = src.scan()
    assert {r.band for r in scan.records} == {"2.4 GHz", "5 GHz", "6 GHz"}
    h = monitor.History()
    for _ in range(80):
        h.add(src.connection())
    assert {e.kind for e in h.events} == {"roam", "disconnect", "reconnect"}


def _check_heatmap() -> None:
    def at(x_m: float, *rssi: int) -> sm.Point:
        readings = tuple(
            sm.Reading(f"02:00:00:00:00:{i:02x}", "Corp", r, 36, "5 GHz")
            for i, r in enumerate(rssi)
        )
        return sm.Point(x_m * 40.0, 40.0, 1.0, readings)

    a, b = at(0.0, -40, -70), at(10.0, -80)
    spec = hm.LayerSpec(hm.STRONGEST)
    grid = hm.compute_grid(800, 200, 40.0, [a, b], spec, 8.0)
    mid = grid.value_at(5.0 * 40.0, 40.0)
    assert mid is not None and abs(mid - -60.0) <= 3.0, mid  # a cell, so near the midpoint
    assert grid.value_at(790.0, 190.0) is None, "painted beyond the radius"
    only_first = hm.LayerSpec(hm.AP, key="02:00:00:00:00:01")
    assert hm.point_value(only_first, b) == sm.NOT_HEARD_DBM, "not heard must be a value"
    assert hm.point_value(hm.LayerSpec(hm.SECOND), a) == -70


def _check_survey_file() -> None:
    survey = syn.demo_survey()
    again = survey_file.loads(survey_file.dumps(survey))
    assert again == survey and again.plan.png == survey.plan.png
    with tempfile.TemporaryDirectory(prefix="wifi-selftest-") as d:
        path = Path(d) / "demo.wfsurvey"
        survey_file.save_survey(path, survey)
        assert survey_file.load_survey(path) == survey
        path.write_text("{", encoding="utf-8")
        try:
            survey_file.load_survey(path)
        except survey_file.SurveyFileError:
            pass
        else:
            raise AssertionError("a corrupt survey file was accepted")


def _check_window() -> str:
    """Build the main window (never shown), check the icon, and report the Qt style."""
    from . import ui

    app = ui.get_app()
    icon = ui.load_icon()
    assert not icon.isNull(), f"icon did not load from {ui.ICON_PATH.name}"
    assert not icon.pixmap(16, 16).isNull(), "icon has no 16 px image"
    win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
    try:
        assert not win.windowIcon().isNull(), "window icon is empty"
        assert win.tabs.count() == 4, win.tabs.count()
    finally:
        win.close()
    return f"style: {app.style().name()}"


CHECKS: list[tuple[str, Callable[[], str | None]]] = [
    ("structure layouts", _check_layouts),
    ("parse normal, hidden and hostile SSIDs", _check_parse_records),
    ("truncated and oversized buffers", _check_hostile_buffers),
    ("channel mapping", _check_channels),
    ("CSV export and formula neutralising", _check_export),
    ("roam, disconnect and reconnect detection", _check_monitor),
    ("demo data", _check_demo),
    ("heatmap interpolation, radius and not-heard values", _check_heatmap),
    ("survey file save, open and refusal of corrupt files", _check_survey_file),
    ("main window and icon", _check_window),
]


def run() -> tuple[bool, list[str]]:
    lines: list[str] = []
    ok = True
    for name, check in CHECKS:
        try:
            detail = check()
        except Exception as exc:  # a self-test must record any failure, not crash
            ok = False
            lines.append(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            lines.append(f"PASS {name}" + (f" ({detail})" if detail else ""))
    passed = sum(1 for x in lines if x.startswith("PASS"))
    lines.append(f"SELF-TEST {'PASS' if ok else 'FAIL'}: {passed}/{len(CHECKS)} checks")
    return ok, lines
