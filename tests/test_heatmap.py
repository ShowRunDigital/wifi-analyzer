"""Heatmap engine: layers, interpolation radius, not-heard values, speed. No Qt."""

import math
import random
import time
import unittest

from wifi_analyzer import heatmap as hm
from wifi_analyzer.survey_model import NOT_HEARD_DBM, Point, Reading

PX_PER_M = 40.0


def rd(bssid, rssi, ssid="Corp", channel=36, band="5 GHz"):
    return Reading(bssid=bssid, ssid=ssid, rssi_dbm=rssi, channel=channel, band=band)


def pt(x_m, y_m, *readings):
    return Point(x=x_m * PX_PER_M, y=y_m * PX_PER_M, time=1.0, readings=tuple(readings))


A = "02:00:00:00:00:0a"
B = "02:00:00:00:00:0b"
C = "02:00:00:00:00:0c"


class InterpolationTests(unittest.TestCase):
    def test_midpoint_of_minus_40_and_minus_80_is_minus_60(self):
        samples = [(0.0, 0.0, -40.0), (400.0, 0.0, -80.0)]  # 10 m apart at 40 px/m
        got = hm.idw(200.0, 0.0, samples, radius_px=8 * PX_PER_M)
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got[0], -60.0, places=9)
        self.assertAlmostEqual(got[1], 200.0)  # distance to the nearest sample, px

    def test_value_at_a_sample_is_the_measured_value(self):
        samples = [(0.0, 0.0, -40.0), (400.0, 0.0, -80.0)]
        self.assertEqual(hm.idw(0.0, 0.0, samples, 320.0)[0], -40.0)

    def test_nothing_beyond_the_radius(self):
        samples = [(0.0, 0.0, -40.0)]
        self.assertIsNotNone(hm.idw(319.0, 0.0, samples, 320.0))
        self.assertIsNone(hm.idw(321.0, 0.0, samples, 320.0))
        self.assertIsNone(hm.idw(0.0, 0.0, [], 320.0))

    def test_a_far_sample_is_ignored_not_averaged_in(self):
        samples = [(0.0, 0.0, -40.0), (1000.0, 0.0, -90.0)]
        self.assertEqual(hm.idw(100.0, 0.0, samples, 320.0)[0], -40.0)


class GridTests(unittest.TestCase):
    def grid(self, points, spec=None, radius_m=8.0, w=1600, h=1000, **kw):
        spec = spec or hm.LayerSpec(hm.STRONGEST)
        return hm.compute_grid(w, h, PX_PER_M, points, spec, radius_m, **kw)

    def test_cell_farther_than_radius_from_every_point_is_unpainted(self):
        g = self.grid([pt(5, 5, rd(A, -50))])
        far = g.value_at(30 * PX_PER_M, 20 * PX_PER_M)
        near = g.value_at(5 * PX_PER_M, 5 * PX_PER_M)
        self.assertIsNone(far)
        self.assertAlmostEqual(near, -50.0)

    def test_grid_matches_brute_force_idw_everywhere(self):
        rng = random.Random(7)
        points = [
            pt(rng.uniform(0, 38), rng.uniform(0, 24), rd(A, rng.randint(-85, -35)))
            for _ in range(25)
        ]
        g = self.grid(points)
        samples = [(p.x, p.y, float(max(r.rssi_dbm for r in p.readings))) for p in points]
        painted = 0
        for r in range(g.rows):
            for c in range(g.cols):
                cx, cy = (c + 0.5) * g.cell_px, (r + 0.5) * g.cell_px
                want = hm.idw(cx, cy, samples, 8 * PX_PER_M)
                got = g.values[r * g.cols + c]
                if want is None:
                    self.assertIsNone(got, (c, r))
                else:
                    painted += 1
                    self.assertIsNotNone(got, (c, r))
                    self.assertAlmostEqual(got, want[0], places=6)
        self.assertGreater(painted, 100)

    def test_ap_heard_at_one_point_only_is_not_heard_at_the_other(self):
        p1 = pt(5, 5, rd(A, -45), rd(B, -60))
        p2 = pt(30, 5, rd(B, -55))
        spec = hm.LayerSpec(hm.AP, key=A)
        self.assertTrue(hm.heard(spec, p1))
        self.assertFalse(hm.heard(spec, p2))
        self.assertEqual(hm.point_value(spec, p2), NOT_HEARD_DBM)
        g = self.grid([p1, p2], spec)
        self.assertEqual(g.value_at(p2.x, p2.y), NOT_HEARD_DBM)  # a real value, not a hole
        self.assertAlmostEqual(g.value_at(p1.x, p1.y), -45.0)
        self.assertEqual(hm.format_value(spec, NOT_HEARD_DBM), "not heard")

    def test_default_cell_count_is_bounded(self):
        g = self.grid([pt(5, 5, rd(A, -50))], w=8000, h=6000)
        self.assertLessEqual(g.cols * g.rows, hm.MAX_CELLS)
        self.assertGreaterEqual(g.cols * g.cell_px, 8000)

    def test_300_points_redraw_in_about_a_second(self):
        rng = random.Random(3)
        points = []
        for _ in range(300):
            readings = [
                rd(f"02:00:00:00:01:{i:02x}", rng.randint(-90, -40), channel=36 + 4 * (i % 6))
                for i in range(25)
            ]
            points.append(pt(rng.uniform(0, 58), rng.uniform(0, 38), *readings))
        for spec in (hm.LayerSpec(hm.STRONGEST), hm.LayerSpec(hm.OVERLAP)):
            t0 = time.perf_counter()
            g = hm.compute_grid(2400, 1600, PX_PER_M, points, spec, 8.0)
            took = time.perf_counter() - t0
            self.assertTrue(any(v is not None for v in g.values))
            self.assertLess(took, 2.5, f"{spec.kind}: {took:.2f} s")


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.p = pt(
            1,
            1,
            rd(A, -50, "Corp", 36),
            rd(B, -62, "Corp", 36),
            rd(C, -75, "Guest", 36),
            rd("02:00:00:00:00:0d", -58, "Other", 6, "2.4 GHz"),
        )

    def value(self, kind, key="", level=-67):
        return hm.point_value(hm.LayerSpec(kind, key, level), self.p)

    def test_strongest_second_network(self):
        self.assertEqual(self.value(hm.STRONGEST), -50)
        self.assertEqual(self.value(hm.SECOND), -58)
        self.assertEqual(self.value(hm.NETWORK, "Corp"), -50)
        self.assertEqual(self.value(hm.NETWORK, "Guest"), -75)
        self.assertEqual(self.value(hm.NETWORK, "Nope"), NOT_HEARD_DBM)

    def test_count_at_or_above_level(self):
        self.assertEqual(self.value(hm.AP_COUNT, level=-62), 3)  # -62 counts: at or above
        self.assertEqual(self.value(hm.AP_COUNT, level=-59), 2)
        self.assertEqual(self.value(hm.AP_COUNT, level=-100), 4)

    def test_overlap_counts_other_aps_on_the_strongest_aps_channel_and_band(self):
        # strongest is A on 5 GHz channel 36; B (-62) and C (-75) share it; the 2.4 GHz AP does not
        self.assertEqual(self.value(hm.OVERLAP, level=-80), 2)
        self.assertEqual(self.value(hm.OVERLAP, level=-70), 1)
        self.assertEqual(self.value(hm.OVERLAP, level=-55), 0)

    def test_same_channel_number_in_another_band_is_not_overlap(self):
        p = pt(1, 1, rd(A, -50, channel=1, band="2.4 GHz"), rd(B, -52, channel=1, band="6 GHz"))
        self.assertEqual(hm.point_value(hm.LayerSpec(hm.OVERLAP, level_dbm=-80), p), 0)

    def test_empty_point_is_a_real_not_heard_value(self):
        empty = pt(1, 1)
        for kind in (hm.STRONGEST, hm.SECOND):
            self.assertEqual(hm.point_value(hm.LayerSpec(kind), empty), NOT_HEARD_DBM)
        for kind in (hm.AP_COUNT, hm.OVERLAP):
            self.assertEqual(hm.point_value(hm.LayerSpec(kind), empty), 0)

    def test_failing_is_below_the_level_and_only_for_signal_layers(self):
        spec = hm.LayerSpec(hm.STRONGEST, level_dbm=-67)
        self.assertTrue(hm.failing(spec, -68.0))
        self.assertFalse(hm.failing(spec, -67.0))
        self.assertTrue(hm.failing(spec, NOT_HEARD_DBM))
        self.assertFalse(hm.failing(hm.LayerSpec(hm.AP_COUNT), 0.0))

    def test_choices_list_networks_and_aps_seen(self):
        points = [self.p, pt(2, 2, rd(A, -60, "Corp", 36), rd("02:00:00:00:00:0e", -70, "Zed", 1))]
        self.assertEqual(hm.networks(points), ["Corp", "Guest", "Other", "Zed"])
        bssids = [b for b, _s, _c in hm.access_points(points)]
        self.assertEqual(len(bssids), len(set(bssids)))
        self.assertIn(A, bssids)

    def test_legend_has_units(self):
        self.assertEqual(hm.legend(hm.LayerSpec(hm.STRONGEST))[2], "dBm")
        self.assertEqual(hm.legend(hm.LayerSpec(hm.AP_COUNT))[2], "APs")
        self.assertEqual(hm.legend(hm.LayerSpec(hm.OVERLAP))[2], "APs")
        self.assertTrue(math.isfinite(hm.legend(hm.LayerSpec(hm.AP))[0]))


if __name__ == "__main__":
    unittest.main()
