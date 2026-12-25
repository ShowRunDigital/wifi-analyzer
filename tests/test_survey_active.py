"""Active survey (#28): latency, the weaker-AP rule, layers, file, CSV. No Qt, no real network
beyond one loopback listener. No test asserts a duration: the clock and the connector are
injected."""

import json
import math
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from wifi_analyzer import export
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_active as sa
from wifi_analyzer import survey_file as sf
from wifi_analyzer import survey_latency as sl
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

SECRET_HOST = "latency-target.example"
SECRET_PORT = 48123


def link(connected=True, ssid="Corp", bssid="02:00:00:00:00:01", rssi=-60, **kw):
    if not connected:
        return sm.Link(time=100.0, connected=False)
    return sm.Link(time=100.0, connected=True, ssid=ssid, bssid=bssid, rssi_dbm=rssi, **kw)


def reading(bssid, rssi, ssid="Corp", channel=36):
    return sm.Reading(bssid, ssid, rssi, channel, "5 GHz")


def point(readings, start=None, end=None, latency=None, x=10.0, y=10.0):
    active = None
    if start is not None:
        active = sm.Active(start, end or start, latency)
    return sm.Point(x, y, 100.0, tuple(readings), active=active)


A, B, C = "02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03"


class FakeConnection:
    def __init__(self, fail=False):
        self.fail = fail
        self.closed = False
        self.sent = []

    def close(self):
        self.closed = True

    def send(self, data):  # a connector that was sent to would be a bug
        self.sent.append(data)


class Connector:
    """Scripted outcomes: a number is a duration in seconds, an exception is a failure."""

    def __init__(self, *script, clock=None):
        self.script = list(script)
        self.calls = []
        self.conns = []
        self.clock = clock

    def __call__(self, address, timeout):
        self.calls.append((address, timeout))
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        self.clock.t += step
        conn = FakeConnection()
        self.conns.append(conn)
        return conn


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def run(*script, **kw):
    clock = Clock()
    conn = Connector(*script, clock=clock)
    target = sl.parse_target(SECRET_HOST, SECRET_PORT)
    got = sl.run_latency(
        target, connector=conn, clock=clock, attempts=len(script), timeout=2.0, **kw
    )
    return got, conn


class LatencyTests(unittest.TestCase):
    def test_median_and_worst_of_successes(self):
        got, conn = run(0.010, 0.030, 0.020, 0.050, 0.040)
        self.assertEqual((got.attempts, got.failed), (5, 0))
        self.assertAlmostEqual(got.median_ms, 30.0)
        self.assertAlmostEqual(got.worst_ms, 50.0)
        self.assertTrue(all(c.closed for c in conn.conns))
        self.assertTrue(all(not c.sent for c in conn.conns), "nothing may be sent")

    def test_failures_are_counted_not_averaged(self):
        got, _ = run(0.010, TimeoutError(), 0.030, OSError("refused"), 0.020)
        self.assertEqual((got.attempts, got.failed), (5, 2))
        self.assertAlmostEqual(got.median_ms, 20.0)
        self.assertAlmostEqual(got.worst_ms, 30.0)

    def test_all_failed_has_no_numbers(self):
        got, _ = run(OSError(), OSError(), OSError())
        self.assertEqual((got.attempts, got.failed), (3, 3))
        self.assertIsNone(got.median_ms)
        self.assertIsNone(got.worst_ms)

    def test_a_connect_slower_than_the_timeout_is_a_failure(self):
        got, _ = run(0.010, 2.5)
        self.assertEqual(got.failed, 1)
        self.assertAlmostEqual(got.worst_ms, 10.0)

    def test_the_connector_gets_the_hard_timeout_and_the_target(self):
        _, conn = run(0.01, 0.02)
        self.assertEqual(conn.calls[0], ((SECRET_HOST, SECRET_PORT), 2.0))

    def test_stop_between_attempts_raises(self):
        stops = iter([False, True])
        clock = Clock()
        conn = Connector(0.01, 0.01, clock=clock)
        with self.assertRaises(sl.LatencyStopped):
            sl.run_latency(
                sl.parse_target("host.example", 80),
                connector=conn,
                clock=clock,
                attempts=2,
                should_stop=lambda: next(stops),
            )
        self.assertEqual(len(conn.calls), 1)

    def test_fixed_small_attempt_count_and_timeout(self):
        self.assertLessEqual(sl.ATTEMPTS, sm.MAX_LATENCY_ATTEMPTS)
        self.assertLessEqual(sl.TIMEOUT_S, 5.0)
        with self.assertRaises(ValueError):
            sl.run_latency(
                sl.parse_target("host.example", 80), attempts=sm.MAX_LATENCY_ATTEMPTS + 1
            )

    def test_target_validation_never_echoes_the_input(self):
        for host, port in (
            ("", 80),
            ("a b", 80),
            ("x" * 300, 80),
            ("host.example", 0),
            ("host.example", 70000),
            ("host.example", "80x"),
            ("ho/st.example", 80),
            ("user@host.example", True),
        ):
            with self.assertRaises(sl.TargetError) as cm:
                sl.parse_target(host, port)
            self.assertNotIn("host.example", str(cm.exception))

    def test_target_repr_hides_the_host(self):
        t = sl.parse_target(SECRET_HOST, SECRET_PORT)
        self.assertNotIn("latency-target", repr(t))
        self.assertNotIn(str(SECRET_PORT), repr(t))
        self.assertNotIn("latency-target", str(t))

    def test_a_real_loopback_listener_answers(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = srv.getsockname()[1]
        got_data = []
        stop = threading.Event()
        seen_all = threading.Event()

        def accept():
            while True:
                c, _ = srv.accept()
                if stop.is_set():
                    c.close()
                    return
                # blocks until the client closes: b"" means it closed without sending anything
                got_data.append(c.recv(10))
                c.close()
                if len(got_data) == 3:
                    seen_all.set()

        t = threading.Thread(target=accept, daemon=True)
        t.start()
        try:
            got = sl.run_latency(sl.parse_target("127.0.0.1", port), attempts=3)
            self.assertTrue(seen_all.wait(10), "the listener saw every connect")
        finally:
            stop.set()
            socket.create_connection(("127.0.0.1", port), timeout=5).close()  # wakes accept
            t.join(10)
            srv.close()
        self.assertFalse(t.is_alive())
        self.assertEqual((got.attempts, got.failed), (3, 0))
        self.assertIsNotNone(got.median_ms)
        self.assertEqual(got_data, [b"", b"", b""], "no payload may be sent")

    def test_a_closed_loopback_port_is_a_counted_failure(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        got = sl.run_latency(sl.parse_target("127.0.0.1", port), attempts=2, timeout=1.0)
        self.assertEqual(got.failed, 2)


class ActiveModelTests(unittest.TestCase):
    def test_roamed_dropped_connected(self):
        a = sm.Active(link(bssid=A), link(bssid=B))
        self.assertTrue(a.roamed)
        self.assertFalse(a.dropped)
        self.assertTrue(a.connected)
        a = sm.Active(link(bssid=A), link(connected=False))
        self.assertTrue(a.dropped)
        self.assertFalse(a.roamed)
        self.assertFalse(a.connected)
        a = sm.Active(link(connected=False), link(connected=False))
        self.assertFalse(a.dropped or a.roamed or a.connected)
        a = sm.Active(link(bssid=A), link(bssid=A, rssi=-70))
        self.assertFalse(a.roamed or a.dropped)

    def test_sticky_gap_setter_validates(self):
        s = sm.blank_survey()
        s.set_sticky_gap(12)
        self.assertEqual(s.sticky_gap_db, 12.0)
        for bad in (0, 41, float("nan"), True, "10"):
            with self.assertRaises(ValueError):
                s.set_sticky_gap(bad)


class StickyTests(unittest.TestCase):
    def sticky(self, p, gap=10.0):
        return sa.sticky_at(p, gap)

    def test_flagged_when_a_stronger_same_ssid_radio_beats_it_by_the_threshold(self):
        p = point([reading(A, -75), reading(B, -62)], link(bssid=A, rssi=-75))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.FLAGGED)
        self.assertEqual(s.gap_db, 13)
        self.assertEqual((s.connected_dbm, s.best_dbm, s.best_bssid), (-75, -62, B))

    def test_exactly_at_the_threshold_is_flagged_and_below_is_not(self):
        p = point([reading(A, -70), reading(B, -60)], link(bssid=A, rssi=-70))
        self.assertEqual(self.sticky(p).state, sa.FLAGGED)
        p = point([reading(A, -69), reading(B, -60)], link(bssid=A, rssi=-69))
        self.assertEqual(self.sticky(p).state, sa.OK)

    def test_threshold_is_editable(self):
        p = point([reading(A, -69), reading(B, -60)], link(bssid=A, rssi=-69))
        self.assertEqual(self.sticky(p, 8).state, sa.FLAGGED)
        self.assertEqual(self.sticky(p, 12).state, sa.OK)

    def test_other_band_radios_are_never_compared_but_are_noted(self):
        b24 = sm.Reading(B, "Corp", -45, 6, "2.4 GHz")
        p = point([reading(A, -75), b24], link(bssid=A, rssi=-75))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.OK, "2.4 GHz is normally stronger: not a sticky client")
        self.assertEqual(s.gap_db, 0)
        self.assertEqual(s.other_band_dbm, -45)
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.STICKY), p), 0)
        # a same-band radio still flags, even with a stronger other-band one around
        p = point([reading(A, -75), b24, reading(C, -60)], link(bssid=A, rssi=-75))
        s = self.sticky(p)
        self.assertEqual((s.state, s.best_bssid, s.gap_db), (sa.FLAGGED, C, 15))

    def test_unknown_band_of_the_connected_radio_is_uncertain(self):
        unk = sm.Reading(A, "Corp", -75, None, "unknown")
        p = point([unk, reading(B, -60)], link(bssid=A, rssi=-75))
        self.assertEqual(self.sticky(p).state, sa.UNCERTAIN)

    def test_an_estimated_connection_signal_never_decides_a_flag(self):
        # the link says -90 (estimated); the scan heard the connected radio at -65
        p = point(
            [reading(A, -65), reading(B, -60)],
            link(bssid=A, rssi=-90, rssi_estimated=True),
        )
        s = self.sticky(p)
        self.assertEqual((s.state, s.connected_dbm), (sa.OK, -65))
        # and a connected radio that was not heard is never judged on the estimate
        p = point([reading(B, -40)], link(bssid=A, rssi=-90, rssi_estimated=True))
        self.assertEqual(self.sticky(p).state, sa.UNCERTAIN)

    def test_other_ssids_never_count(self):
        p = point([reading(A, -75), reading(B, -50, ssid="Guest")], link(bssid=A, rssi=-75))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.OK)
        self.assertEqual(s.gap_db, 0)

    def test_connected_ap_not_heard_is_never_flagged(self):
        # the connection query says -80, but that is another source and time: do not flag
        p = point([reading(B, -50)], link(bssid=A, rssi=-80))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.UNCERTAIN)
        self.assertIsNone(s.gap_db)
        self.assertIn("not heard", s.reason)
        self.assertIn("different source", s.reason)

    def test_connected_ap_not_heard_and_signal_unknown(self):
        p = point([reading(B, -50)], link(bssid=A, rssi=None))
        self.assertEqual(self.sticky(p).state, sa.UNCERTAIN)

    def test_uses_the_scan_value_not_the_connection_value(self):
        # the connection query says -90 (stale), the same scan heard it at -65: compare -65
        p = point([reading(A, -65), reading(B, -60)], link(bssid=A, rssi=-90))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.OK)
        self.assertEqual(s.connected_dbm, -65)

    def test_roamed_or_dropped_points_are_uncertain(self):
        rs = [reading(A, -80), reading(B, -50)]
        p = point(rs, link(bssid=A, rssi=-80), link(bssid=B, rssi=-50))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.UNCERTAIN)
        self.assertIn("roamed", s.reason)
        p = point(rs, link(bssid=A, rssi=-80), link(connected=False))
        s = self.sticky(p)
        self.assertEqual(s.state, sa.UNCERTAIN)
        self.assertIn("dropped", s.reason)

    def test_not_connected_and_not_measured(self):
        rs = [reading(A, -80)]
        s = self.sticky(point(rs, link(connected=False)))
        self.assertEqual(s.state, sa.NOT_CONNECTED)
        self.assertIsNone(s.gap_db)
        s = self.sticky(point(rs))
        self.assertEqual(s.state, sa.NONE)

    def test_hidden_or_missing_network_name_is_uncertain(self):
        p = point([reading(A, -80, ssid="")], link(ssid="", bssid=A, rssi=-80))
        self.assertEqual(self.sticky(p).state, sa.UNCERTAIN)

    def test_duplicate_readings_use_the_strongest_per_bssid(self):
        p = point([reading(A, -80), reading(A, -70), reading(B, -64)], link(bssid=A, rssi=-70))
        s = self.sticky(p)
        self.assertEqual(s.connected_dbm, -70)
        self.assertEqual(s.state, sa.OK)


class LayerTests(unittest.TestCase):
    def pts(self):
        ok = point([reading(A, -60)], link(rssi=-61), x=10, y=10)
        dropped = point([reading(A, -60)], link(), link(connected=False), x=50, y=10)
        nodata = point([reading(A, -60)], x=90, y=10)
        notconn = point([reading(A, -60)], link(connected=False), x=130, y=10)
        return ok, dropped, nodata, notconn

    def test_connected_value_is_the_connection_signal_and_missing_is_nan(self):
        ok, dropped, nodata, notconn = self.pts()
        spec = hm.LayerSpec(hm.CONNECTED)
        self.assertEqual(hm.point_value(spec, ok), -61)
        for p in (dropped, nodata, notconn):
            self.assertTrue(math.isnan(hm.point_value(spec, p)), "unmeasured is not a number")
            self.assertFalse(hm.has_value(spec, p))
        self.assertTrue(hm.has_value(spec, ok))

    def test_connected_value_is_the_weaker_when_it_roamed(self):
        p = point([], link(bssid=A, rssi=-60), link(bssid=B, rssi=-72))
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.CONNECTED), p), -72)

    def test_connected_never_uses_the_not_heard_stand_in(self):
        spec = hm.LayerSpec(hm.CONNECTED)
        self.assertEqual(hm.format_value(spec, -105.0), "-105 dBm")
        self.assertTrue(hm.failing(spec, -75.0))

    def test_latency_values(self):
        spec = hm.LayerSpec(hm.LATENCY)
        fine = point([], link(), latency=sm.Latency(5, 0, 12.0, 20.0))
        part = point([], link(), latency=sm.Latency(5, 2, 40.0, 90.0))
        dead = point([], link(), latency=sm.Latency(5, 5, None, None))
        none = point([], link())
        self.assertEqual(hm.point_value(spec, fine), 12.0)
        # any failed connect puts the point in the degraded class, whatever its median
        self.assertEqual(hm.point_value(spec, part), hm.LATENCY_DEGRADED_MS)
        self.assertEqual(hm.point_value(spec, dead), hm.LATENCY_DEGRADED_MS)
        self.assertTrue(math.isnan(hm.point_value(spec, none)))
        self.assertIn("failures", hm.format_value(spec, hm.LATENCY_DEGRADED_MS))
        self.assertEqual(hm.format_value(spec, 12.0), "12 ms")
        self.assertEqual(hm.band_index(spec, hm.point_value(spec, part)), hm.N_BANDS - 1)
        self.assertEqual(hm.band_index(spec, hm.point_value(spec, fine)), 0)
        self.assertFalse(hm.higher_is_better(spec))
        self.assertEqual(hm.worse(spec, 10.0, 80.0), 80.0)

    def test_a_real_slow_median_is_a_number_not_a_failure(self):
        spec = hm.LayerSpec(hm.LATENCY)
        slow = point([], link(), latency=sm.Latency(5, 0, 6000.0, 7000.0))
        self.assertEqual(hm.point_value(spec, slow), 6000.0)
        self.assertEqual(hm.format_value(spec, 6000.0), "6000 ms")
        self.assertLess(6000.0, hm.LATENCY_DEGRADED_MS)
        self.assertLessEqual(sm.MAX_LATENCY_MS, 10_000.0)
        self.assertGreater(hm.LATENCY_DEGRADED_MS, sm.MAX_LATENCY_MS)

    def test_failures_win_in_a_cell_and_in_the_blend(self):
        spec = hm.LayerSpec(hm.LATENCY)
        good = point([], link(), latency=sm.Latency(5, 0, 10.0, 12.0), x=10, y=10)
        part = point([], link(), latency=sm.Latency(5, 4, 10.0, 11.0), x=10.4, y=10)
        grid = hm.compute_grid(200, 40, 10.0, [good, part], spec, 3.0)
        self.assertEqual(grid.value_at(10, 10), hm.LATENCY_DEGRADED_MS)
        far = point([], link(), latency=sm.Latency(5, 0, 10.0, 12.0), x=30, y=10)
        grid = hm.compute_grid(200, 40, 10.0, [part, far], spec, 20.0)
        between = grid.value_at(20, 10)
        self.assertGreater(between, sm.MAX_LATENCY_MS, "a blend never reads as a real time")
        self.assertIn("failures", hm.format_value(spec, between))

    def test_sticky_layer_values(self):
        spec = hm.LayerSpec(hm.STICKY, gap_db=10.0)
        flagged = point([reading(A, -75), reading(B, -62)], link(bssid=A, rssi=-75))
        fine = point([reading(A, -61), reading(B, -62)], link(bssid=A, rssi=-61))
        unsure = point([reading(B, -62)], link(bssid=A, rssi=-80))
        self.assertEqual(hm.point_value(spec, flagged), 13)
        self.assertEqual(hm.point_value(spec, fine), 0)
        self.assertTrue(math.isnan(hm.point_value(spec, unsure)))
        self.assertTrue(hm.failing(spec, 13.0))
        self.assertFalse(hm.failing(spec, 9.0))
        self.assertFalse(hm.higher_is_better(spec))

    def test_unmeasured_points_paint_nothing_and_do_not_drag_a_value(self):
        ok, dropped, nodata, notconn = self.pts()
        spec = hm.LayerSpec(hm.CONNECTED)
        grid = hm.compute_grid(200, 40, 10.0, [ok, dropped, nodata, notconn], spec, 3.0)
        self.assertEqual(grid.value_at(10, 10), -61)
        for x in (50, 90, 130):
            self.assertIsNone(grid.value_at(x, 10), "no value where nothing was measured")
        grid_only = hm.compute_grid(200, 40, 10.0, [ok], spec, 3.0)
        self.assertEqual(grid.values, grid_only.values)

    def test_a_cell_never_shows_a_place_better_than_measured(self):
        a = point([], link(rssi=-55), x=10, y=10)
        b = point([], link(rssi=-80), x=10.4, y=10)
        grid = hm.compute_grid(200, 40, 10.0, [a, b], hm.LayerSpec(hm.CONNECTED), 3.0)
        self.assertEqual(grid.value_at(10, 10), -80)
        lat_a = point([], link(), latency=sm.Latency(5, 0, 10.0, 12.0), x=10, y=10)
        lat_b = point([], link(), latency=sm.Latency(5, 0, 90.0, 99.0), x=10.4, y=10)
        grid = hm.compute_grid(200, 40, 10.0, [lat_a, lat_b], hm.LayerSpec(hm.LATENCY), 3.0)
        self.assertEqual(grid.value_at(10, 10), 90.0)

    def test_every_layer_has_info_and_bands(self):
        for kind in (hm.CONNECTED, hm.LATENCY, hm.STICKY):
            spec = hm.LayerSpec(kind, level_dbm=-67, gap_db=10.0)
            self.assertIn(kind, hm.LAYERS)
            self.assertEqual(len(hm.band_labels(spec)), hm.N_BANDS)
            self.assertEqual(len(hm.band_edges(spec)), hm.N_BANDS - 1)
            self.assertTrue(hm.cell_rule(spec))
            self.assertTrue(hm.format_value(spec, None))

    def test_sticky_bands_follow_the_threshold(self):
        spec = hm.LayerSpec(hm.STICKY, gap_db=12.0)
        self.assertEqual(hm.band_edges(spec), [6.0, 12.0, 24.0])
        self.assertFalse(hm.band_failing(spec, 1))
        self.assertTrue(hm.band_failing(spec, 2))


class SummaryTests(unittest.TestCase):
    def survey(self):
        s = sm.blank_survey()
        s.add_point(
            point(
                [reading(A, -75), reading(B, -62)],
                link(bssid=A, rssi=-75),
                latency=sm.Latency(5, 1, 30.0, 80.0),
                x=40,
                y=40,
            )
        )
        s.add_point(
            point(
                [reading(A, -60)],
                link(bssid=A, rssi=-60),
                latency=sm.Latency(5, 0, 10.0, 12.0),
                x=80,
                y=40,
            )
        )
        s.add_point(point([reading(A, -60)], link(bssid=A), link(bssid=B), x=120, y=40))
        s.add_point(point([reading(A, -60)], link(), link(connected=False), x=160, y=40))
        s.add_point(point([reading(A, -60)], link(connected=False), x=200, y=40))
        s.add_point(point([reading(A, -60)], x=240, y=40))
        return s

    def test_counts(self):
        sm_ = sa.summarize(self.survey())
        self.assertEqual(sm_.points, 6)
        self.assertEqual(sm_.measured, 5)
        self.assertEqual(sm_.unmeasured, (6,))
        self.assertEqual(sm_.not_connected, (5,))
        self.assertEqual(sm_.dropped, (4,))
        self.assertEqual(sm_.roamed, (3,))
        self.assertEqual([p.number for p in sm_.sticky], [1])
        self.assertEqual(sm_.sticky_uncertain, (3, 4))
        self.assertEqual(sm_.latency_points, 2)
        self.assertEqual(sm_.latency_partial, (1,))
        self.assertEqual(sm_.latency_dead, ())

    def test_other_band_and_estimated_points_are_listed(self):
        s = sm.blank_survey()
        b24 = sm.Reading(B, "Corp", -45, 6, "2.4 GHz")
        s.add_point(point([reading(A, -75), b24], link(bssid=A, rssi=-75), x=40, y=40))
        s.add_point(point([reading(A, -60)], link(bssid=A, rssi=-60, rssi_estimated=True)))
        out = sa.summarize(s)
        self.assertEqual(out.other_band, (1,))
        self.assertEqual(out.connected_estimated, (2,))
        text = "\n".join(sa.describe(out, str, str))
        self.assertIn("another band", text)
        self.assertIn("Estimated by Windows from the link quality, not measured, at: 2.", text)
        self.assertIn("same band", text)

    def test_no_active_data_has_no_findings(self):
        s = sm.blank_survey()
        s.add_point(point([reading(A, -60)]))
        out = sa.summarize(s)
        self.assertEqual(out.measured, 0)
        self.assertFalse(out.has_data)
        self.assertEqual(out.sections, ())

    def test_text_is_masked_by_the_callers_functions(self):
        out = sa.summarize(self.survey())
        plain = "\n".join(sa.describe(out, lambda x: x, lambda x: x))
        self.assertIn(A, plain)
        self.assertIn("Corp", plain)
        masked = "\n".join(sa.describe(out, lambda _x: "SSID 1", lambda _x: "xx:xx"))
        self.assertNotIn(A, masked)
        self.assertNotIn(B, masked)
        self.assertNotIn("Corp", masked)
        self.assertIn("SSID 1", masked)

    def test_text_says_it_is_separate_and_states_the_rule(self):
        text = "\n".join(sa.describe(sa.summarize(self.survey()), str, str))
        self.assertIn("not part of the requirement", text)
        self.assertIn("10 dB", text)
        self.assertIn("project", text)

    def test_connected_networks_are_listed_with_their_point_counts_and_masked(self):
        out = sa.summarize(self.survey())
        self.assertEqual(out.networks, (("Corp", 4),))
        plain = "\n".join(sa.describe(out, lambda x: x, lambda x: x))
        self.assertIn("Connected to: Corp (4 points).", plain)
        masked = "\n".join(sa.describe(out, lambda _x: "SSID 1", lambda _x: "xx"))
        self.assertIn("Connected to: SSID 1 (4 points).", masked)

    def test_ssids_listed_for_masking(self):
        out = sa.summarize(self.survey())
        self.assertIn("Corp", out.ssids)

    def test_a_threshold_change_changes_the_flags(self):
        s = self.survey()
        s.set_sticky_gap(20)
        self.assertEqual(sa.summarize(s).sticky, ())


class FileTests(unittest.TestCase):
    def survey(self):
        s = sm.blank_survey()
        s.add_point(
            point(
                [reading(A, -75), reading(B, -62)],
                link(bssid=A, rssi=-75, rx_kbps=866000, tx_kbps=720000, rssi_estimated=True),
                link(bssid=B, rssi=-62),
                sm.Latency(5, 1, 30.5, 80.25),
                x=40,
                y=40,
            )
        )
        s.add_point(point([reading(A, -60)], link(connected=False), x=80, y=40))
        s.add_point(point([reading(A, -60)], x=120, y=40))
        s.set_sticky_gap(12.5)
        return s

    def test_round_trip(self):
        s = self.survey()
        text = sf.dumps(s)
        back = sf.loads(text)
        self.assertEqual(back.points, s.points)
        self.assertEqual(back.sticky_gap_db, 12.5)
        self.assertEqual(json.loads(text)["schema"], sf.SCHEMA)
        self.assertGreaterEqual(sf.SCHEMA, 5)

    def test_older_file_opens_with_not_measured_points(self):
        doc = json.loads(sf.dumps(self.survey()))
        doc["schema"] = 4
        del doc["sticky_gap_db"]
        for p in doc["points"]:
            p.pop("active", None)
        back = sf.loads(json.dumps(doc))
        self.assertTrue(all(p.active is None for p in back.points))
        self.assertEqual(back.sticky_gap_db, sm.STICKY_DEFAULT_GAP_DB)

    def test_older_schema_may_not_carry_new_fields(self):
        # each field is tested alone, so each guard must bite by itself
        base = json.loads(sf.dumps(self.survey()))
        base["schema"] = 4
        only_points = {k: v for k, v in base.items() if k != "sticky_gap_db"}
        only_root = json.loads(json.dumps(base))
        for p in only_root["points"]:
            p.pop("active", None)
        self.assertTrue(any("active" in p for p in only_points["points"]))
        self.assertIn("sticky_gap_db", only_root)
        for name, doc in (("a point's active data", only_points), ("sticky_gap_db", only_root)):
            with self.subTest(name), self.assertRaises(sf.SurveyFileError):
                sf.loads(json.dumps(doc))
        clean = json.loads(json.dumps(only_points))
        for p in clean["points"]:
            p.pop("active", None)
        sf.loads(json.dumps(clean))  # and with neither, schema 4 opens

    def test_newer_schema_refused(self):
        doc = json.loads(sf.dumps(self.survey()))
        doc["schema"] = sf.SCHEMA + 1
        with self.assertRaises(sf.SurveyFileError):
            sf.loads(json.dumps(doc))

    def test_the_file_never_holds_a_target(self):
        s = self.survey()
        sl.parse_target(SECRET_HOST, SECRET_PORT)  # created, never stored anywhere
        text = sf.dumps(s)
        for needle in (SECRET_HOST, str(SECRET_PORT), "host", "port", "target"):
            self.assertNotIn(needle, text.lower().replace("ssid", ""), needle)

    def mutate(self, fn):
        doc = json.loads(sf.dumps(self.survey()))
        fn(doc)
        with self.assertRaises(sf.SurveyFileError):
            sf.loads(json.dumps(doc))

    def test_strict_validation_of_active(self):

        def a(d):
            return d["points"][0]["active"]

        cases = {
            "unknown key": lambda d: a(d).update(extra=1),
            "missing start": lambda d: a(d).pop("start"),
            "active not an object": lambda d: d["points"][0].update(active=[]),
            "connected not a bool": lambda d: a(d)["start"].update(connected=1),
            "not connected with a bssid": lambda d: d["points"][1]["active"]["start"].update(
                bssid=A
            ),
            "not connected with a signal": lambda d: d["points"][1]["active"]["start"].update(
                rssi_dbm=-60
            ),
            "connected without a bssid": lambda d: a(d)["start"].update(bssid=None),
            "bad bssid": lambda d: a(d)["start"].update(bssid="nope"),
            "rssi out of range": lambda d: a(d)["start"].update(rssi_dbm=5),
            "rssi bool": lambda d: a(d)["start"].update(rssi_dbm=True),
            "negative rate": lambda d: a(d)["start"].update(rx_kbps=-1),
            "huge rate": lambda d: a(d)["start"].update(tx_kbps=10**12),
            "ssid too long": lambda d: a(d)["start"].update(ssid="x" * 65),
            "latency failed > attempts": lambda d: a(d)["latency"].update(failed=9),
            "latency attempts 0": lambda d: a(d)["latency"].update(attempts=0),
            "latency too many attempts": lambda d: a(d)["latency"].update(attempts=999),
            "latency median above the hard timeout": lambda d: a(d)["latency"].update(
                median_ms=10_001.0, worst_ms=10_001.0
            ),
            "latency nan": lambda d: a(d)["latency"].update(median_ms=float("nan")),
            "latency negative": lambda d: a(d)["latency"].update(median_ms=-1),
            "latency worst below median": lambda d: a(d)["latency"].update(worst_ms=1.0),
            "latency numbers with all failed": lambda d: a(d)["latency"].update(failed=5),
            "latency none with successes": lambda d: a(d)["latency"].update(median_ms=None),
            "latency extra key": lambda d: a(d)["latency"].update(host="x"),
            "gap out of range": lambda d: d.update(sticky_gap_db=0.5),
            "gap not a number": lambda d: d.update(sticky_gap_db="10"),
        }
        for name, fn in cases.items():
            with self.subTest(name):
                self.mutate(fn)

    def test_nan_in_the_text_is_refused_by_the_parser(self):
        text = sf.dumps(self.survey()).replace('"median_ms":30.5', '"median_ms":NaN')
        with self.assertRaises(sf.SurveyFileError):
            sf.loads(text)

    def test_save_and_load_a_file(self):
        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            path = Path(d) / "a.wfsurvey"
            sf.save_survey(path, self.survey())
            self.assertEqual(sf.load_survey(path).points, self.survey().points)


class CsvTests(unittest.TestCase):
    def rows(self, survey):
        import csv

        with tempfile.TemporaryDirectory(prefix="wifi28-") as d:
            path = Path(d) / "p.csv"
            export.points_to_csv(path, survey)
            with path.open(encoding="utf-8-sig", newline="") as fh:
                return list(csv.DictReader(fh))

    def test_columns_and_values(self):
        s = FileTests().survey()
        rows = self.rows(s)
        for col in (
            "active_measured",
            "link_connected",
            "link_ssid",
            "link_bssid",
            "link_rssi_dbm",
            "link_rx_rate_kbps_unit_unverified",
            "link_tx_rate_kbps_unit_unverified",
            "roamed",
            "dropped",
            "latency_attempts",
            "latency_failed",
            "latency_median_ms",
            "latency_worst_ms",
            "weaker_ap_state",
            "weaker_ap_gap_db",
        ):
            self.assertIn(col, export.POINTS_HEADER)
        first = rows[0]
        self.assertEqual(first["active_measured"], "yes")
        self.assertEqual(first["roamed"], "yes")
        self.assertEqual(first["latency_failed"], "1")
        self.assertEqual(first["latency_median_ms"], "30.5")
        notconn = [r for r in rows if r["point"] == "2"][0]
        self.assertEqual(notconn["link_connected"], "no")
        self.assertEqual(notconn["link_rssi_dbm"], "")
        none = [r for r in rows if r["point"] == "3"][0]
        self.assertEqual(none["active_measured"], "no")
        self.assertEqual(none["link_connected"], "")
        self.assertEqual(none["latency_median_ms"], "")

    def test_text_cells_are_formula_protected(self):
        s = sm.blank_survey()
        s.add_point(point([reading(A, -60, ssid="=x")], link(ssid="=cmd", bssid=A)))
        rows = self.rows(s)
        self.assertTrue(rows[0]["link_ssid"].startswith("'"))

    def test_the_csv_never_holds_a_target(self):
        rows = self.rows(FileTests().survey())
        self.assertNotIn(SECRET_HOST, json.dumps(rows))


class DemoTests(unittest.TestCase):
    def test_demo_has_active_data_with_every_state(self):
        s = syn.demo_survey()
        self.assertTrue(all(p.active is not None for p in s.points))
        out = sa.summarize(s)
        self.assertGreater(len(out.sticky), 0)
        self.assertGreater(out.latency_points, 0)
        self.assertGreater(len(out.sticky_uncertain) + len(out.roamed), 0)
        self.assertGreater(len(out.not_connected) + len(out.dropped), 0)

    def test_demo_round_trips(self):
        s = syn.demo_survey()
        self.assertEqual(sf.loads(sf.dumps(s)).points, s.points)

    def test_demo_after_walk_still_builds(self):
        self.assertTrue(syn.demo_survey_after().points)


class SelfTestTests(unittest.TestCase):
    def test_selftest_passes_and_covers_active(self):
        from wifi_analyzer import selftest

        ok, lines = selftest.run()
        self.assertTrue(ok, "\n".join(lines))
        self.assertTrue(any("active" in x.lower() and x.startswith("PASS") for x in lines))


if __name__ == "__main__":
    unittest.main()
