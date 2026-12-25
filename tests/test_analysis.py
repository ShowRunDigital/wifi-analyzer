"""Requirements, results, findings, inventory, the names file and the schema 2 survey file.
No Qt. Synthetic data only."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from wifi_analyzer import analysis as an
from wifi_analyzer import apnames, export, survey_file
from wifi_analyzer import heatmap as hm
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

PPM = 40.0


def rd(bssid, rssi, ssid="Corp", channel=36, band="5 GHz"):
    return sm.Reading(bssid=bssid, ssid=ssid, rssi_dbm=rssi, channel=channel, band=band)


def pt(x_m, y_m, *readings, t=1_700_000_000.0):
    return sm.Point(x=x_m * PPM, y=y_m * PPM, time=t, readings=tuple(readings))


def bss(n, last="1"):
    """A BSSID; different n give different radios, `last` is the digit that is grouped."""
    return f"02:00:00:00:{n:02x}:0{last}"


def survey(*points, req=None, w=1600, h=1000, ppm=PPM, radius=8.0):
    s = sm.Survey(sm.Plan(w, h, None), sm.Scale(ppm, "m"), list(points), radius_m=radius)
    if req is not None:
        s.requirement = req
    return s


VOICE = sm.PRESETS[sm.PROFILE_VOICE]


def good_point(x, y):
    """Two APs on different channels, both strong."""
    return pt(x, y, rd(bss(1), -50, channel=36), rd(bss(2), -55, channel=149))


class DefaultsTests(unittest.TestCase):
    def test_three_profiles_and_custom_with_project_defaults(self):
        self.assertEqual(
            [p for p in sm.PROFILES],
            ["Voice and video", "General data", "Handheld scanners", "Custom"],
        )
        self.assertEqual(set(sm.PRESETS), set(sm.PROFILES))
        self.assertEqual(sm.DEFAULT_REQUIREMENT.primary_dbm, sm.DEFAULT_LEVEL_DBM)

    def test_values_are_validated(self):
        ok = sm.Requirement("Custom", -70, -75, 3, -80)
        for bad in (
            {"profile": "Nope"},
            {"primary_dbm": -101},
            {"primary_dbm": -19},
            {"second_dbm": "x"},
            {"cochannel_max": 0},
            {"cochannel_max": 21},
            {"cochannel_dbm": True},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                replace(ok, **bad)

    def test_changing_the_requirement_marks_the_survey_changed(self):
        s = survey()
        s.mark_clean()
        s.set_requirement(s.requirement)
        self.assertFalse(s.dirty)
        s.set_requirement(sm.PRESETS[sm.PROFILE_DATA])
        self.assertTrue(s.dirty)


class AcceptanceExamples(unittest.TestCase):
    """The examples the task names, one by one."""

    def test_one_point_at_minus_80_fails_primary_and_lists_a_weak_area(self):
        a = an.analyse(survey(pt(5, 5, rd(bss(1), -80)), req=VOICE))
        primary = a.checks[0]
        self.assertEqual((primary.kind, primary.passed), ("primary", False))
        self.assertEqual(primary.failing_points, (1,))
        self.assertIs(a.passed, False)
        weak = [f for f in a.findings if f.kind == an.FINDING_WEAK]
        self.assertEqual(len(weak), 1)
        self.assertEqual(weak[0].points, (1,))
        self.assertIn("point 1", weak[0].where)
        self.assertIn("-67", weak[0].detail)
        self.assertTrue(weak[0].next_step)

    def test_a_single_ap_heard_everywhere_fails_second_ap_coverage(self):
        pts = [pt(x, 5, rd(bss(1), -50)) for x in (2, 6, 10)]
        a = an.analyse(survey(*pts, req=VOICE))
        by = {c.kind: c for c in a.checks}
        self.assertTrue(by["primary"].passed)
        self.assertFalse(by["second"].passed)
        self.assertEqual(by["second"].failing_points, (1, 2, 3))
        self.assertEqual(by["second"].worst, "not heard")
        self.assertEqual([f.kind for f in a.findings], [an.FINDING_SECOND])

    def test_three_radios_on_channel_36_above_the_level_exceed_a_maximum_of_2(self):
        three = (rd(bss(1), -50), rd(bss(2), -55), rd(bss(3), -60))
        req = replace(VOICE, cochannel_max=2, cochannel_dbm=-70)
        a = an.analyse(survey(pt(5, 5, *three), req=req))
        co = a.checks[2]
        self.assertFalse(co.passed)
        self.assertEqual(co.worst, "3 APs on one channel")
        f = [x for x in a.findings if x.kind == an.FINDING_COCHANNEL]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].points, (1,))
        self.assertEqual(f[0].aps, (1, 2, 3))
        self.assertIn("channel 36", f[0].title)
        # exactly the maximum is allowed, and a lower level that hides one of them is too
        ok = an.analyse(survey(pt(5, 5, *three), req=replace(req, cochannel_max=3)))
        self.assertTrue(ok.checks[2].passed)
        low = an.analyse(survey(pt(5, 5, *three), req=replace(req, cochannel_dbm=-58)))
        self.assertTrue(low.checks[2].passed)

    def test_a_24_ghz_ap_on_channel_3_is_listed_and_1_6_11_are_not(self):
        pts = [
            pt(
                5,
                5,
                rd(bss(1), -50, channel=1, band="2.4 GHz"),
                rd(bss(2), -50, channel=6, band="2.4 GHz"),
                rd(bss(3), -50, channel=11, band="2.4 GHz"),
                rd(bss(4), -60, channel=3, band="2.4 GHz"),
                rd(bss(5), -60, channel=None, band="2.4 GHz"),
                rd(bss(6), -60, channel=3, band="5 GHz"),
            )
        ]
        a = an.analyse(survey(*pts, req=VOICE))
        f = [x for x in a.findings if x.kind == an.FINDING_BAND24]
        self.assertEqual(len(f), 1)
        numbers = {e.number: e for e in a.inventory}
        self.assertEqual({numbers[n].channel for n in f[0].aps}, {3})
        self.assertEqual(len(f[0].aps), 1)
        self.assertIn("1, 6 and 11", f[0].detail)  # labelled as the usual plan
        self.assertIn("local rules", f[0].detail)

    def test_nothing_wrong_gives_a_pass_and_no_findings(self):
        a = an.analyse(survey(good_point(5, 5), good_point(10, 5), req=VOICE))
        self.assertIs(a.passed, True)
        self.assertEqual(a.findings, ())
        self.assertTrue(all(c.share_pct == 100.0 for c in a.checks))


class NeverBetterThanMeasured(unittest.TestCase):
    def test_a_cell_that_holds_a_passing_and_a_failing_point_is_the_failing_one(self):
        """Only that one cell is painted (the radius is smaller than a cell), so the result
        is decided by the worst-of-cell rule alone and by nothing around it."""
        good_readings = good_point(0, 0).readings
        for order in (0, 1):
            good = sm.Point(3000.0, 2000.0, 1.0, good_readings)
            bad = sm.Point(3004.0, 2000.0, 1.0, (rd(bss(1), -90),))
            s = sm.Survey(
                sm.Plan(6000, 4000, None),
                sm.Scale(10.0, "m"),
                [good, bad] if order == 0 else [bad, good],
                radius_m=1.0,
                requirement=VOICE,
            )
            a = an.analyse(s)
            grid = a.grids["primary"]
            self.assertGreater(grid.cell_px, 4 * 2)
            painted = [i for i, v in enumerate(grid.values) if v is not None]
            self.assertEqual(painted, [grid.index_at(good.x, good.y)])
            self.assertEqual(grid.values[painted[0]], -90.0)
            self.assertFalse(a.checks[0].passed, order)
            self.assertEqual(a.checks[0].share_pct, 0.0)

    def test_a_passing_and_a_failing_point_in_one_cell_of_a_large_plan_fail(self):
        """The review finding: on a big plan a cell is several pixels wide and two points can
        share it. The cell shows the worst, so the share can never read as a pass."""
        w, h = 6000, 4000
        for order in (0, 1):
            good, bad = pt(10, 10, *good_point(10, 10).readings), pt(10.05, 10, rd(bss(1), -90))
            pts = [good, bad] if order == 0 else [bad, good]
            a = an.analyse(survey(*pts, req=VOICE, w=w, h=h))
            grid = a.grids["primary"]
            self.assertGreater(grid.cell_px, 1)
            self.assertEqual(grid.index_at(good.x, good.y), grid.index_at(bad.x, bad.y))
            self.assertFalse(a.checks[0].passed, order)
            self.assertLess(a.checks[0].share_pct, 100.0)

    def test_one_failing_cell_among_thousands_is_never_shown_as_100_percent(self):
        pts = [good_point(x, y) for x in range(2, 38, 2) for y in range(2, 24, 2)]
        pts.append(pt(20.5, 12.5, rd(bss(1), -80)))
        a = an.analyse(survey(*pts, req=VOICE))
        share = a.checks[0].share_pct
        self.assertFalse(a.checks[0].passed)
        self.assertLessEqual(share, 99.9)
        self.assertGreater(share, 90.0)

    def test_the_share_is_rounded_down_not_up(self):
        a = an.analyse(survey(pt(5, 5, rd(bss(1), -50)), pt(30, 5, rd(bss(1), -80)), req=VOICE))
        c = a.checks[0]
        exact = 100.0 * (1 - c.failing_m2 / c.measured_m2)
        self.assertLessEqual(c.share_pct, exact + 1e-9)
        self.assertGreater(c.share_pct, exact - 0.1 - 1e-9)

    def test_equal_readings_exactly_at_the_level_pass_despite_float_noise(self):
        pts = [pt(x, y, rd(bss(1), -67), rd(bss(2), -72)) for x in (3, 7, 11, 13) for y in (4, 9)]
        req = replace(VOICE, cochannel_max=3)
        a = an.analyse(survey(*pts, req=req))
        self.assertTrue(a.checks[0].passed)
        self.assertTrue(a.checks[1].passed)
        self.assertEqual(a.checks[0].share_pct, 100.0)

    def test_one_dbm_below_the_level_fails(self):
        a = an.analyse(survey(pt(5, 5, rd(bss(1), -68)), req=VOICE))
        self.assertFalse(a.checks[0].passed)

    def test_not_heard_never_meets_a_level_even_the_lowest(self):
        req = replace(VOICE, second_dbm=-100)
        a = an.analyse(survey(pt(5, 5, rd(bss(1), -50)), req=req))
        self.assertFalse(a.checks[1].passed)
        self.assertFalse(an.signal_ok(float(sm.NOT_HEARD_DBM), -100))

    def test_a_point_with_no_ap_at_all_is_a_weak_area_that_says_so(self):
        a = an.analyse(survey(pt(5, 5), req=VOICE))
        weak = [f for f in a.findings if f.kind == an.FINDING_WEAK][0]
        self.assertIn("no AP was heard", weak.detail)
        self.assertFalse(a.checks[0].passed)


class RoundingAndWeights(unittest.TestCase):
    def test_one_failing_cell_among_2100_is_99_9_not_100(self):
        """100 * 2099 / 2100 = 99.952: round() would print 100.0, floor gives 99.9."""
        w, h = 8192, 4096
        s = sm.Survey(sm.Plan(w, h, None), sm.Scale(20.0, "m"), radius_m=1.0, requirement=VOICE)
        cell = 53  # ceil(sqrt(8192 * 4096 / 12000)); checked below
        cols = -(-w // cell)
        good = good_point(0, 0).readings
        for n in range(2100):
            x, y = (n % cols + 0.5) * cell, (n // cols + 0.5) * cell
            s.points.append(sm.Point(x, y, 1.0, (rd(bss(1), -90),) if n == 7 else good))
        a = an.analyse(s)
        grid = a.grids["primary"]
        self.assertEqual(grid.cell_px, cell)
        self.assertEqual(sum(v is not None for v in grid.values), 2100)
        c = a.checks[0]
        self.assertFalse(c.passed)
        self.assertEqual(c.share_pct, 99.9)
        self.assertEqual(round(100.0 * 2099 / 2100, 1), 100.0)  # why the test exists

    def test_cells_that_stick_out_of_the_plan_count_for_the_part_that_is_on_it(self):
        # 1005 px wide: cells of 10 px, so the last column is 5 px wide (half a cell). The
        # radius (2 px) is smaller than a cell: only the cells that hold a point are measured.
        s = sm.Survey(sm.Plan(1005, 1000, None), sm.Scale(2.0, "m"), radius_m=1.0)
        s.requirement = VOICE
        s.points.append(sm.Point(505.0, 505.0, 1.0, good_point(0, 0).readings))
        s.points.append(sm.Point(1002.0, 505.0, 1.0, (rd(bss(1), -90),)))
        a = an.analyse(s)
        g = a.grids["primary"]
        self.assertEqual((g.cell_px, g.cols), (10, 101))
        c = a.checks[0]
        cell_m2 = (10 / 2.0) ** 2
        self.assertAlmostEqual(c.measured_m2, 1.5 * cell_m2)  # a full cell and half a cell
        self.assertAlmostEqual(c.failing_m2, 0.5 * cell_m2)
        self.assertEqual(c.share_pct, 66.6)  # unweighted it would be 50.0


class NonStandardChannels(unittest.TestCase):
    def test_every_24_ghz_channel_but_1_6_11_is_listed(self):
        for ch in (2, 3, 4, 5, 7, 8, 9, 10, 12, 13, 14):
            a = an.analyse(survey(pt(5, 5, rd(bss(1), -50, channel=ch, band="2.4 GHz")), req=VOICE))
            f = [x for x in a.findings if x.kind == an.FINDING_BAND24]
            self.assertEqual(len(f), 1, ch)
            self.assertIn(f"channel {ch}", f[0].detail)
        for ch in (1, 6, 11):
            a = an.analyse(survey(pt(5, 5, rd(bss(1), -50, channel=ch, band="2.4 GHz")), req=VOICE))
            self.assertFalse([x for x in a.findings if x.kind == an.FINDING_BAND24], ch)

    def test_the_cap_starts_exactly_above_the_limit(self):
        limit = an.MAX_POINTS_LISTED
        for n, more in ((limit, None), (limit + 1, 1)):
            readings = [rd(bss(i), -50 - i, channel=3, band="2.4 GHz") for i in range(n)]
            a = an.analyse(survey(pt(5, 5, *readings), req=VOICE))
            f = [x for x in a.findings if x.kind == an.FINDING_BAND24][0]
            self.assertEqual(len(f.aps), n)
            self.assertEqual(f.detail.count(" on channel "), limit)
            for text in (f.detail, f.where):
                if more is None:
                    self.assertNotIn(" more (", text, n)
                else:
                    self.assertIn(f"and {more} more (see the AP inventory)", text)

    def test_other_bands_with_the_same_numbers_are_not_24_ghz(self):
        r = [rd(bss(i), -50, channel=3, band=b) for i, b in ((1, "5 GHz"), (2, "6 GHz"))]
        a = an.analyse(survey(pt(5, 5, *r), req=VOICE))
        self.assertFalse([x for x in a.findings if x.kind == an.FINDING_BAND24])

    def test_a_long_list_is_counted_not_cut_off(self):
        readings = [
            rd(bss(i), -50 - i, channel=(2, 4, 12)[i % 3], band="2.4 GHz") for i in range(40)
        ]
        a = an.analyse(survey(pt(5, 5, *readings), req=VOICE))
        f = [x for x in a.findings if x.kind == an.FINDING_BAND24][0]
        self.assertEqual(len(f.aps), len(a.inventory))
        self.assertIn(f"and {len(f.aps) - an.MAX_POINTS_LISTED} more", f.detail)
        self.assertIn(f"and {len(f.aps) - an.MAX_POINTS_LISTED} more", f.where)
        self.assertEqual(f.detail.count(" on channel "), an.MAX_POINTS_LISTED)  # no more listed
        weak = an.analyse(survey(*[pt(1 + i, 1, rd(bss(1), -90)) for i in range(30)], req=VOICE))
        where = [x for x in weak.findings if x.kind == an.FINDING_WEAK][0].where
        self.assertIn("and 18 more", where)


class UnknownChannel(unittest.TestCase):
    """The strongest AP's channel is unknown: the co-channel rule cannot be applied there, and
    that must never read as a pass."""

    def two_aps_one_unknown(self, x=5):
        return pt(x, 5, rd(bss(1), -50, channel=None, band="unknown"), rd(bss(2), -55, channel=149))

    def test_not_a_silent_pass(self):
        a = an.analyse(survey(self.two_aps_one_unknown(), req=VOICE))
        co = a.checks[2]
        self.assertIsNone(co.passed)
        self.assertEqual(co.unjudged_points, (1,))
        self.assertIn("not judged", co.worst)
        self.assertIsNone(co.share_pct)
        self.assertIsNone(a.passed)  # nothing failed, yet not a PASS
        self.assertIn("Not fully judged", a.note)
        self.assertIsNone(a.grids["cochannel"])
        f = [x for x in a.findings if x.kind == an.FINDING_UNJUDGED]
        self.assertEqual((len(f), f[0].points), (1, (1,)))
        self.assertIn("not a pass", f[0].detail)

    def test_only_the_unknown_points_are_left_out(self):
        crowded = (rd(bss(1), -50), rd(bss(2), -55), rd(bss(3), -60))
        s = survey(self.two_aps_one_unknown(2), pt(30, 5, *crowded), req=VOICE)
        a = an.analyse(s)
        co = a.checks[2]
        self.assertFalse(co.passed)  # the judged point is crowded
        self.assertEqual((co.failing_points, co.unjudged_points), ((2,), (1,)))
        self.assertIs(a.passed, False)
        self.assertGreater(co.share_pct, -1)
        grid = a.grids["cochannel"]
        self.assertIsNone(grid.value_at(2 * PPM, 5 * PPM))  # nothing painted at the unjudged one

    def test_a_gap_next_to_a_pass_is_never_a_pass(self):
        # one point fine, one point whose strongest AP's channel is unknown
        a = an.analyse(survey(self.two_aps_one_unknown(2), good_point(30, 5), req=VOICE))
        co = a.checks[2]
        self.assertEqual(co.unjudged_points, (1,))
        self.assertGreater(co.measured_m2, 0)  # the good point was judged
        self.assertEqual(co.failing_points, ())  # and nothing judged failed
        self.assertIsNone(co.passed)  # the check itself carries it, not only the headline
        self.assertEqual(co.verdict, "NOT FULLY JUDGED")
        self.assertIsNone(a.passed)
        self.assertIn("Not fully judged", a.note)
        self.assertEqual([c.verdict for c in a.checks[:2]], ["PASS", "PASS"])

    def test_the_verdict_words(self):
        base = an.analyse(survey(good_point(5, 5), req=VOICE)).checks[2]
        self.assertEqual(base.verdict, "PASS")
        from dataclasses import replace

        self.assertEqual(replace(base, passed=False).verdict, "FAIL")
        self.assertEqual(replace(base, passed=None, measured_m2=None).verdict, "NOT JUDGED")
        gap = replace(base, passed=None, unjudged_points=(1,))
        self.assertEqual(gap.verdict, "NOT FULLY JUDGED")

    def test_a_clean_survey_with_every_channel_known_still_passes(self):
        a = an.analyse(survey(good_point(5, 5), req=VOICE))
        self.assertIs(a.passed, True)
        self.assertEqual(a.checks[2].unjudged_points, ())


class NotJudged(unittest.TestCase):
    def test_no_scale_means_no_pass_or_fail_but_still_an_inventory(self):
        s = survey(good_point(5, 5))
        s.scale = sm.Scale(None, "m")
        a = an.analyse(s)
        self.assertIsNone(a.passed)
        self.assertEqual(a.checks, ())
        self.assertIn("scale", a.note)
        self.assertEqual(len(a.inventory), 2)

    def test_no_points_means_not_judged(self):
        a = an.analyse(survey())
        self.assertIsNone(a.passed)
        self.assertIn("no measured points", a.note)
        self.assertEqual((a.findings, a.inventory), ((), ()))


class InventoryTests(unittest.TestCase):
    def test_one_radio_per_ap_key_with_all_the_columns(self):
        x = [bss(1, d) for d in "123"]  # one radio, three SSIDs
        p1 = pt(
            1,
            1,
            rd(x[0], -60, "A"),
            rd(x[1], -58, "B"),
            rd(x[2], -70, "A"),
            rd(bss(2), -45, "C", 149),
        )
        p2 = pt(9, 1, rd(x[0], -50, "A"))
        a = an.analyse(survey(p1, p2, req=VOICE))
        self.assertEqual(len(a.inventory), 2)
        e = [e for e in a.inventory if e.channel == 36][0]
        self.assertEqual(e.bssids, tuple(x))
        self.assertEqual(e.ssids, ("A", "B"))
        self.assertEqual(
            (e.band, e.strongest_dbm, e.strongest_point, e.points_heard), ("5 GHz", -50, 2, 2)
        )
        self.assertEqual(a.inventory[0].channel, 149)  # strongest first, numbered from 1
        self.assertEqual([e.number for e in a.inventory], [1, 2])

    def test_names_override_the_grouping_and_label_each_radio(self):
        try:
            b24 = rd(bss(1, "1"), -50, "A", 6, "2.4 GHz")
            b5 = rd(bss(2, "1"), -52, "A", 36, "5 GHz")
            other = rd(bss(3, "1"), -60, "B", 36, "5 GHz")
            s = survey(pt(1, 1, b24, b5, other), req=VOICE)
            s.ap_names = {b24.bssid: "lobby", b5.bssid: "lobby"}
            a = an.analyse(s)
            names = {(e.band, e.name) for e in a.inventory}
            self.assertEqual(names, {("2.4 GHz", "lobby"), ("5 GHz", "lobby"), ("5 GHz", "")})
            # lobby's two radios are ONE AP for the second-AP rule: the second AP is "B"
            self.assertEqual(a.values["second"], [-60.0])
        finally:
            hm.set_ap_names({})

    def test_one_surveys_names_never_leak_into_the_next_analysis(self):
        try:
            r1, r2 = rd(bss(1), -50, "A"), rd(bss(2), -60, "B")
            named = survey(pt(1, 1, r1, r2), req=VOICE)
            named.ap_names = {r1.bssid: "x", r2.bssid: "x"}
            self.assertEqual(an.analyse(named).values["second"], [-100.0])  # one AP
            plain = survey(pt(1, 1, r1, r2), req=VOICE)
            self.assertEqual(an.analyse(plain).values["second"], [-60.0])  # two APs
        finally:
            hm.set_ap_names({})


class TokenAndSnapshot(unittest.TestCase):
    def test_the_token_changes_with_everything_a_result_depends_on(self):
        s = survey(good_point(5, 5), req=VOICE)
        base = an.survey_token(s)
        self.assertEqual(base, an.survey_token(s))
        changed = []
        s.add_point(good_point(9, 9))
        changed.append(an.survey_token(s))
        s.radius_m = 5.0
        changed.append(an.survey_token(s))
        s.scale = sm.Scale(30.0, "m")
        changed.append(an.survey_token(s))
        s.ap_names = {bss(1): "n"}
        changed.append(an.survey_token(s))
        changed.append(an.survey_token(s, sm.PRESETS[sm.PROFILE_DATA]))
        self.assertEqual(len({base, *changed}), 6)

    def test_a_result_keeps_its_own_copy_of_the_survey(self):
        s = survey(good_point(5, 5), req=VOICE)
        a = an.analyse(s)
        s.add_point(good_point(9, 9))
        s.set_requirement(sm.PRESETS[sm.PROFILE_DATA])
        self.assertEqual(len(a.snapshot.points), 1)
        self.assertEqual(a.snapshot.requirement, VOICE)
        self.assertNotEqual(a.token, an.survey_token(s))

    def test_the_demo_survey_is_judged(self):
        a = an.analyse(syn.demo_survey())
        self.assertIs(a.passed, False)
        self.assertEqual(len(a.checks), 3)
        self.assertTrue(a.findings)
        self.assertGreaterEqual(len(a.inventory), 4)


def drop_planning(doc):
    """An older schema has none of the planning fields (schema 4) nor the active ones (5)."""
    for key in ("walls", "virtual_aps", "wall_losses", "exponent_n", "sticky_gap_db"):
        doc.pop(key, None)
    for p in doc["points"]:
        p.pop("active", None)


class FileSchemaTests(unittest.TestCase):
    def sample(self):
        s = survey(good_point(5, 5), req=sm.PRESETS[sm.PROFILE_SCANNERS])
        s.ap_names = {bss(1): "lobby", bss(2): "caf\u00e9"}
        return s

    def test_requirement_and_names_round_trip(self):
        s = self.sample()
        back = survey_file.loads(survey_file.dumps(s))
        self.assertEqual(back, s)
        self.assertEqual(back.requirement.profile, "Handheld scanners")
        self.assertEqual(back.ap_names, s.ap_names)
        self.assertEqual(json.loads(survey_file.dumps(s))["schema"], survey_file.SCHEMA)

    def test_a_schema_1_file_still_opens_and_keeps_its_pass_level(self):
        doc = json.loads(survey_file.dumps(self.sample()))
        doc["schema"] = 1
        del doc["requirement"], doc["ap_names"], doc["ap_positions"]
        drop_planning(doc)
        doc["level_dbm"] = -71
        back = survey_file.loads(json.dumps(doc))
        self.assertEqual(back.requirement.profile, "Custom")
        self.assertEqual(back.requirement.primary_dbm, -71)
        self.assertEqual(back.ap_names, {})
        self.assertEqual(len(back.points), 1)

    def test_schema_1_cannot_carry_schema_2_fields(self):
        doc = json.loads(survey_file.dumps(self.sample()))
        doc["schema"] = 1
        with self.assertRaises(survey_file.SurveyFileError):
            survey_file.loads(json.dumps(doc))

    def test_the_demo_survey_from_an_old_file_is_the_same_survey(self):
        s = syn.demo_survey()
        doc = json.loads(survey_file.dumps(s))
        doc["schema"] = 1
        del doc["requirement"], doc["ap_names"], doc["ap_positions"]
        drop_planning(doc)
        back = survey_file.loads(json.dumps(doc))
        # an old file has no active data: the points are the same without it
        self.assertEqual(back.points, [replace(p, active=None) for p in s.points])
        self.assertEqual(back.level_dbm, s.level_dbm)

    def refuse(self, fn, why):
        doc = json.loads(survey_file.dumps(self.sample()))
        fn(doc)
        with self.assertRaises(survey_file.SurveyFileError, msg=why):
            survey_file.loads(json.dumps(doc))

    def test_bad_requirements_and_names_are_refused(self):
        r = "requirement"
        cases = {
            "not an object": lambda d: d.update({r: []}),
            "unknown profile": lambda d: d[r].update(profile="Nope"),
            "missing field": lambda d: d[r].pop("primary_dbm"),
            "extra field": lambda d: d[r].update(extra=1),
            "level too low": lambda d: d[r].update(primary_dbm=-200),
            "level a float": lambda d: d[r].update(second_dbm=-70.5),
            "level a bool": lambda d: d[r].update(cochannel_dbm=True),
            "max zero": lambda d: d[r].update(cochannel_max=0),
            "max huge": lambda d: d[r].update(cochannel_max=10**30),
            "names a list": lambda d: d.update(ap_names=[]),
            "bssid bad": lambda d: d["ap_names"].update({"nope": "x"}),
            "name empty": lambda d: d["ap_names"].update({bss(5): ""}),
            "name long": lambda d: d["ap_names"].update({bss(5): "x" * 65}),
            "name number": lambda d: d["ap_names"].update({bss(5): 5}),
            "too many names": lambda d: d.update(
                ap_names={
                    f"02:00:00:{i >> 16 & 255:02x}:{i >> 8 & 255:02x}:{i & 255:02x}": "n"
                    for i in range(sm.MAX_AP_NAMES + 1)
                }  # fmt: skip
            ),
        }
        for why, fn in cases.items():
            self.refuse(fn, why)

    def test_names_have_control_characters_removed(self):
        doc = json.loads(survey_file.dumps(self.sample()))
        doc["ap_names"][bss(1)] = "a\u202eb\x1bc"
        back = survey_file.loads(json.dumps(doc))
        self.assertEqual(back.ap_names[bss(1)], "abc")


class NamesFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wf-names-16-")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data, name="names.csv"):
        path = self.dir / name
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def refused(self, data, why, **kw):
        with self.assertRaises(apnames.NamesFileError, msg=why) as cm:
            apnames.load_names(self.write(data, **kw))
        self.assertTrue(str(cm.exception))
        self.assertNotIn("Traceback", str(cm.exception))
        return str(cm.exception)

    def test_a_good_file_with_header_dashes_capitals_and_a_bom(self):
        text = "\ufeffBSSID,Name\n02-AA-BB-CC-DD-01,Lobby\n\n02:aa:bb:cc:dd:02,Caf\u00e9 2\n"
        got = apnames.load_names(self.write(text))
        self.assertEqual(got, {"02:aa:bb:cc:dd:01": "Lobby", "02:aa:bb:cc:dd:02": "Caf\u00e9 2"})

    def test_a_file_without_a_header_and_the_same_name_twice(self):
        got = apnames.load_names(self.write("02:00:00:00:00:01,x\n02:00:00:00:00:02,x\n"))
        self.assertEqual(set(got.values()), {"x"})

    def test_a_line_break_inside_a_quoted_name_is_a_space_not_nothing(self):
        got = apnames.load_names(
            self.write('02:00:00:00:00:01,"a\nb"\n02:00:00:00:00:02,"c\r\n\td"\n')
        )
        self.assertEqual(got, {"02:00:00:00:00:01": "a b", "02:00:00:00:00:02": "c d"})

    def test_a_quoted_name_with_a_comma(self):
        got = apnames.load_names(self.write('02:00:00:00:00:01,"Hall, east"\n'))
        self.assertEqual(got["02:00:00:00:00:01"], "Hall, east")

    def test_every_way_a_file_can_be_wrong_is_refused_with_a_line_number(self):
        self.assertIn("Line 2", self.refused("bssid,name\nnot-a-bssid,x\n", "bad bssid"))
        self.assertIn("Line 1", self.refused("02:00:00:00:00:01\n", "one column"))
        self.assertIn("Line 1", self.refused("02:00:00:00:00:01,a,b\n", "three columns"))
        self.assertIn("Line 2", self.refused("02:00:00:00:00:01,a\n02:00:00:00:00:02,\n", "empty"))
        self.assertIn("Line 1", self.refused(f"02:00:00:00:00:01,{'x' * 65}\n", "long name"))
        self.assertIn(
            "Line 2",
            self.refused("02:00:00:00:00:01,a\n02:00:00:00:00:01,b\n", "conflicting duplicate"),
        )
        self.assertIn("Line 2", self.refused("bssid,name\nbssid,name\n", "a second header"))
        self.refused("02:00:00:00:00:01,\x1b\u202e\n", "name that is only control characters")

    def test_encoding_nulls_and_broken_csv(self):
        self.assertIn("UTF-8", self.refused(b"02:00:00:00:00:01,caf\xe9\n", "latin-1"))
        self.assertIn("UTF-8", self.refused("02:00:00:00:00:01,x\n".encode("utf-16"), "utf-16"))
        self.refused(b"02:00:00:00:00:01,a\x00b\n", "null byte")
        self.refused('02:00:00:00:00:01,"unterminated\n', "unbalanced quote")
        self.refused("02:00:00:00:00:01," + "x" * 200_000 + "\n", "a field over the csv limit")

    def test_size_and_row_limits(self):
        big = b"#" * (apnames.MAX_FILE_BYTES + 1)
        self.assertIn("too large", self.refused(big, "file too big"))
        rows = "".join(
            f"02:00:{i >> 16 & 255:02x}:{i >> 8 & 255:02x}:{i & 255:02x}:01,n\n"
            for i in range(apnames.MAX_ROWS + 1)
        )
        self.assertLess(len(rows), apnames.MAX_FILE_BYTES)
        self.assertIn("more than", self.refused(rows, "too many rows"))
        ok = apnames.load_names(self.write(rows[: rows.rindex("\n", 0, len(rows) - 1) + 1]))
        self.assertEqual(len(ok), apnames.MAX_ROWS)

    def test_a_directory_and_a_missing_file(self):
        with self.assertRaises(apnames.NamesFileError):
            apnames.load_names(self.dir)
        with self.assertRaises(apnames.NamesFileError):
            apnames.load_names(self.dir / "missing.csv")

    def test_an_empty_file_gives_no_names(self):
        self.assertEqual(apnames.load_names(self.write("")), {})
        self.assertEqual(apnames.load_names(self.write("bssid,name\n")), {})

    def test_a_formula_name_is_kept_as_text_and_neutralised_on_export(self):
        got = apnames.load_names(
            self.write('02:00:00:00:00:01,=HYPERLINK("http://host.example")\n')
        )
        s = survey(pt(1, 1, rd("02:00:00:00:00:01", -50, "=SSID()")), req=VOICE)
        s.ap_names = got
        inv = an.analyse(s).inventory
        out = self.dir / "inv.csv"
        export.inventory_to_csv(out, inv)
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("'=SSID()", text)
        self.assertNotRegex(text, r"(?m)(^|,)=")
        self.assertTrue(text.startswith("ap,name,bssids"))

    def test_exporting_the_inventory_twice_gives_the_same_file(self):
        inv = an.analyse(syn.demo_survey()).inventory
        a, b = self.dir / "a.csv", self.dir / "b.csv"
        export.inventory_to_csv(a, inv)
        export.inventory_to_csv(b, inv)
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["a.csv", "b.csv"])


if __name__ == "__main__":
    unittest.main()
