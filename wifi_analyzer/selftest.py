"""--self-test: exercise parsing, export, monitoring and the window on synthetic data.

The window check builds the main window without showing it. Everything else needs neither Qt
nor Windows."""

from __future__ import annotations

import csv
import dataclasses
import json
import math
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import (
    analysis,
    apnames,
    controller_capture,
    controller_client,
    controller_model,
    export,
    monitor,
    parse,
    predict,
    predict_runner,
    survey_active,
    survey_aps,
    survey_compare,
    survey_file,
    survey_latency,
)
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
            sm.Reading(f"02:00:00:00:{i:02x}:01", "Corp", r, 36, "5 GHz")
            for i, r in enumerate(rssi)
        )
        return sm.Point(x_m * 40.0, 40.0, 1.0, readings)

    a, b = at(0.0, -40, -70), at(10.0, -80)
    spec = hm.LayerSpec(hm.STRONGEST)
    grid = hm.compute_grid(800, 200, 40.0, [a, b], spec, 8.0)
    mid = grid.value_at(5.0 * 40.0, 40.0)
    assert mid is not None and abs(mid - -60.0) <= 3.0, mid  # a cell, so near the midpoint
    assert grid.value_at(790.0, 190.0) is None, "painted beyond the radius"
    only_first = hm.LayerSpec(hm.AP, key="02:00:00:00:01:01")
    assert hm.point_value(only_first, b) == sm.NOT_HEARD_DBM, "not heard must be a value"
    assert hm.point_value(hm.LayerSpec(hm.SECOND), a) == -70


def _check_active() -> str:
    """Latency against a stub connector (no network), the weaker-AP rule, and the file."""

    class Conn:
        def close(self) -> None:
            pass

    ticks = iter([0.0, 0.01, 1.0, 1.03, 2.0, 2.02])
    calls: list[object] = []

    def connect(address: tuple[str, int], timeout: float) -> Conn:
        calls.append((address, timeout))
        return Conn()

    target = survey_latency.parse_target("host.example", 443)
    lat = survey_latency.run_latency(
        target, connector=connect, clock=lambda: next(ticks), attempts=3
    )
    assert (lat.attempts, lat.failed) == (3, 0) and len(calls) == 3, lat
    assert lat.median_ms is not None and abs(lat.median_ms - 20.0) < 1e-6, lat
    assert "host.example" not in repr(target) and "443" not in repr(target)

    def rd(last: int, rssi: int) -> sm.Reading:
        return sm.Reading(f"02:00:00:00:00:{last:02x}", "Corp", rssi, 36, "5 GHz")

    link = sm.Link(1.0, True, "Corp", "02:00:00:00:00:01", -75)
    weak = sm.Point(0.0, 0.0, 1.0, (rd(1, -75), rd(2, -60)), active=sm.Active(link, link, lat))
    assert survey_active.sticky_at(weak, 10.0).state == survey_active.FLAGGED
    unheard = sm.Point(0.0, 0.0, 1.0, (rd(2, -60),), active=sm.Active(link, link))
    assert survey_active.sticky_at(unheard, 10.0).state == survey_active.UNCERTAIN, "no guessing"
    assert math.isnan(hm.point_value(hm.LayerSpec(hm.STICKY), unheard)), "unmeasured is not 0"

    survey = syn.demo_survey()
    assert any(p.active and p.active.latency for p in survey.points)
    text = survey_file.dumps(survey)
    assert "host.example" not in text and survey_file.loads(text) == survey
    out = survey_active.summarize(survey)
    assert out.sticky and out.latency_points, "the demo walk shows the active results"
    return f"{len(out.sticky)} demo points flagged"


def _check_survey_file() -> None:
    survey = syn.demo_survey()
    again = survey_file.loads(survey_file.dumps(survey))
    assert again == survey and again.plan.png == survey.plan.png
    with tempfile.TemporaryDirectory(prefix="wifi-selftest-") as d:
        path = Path(d) / "demo.wfsurvey"
        survey_file.save_survey(path, survey)
        assert survey_file.load_survey(path) == survey
        assert json.loads(path.read_text(encoding="utf-8"))["schema"] == survey_file.SCHEMA
        path.write_text("{", encoding="utf-8")
        try:
            survey_file.load_survey(path)
        except survey_file.SurveyFileError:
            pass
        else:
            raise AssertionError("a corrupt survey file was accepted")


def _check_requirements() -> None:
    """The task's examples: a weak point, a lone AP, a crowded channel, a 2.4 GHz channel 3."""
    req = sm.PRESETS[sm.PROFILE_VOICE]

    def survey_of(*readings: sm.Reading) -> sm.Survey:
        s = sm.Survey(sm.Plan(800, 400, None), sm.Scale(40.0, "m"), radius_m=8.0, requirement=req)
        s.points.append(sm.Point(200.0, 200.0, 1.0, readings))
        return s

    def rd(n: int, rssi: int, channel: int = 36, band: str = "5 GHz") -> sm.Reading:
        return sm.Reading(f"02:00:00:00:{n:02x}:01", "Corp", rssi, channel, band)

    weak = analysis.analyse(survey_of(rd(1, -80)))
    assert weak.checks[0].passed is False and weak.findings[0].points == (1,), weak.checks
    lone = analysis.analyse(survey_of(rd(1, -50)))
    assert lone.checks[0].passed and not lone.checks[1].passed, lone.checks
    crowd = analysis.analyse(survey_of(rd(1, -50), rd(2, -55), rd(3, -60)))
    assert not crowd.checks[2].passed, crowd.checks
    odd = analysis.analyse(survey_of(rd(1, -50, 3, "2.4 GHz")))
    assert any(f.kind == analysis.FINDING_BAND24 for f in odd.findings), odd.findings
    names = apnames.parse_names("bssid,name\n02-00-00-00-00-01,Lobby\n")
    assert names == {"02:00:00:00:00:01": "Lobby"}, names
    try:
        apnames.parse_names("not a bssid,x\n")
    except apnames.NamesFileError:
        pass
    else:
        raise AssertionError("a bad names file was accepted")


def _check_compare() -> None:
    """The difference maths and AP positions: identical walks are unchanged, a 10 dB gain is an
    improvement only within the common radius, a place walked once is not comparable, a
    different plan is refused, and an AP heard strongest at a corner is placed there, marked."""

    def walk(*pts: tuple[float, float, int]) -> sm.Survey:
        s = sm.Survey(sm.Plan(800, 400, None), sm.Scale(40.0, "m"), radius_m=4.0)
        for x_m, y_m, rssi in pts:
            reading = sm.Reading("02:00:00:00:01:01", "Corp", rssi, 36, "5 GHz")
            s.points.append(sm.Point(x_m * 40.0, y_m * 40.0, 1.0, (reading,)))
        return s

    req = sm.DEFAULT_REQUIREMENT

    def kind_at(cmp: survey_compare.Comparison, x_m: float, y_m: float) -> int:
        g = cmp.diffs[hm.STRONGEST]
        i = g.index_at(x_m * 40.0, y_m * 40.0)
        assert i is not None
        return g.classes[i]

    same = survey_compare.compare(walk((5, 5, -60)), walk((5, 5, -60)), req)
    assert kind_at(same, 5, 5) == survey_compare.C_SAME, "identical walks must be unchanged"
    better = survey_compare.compare(walk((5, 5, -70)), walk((5, 5, -60), (16, 5, -60)), req)
    assert kind_at(better, 5, 5) == survey_compare.C_BETTER, "a 10 dB gain is an improvement"
    assert kind_at(better, 10, 5) == survey_compare.C_UNMEASURED, "claimed beyond the radius"
    assert kind_at(better, 16, 5) == survey_compare.C_NOT_COMPARABLE, "one walk only"
    noise = survey_compare.compare(walk((5, 5, -70)), walk((5, 5, -67)), req)
    assert kind_at(noise, 5, 5) == survey_compare.C_SAME, "3 dB is noise, not improvement"
    assert survey_compare.alignment_problem(walk((5, 5, -60)), sm.blank_survey()) is not None
    corner = walk((0, 0, -45), (3, 0, -62), (0, 3, -63), (10, 8, -60))
    pos = survey_aps.positions(corner, analysis.build_inventory(corner))[0]
    assert pos.low and pos.x < 20 and pos.y < 20, pos  # near the corner, marked low confidence
    held = walk((0, 0, -45))
    held.set_ap_position("02:00:00:00:01:01", 80.0, 40.0)
    assert survey_file.loads(survey_file.dumps(held)).ap_positions == held.ap_positions


def _check_predict() -> str:
    """Planning maths on synthetic data: the formula by hand, a wall, wall geometry and the
    survey file's planning fields."""
    ap = sm.VirtualAp("A", 0.0, 0.0, parse.BAND_5, 20.0)

    def level(walls: list[sm.Wall]) -> float:
        s = sm.Survey(sm.Plan(400, 100, None), sm.Scale(10.0, sm.UNIT_M))
        s.virtual_aps, s.walls = [ap], walls
        inp = predict.input_from(s)
        assert inp is not None
        return predict.rx_dbm(inp, ap, 100.0, 0.0)  # 10 m away

    by_hand = 20.0 - (20 * math.log10(5200) + 20 * math.log10(10) - 28)
    assert abs(level([]) - by_hand) < 1e-9, "10 m at 5 GHz does not match the formula"
    wall = sm.Wall(50.0, -20.0, 50.0, 20.0, sm.MATERIAL_CUSTOM, 10.0)
    assert abs((level([]) - level([wall])) - 10.0) < 1e-9, "a 10 dB wall must cost 10 dB"
    aside = sm.Wall(50.0, 30.0, 50.0, 60.0, sm.MATERIAL_CUSTOM, 10.0)
    assert level([aside]) == level([]), "a wall that is not between must change nothing"
    assert predict.segments_intersect((0, 0), (10, 0), (10, 0), (10, 9)), "touching ends"
    assert not predict.segments_intersect((0, 0), (10, 0), (11, 0), (15, 0)), "collinear gap"
    demo = syn.demo_survey()
    again = survey_file.loads(survey_file.dumps(demo))
    assert again.walls == demo.walls and again.virtual_aps == demo.virtual_aps
    inp = predict.input_from(demo)
    assert inp is not None
    walk = predict.compare_walk(inp, tuple(demo.points))
    assert walk.summary is not None and walk.summary.n > 10, "the demo walk has no comparison"
    return f"{len(demo.walls)} walls, {len(demo.virtual_aps)} virtual APs, {walk.summary.n} points"


def _check_report() -> str:
    """Write a small PDF from the demo survey with a hostile network name and read it back."""
    import re

    from . import report, ui

    ui.get_app()
    base = syn.demo_survey()
    hostile = "<b>x</b>"
    points = list(base.points)
    extra = (sm.Reading("02:99:00:00:00:01", hostile, -60, 3, "2.4 GHz"),)
    points[0] = sm.Point(points[0].x, points[0].y, points[0].time, points[0].readings + extra)
    survey = sm.Survey(base.plan, base.scale, points, radius_m=base.radius_m)
    result = analysis.analyse(survey)
    survey.walls, survey.virtual_aps = list(base.walls), list(base.virtual_aps)
    survey.wall_losses, survey.exponent_n = dict(base.wall_losses), base.exponent_n
    inp = predict.input_from(survey)
    assert inp is not None
    forecast = predict_runner.PredictResult(
        predict_runner.PredictRunner.make_token(inp, tuple(survey.points), {}),
        predict.compute(inp),
        predict.compare_walk(inp, tuple(survey.points)),
    )
    assert result.passed is False and result.findings and len(result.inventory) >= 5
    drawn: list[str] = []
    with tempfile.TemporaryDirectory(prefix="wifi-selftest-") as d:
        path = Path(d) / "report.pdf"
        other = analysis.snapshot_of(syn.demo_survey_after())
        cmp = survey_compare.compare(analysis.snapshot_of(survey), other, result.requirement)
        pages = report.write_pdf(
            path,
            result,
            report.ReportOptions(now=1.8e9),
            capture=drawn,
            comparison=cmp,
            prediction=forecast,
        )
        data = path.read_bytes()
        assert [p.name for p in Path(d).iterdir()] == ["report.pdf"]
    assert data.startswith(b"%PDF-"), data[:8]
    found = len(re.findall(rb"/Type\s*/Page(?![s\w])", data))
    assert found == pages >= 4, (found, pages)
    assert hostile in drawn, "the network name was not drawn as plain text"
    assert "Comparison with another walk" in drawn, "the comparison is not in the report"
    assert "Estimated access point positions" in drawn, "the AP positions are not in the report"
    assert "Predicted coverage (planning)" in drawn, "the prediction is not in the report"
    assert predict.BANNER.upper() + "." in drawn, "the prediction is not marked as one"
    return f"{pages} pages, {len(data) // 1024} KB"


def _check_controller() -> str:
    """Controller data on synthetic input: tolerant parsing, exact matching, capture
    sanitising, and a client that can only GET and cannot skip certificate checks."""
    import json
    import ssl

    docs = syn.demo_controller_docs()
    snap = controller_model.parse_all(docs)
    assert len(snap.radios) >= 7 and all(r.ap_name for r in snap.radios), snap
    junk = {n: [None, 5, "x", {"a": [1]}] for n in controller_model.LIST_NAMES}
    assert controller_model.parse_all(junk).radios == (), "junk produced radios"
    scan = syn.DemoSource().scan().records
    heard = controller_model.match_scan(snap.radios, scan)
    assert 0 < len(heard) < len(snap.radios), heard
    near_miss = dataclasses.replace(scan[0], bssid="02:00:5e:00:53:ff")
    assert controller_model.match_scan(snap.radios, [near_miss]) == {}, "a near match was used"
    blob = json.dumps(controller_capture.sanitise(docs))
    for secret in ("AP-Lobby", "Corp-Staff", "192.0.2.21", "00:00:5e:00:53:a0"):
        assert secret not in blob, secret
    with tempfile.TemporaryDirectory(prefix="wifi-selftest-") as d:
        path = Path(d) / "capture.json"
        controller_capture.save_capture(path, docs)
        back = controller_model.parse_all(controller_capture.load_capture(path))
        assert len(back.radios) == len(snap.radios), "the capture did not read back"
    ctx = controller_client.make_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert controller_client._GetRequest("https://host.example/x").get_method() == "GET"
    assert controller_client.clamp_auto_refresh(1) == controller_client.MIN_AUTO_REFRESH_S
    secret = controller_client.Secret("synthetic-password")
    assert "synthetic-password" not in repr(secret) + str(secret)
    return f"{len(snap.radios)} radios, {len(heard)} heard"


def _check_window() -> str:
    """Build the main window (never shown), check the icon, and report the Qt style."""
    from . import theme, ui

    app = ui.get_app()
    icon = ui.load_icon()
    assert not icon.isNull(), f"icon did not load from {ui.ICON_PATH.name}"
    assert not icon.pixmap(16, 16).isNull(), "icon has no 16 px image"
    win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
    try:
        assert not win.windowIcon().isNull(), "window icon is empty"
        assert win.tabs.count() == 5, win.tabs.count()
        assert [b.text() for b in win.menu.buttons] == [
            win.tabs.tabText(i) for i in range(win.tabs.count())
        ], "the side menu and the pages disagree"
    finally:
        win.close()
    return f"style: {theme.style_name(app)}"


CHECKS: list[tuple[str, Callable[[], str | None]]] = [
    ("structure layouts", _check_layouts),
    ("parse normal, hidden and hostile SSIDs", _check_parse_records),
    ("truncated and oversized buffers", _check_hostile_buffers),
    ("channel mapping", _check_channels),
    ("CSV export and formula neutralising", _check_export),
    ("roam, disconnect and reconnect detection", _check_monitor),
    ("demo data", _check_demo),
    ("heatmap interpolation, radius and not-heard values", _check_heatmap),
    ("active survey: latency stub, weaker-AP rule, file", _check_active),
    ("survey file save, open and refusal of corrupt files", _check_survey_file),
    ("requirements, findings and names file", _check_requirements),
    ("walk comparison and AP positions", _check_compare),
    ("planning prediction, walls and virtual APs", _check_predict),
    ("controller data, matching, capture and GET-only client", _check_controller),
    ("PDF report written and read back", _check_report),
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
