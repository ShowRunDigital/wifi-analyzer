"""The active survey on the Survey tab and in the report (#28). Offscreen; no real network: the
latency connector and the connection source are stubs. No test asserts a duration."""

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from qt_env import ensure_app
from test_survey_ui import FakePrompts, FakeScanner, wait_idle
from wifi_analyzer import analysis as an
from wifi_analyzer import export, report
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_file as sf
from wifi_analyzer import survey_latency as sl
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.monitor import ConnectionSample
from wifi_analyzer.survey_ui import SurveyTab
from wifi_analyzer.wlan_api import WlanError

APP = ensure_app()
HOST = "latency-target.example"
PORT = 48123
PRIVATE_SSID = "Private-Net-xyz"
BSSID = "02:00:00:00:00:00"  # the first radio FakeScanner.fresh() hears


def sample(connected=True, bssid=BSSID, ssid="Corp", rssi=-50, **kw):
    if not connected:
        return ConnectionSample(time=1_800_000_000.0, connected=False, note="x")
    return ConnectionSample(
        time=1_800_000_000.0,
        connected=True,
        ssid=ssid,
        bssid=bssid,
        rssi_dbm=rssi,
        quality=80,
        rx_kbps=866000,
        tx_kbps=720000,
        **kw,
    )


class Conn:
    """Scripted connection samples; the last one repeats. Records the thread of every call."""

    def __init__(self, *script):
        self.script = list(script) or [sample()]
        self.calls = []
        self.threads = []

    def __call__(self, x_m, y_m):
        self.calls.append((x_m, y_m))
        self.threads.append(threading.current_thread())
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


class Connector:
    def __init__(self, fail=False):
        self.calls = []
        self.threads = []
        self.fail = fail
        self.on_call = None

    def __call__(self, address, timeout):
        self.calls.append((address, timeout))
        self.threads.append(threading.current_thread())
        if self.on_call:
            self.on_call()
        if self.fail:
            raise ConnectionRefusedError("refused")

        class C:
            def close(self):
                pass

        return C()


class Case(unittest.TestCase):
    def make(self, conn=None, connector=None, survey=None, scanner=None):
        self.prompts = FakePrompts()
        self.scanner = scanner or FakeScanner()
        self.conn = conn
        self.connector = connector or Connector()
        tab = SurveyTab(
            self.scanner,
            prompts=self.prompts,
            survey=survey,
            conn_fn=conn,
            latency_connector=self.connector,
        )
        tab.resize(1000, 640)
        self.addCleanup(tab.shutdown)
        self.addCleanup(tab.deleteLater)
        return tab

    def latency_on(self, tab, host=HOST, port=PORT):
        tab.latency_box.setChecked(True)
        tab.latency_host.setText(host)
        tab.latency_port.setValue(port)


class MeasureTests(Case):
    def test_a_point_records_the_connection_at_start_and_end_off_the_ui_thread(self):
        conn = Conn(sample(rssi=-61), sample(rssi=-63))
        tab = self.make(conn)
        tab.start_measurement(400.0, 300.0)
        wait_idle(tab)
        (p,) = tab.survey.points
        self.assertIsNotNone(p.active)
        self.assertEqual((p.active.start.rssi_dbm, p.active.end.rssi_dbm), (-61, -63))
        self.assertEqual(p.active.start.rx_kbps, 866000)
        self.assertIsNone(p.active.latency)
        self.assertEqual(len(conn.calls), 2)
        self.assertNotIn(threading.main_thread(), conn.threads)

    def test_not_connected_is_recorded_as_such_and_never_as_a_value(self):
        tab = self.make(Conn(sample(connected=False)))
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        (p,) = tab.survey.points
        self.assertFalse(p.active.start.connected)
        self.assertIsNone(p.active.start.rssi_dbm)
        self.assertIn("Not connected", tab.message.text())
        self.assertFalse(hm.has_value(hm.LayerSpec(hm.CONNECTED), p))

    def test_a_roam_and_a_drop_during_the_point_are_recorded(self):
        tab = self.make(Conn(sample(), sample(bssid="02:00:00:00:00:09")))
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertTrue(tab.survey.points[0].active.roamed)
        self.assertIn("roamed", tab.message.text())
        tab = self.make(Conn(sample(), sample(connected=False)))
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertTrue(tab.survey.points[0].active.dropped)

    def test_a_connection_that_cannot_be_read_leaves_the_point_not_measured(self):
        for bad in (WlanError("no_adapter"), sample(bssid=None), sample(bssid="nope")):
            with self.subTest(str(bad)[:20]):
                tab = self.make(Conn(bad))
                tab.start_measurement(10.0, 10.0)
                wait_idle(tab)
                (p,) = tab.survey.points
                self.assertIsNone(p.active)
                self.assertIn("No connection data", tab.message.text())
                sf.loads(sf.dumps(tab.survey))  # and the file is still valid

    def test_without_a_connection_source_nothing_is_recorded_or_said(self):
        tab = self.make(None)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertIsNone(tab.survey.points[0].active)
        self.assertNotIn("connection data", tab.message.text())

    def test_the_flagged_point_says_so_in_the_message(self):
        # FakeScanner hears Corp at -50 (…:00) and -57 (…:01): connect to the weaker one
        tab = self.make(Conn(sample(bssid="02:00:00:00:00:01", rssi=-57)))
        tab.survey.set_sticky_gap(5.0)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertIn("Stayed on a weaker AP: 7 dB", tab.message.text())


class LatencyTests(Case):
    def test_off_by_default_and_nothing_is_connected_to(self):
        tab = self.make(Conn())
        self.assertFalse(tab.latency_box.isChecked())
        self.assertFalse(tab.latency_host.isEnabled())
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertEqual(self.connector.calls, [])
        self.assertIsNone(tab.survey.points[0].active.latency)

    def test_the_notice_says_it_opens_connections(self):
        tab = self.make(Conn())
        text = tab.latency_note.text()
        self.assertIn("Opens", text)
        self.assertIn("TCP connections", text)
        self.assertIn("never in the survey file", text)

    def test_on_it_connects_off_the_ui_thread_with_the_hard_timeout(self):
        tab = self.make(Conn())
        self.latency_on(tab)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertEqual(len(self.connector.calls), sl.ATTEMPTS)
        self.assertEqual(self.connector.calls[0], ((HOST, PORT), sl.TIMEOUT_S))
        self.assertNotIn(threading.main_thread(), self.connector.threads)
        lat = tab.survey.points[0].active.latency
        self.assertEqual((lat.attempts, lat.failed), (sl.ATTEMPTS, 0))
        self.assertIn("Latency: median", tab.message.text())

    def test_failures_are_recorded_as_failures(self):
        tab = self.make(Conn(), Connector(fail=True))
        self.latency_on(tab)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        lat = tab.survey.points[0].active.latency
        self.assertEqual((lat.failed, lat.median_ms), (sl.ATTEMPTS, None))
        self.assertIn("none of", tab.message.text())

    def test_partial_failure_is_visible_in_message_layer_and_readout(self):
        calls = []

        def flaky(address, timeout):
            calls.append(1)
            if len(calls) != 1:  # one success of five, at 10 ms
                raise ConnectionRefusedError("refused")

            class C:
                def close(self):
                    pass

            return C()

        tab = self.make(Conn(), flaky)
        self.latency_on(tab)
        tab.start_measurement(100.0, 100.0)
        wait_idle(tab)
        lat = tab.survey.points[0].active.latency
        self.assertEqual(lat.failed, sl.ATTEMPTS - 1)
        self.assertIsNotNone(lat.median_ms)
        self.assertIn("4 of 5 failed", tab.message.text())
        tab.set_layer(hm.LATENCY)
        tab.view.refresh_now()
        value = tab.view.values[0]
        self.assertEqual(hm.band_index(tab.current_spec(), value), hm.N_BANDS - 1)
        self.assertIn("failures", tab.view.value_text_at(100.0, 100.0))
        self.assertIn("any connect failed", tab.active_hint.text())
        self.assertIn("any connect failed", hm.band_labels(tab.current_spec())[-1])

    def test_an_estimated_signal_is_marked(self):
        tab = self.make(Conn(sample(rssi=-61, rssi_estimated=True)))
        tab.start_measurement(100.0, 100.0)
        wait_idle(tab)
        self.assertIn("estimated", tab.message.text())
        tab.set_layer(hm.CONNECTED)
        self.assertIn("1 point uses a signal Windows estimated", tab.active_hint.text())
        tab.set_layer(hm.STRONGEST)
        self.assertNotIn("estimated", tab.active_hint.text())

    def test_an_unusable_target_stops_before_anything_starts_and_is_not_echoed(self):
        tab = self.make(Conn())
        tab.latency_box.setChecked(True)
        tab.latency_host.setText("bad host/secret-name")
        self.assertFalse(tab.start_measurement(10.0, 10.0))
        self.assertFalse(tab.is_measuring())
        self.assertEqual(self.scanner.calls, [])
        self.assertIn("cannot run", tab.message.text())
        self.assertNotIn("secret-name", tab.message.text())

    def test_cancelling_stops_between_connects_and_records_nothing(self):
        tab = self.make(Conn())
        self.latency_on(tab)
        self.connector.on_call = tab._stop.set
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertEqual(len(self.connector.calls), 1)
        self.assertEqual(tab.survey.points, [])
        self.assertIn("stopped", tab.message.text())

    def test_the_target_is_nowhere_it_could_leak(self):
        tab = self.make(Conn())
        self.latency_on(tab)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        seen = [tab.message.text(), tab.readout.text()]
        # the survey file, as saved by the program
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            path = Path(d) / "s.wfsurvey"
            self.assertTrue(tab.save(path))
            seen.append(path.read_text(encoding="utf-8"))
            csv = Path(d) / "p.csv"
            self.assertTrue(tab.export_csv(csv))
            seen.append(csv.read_text(encoding="utf-8-sig"))
        seen.append(json.dumps(sf.survey_to_doc(tab.survey)))
        seen.append(repr(tab.survey))
        seen.append(repr(tab.survey.points))
        for text in seen:
            self.assertNotIn(HOST, text)
            self.assertNotIn(str(PORT), text)
        # the target is read again at each measurement: it is in the widgets, nowhere else
        self.assertFalse(
            [k for k, v in vars(tab.survey).items() if HOST in repr(v) or str(PORT) in repr(v)]
        )

    def test_an_internal_error_never_quotes_the_target(self):
        def boom(address, timeout):
            raise RuntimeError(f"failed for {address}")

        tab = self.make(Conn(), boom)
        self.latency_on(tab)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        self.assertNotIn(HOST, tab.message.text())
        self.assertIn("RuntimeError", tab.message.text())
        self.assertEqual(tab.survey.points, [])


class LayerUiTests(Case):
    def test_layers_exist_and_blank_points_are_not_zero(self):
        tab = self.make(Conn(sample(rssi=-61)))
        tab.start_measurement(100.0, 100.0)
        wait_idle(tab)
        tab.survey.add_point(sm.Point(900.0, 100.0, 1.0, ()))  # no active data
        for kind in (hm.CONNECTED, hm.LATENCY, hm.STICKY):
            self.assertGreaterEqual(tab.layer_box.findData(kind), 0, kind)
            tab.set_layer(kind)
            tab.view.refresh_now()
            self.assertEqual(len(tab.view.values), 2)
            self.assertTrue(tab.active_hint.isVisibleTo(tab) or not tab.isVisible())
            tab.view.grab()  # paints rings, legend and map without raising
            tab.legend.grab()
        tab.set_layer(hm.CONNECTED)
        tab.view.refresh_now()
        self.assertEqual(tab.view.values[0], -61)
        self.assertTrue(tab.view.values[1] != tab.view.values[1])  # NaN: not measured
        self.assertEqual(
            hm.format_value(tab.current_spec(), tab.view.grid.value_at(100.0, 100.0)), "-61 dBm"
        )
        self.assertIsNone(tab.view.grid.value_at(900.0, 100.0))
        self.assertIn("no active measurement", tab.view.value_text_at(900.0, 100.0))

    def test_the_gap_spin_edits_the_survey_and_the_layer(self):
        tab = self.make(Conn())
        self.assertEqual(tab.gap_spin.value(), sm.STICKY_DEFAULT_GAP_DB)
        tab.gap_spin.setValue(15.5)
        self.assertEqual(tab.survey.sticky_gap_db, 15.5)
        self.assertEqual(tab.current_spec().gap_db, 15.5)
        self.assertTrue(tab.survey.dirty)

    def test_opening_a_file_shows_its_threshold_and_older_points_are_not_measured(self):
        s = syn.demo_survey()
        s.set_sticky_gap(14.0)
        doc = sf.survey_to_doc(s)
        for p in doc["points"]:
            p.pop("active")
        doc["sticky_gap_db"] = 14.0
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            path = Path(d) / "a.wfsurvey"
            path.write_text(json.dumps(doc), encoding="utf-8")
            tab = self.make(Conn())
            self.assertTrue(tab.open_survey_file(path))
        self.assertEqual(tab.gap_spin.value(), 14.0)
        tab.set_layer(hm.STICKY)
        tab.view.refresh_now()
        self.assertTrue(all(v != v for v in tab.view.values))
        self.assertIsNone(tab.view.grid.value_at(100.0, 100.0))


def active_survey():
    """Points on three radios of 'Corp' (one connected to a weaker one) and a connected network
    that no scan heard, so masking has to cover a name the inventory does not hold."""
    s = sm.blank_survey()
    rd = [
        sm.Reading("02:00:00:00:00:a1", "Corp", -75, 36, "5 GHz"),
        sm.Reading("02:00:00:00:01:b1", "Corp", -60, 100, "5 GHz"),
    ]
    link = sm.Link(1.0, True, "Corp", "02:00:00:00:00:a1", -75, rx_kbps=1, tx_kbps=1)
    s.add_point(sm.Point(100, 100, 1.0, tuple(rd), active=sm.Active(link, link)))
    other = sm.Link(1.0, True, PRIVATE_SSID, "02:00:00:00:77:77", -66)
    s.add_point(
        sm.Point(
            200,
            100,
            1.0,
            tuple(rd),
            active=sm.Active(other, other, sm.Latency(5, 1, 25.0, 60.0)),
        )
    )
    s.ap_names = {"02:00:00:00:00:a1": "Lobby AP"}
    return s


class ResultsAndReportTests(Case):
    def setUp(self):
        self.addCleanup(hm.set_ap_names, {})

    def pdf(self, survey, **options):
        a = an.analyse(survey)
        cap = []
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            report.write_pdf(
                Path(d) / "r.pdf",
                a,
                report.ReportOptions(now=1_800_000_000.0, **options),
                capture=cap,
            )
        return a, cap

    def test_the_analysis_keeps_active_apart_from_the_verdict(self):
        s = active_survey()
        plain = sm.blank_survey()
        for p in s.points:
            plain.add_point(replace(p, active=None))
        a, b = an.analyse(s), an.analyse(plain)
        self.assertEqual((a.passed, a.checks, a.findings), (b.passed, b.checks, b.findings))
        self.assertTrue(a.active.has_data)
        self.assertFalse(b.active.has_data)

    def test_the_token_notices_a_changed_threshold(self):
        s = active_survey()
        before = an.survey_token(s)
        s.set_sticky_gap(20)
        self.assertNotEqual(an.survey_token(s), before)

    def test_report_has_a_separate_active_section(self):
        _, cap = self.pdf(active_survey())
        text = "\n".join(cap)
        heading = "Active measurements (separate from the requirement results)"
        self.assertIn(heading, cap)
        self.assertLess(cap.index("Findings"), cap.index(heading))
        self.assertIn("not part of the requirement verdict", text)
        self.assertIn("Lobby AP (02:00:00:00:00:a1)", text)
        self.assertIn("(this project's choice, not a standard)", text)
        self.assertIn("Some connects failed at: 2.", text)
        self.assertIn("same band", text)

    def test_masking_covers_every_name_and_address_of_the_active_section(self):
        _, cap = self.pdf(active_survey(), mask=True)
        text = "\n".join(cap)
        start = cap.index("Active measurements (separate from the requirement results)")
        active = "\n".join(cap[start : start + 40])
        self.assertIn("xx:xx:xx:xx:xx:xx", active)
        for secret in (PRIVATE_SSID, "02:00:00:00:00:a1", "02:00:00:00:01:b1", "Lobby AP"):
            self.assertNotIn(secret, text, secret)
        self.assertNotIn("02:00:00:00:77:77", text)

    def test_the_report_never_holds_a_target(self):
        tab = self.make(Conn())
        self.latency_on(tab)
        tab.start_measurement(10.0, 10.0)
        wait_idle(tab)
        _, cap = self.pdf(tab.survey)
        self.assertNotIn(HOST, "\n".join(cap))
        self.assertNotIn(str(PORT), "\n".join(cap))

    def test_no_active_data_no_section(self):
        s = sm.blank_survey()
        s.add_point(sm.Point(100, 100, 1.0, active_survey().points[0].readings))
        _, cap = self.pdf(s)
        self.assertFalse([c for c in cap if c.startswith("Active measurements")])

    def test_the_results_page_has_its_own_tab_for_active_tests(self):
        tab = self.make(Conn(), survey=active_survey())
        tab.show_results()
        end = time.monotonic() + 60
        while tab.results.busy and time.monotonic() < end:
            tab.results.poll()
            APP.processEvents()
            time.sleep(0.005)
        r = tab.results
        text = r.active.toPlainText()
        self.assertIn("separate from the requirement results", text)
        self.assertIn("Lobby AP (02:00:00:00:00:a1)", text)
        self.assertNotIn("separate from the requirement", r.findings.toPlainText())
        tab.survey.set_sticky_gap(30.0)
        tab.results.survey_changed()
        self.assertFalse(r.is_current())

    def test_csv_columns_hold_the_active_data_and_never_a_target(self):
        tab = self.make(Conn(), survey=active_survey())
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            path = Path(d) / "p.csv"
            export.points_to_csv(path, tab.survey)
            head = path.read_text(encoding="utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(head, export.POINTS_HEADER)
        self.assertIn("weaker_ap_state", head)


class DemoTests(Case):
    def test_the_demo_source_and_connector_make_a_demo_measurement_without_a_network(self):
        src = syn.DemoSource()
        scanner = FakeScanner()
        scanner.results = []

        def scan(epoch, x_m, y_m):
            return syn.demo_scan_at(x_m, y_m, time.time() + 1)

        tab = SurveyTab(
            scan,
            prompts=FakePrompts(),
            survey=sm.Survey(syn.demo_survey().plan, syn.demo_survey().scale),
            conn_fn=src.connection_at,
            latency_connector=syn.demo_connector,
        )
        self.addCleanup(tab.shutdown)
        self.addCleanup(tab.deleteLater)
        self.latency_on(tab, "demo.example", 443)
        tab.start_measurement(5.0 * 40, 5.0 * 40)
        wait_idle(tab, 30)
        (p,) = tab.survey.points
        self.assertTrue(p.active.start.connected)
        self.assertEqual(p.active.latency.failed, 0)
        self.assertEqual(p.active.start.ssid, "Corp-Staff")

    def test_demo_report_section_is_there_and_masked(self):
        a = an.analyse(syn.demo_survey())
        self.assertIsNotNone(a.active)
        cap = []
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            report.write_pdf(Path(d) / "r.pdf", a, report.ReportOptions(mask=True), capture=cap)
        text = "\n".join(cap)
        self.assertIn("Active measurements (separate", text)
        self.assertNotIn("Corp-Staff", text)
        self.assertNotIn("02:00:5e:00:53", text)


if __name__ == "__main__":
    unittest.main()
