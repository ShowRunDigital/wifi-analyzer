import unittest

from wifi_analyzer import chart, parse
from wifi_analyzer import synthetic as syn
from wifi_analyzer.monitor import ConnectionSample


def recs(*items):
    return parse.parse_bss_list(syn.build_bss_list(list(items))).records


def conn(t, rssi=-60, bssid="02:00:00:00:00:0a", connected=True):
    if not connected:
        return ConnectionSample(time=t, connected=False)
    return ConnectionSample(time=t, connected=True, bssid=bssid, rssi_dbm=rssi)


class ChannelChartTests(unittest.TestCase):
    def test_ticks(self):
        t24 = chart.axis_ticks("2.4 GHz")
        self.assertEqual([lbl for _, lbl in t24][:3], ["1", "2", "3"])
        self.assertEqual(dict((lbl, mhz) for mhz, lbl in t24)["6"], 2437)
        t5 = dict((lbl, mhz) for mhz, lbl in chart.axis_ticks("5 GHz"))
        self.assertEqual(t5["36"], 5180)
        t6 = dict((lbl, mhz) for mhz, lbl in chart.axis_ticks("6 GHz"))
        self.assertEqual(t6["1"], 5955)
        with self.assertRaises(ValueError):
            chart.axis_ticks("60 GHz")

    def test_shapes_only_for_requested_band(self):
        rs = recs(
            syn.SynthBss(ssid=b"a", freq_khz=2437000),
            syn.SynthBss(ssid=b"b", freq_khz=5180000),
            syn.SynthBss(ssid=b"c", freq_khz=0),
        )
        shapes = chart.channel_shapes(rs, "2.4 GHz", 600, 200)
        self.assertEqual([s.label for s in shapes], ["a"])

    def test_shape_geometry_stays_inside_canvas(self):
        rs = recs(
            syn.SynthBss(freq_khz=2412000, rssi=-30),
            syn.SynthBss(freq_khz=2484000, rssi=-100),
            syn.SynthBss(freq_khz=2437000, rssi=-200),
            syn.SynthBss(freq_khz=2437000, rssi=50),
        )
        for s in chart.channel_shapes(rs, "2.4 GHz", 600, 200):
            xs = s.points[0::2]
            ys = s.points[1::2]
            self.assertTrue(all(0 <= x <= 600 for x in xs), xs)
            self.assertTrue(all(0 <= y <= 200 for y in ys), ys)

    def test_strong_signal_is_taller(self):
        rs = recs(
            syn.SynthBss(ssid=b"s", freq_khz=2437000, rssi=-40),
            syn.SynthBss(ssid=b"w", freq_khz=2437000, rssi=-90),
        )
        s, w = chart.channel_shapes(rs, "2.4 GHz", 600, 200)
        self.assertLess(min(s.points[1::2]), min(w.points[1::2]))  # smaller y = taller

    def test_unknown_width_is_nominal_and_known_width_is_wider(self):
        rs = recs(
            syn.SynthBss(ssid=b"u", freq_khz=5180000),
            syn.SynthBss(ssid=b"k", freq_khz=5180000, ies=syn.ht_op_ie(36, 0b101)),
        )
        u, k = chart.channel_shapes(rs, "5 GHz", 800, 200)
        self.assertTrue(u.nominal)
        self.assertFalse(k.nominal)

        def width(shape):
            return max(shape.points[0::2]) - min(shape.points[0::2])

        self.assertGreater(width(k), width(u))


class SignalChartTests(unittest.TestCase):
    def test_segments_break_on_disconnect(self):
        samples = [conn(0), conn(2), conn(4, connected=False), conn(6), conn(8)]
        segs, roams = chart.signal_segments(samples, 300, 100, window_s=10, now=10)
        self.assertEqual([len(s) for s in segs], [2, 2])
        self.assertEqual(roams, [])

    def test_roam_marker_x_position(self):
        samples = [conn(0), conn(5), conn(6, bssid="02:00:00:00:00:0b")]
        _, roams = chart.signal_segments(samples, 100, 100, window_s=10, now=10)
        self.assertEqual(len(roams), 1)
        self.assertAlmostEqual(roams[0], 60.0)

    def test_old_samples_outside_window_dropped_and_coordinates_in_bounds(self):
        samples = [conn(t, rssi=-60 - (t % 50) * 5) for t in range(0, 200, 2)]
        samples.append(conn(200, rssi=-500))
        segs, _ = chart.signal_segments(samples, 300, 100, window_s=60, now=200)
        pts = [p for seg in segs for p in seg]
        self.assertTrue(pts)
        for x, y in pts:
            self.assertTrue(0 <= x <= 300 and 0 <= y <= 100, (x, y))
        self.assertEqual(len(pts), 31)

    def test_empty(self):
        self.assertEqual(chart.signal_segments([], 100, 100, 60, 0), ([], []))


if __name__ == "__main__":
    unittest.main()
