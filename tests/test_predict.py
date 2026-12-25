"""Predictive planning, the maths and the data (no Qt): the model formula, wall crossings, the
predicted grids, the comparison with a measured walk, the model and the survey file."""

import json
import math
import random
import unittest
from fractions import Fraction

from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import predict as pr
from wifi_analyzer import survey_file
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

BSSID = "02:00:00:00:00:0a"
SIBLING = "02:00:00:00:00:0b"  # the same radio (differs only in the last hex digit)


def wall(x1, y1, x2, y2, db=10.0, material=sm.MATERIAL_CUSTOM):
    return sm.Wall(x1, y1, x2, y2, material, db if material == sm.MATERIAL_CUSTOM else None)


def ap(x=0.0, y=0.0, band="5 GHz", eirp=20.0, name="AP", match=None):
    return sm.VirtualAp(name, x, y, band, eirp, match)


def planning_input(walls=(), aps=(), n=20.0, ppm=10.0, w=1000, h=600, losses=None):
    s = sm.Survey(sm.Plan(w, h, None), sm.Scale(ppm, "m"))
    s.wall_losses = dict(losses or sm.DEFAULT_WALL_LOSS_DB)
    s.walls = list(walls)
    s.virtual_aps = list(aps)
    s.exponent_n = n
    inp = pr.input_from(s)
    assert inp is not None
    return inp


def reference_intersect(a, b, c, d):
    """Closed segments share a point? Exact arithmetic, a different route from the program."""
    a, b, c, d = (tuple(Fraction(v) for v in p) for p in (a, b, c, d))
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    qp = (c[0] - a[0], c[1] - a[1])
    den = r[0] * s[1] - r[1] * s[0]

    def cross(u, v):
        return u[0] * v[1] - u[1] * v[0]

    if den != 0:
        t = cross(qp, s) / den
        u = cross(qp, r) / den
        return 0 <= t <= 1 and 0 <= u <= 1
    if cross(qp, r) != 0 and (r != (0, 0)):
        return False
    if r == (0, 0) and s == (0, 0):
        return a == c
    if r == (0, 0):
        return (
            cross((a[0] - c[0], a[1] - c[1]), s) == 0
            and min(c[0], d[0]) <= a[0] <= max(c[0], d[0])
            and min(c[1], d[1]) <= a[1] <= max(c[1], d[1])
        )
    if s == (0, 0):
        return (
            cross(qp, r) == 0
            and min(a[0], b[0]) <= c[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])
        )
    # collinear: the intervals along the dominant axis overlap
    k = 0 if abs(r[0]) >= abs(r[1]) else 1
    lo1, hi1 = sorted((a[k], b[k]))
    lo2, hi2 = sorted((c[k], d[k]))
    return max(lo1, lo2) <= min(hi1, hi2)


class FormulaTests(unittest.TestCase):
    def test_ten_metres_at_5_ghz_matches_the_formula_by_hand(self):
        # L = 20 log10(5200) + N log10(10) - 28; with N = 20 that is 74.3201 + 20 - 28
        self.assertAlmostEqual(pr.path_loss_db(5200.0, 20.0, 10.0), 66.3201, places=3)
        # and with the office value N = 31: 74.3201 + 31 - 28
        self.assertAlmostEqual(pr.path_loss_db(5200.0, 31.0, 10.0), 77.3201, places=3)
        inp = planning_input(aps=[ap(0, 0, "5 GHz", 20.0)], n=20.0)
        got = pr.rx_dbm(inp, inp.aps[0], 100.0, 0.0)  # 100 px at 10 px/m = 10 m
        self.assertAlmostEqual(got, 20.0 - 66.3201, places=3)

    def test_free_space_floor_near_one_metre(self):
        for d in (0.0, 0.01, 0.5, 1.0):
            self.assertEqual(pr.path_loss_db(5200.0, 31.0, d), pr.path_loss_db(5200.0, 31.0, 1.0))
        self.assertGreater(pr.path_loss_db(5200.0, 31.0, 1.01), pr.path_loss_db(5200.0, 31.0, 1.0))

    def test_the_band_picks_the_frequency(self):
        self.assertEqual(pr.band_mhz("5 GHz"), 5200.0)
        self.assertLess(pr.band_mhz("2.4 GHz"), pr.band_mhz("5 GHz"))
        self.assertGreater(pr.band_mhz("6 GHz"), pr.band_mhz("5 GHz"))
        with self.assertRaises(ValueError):
            pr.band_mhz("unknown")

    def test_default_exponent_is_free_space_like_so_walls_are_not_double_counted(self):
        self.assertEqual(sm.PREDICT_N_DEFAULT, 20.0)
        self.assertIn("double", pr.EXPONENT_NOTE.lower())
        self.assertIn("31", pr.EXPONENT_NOTE)

    def test_the_sources_are_labelled(self):
        text = pr.MODEL_TEXT
        self.assertIn("ITU-R P.1238", text)
        self.assertIn("secondary", text)
        self.assertIn("project assumption", text)


class WallTests(unittest.TestCase):
    def setUp(self):
        self.ap = ap(0, 0)

    def rx(self, walls, x=100.0, y=0.0, **kw):
        inp = planning_input(walls=walls, aps=[self.ap], **kw)
        return pr.rx_dbm(inp, inp.aps[0], x, y)

    def test_a_wall_between_lowers_it_by_exactly_its_loss(self):
        base = self.rx([])
        self.assertAlmostEqual(base - self.rx([wall(50, -20, 50, 20, 10.0)]), 10.0, places=9)

    def test_a_wall_not_between_changes_nothing(self):
        base = self.rx([])
        beyond = wall(150, -20, 150, 20)
        beside = wall(50, 30, 50, 60)
        behind = wall(-30, -20, -30, 20)
        self.assertEqual(self.rx([beyond, beside, behind]), base)

    def test_walls_add_up_and_a_material_uses_the_table(self):
        base = self.rx([])
        two = [wall(30, -20, 30, 20, 4.0), wall(60, -20, 60, 20, 6.5)]
        self.assertAlmostEqual(base - self.rx(two), 10.5)
        brick = sm.Wall(50, -20, 50, 20, sm.MATERIAL_BRICK, None)
        table = dict(sm.DEFAULT_WALL_LOSS_DB)
        table[sm.MATERIAL_BRICK] = 17.0
        self.assertAlmostEqual(base - self.rx([brick], losses=table), 17.0)

    def test_the_model_exponent_does_not_change_the_wall_loss(self):
        w = [wall(50, -20, 50, 20, 10.0)]
        for n in (20.0, 31.0):
            self.assertAlmostEqual(self.rx([], n=n) - self.rx(w, n=n), 10.0)

    def test_a_wall_is_counted_once_however_the_path_touches_it(self):
        base = self.rx([])
        # the receiver stands exactly on the wall; the path ends on it
        self.assertAlmostEqual(base - self.rx([wall(100, -20, 100, 20, 7.0)]), 7.0, places=9)
        # the path runs along the wall
        self.assertAlmostEqual(base - self.rx([wall(20, 0, 80, 0, 7.0)]), 7.0, places=9)
        # the wall's end touches the path
        self.assertAlmostEqual(base - self.rx([wall(50, 0, 50, 20, 7.0)]), 7.0, places=9)


class JointTests(unittest.TestCase):
    """Pieces of one straight wall that meet end to end are one wall; real corners are not."""

    def rx(self, walls, **kw):
        inp = planning_input(walls=walls, aps=[ap(0, 0)], **kw)
        return pr.rx_dbm(inp, inp.aps[0], 100.0, 0.0)

    def lost(self, walls):
        return self.rx([]) - self.rx(walls)

    def test_a_path_through_the_joint_of_two_pieces_is_counted_once(self):
        two = [wall(50, -20, 50, 0, 5.0), wall(50, 0, 50, 20, 5.0)]
        self.assertAlmostEqual(self.lost(two), 5.0, places=9)
        self.assertAlmostEqual(self.lost(list(reversed(two))), 5.0, places=9)
        flipped = [wall(50, 0, 50, -20, 5.0), wall(50, 20, 50, 0, 5.0)]  # drawn the other way
        self.assertAlmostEqual(self.lost(flipped), 5.0, places=9)

    def test_a_chain_of_pieces_is_one_wall_and_the_order_does_not_matter(self):
        chain = [wall(50, -30, 50, -10, 4.0), wall(50, 10, 50, 30, 4.0), wall(50, -10, 50, 10, 4.0)]
        self.assertAlmostEqual(self.lost(chain), 4.0, places=9)

    def test_nothing_is_joined_that_is_not_one_straight_wall(self):
        # a real corner through its exact corner point: each wall still counts
        corner = [wall(50, 0, 50, 20, 5.0), wall(50, 0, 80, 0, 5.0)]
        self.assertAlmostEqual(self.lost(corner), 10.0, places=9)
        # a different loss on each piece
        mixed = [wall(50, -20, 50, 0, 5.0), wall(50, 0, 50, 20, 8.0)]
        self.assertAlmostEqual(self.lost(mixed), 13.0, places=9)
        # a gap between the pieces leaves a door: the path through the gap loses nothing
        gap = [wall(50, -20, 50, -1, 5.0), wall(50, 1, 50, 20, 5.0)]
        self.assertAlmostEqual(self.lost(gap), 0.0, places=9)
        # overlapping pieces are two walls on top of each other, as drawn
        over = [wall(50, -20, 50, 5, 5.0), wall(50, -5, 50, 20, 5.0)]
        self.assertAlmostEqual(self.lost(over), 10.0, places=9)
        # two separate walls crossed one after the other
        apart = [wall(40, -20, 40, 20, 5.0), wall(60, -20, 60, 20, 5.0)]
        self.assertAlmostEqual(self.lost(apart), 10.0, places=9)

    def test_collinear_pieces_from_the_same_end_running_the_same_way_are_not_joined(self):
        # both start at (50, 0) and run towards +y, one inside the other: that is two walls
        # drawn on top of each other (each counts), not one wall in two pieces
        same = [((50.0, 0.0), (50.0, 20.0), 5.0), ((50.0, 0.0), (50.0, 40.0), 5.0)]
        self.assertEqual(len(pr._joined(same)), 2)
        self.assertEqual(sorted(pr._joined(same)), sorted(same))
        self.assertAlmostEqual(
            self.lost([wall(50, 0, 50, 20, 5.0), wall(50, 0, 50, 40, 5.0)]), 10.0
        )
        # the negative case: the same pieces end to end (opposite sides of the joint) do join
        chain = [((50.0, 0.0), (50.0, 20.0), 5.0), ((50.0, 0.0), (50.0, -20.0), 5.0)]
        self.assertEqual(len(pr._joined(chain)), 1)

    def test_the_pieces_drawn_in_the_demo_are_untouched(self):
        s = syn.demo_survey()
        inp = pr.input_from(s)
        self.assertEqual(len(pr._boxes(inp)), len(inp.walls))  # their door gaps keep them apart


class SegmentTests(unittest.TestCase):
    def test_named_cases(self):
        cases = [
            ("cross", (0, 0), (10, 10), (0, 10), (10, 0), True),
            ("apart", (0, 0), (10, 0), (0, 5), (10, 5), False),
            ("near miss", (0, 0), (10, 0), (11, 5), (11, -5), False),
            ("T touch: end on the middle", (0, 0), (10, 0), (5, 0), (5, 7), True),
            ("shared end point", (0, 0), (10, 0), (10, 0), (10, 9), True),
            ("collinear overlap", (0, 0), (10, 0), (5, 0), (15, 0), True),
            ("collinear touch at one end", (0, 0), (10, 0), (10, 0), (15, 0), True),
            ("collinear apart", (0, 0), (10, 0), (11, 0), (15, 0), False),
            ("collinear inside", (0, 0), (10, 0), (2, 0), (4, 0), True),
            ("collinear diagonal apart", (0, 0), (2, 2), (3, 3), (5, 5), False),
            ("parallel", (0, 0), (10, 10), (0, 1), (10, 11), False),
            ("just short of the line", (0, 0), (4, 4), (5, 0), (5, 9), False),
            ("point on a segment", (3, 0), (3, 0), (0, 0), (10, 0), True),
            ("point off a segment", (3, 1), (3, 1), (0, 0), (10, 0), False),
        ]
        for name, a, b, c, d, want in cases:
            with self.subTest(name):
                self.assertIs(pr.segments_intersect(a, b, c, d), want)
                self.assertIs(pr.segments_intersect(c, d, a, b), want)  # either way round
                self.assertIs(pr.segments_intersect(b, a, d, c), want)  # either direction

    def test_it_agrees_with_an_exact_reference_on_many_small_cases(self):
        rng = random.Random(21)
        seen = {True: 0, False: 0}
        for _ in range(6000):
            a, b, c, d = (((rng.randint(0, 4)), rng.randint(0, 4)) for _ in range(4))
            want = reference_intersect(a, b, c, d)
            seen[want] += 1
            self.assertIs(pr.segments_intersect(a, b, c, d), want, (a, b, c, d))
        self.assertGreater(seen[True], 500)
        self.assertGreater(seen[False], 500)  # the loop really exercised both answers

    def test_distance_to_a_segment_for_picking_walls(self):
        self.assertAlmostEqual(pr.point_segment_distance((5, 3), (0, 0), (10, 0)), 3.0)
        self.assertAlmostEqual(pr.point_segment_distance((-3, 4), (0, 0), (10, 0)), 5.0)
        self.assertAlmostEqual(pr.point_segment_distance((13, 4), (0, 0), (10, 0)), 5.0)
        self.assertAlmostEqual(pr.point_segment_distance((3, 4), (0, 0), (0, 0)), 5.0)

    def test_the_guard_bites(self):
        # a reference that is wrong on touching segments would disagree with the program here
        self.assertTrue(reference_intersect((0, 0), (10, 0), (10, 0), (10, 9)))
        self.assertFalse(reference_intersect((0, 0), (10, 0), (11, 0), (15, 0)))


class PredictGridTests(unittest.TestCase):
    def test_no_scale_no_prediction(self):
        s = sm.Survey(sm.Plan(400, 300, None), sm.Scale(None, "m"))
        s.virtual_aps = [ap(100, 100)]
        self.assertIsNone(pr.input_from(s))
        self.assertIn("scale", pr.missing_input_reason(s).lower())

    def test_cells_hold_the_value_at_their_centre(self):
        inp = planning_input(aps=[ap(300, 200)], w=600, h=400)
        got = pr.compute(inp)
        self.assertEqual(got.token, inp)
        self.assertEqual(len(got.strongest), got.cols * got.rows)
        for col, row in ((0, 0), (got.cols - 1, got.rows - 1), (got.cols // 2, got.rows // 3)):
            cx, cy = (col + 0.5) * got.cell_px, (row + 0.5) * got.cell_px
            want = pr.rx_dbm(inp, inp.aps[0], cx, cy)
            self.assertAlmostEqual(got.strongest[row * got.cols + col], want)

    def test_strongest_and_second_and_the_best_ap(self):
        inp = planning_input(aps=[ap(100, 100, eirp=20.0), ap(500, 100, eirp=20.0)], w=600, h=200)
        got = pr.compute(inp)
        left = (0 + 0.5) * got.cell_px, 100.0
        i = got.index_at(*left)
        self.assertEqual(got.best[i], 0)
        right = got.index_at(590.0, 100.0)
        self.assertEqual(got.best[right], 1)
        a = pr.rx_dbm(inp, inp.aps[0], *self._centre(got, i))
        b = pr.rx_dbm(inp, inp.aps[1], *self._centre(got, i))
        self.assertAlmostEqual(got.strongest[i], max(a, b))
        self.assertAlmostEqual(got.second[i], min(a, b))
        self.assertLessEqual(max(got.second), max(got.strongest))

    @staticmethod
    def _centre(got, i):
        return ((i % got.cols) + 0.5) * got.cell_px, ((i // got.cols) + 0.5) * got.cell_px

    def test_one_ap_has_no_second_ap(self):
        got = pr.compute(planning_input(aps=[ap(100, 100)], w=300, h=200))
        self.assertTrue(all(v == sm.NOT_HEARD_DBM for v in got.second))

    def test_a_wall_darkens_only_the_cells_behind_it(self):
        walls = [wall(300, 0, 300, 600, 12.0)]
        open_ = pr.compute(planning_input(aps=[ap(100, 300)], w=600, h=600))
        shut = pr.compute(planning_input(walls=walls, aps=[ap(100, 300)], w=600, h=600))
        for i, (a, b) in enumerate(zip(open_.strongest, shut.strongest, strict=True)):
            x, _ = self._centre(open_, i)
            if x < 300:
                self.assertEqual(a, b)
            else:
                self.assertAlmostEqual(a - b, 12.0)

    def test_moving_an_ap_changes_the_map_and_the_input(self):
        a = planning_input(aps=[ap(100, 100)], w=600, h=200)
        b = planning_input(aps=[ap(500, 100)], w=600, h=200)
        self.assertNotEqual(a, b)
        self.assertNotEqual(pr.compute(a).strongest, pr.compute(b).strongest)
        self.assertEqual(a, planning_input(aps=[ap(100, 100)], w=600, h=200))

    def test_the_result_is_for_its_inputs_only(self):
        a = planning_input(aps=[ap(100, 100)])
        self.assertNotEqual(a, planning_input(aps=[ap(100, 100)], n=31.0))
        self.assertNotEqual(a, planning_input(aps=[ap(100, 100, eirp=17.0)]))
        self.assertNotEqual(a, planning_input(aps=[ap(100, 100)], ppm=20.0))
        self.assertNotEqual(a, planning_input(walls=[wall(5, 5, 9, 9)], aps=[ap(100, 100)]))
        table = dict(sm.DEFAULT_WALL_LOSS_DB)
        table[sm.MATERIAL_BRICK] += 1
        self.assertNotEqual(a, planning_input(aps=[ap(100, 100)], losses=table))

    def test_cancel_stops_it(self):
        inp = planning_input(aps=[ap(100, 100)], w=600, h=400)
        with self.assertRaises(hm.Cancelled):
            pr.compute(inp, cancel=lambda: True)

    def test_a_grid_for_the_heat_painter(self):
        got = pr.compute(planning_input(aps=[ap(100, 100), ap(300, 100)], w=400, h=200))
        for kind in (pr.PREDICT_STRONGEST, pr.PREDICT_SECOND):
            grid = got.grid(kind)
            self.assertEqual((grid.cols, grid.rows), (got.cols, got.rows))
            self.assertEqual(len(grid.values), len(grid.nearest_px))
            self.assertTrue(all(v is not None for v in grid.values))
            self.assertEqual(grid.held, {})  # nothing here is a measured point


class WalkErrorTests(unittest.TestCase):
    def survey(self, readings_at, matches=BSSID, walls=()):
        s = sm.Survey(sm.Plan(1000, 600, None), sm.Scale(10.0, "m"))
        for i, (x, y, rssi_by_bssid) in enumerate(readings_at):
            rs = tuple(sm.Reading(b, "Corp", v, 36, "5 GHz") for b, v in rssi_by_bssid.items())
            s.add_point(sm.Point(x, y, 1_700_000_000.0 + i, rs))
        s.walls = list(walls)
        s.virtual_aps = [ap(0, 0, name="North", match=matches)]
        return s

    def walk(self, s):
        inp = pr.input_from(s)
        return pr.compare_walk(inp, tuple(s.points))

    def test_signed_error_is_predicted_minus_measured(self):
        s = self.survey([(100, 0, {BSSID: -50}), (200, 0, {BSSID: -80})])
        inp = pr.input_from(s)
        w = pr.compare_walk(inp, tuple(s.points))
        p0 = pr.rx_dbm(inp, inp.aps[0], 100, 0)
        p1 = pr.rx_dbm(inp, inp.aps[0], 200, 0)
        self.assertEqual([e.point for e in w.entries], [0, 1])
        self.assertAlmostEqual(w.entries[0].error_db, p0 + 50)
        self.assertAlmostEqual(w.entries[1].error_db, p1 + 80)
        self.assertEqual(w.entries[0].measured_dbm, -50)
        self.assertEqual(w.summary.n, 2)
        self.assertAlmostEqual(w.summary.bias_db, (p0 + 50 + p1 + 80) / 2)
        self.assertAlmostEqual(w.summary.mae_db, (abs(p0 + 50) + abs(p1 + 80)) / 2)
        self.assertAlmostEqual(w.summary.rmse_db, math.sqrt(((p0 + 50) ** 2 + (p1 + 80) ** 2) / 2))
        self.assertAlmostEqual(w.summary.worst_over_db, max(p0 + 50, p1 + 80))
        self.assertAlmostEqual(w.summary.worst_under_db, min(p0 + 50, p1 + 80))

    def test_the_other_ssids_of_the_same_radio_are_the_same_radio(self):
        s = self.survey([(100, 0, {BSSID: -70, SIBLING: -52})])
        w = self.walk(s)
        self.assertEqual(w.entries[0].measured_dbm, -52)

    def test_a_point_that_did_not_hear_the_radio_is_not_an_error(self):
        s = self.survey(
            [(100, 0, {BSSID: -60}), (200, 0, {"02:00:00:00:99:01": -40}), (300, 0, {})]
        )
        w = self.walk(s)
        self.assertEqual([e.point for e in w.entries], [0])
        self.assertEqual(w.not_heard, 2)
        self.assertEqual(w.summary.n, 1)

    def test_an_ap_that_is_not_matched_is_not_compared(self):
        s = self.survey([(100, 0, {BSSID: -60})], matches=None)
        w = self.walk(s)
        self.assertEqual(w.entries, ())
        self.assertIsNone(w.summary)
        self.assertEqual(w.matched_aps, 0)

    def test_a_radio_that_was_never_heard_has_nothing_to_compare(self):
        s = self.survey([(100, 0, {BSSID: -60})], matches="02:00:00:00:77:77")
        w = self.walk(s)
        self.assertEqual(w.entries, ())
        self.assertEqual(w.unheard_matches, 1)

    def test_walls_are_in_the_predicted_side_of_the_error(self):
        s = self.survey([(100, 0, {BSSID: -60})])
        base = self.walk(s).entries[0].error_db
        s.walls = [wall(50, -10, 50, 10, 9.0)]
        self.assertAlmostEqual(self.walk(s).entries[0].error_db, base - 9.0)

    def test_the_summary_says_how_far_it_reaches(self):
        s = self.survey([(100, 0, {BSSID: -60})])
        text = pr.summary_text(self.walk(s))
        self.assertIn("1 point", text)
        self.assertIn("only", text.lower())
        self.assertRegex(text, r"[+-]\d")


class SeparationTests(unittest.TestCase):
    def test_a_prediction_never_changes_the_measured_results(self):
        base = syn.demo_survey()
        plain = an.analyse(an.snapshot_of(base))
        withp = syn.demo_survey()
        withp.walls = [wall(100, 100, 400, 100)]
        withp.virtual_aps = [ap(300, 300)]
        mixed = an.analyse(an.snapshot_of(withp))
        self.assertEqual(plain.passed, mixed.passed)
        self.assertEqual(plain.checks, mixed.checks)
        self.assertEqual(plain.values, mixed.values)
        snap = an.snapshot_of(withp)
        self.assertEqual((snap.walls, snap.virtual_aps), ([], []))

    def test_the_planning_data_is_not_part_of_the_measured_token(self):
        a, b = syn.demo_survey(), syn.demo_survey()
        b.walls = [wall(1, 1, 9, 9)]
        self.assertEqual(an.survey_token(a)[1:], an.survey_token(b)[1:])


class ModelTests(unittest.TestCase):
    def blank(self):
        return sm.blank_survey()

    def test_defaults_are_labelled_planning_estimates_in_the_published_ranges(self):
        d = sm.DEFAULT_WALL_LOSS_DB
        self.assertEqual(set(d), set(sm.MATERIALS))
        self.assertTrue(3 <= d[sm.MATERIAL_DRYWALL] <= 10)
        self.assertTrue(0 <= d[sm.MATERIAL_GLASS] <= 8)
        self.assertTrue(20 <= d[sm.MATERIAL_COATED_GLASS] <= 40)
        self.assertTrue(10 <= d[sm.MATERIAL_BRICK] <= 30)
        self.assertTrue(10 <= d[sm.MATERIAL_CONCRETE] <= 30)
        self.assertIn("estimate", sm.WALL_LOSS_NOTE.lower())

    def test_add_edit_delete_and_undo_walls(self):
        s = self.blank()
        i = s.add_wall(sm.Wall(0, 0, 100, 0, sm.MATERIAL_BRICK, None))
        self.assertEqual((i, len(s.walls), s.dirty), (0, 1, True))
        s.replace_wall(0, sm.Wall(0, 0, 100, 50, sm.MATERIAL_GLASS, None))
        self.assertEqual(s.walls[0].material, sm.MATERIAL_GLASS)
        s.remove_wall(0)
        self.assertEqual(s.walls, [])
        for _ in range(3):
            self.assertIsNotNone(s.undo_plan())
        self.assertEqual(s.walls, [])
        self.assertIsNone(s.undo_plan())
        self.assertFalse(s.can_undo_plan)

    def test_undo_covers_aps_the_loss_table_and_the_exponent(self):
        s = self.blank()
        s.add_virtual_ap(ap(10, 10))
        s.set_wall_loss(sm.MATERIAL_BRICK, 15.0)
        s.set_exponent(25.0)
        s.undo_plan()
        self.assertEqual(s.exponent_n, sm.PREDICT_N_DEFAULT)
        s.undo_plan()
        self.assertEqual(
            s.wall_losses[sm.MATERIAL_BRICK], sm.DEFAULT_WALL_LOSS_DB[sm.MATERIAL_BRICK]
        )
        s.undo_plan()
        self.assertEqual(s.virtual_aps, [])

    def test_a_planning_edit_does_not_touch_the_point_undo(self):
        s = self.blank()
        s.add_point(sm.Point(5, 5, 1.0, ()))
        s.add_wall(wall(0, 0, 9, 9))
        self.assertEqual(s.undo(), "add")  # the point, not the wall
        self.assertEqual(len(s.walls), 1)

    def test_limits_refuse_instead_of_dropping(self):
        s = self.blank()
        for i in range(sm.MAX_WALLS):
            s.add_wall(wall(0, i, 5, i))
        with self.assertRaises(ValueError):
            s.add_wall(wall(0, 999, 5, 999))
        self.assertEqual(len(s.walls), sm.MAX_WALLS)
        for i in range(sm.MAX_VIRTUAL_APS):
            s.add_virtual_ap(ap(i, i))
        with self.assertRaises(ValueError):
            s.add_virtual_ap(ap(1, 1))
        self.assertEqual(len(s.virtual_aps), sm.MAX_VIRTUAL_APS)

    def test_bad_values_are_refused(self):
        for bad in (
            lambda: sm.Wall(0, 0, 0, 0, sm.MATERIAL_BRICK, None),
            lambda: sm.Wall(0, 0, 5, 5, "Marble", None),
            lambda: sm.Wall(0, 0, 5, 5, sm.MATERIAL_CUSTOM, None),
            lambda: sm.Wall(0, 0, 5, 5, sm.MATERIAL_BRICK, 4.0),
            lambda: sm.Wall(0, 0, 5, 5, sm.MATERIAL_CUSTOM, -1.0),
            lambda: sm.Wall(0, 0, 5, 5, sm.MATERIAL_CUSTOM, 999.0),
            lambda: sm.Wall(float("nan"), 0, 5, 5, sm.MATERIAL_CUSTOM, 3.0),
            lambda: sm.VirtualAp("A", 0, 0, "unknown", 20.0),
            lambda: sm.VirtualAp("A", 0, 0, "5 GHz", 99.0),
            lambda: sm.VirtualAp("A", float("inf"), 0, "5 GHz", 20.0),
            lambda: sm.VirtualAp("", 0, 0, "5 GHz", 20.0),
            lambda: sm.VirtualAp("A", 0, 0, "5 GHz", 20.0, "not a bssid"),
            lambda: self.blank().set_exponent(5.0),
            lambda: self.blank().set_wall_loss(sm.MATERIAL_BRICK, -3.0),
            lambda: self.blank().set_wall_loss("Marble", 3.0),
        ):
            with self.assertRaises(ValueError):
                bad()


def doc_of(survey):
    return survey_file.survey_to_doc(survey)


class FileTests(unittest.TestCase):
    def planned(self):
        s = syn.demo_survey()
        s.add_wall(sm.Wall(10, 20, 300, 20, sm.MATERIAL_CONCRETE, None))
        s.add_wall(sm.Wall(40, 20, 40, 200, sm.MATERIAL_CUSTOM, 7.5))
        s.add_virtual_ap(ap(120, 80, "6 GHz", 17.0, "Lobby", BSSID))
        s.set_wall_loss(sm.MATERIAL_DRYWALL, 6.5)
        s.set_exponent(24.0)
        return s

    def test_round_trip(self):
        s = self.planned()
        again = survey_file.loads(survey_file.dumps(s))
        self.assertEqual(again, s)
        self.assertEqual(again.walls, s.walls)
        self.assertEqual(again.virtual_aps, s.virtual_aps)
        self.assertEqual(again.wall_losses, s.wall_losses)
        self.assertEqual(again.exponent_n, 24.0)
        self.assertFalse(again.dirty)

    def test_the_schema_is_bumped_and_older_files_open(self):
        self.assertEqual(survey_file.SCHEMA, 5)
        doc = doc_of(self.planned())
        self.assertEqual(doc["schema"], 5)
        for old in (1, 2, 3):
            d = {k: v for k, v in doc_of(syn.demo_survey()).items()}
            d.pop("sticky_gap_db", None)  # the active fields came with schema 5
            d["points"] = [{k: v for k, v in p.items() if k != "active"} for p in d["points"]]
            for key in ("walls", "virtual_aps", "wall_losses", "exponent_n"):
                d.pop(key, None)
            if old < 3:
                d.pop("ap_positions", None)
            if old < 2:
                for key in ("requirement", "ap_names"):
                    d.pop(key, None)
            d["schema"] = old
            s = survey_file.loads(json.dumps(d))
            self.assertEqual((s.walls, s.virtual_aps), ([], []))
            self.assertEqual(s.wall_losses, sm.DEFAULT_WALL_LOSS_DB)
            self.assertEqual(s.exponent_n, sm.PREDICT_N_DEFAULT)

    def test_old_schemas_may_not_carry_the_new_fields(self):
        for field_name, value in (("walls", []), ("virtual_aps", []), ("exponent_n", 20.0)):
            d = doc_of(syn.demo_survey())
            d["schema"] = 3
            d[field_name] = value
            with self.assertRaises(survey_file.SurveyFileError):
                survey_file.loads(json.dumps(d))

    def test_a_newer_schema_is_refused(self):
        d = doc_of(syn.demo_survey())
        d["schema"] = survey_file.SCHEMA + 1
        with self.assertRaises(survey_file.SurveyFileError):
            survey_file.loads(json.dumps(d))

    def test_untrusted_planning_input_is_validated(self):
        w = {"x1": 1, "y1": 1, "x2": 9, "y2": 9, "material": "Brick"}
        a = {"name": "A", "x": 5, "y": 5, "band": "5 GHz", "eirp_dbm": 20}
        bad_docs = [
            {"walls": "no"},
            {"walls": [dict(w, material="Marble")]},
            {"walls": [dict(w, x1=-1)]},
            {"walls": [dict(w, x2=10**9)]},
            {"walls": [dict(w, x1="1")]},
            {"walls": [dict(w, x1=True)]},
            {"walls": [dict(w, extra=1)]},
            {"walls": [dict(w, material="Custom")]},  # a custom wall needs its own loss
            {"walls": [dict(w, loss_db=4)]},  # an ordinary material takes its loss from the table
            {"walls": [dict(w, material="Custom", loss_db=-5)]},
            {"walls": [dict(w, material="Custom", loss_db=1e9)]},
            {"walls": [dict(w, x2=1, y2=1)]},  # zero length
            {"walls": [w] * (sm.MAX_WALLS + 1)},
            {"virtual_aps": [dict(a, band="unknown")]},
            {"virtual_aps": [dict(a, eirp_dbm=500)]},
            {"virtual_aps": [dict(a, x=-5)]},
            {"virtual_aps": [dict(a, name="")]},
            {"virtual_aps": [dict(a, name="x" * 500)]},
            {"virtual_aps": [dict(a, match_bssid="zz")]},
            {"virtual_aps": [dict(a, extra=1)]},
            {"virtual_aps": [a] * (sm.MAX_VIRTUAL_APS + 1)},
            {"wall_losses": {"Marble": 4}},
            {"wall_losses": {"Brick": -4}},
            {"wall_losses": {"Brick": "4"}},
            {"wall_losses": []},
            {"exponent_n": 2},
            {"exponent_n": 1e9},
            {"exponent_n": float("inf")},
            {"exponent_n": "20"},
        ]
        for extra in bad_docs:
            with self.subTest(str(extra)[:60]):
                d = doc_of(syn.demo_survey())
                d.update(extra)
                text = json.dumps(d).replace("Infinity", "1e999")
                with self.assertRaises(survey_file.SurveyFileError):
                    survey_file.loads(text)

    def test_the_guard_bites_a_good_planning_document_loads(self):
        d = doc_of(syn.demo_survey())
        d["walls"] = [{"x1": 1, "y1": 1, "x2": 9, "y2": 9, "material": "Brick"}]
        d["virtual_aps"] = [
            {"name": "A", "x": 5, "y": 5, "band": "5 GHz", "eirp_dbm": 20, "match_bssid": BSSID}
        ]
        s = survey_file.loads(json.dumps(d))
        self.assertEqual(len(s.walls), 1)
        self.assertEqual(s.virtual_aps[0].match_bssid, BSSID)


if __name__ == "__main__":
    unittest.main()
