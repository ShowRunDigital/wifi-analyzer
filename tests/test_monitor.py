import unittest

from wifi_analyzer.monitor import (
    MIN_SCAN_INTERVAL_S,
    ConnectionSample,
    History,
    ScanGate,
)

A = "02:00:00:00:00:0a"
B = "02:00:00:00:00:0b"


def up(t, bssid=A, rssi=-60):
    return ConnectionSample(
        time=t, connected=True, ssid="Corp", bssid=bssid, rssi_dbm=rssi, quality=80, channel=36
    )


def down(t):
    return ConnectionSample(time=t, connected=False)


class HistoryTests(unittest.TestCase):
    def kinds(self, h, samples):
        out = []
        for s in samples:
            out.extend(e.kind for e in h.add(s))
        return out

    def test_steady_state_has_no_events(self):
        self.assertEqual(self.kinds(History(), [up(0), up(2), up(4)]), [])

    def test_first_sample_never_an_event(self):
        self.assertEqual(self.kinds(History(), [down(0)]), [])
        self.assertEqual(self.kinds(History(), [up(0)]), [])

    def test_roam(self):
        h = History()
        self.kinds(h, [up(0)])
        ev = h.add(up(2, bssid=B))
        self.assertEqual([e.kind for e in ev], ["roam"])
        self.assertIn(A, ev[0].detail)
        self.assertIn(B, ev[0].detail)

    def test_disconnect_then_reconnect_same_ap(self):
        h = History()
        kinds = self.kinds(h, [up(0), down(2), down(4), up(10)])
        self.assertEqual(kinds, ["disconnect", "reconnect"])
        self.assertIn("8 s", h.events[-1].detail)

    def test_reconnect_to_different_ap_is_one_event(self):
        h = History()
        kinds = self.kinds(h, [up(0), down(2), up(5, bssid=B)])
        self.assertEqual(kinds, ["disconnect", "reconnect"])
        self.assertIn("different AP", h.events[-1].detail)

    def test_start_disconnected_then_connect_is_reconnect_without_crash(self):
        h = History()
        self.assertEqual(self.kinds(h, [down(0), up(3)]), ["reconnect"])

    def test_missing_bssid_is_not_a_roam(self):
        h = History()
        self.kinds(h, [up(0)])
        s = ConnectionSample(time=2, connected=True, ssid="Corp", bssid=None)
        self.assertEqual(h.add(s), [])

    def test_rows_carry_event_text(self):
        h = History()
        self.kinds(h, [up(0), up(2, bssid=B)])
        rows = h.rows()
        self.assertEqual(rows[0][1], "")
        self.assertTrue(rows[1][1].startswith("roam"))

    def test_history_is_bounded(self):
        h = History(max_samples=5, max_events=2)
        for i in range(20):
            h.add(up(i * 2, bssid=A if i % 2 else B))
        self.assertEqual(len(h.samples), 5)
        self.assertEqual(len(h.events), 2)


class ScanGateTests(unittest.TestCase):
    def test_minimum_is_ten_seconds(self):
        self.assertGreaterEqual(MIN_SCAN_INTERVAL_S, 10)

    def test_gate(self):
        now = [100.0]
        g = ScanGate(clock=lambda: now[0])
        self.assertEqual(g.remaining(), 0)
        g.mark()
        now[0] = 104.0
        self.assertAlmostEqual(g.remaining(), MIN_SCAN_INTERVAL_S - 4)
        self.assertFalse(g.ready())
        now[0] = 110.5
        self.assertTrue(g.ready())
        self.assertEqual(g.remaining(), 0)

    def test_custom_interval_cannot_go_below_minimum(self):
        g = ScanGate(interval=1, clock=lambda: 0.0)
        g.mark()
        self.assertEqual(g.remaining(), MIN_SCAN_INTERVAL_S)


if __name__ == "__main__":
    unittest.main()
