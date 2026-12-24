"""The difference of two walks: alignment, classes, noise band, never-rosier cells, shares."""

import math
import random
import unittest

from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_compare as sc
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

PPM = 40.0
W, H = 800, 400  # 20 m by 10 m


def rd(n, rssi, channel=36, band="5 GHz"):
    return sm.Reading(f"02:00:00:00:{n:02x}:01", "Corp", rssi, channel, band)


def pt(x_m, y_m, *readings):
    return sm.Point(x_m * PPM, y_m * PPM, 1.0, tuple(readings))


def survey(*points, radius=4.0, png=None, w=W, h=H, ppm=PPM, names=None):
    s = sm.Survey(sm.Plan(w, h, png), sm.Scale(ppm, "m"), list(points), radius_m=radius)
    s.ap_names = dict(names or {})
    return s


def one(x_m, y_m, strongest, second=None):
    readings = [rd(1, strongest)]
    if second is not None:
        readings.append(rd(2, second))
    return pt(x_m, y_m, *readings)


def compare(before, after, req=None):
    return sc.compare(before, after, req or sm.DEFAULT_REQUIREMENT)


def cell_class(cmp, kind, x_m, y_m):
    g = cmp.diffs[kind]
    i = g.index_at(x_m * PPM, y_m * PPM)
    return g.classes[i], g.delta[i]


class ClassifyTests(unittest.TestCase):
    def test_the_unchanged_band_is_inclusive_and_symmetric(self):
        self.assertEqual(sc.classify(0.0), sc.C_SAME)
        self.assertEqual(sc.classify(sc.NOISE_BAND_DB), sc.C_SAME)
        self.assertEqual(sc.classify(-sc.NOISE_BAND_DB), sc.C_SAME)
        self.assertEqual(sc.classify(sc.NOISE_BAND_DB + 0.01), sc.C_BETTER)
        self.assertEqual(sc.classify(-sc.NOISE_BAND_DB - 0.01), sc.C_WORSE)

    def test_much_starts_above_the_much_width(self):
        self.assertEqual(sc.classify(10.0), sc.C_BETTER)  # a 10 dB gain is an improvement
        self.assertEqual(sc.classify(10.5), sc.C_MUCH_BETTER)
        self.assertEqual(sc.classify(-10.0), sc.C_WORSE)
        self.assertEqual(sc.classify(-10.5), sc.C_MUCH_WORSE)

    def test_classes_are_monotone_in_the_difference(self):
        rng = random.Random(7)
        values = sorted(rng.uniform(-40, 40) for _ in range(300))
        classes = [sc.classify(v) for v in values]
        self.assertEqual(classes, sorted(classes))
        self.assertEqual(set(classes), {0, 1, 2, 3, 4})

    def test_the_widths_are_stated_in_the_labels(self):
        self.assertIn(f"{sc.NOISE_BAND_DB:g} dB", sc.CLASS_LABELS[sc.C_SAME])
        self.assertIn(f"{sc.NOISE_BAND_DB:g} dB", sc.RULE_TEXT)


class CellDeltaTests(unittest.TestCase):
    def test_a_cell_is_never_rosier_than_either_of_its_changes(self):
        rng = random.Random(3)
        for _ in range(500):
            wb, wa = rng.uniform(-95, -50), rng.uniform(-95, -50)
            bb, ba = wb + rng.uniform(0, 30), wa + rng.uniform(0, 30)
            d = sc.cell_delta(wb, wa, bb, ba)
            self.assertLessEqual(d, wa - wb + 1e-9)
            self.assertLessEqual(d, ba - bb + 1e-9)

    def test_improved_needs_both_weakest_and_strongest_to_improve(self):
        # weakest +30 dB but strongest unchanged: not an improvement
        self.assertEqual(sc.classify(sc.cell_delta(-90, -60, -60, -60)), sc.C_SAME)
        # weakest +10, strongest -20: worse
        self.assertEqual(sc.classify(sc.cell_delta(-80, -70, -50, -70)), sc.C_MUCH_WORSE)

    def test_a_cell_holding_two_points_in_each_walk_uses_the_worse_change(self):
        # both points in one cell (0.1 m apart) in each walk
        before = survey(pt(5, 5, rd(1, -60)), pt(5.05, 5, rd(1, -60)))
        after = survey(pt(5, 5, rd(1, -50)), pt(5.05, 5, rd(1, -80)))
        cmp = compare(before, after)
        cls, delta = cell_class(cmp, hm.STRONGEST, 5, 5)
        self.assertEqual((cls, delta), (sc.C_MUCH_WORSE, -20.0))  # not the +10 of the best

    def test_a_big_gain_at_the_weak_point_alone_is_not_called_better(self):
        before = survey(pt(5, 5, rd(1, -90)), pt(5.05, 5, rd(1, -60)))
        after = survey(pt(5, 5, rd(1, -60)), pt(5.05, 5, rd(1, -60)))
        cls, delta = cell_class(compare(before, after), hm.STRONGEST, 5, 5)
        self.assertEqual((cls, delta), (sc.C_SAME, 0.0))


class AlignmentTests(unittest.TestCase):
    def test_same_plan_and_scale_is_aligned(self):
        self.assertIsNone(sc.alignment_problem(survey(), survey()))
        png = syn.simple_png(W, H)
        self.assertIsNone(sc.alignment_problem(survey(png=png), survey(png=bytes(png))))

    def test_each_difference_is_refused_and_named(self):
        png = syn.simple_png(W, H)
        other = syn.simple_png(W, H, gray=100)
        cases = [
            (survey(), survey(w=W + 1), "different sizes"),
            (survey(png=png), survey(png=other), "not the same"),
            (survey(png=png), survey(), "not the same"),
            (survey(), survey(ppm=PPM * 1.5), "scales differ"),
            (survey(), sm.Survey(sm.Plan(W, H, None), sm.Scale(None, "m")), "scale is not set"),
        ]
        for a, b, words in cases:
            problem = sc.alignment_problem(a, b)
            self.assertIsNotNone(problem, words)
            self.assertIn(words, problem)
            with self.assertRaises(sc.CompareError):
                compare(a, b)

    def test_a_scale_that_differs_only_by_float_noise_is_aligned(self):
        self.assertIsNone(sc.alignment_problem(survey(), survey(ppm=PPM * (1 + 1e-9))))

    def test_two_blank_grids_are_compared_with_a_note(self):
        cmp = compare(survey(one(5, 5, -60)), survey(one(5, 5, -60)))
        self.assertIn("blank grids", cmp.note)
        png = syn.simple_png(W, H)
        cmp = compare(survey(one(5, 5, -60), png=png), survey(one(5, 5, -60), png=png))
        self.assertEqual(cmp.note, "")


class DifferenceMapTests(unittest.TestCase):
    def test_identical_surveys_show_everything_unchanged(self):
        s = syn.demo_survey()
        cmp = compare(s, syn.demo_survey())
        for kind in sc.DIFF_KINDS:
            counts = cmp.diffs[kind].counts()
            self.assertEqual(set(counts), {sc.C_SAME, sc.C_UNMEASURED}, kind)
            self.assertGreater(counts[sc.C_SAME], 100)
            self.assertTrue(all(d == 0 for d in cmp.diffs[kind].delta if d is not None))
        for row in cmp.shares:
            if row.verdict != sc.NOT_JUDGED:
                self.assertEqual(row.change_pp, 0.0, row.title)
                self.assertNotIn(row.verdict, (sc.IMPROVED, sc.WORSE_VERDICT), row.title)

    def test_a_ten_db_gain_is_an_improvement_only_within_the_common_radius(self):
        before = survey(one(5, 5, -70), radius=4.0)
        after = survey(one(5, 5, -60), one(16, 5, -60), radius=4.0)
        cmp = compare(before, after)
        g = cmp.diffs[hm.STRONGEST]
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 5, 5), (sc.C_BETTER, 10.0))
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 7, 5)[0], sc.C_BETTER)  # 2 m away
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 10, 5)[0], sc.C_UNMEASURED)  # 5 m away
        # the place only the after walk measured is not comparable, never "better"
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 16, 5), (sc.C_NOT_COMPARABLE, None))
        self.assertIn("after walk only", g.text_at(16 * PPM, 5 * PPM))
        for i, c in enumerate(g.classes):
            if c in (sc.C_BETTER, sc.C_MUCH_BETTER):
                x = (i % g.cols + 0.5) * g.cell_px / PPM
                y = (i // g.cols + 0.5) * g.cell_px / PPM
                self.assertLessEqual(math.hypot(x - 5, y - 5), 4.0 + g.cell_px / PPM)

    def test_a_place_measured_in_one_walk_only_is_not_comparable(self):
        before = survey(one(3, 5, -60), one(10, 5, -60), radius=2.0)
        after = survey(one(3, 5, -60), radius=2.0)
        cmp = compare(before, after)
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 3, 5)[0], sc.C_SAME)
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 10, 5), (sc.C_NOT_COMPARABLE, None))
        self.assertIn("before walk only", cmp.diffs[hm.STRONGEST].text_at(10 * PPM, 5 * PPM))
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 17, 8)[0], sc.C_UNMEASURED)

    def test_a_small_change_is_not_shown_as_improvement(self):
        before = survey(one(5, 5, -70))
        after = survey(one(5, 5, -67))  # +3 dB: inside the unchanged band
        self.assertEqual(cell_class(compare(before, after), hm.STRONGEST, 5, 5)[0], sc.C_SAME)
        after = survey(one(5, 5, -66))
        self.assertEqual(cell_class(compare(before, after), hm.STRONGEST, 5, 5)[0], sc.C_BETTER)

    def test_the_second_ap_layer_is_compared_too(self):
        before = survey(one(5, 5, -50, second=-85))
        after = survey(one(5, 5, -50, second=-70))
        cmp = compare(before, after)
        self.assertEqual(cell_class(cmp, hm.SECOND, 5, 5), (sc.C_MUCH_BETTER, 15.0))
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 5, 5)[0], sc.C_SAME)

    def test_swapping_the_walks_swaps_better_and_worse(self):
        a, b = survey(one(5, 5, -70)), survey(one(5, 5, -55))
        self.assertEqual(cell_class(compare(a, b), hm.STRONGEST, 5, 5)[0], sc.C_MUCH_BETTER)
        self.assertEqual(cell_class(compare(b, a), hm.STRONGEST, 5, 5)[0], sc.C_MUCH_WORSE)

    def test_the_common_radius_is_the_smaller_one(self):
        before = survey(one(10, 5, -60), radius=2.0)
        after = survey(one(10, 5, -60), radius=6.0)
        cmp = compare(before, after)
        self.assertEqual(cmp.radius_m, 2.0)
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 14, 5)[0], sc.C_UNMEASURED)  # 4 m: beyond
        self.assertEqual(cell_class(cmp, hm.STRONGEST, 11, 5)[0], sc.C_SAME)

    def test_a_group_name_table_is_applied_to_both_walks(self):
        a1, a2 = "02:00:00:00:01:01", "02:00:00:00:09:01"
        r = lambda b, v: sm.Reading(b, "Corp", v, 36, "5 GHz")  # noqa: E731 - test shorthand
        pts = [pt(5, 5, r(a1, -50), r(a2, -60))]
        names = {a1: "Lobby", a2: "Lobby"}  # one AP in both walks: no second AP
        cmp = sc.compare(survey(*pts), survey(*pts), sm.DEFAULT_REQUIREMENT, ap_names=names)
        self.assertEqual(cmp.diffs[hm.SECOND].before[cmp.diffs[hm.SECOND].index_at(200, 200)], -100)
        hm.set_ap_names({})

    def test_empty_walks_compare_to_nothing(self):
        cmp = compare(survey(), survey(one(5, 5, -60)))
        self.assertEqual(
            set(cmp.diffs[hm.STRONGEST].counts()), {sc.C_NOT_COMPARABLE, sc.C_UNMEASURED}
        )
        self.assertEqual(cmp.shares[0].verdict, sc.NOT_JUDGED)


class ShareTests(unittest.TestCase):
    REQ = sm.Requirement(sm.PROFILE_CUSTOM, -67, -75, 3, -80)

    def test_a_real_improvement_is_rated_and_counted_on_the_common_area_only(self):
        before = survey(one(5, 5, -80), one(15, 5, -80), radius=3.0)
        after = survey(one(5, 5, -55), radius=3.0)
        row = compare(before, after, self.REQ).shares[0]
        self.assertEqual((row.before_pct, row.after_pct, row.change_pp), (0.0, 100.0, 100.0))
        self.assertEqual(row.verdict, sc.IMPROVED)
        # the area is the circle around the one common point, not the other point's circle
        self.assertAlmostEqual(row.common_m2, math.pi * 9, delta=6.0)

    def test_a_loss_is_rated_worse(self):
        before = survey(one(5, 5, -55))
        after = survey(one(5, 5, -80))
        row = compare(before, after, self.REQ).shares[0]
        self.assertEqual((row.before_pct, row.after_pct), (100.0, 0.0))
        self.assertEqual(row.verdict, sc.WORSE_VERDICT)
        self.assertEqual(row.change_pp, -100.0)

    def test_a_change_across_the_level_inside_the_noise_band_is_not_an_improvement(self):
        before = survey(one(5, 5, -68))  # fails -67 by 1 dB
        after = survey(one(5, 5, -66))  # passes by 1 dB: both inside the noise band
        row = compare(before, after, self.REQ).shares[0]
        self.assertEqual((row.before_pct, row.after_pct), (0.0, 100.0))
        self.assertEqual(row.verdict, sc.NO_CHANGE)

    def test_a_change_just_outside_the_noise_band_is_rated(self):
        before = survey(one(5, 5, -71))  # 4 dB below -67
        after = survey(one(5, 5, -63))  # 4 dB above
        self.assertEqual(compare(before, after, self.REQ).shares[0].verdict, sc.IMPROVED)

    def test_not_heard_never_counts_as_meeting_a_level(self):
        before = survey(one(5, 5, -55))  # no second AP at all
        after = survey(one(5, 5, -55))
        row = compare(before, after, self.REQ).shares[1]
        self.assertEqual((row.before_pct, row.after_pct), (0.0, 0.0))

    def test_the_change_is_never_better_than_the_rounded_shares_show(self):
        rng = random.Random(11)
        for _ in range(30):
            pts_b = [
                one(rng.uniform(1, 19), rng.uniform(1, 9), rng.randint(-85, -55)) for _ in range(6)
            ]
            pts_a = [one(p.x / PPM, p.y / PPM, rng.randint(-85, -55)) for p in pts_b]
            row = compare(survey(*pts_b), survey(*pts_a), self.REQ).shares[0]
            if row.common_m2 is None:
                continue
            self.assertLessEqual(row.change_pp, round(row.after_pct - row.before_pct, 1) + 1e-9)

    def test_cochannel_change_is_shown_but_not_rated(self):
        crowd = [rd(1, -50), rd(2, -55), rd(3, -60), rd(4, -62)]  # four APs on channel 36
        before = survey(pt(5, 5, *crowd))
        after = survey(pt(5, 5, rd(1, -50)))
        row = compare(before, after, self.REQ).shares[2]
        self.assertEqual((row.before_pct, row.after_pct), (0.0, 100.0))
        self.assertEqual(row.verdict, sc.NOT_RATED)

    def test_an_unjudged_point_means_the_row_is_never_an_improvement(self):
        unknown = sm.Reading("02:00:00:00:01:01", "Corp", -50, None, "5 GHz")
        before = survey(pt(5, 5, unknown), pt(15, 5, rd(1, -50)))
        after = survey(pt(5, 5, rd(1, -50)), pt(15, 5, rd(1, -50)))
        row = compare(before, after, self.REQ).shares[2]
        self.assertEqual(row.verdict, sc.PART_JUDGED)
        for r in compare(before, after, self.REQ).shares:
            self.assertNotEqual(r.verdict == sc.IMPROVED and r.kind == an.KIND_COCHANNEL, True)


class ComparisonObjectTests(unittest.TestCase):
    def test_it_holds_frozen_copies_and_a_coverage_survey_of_both_walks(self):
        before, after = survey(one(5, 5, -60)), survey(one(15, 5, -60))
        cmp = compare(before, after)
        cover = cmp.coverage_survey()
        self.assertEqual(len(cover.points), 2)
        self.assertEqual(cover.radius_m, cmp.radius_m)

    def test_the_token_changes_when_either_walk_changes(self):
        a, b = survey(one(5, 5, -60)), survey(one(5, 5, -60))
        t1 = compare(a, b).token
        a.points.append(one(8, 5, -60))
        self.assertNotEqual(compare(a, b).token, t1)


if __name__ == "__main__":
    unittest.main()
