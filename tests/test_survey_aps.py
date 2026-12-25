"""Estimated and hand-placed AP positions, and the schema 3 file that stores the latter."""

import json
import math
import unittest

from wifi_analyzer import analysis as an
from wifi_analyzer import survey_aps as sa
from wifi_analyzer import survey_file as sf
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

PPM = 40.0
W, H = 800, 400


def rd(n, rssi, channel=36, band="5 GHz"):
    return sm.Reading(f"02:00:00:00:{n:02x}:01", "Corp", rssi, channel, band)


def pt(x_m, y_m, *readings):
    return sm.Point(x_m * PPM, y_m * PPM, 1.0, tuple(readings))


def survey(*points, radius=4.0):
    return sm.Survey(sm.Plan(W, H, None), sm.Scale(PPM, "m"), list(points), radius_m=radius)


def positions_of(s):
    return sa.positions(s, an.build_inventory(s))


def grid_survey(ap_xy=(10.0, 5.0), rssi_at_1m=-40.0, step=2.5):
    """A walked grid with one AP at ap_xy; the signal falls with distance."""
    pts = []
    y = 1.25
    while y < 10:
        x = 1.25
        while x < 20:
            d = max(math.hypot(x - ap_xy[0], y - ap_xy[1]), 1.0)
            pts.append(pt(x, y, rd(1, round(rssi_at_1m - 28 * math.log10(d)))))
            x += step
        y += step
    return survey(*pts)


class BoundaryTests(unittest.TestCase):
    def test_the_outer_ring_of_a_grid_is_the_edge_and_the_inside_is_not(self):
        pts = [(float(x), float(y)) for x in range(4) for y in range(4)]
        edge = sa.boundary_points(pts)
        self.assertEqual(len(edge), 12)
        self.assertNotIn((1.0, 1.0), edge)
        self.assertIn((3.0, 1.0), edge)  # on a side, not a corner

    def test_few_and_collinear_points_are_all_edge(self):
        self.assertEqual(sa.boundary_points([(1.0, 1.0)]), {(1.0, 1.0)})
        line = [(float(x), 2.0) for x in range(5)]
        self.assertEqual(sa.boundary_points(line), set(line))
        self.assertEqual(sa.boundary_points([]), set())


class EstimateTests(unittest.TestCase):
    def test_an_ap_in_the_middle_of_a_walked_grid_is_placed_near_it_with_fair_confidence(self):
        s = grid_survey()
        (pos,) = positions_of(s)
        self.assertEqual(pos.source, sa.SOURCE_ESTIMATE)
        self.assertLess(math.hypot(pos.x / PPM - 10.0, pos.y / PPM - 5.0), 1.5)
        self.assertEqual((pos.confidence, pos.reasons), (sa.CONF_FAIR, ()))
        self.assertFalse(pos.low)

    def test_an_ap_heard_strongest_at_one_corner_with_three_points_is_placed_there_and_low(self):
        s = survey(
            pt(0, 0, rd(1, -45)),
            pt(3, 0, rd(1, -62)),
            pt(0, 3, rd(1, -63)),
            pt(10, 8, rd(2, -50)),  # another AP elsewhere makes the walked area larger
            pt(20, 10, rd(2, -50)),
            pt(0, 10, rd(2, -50)),
            pt(20, 0, rd(2, -50)),
        )
        by_ap = {p.number: p for p in positions_of(s)}
        corner = next(p for p in by_ap.values() if p.x / PPM < 1.0 and p.y / PPM < 1.0)
        self.assertLess(math.hypot(corner.x, corner.y) / PPM, 0.7)
        self.assertEqual(corner.confidence, sa.CONF_LOW)
        self.assertTrue(any("edge of the walked area" in r for r in corner.reasons))
        self.assertTrue(corner.low)

    def test_heard_at_fewer_than_three_points_is_low_and_says_how_many(self):
        s = survey(
            pt(5, 5, rd(1, -45)),
            pt(8, 5, rd(1, -50)),
            pt(5, 8, rd(2, -50)),
            pt(10, 10, rd(2, -50)),
            pt(2, 2, rd(2, -50)),
            pt(15, 2, rd(2, -50)),
            pt(15, 8, rd(2, -50)),
        )
        first = next(p for p in positions_of(s) if p.points_used == 2)
        self.assertTrue(any("only 2 points" in r for r in first.reasons))
        self.assertEqual(first.confidence, sa.CONF_LOW)

    def test_one_point_places_it_exactly_there(self):
        s = survey(pt(5, 5, rd(1, -45)), pt(6, 5, rd(2, -50)), pt(7, 5, rd(2, -50)))
        pos = next(p for p in positions_of(s) if p.points_used == 1)
        self.assertEqual((pos.x, pos.y), (5 * PPM, 5 * PPM))
        self.assertTrue(any("only 1 point" in r for r in pos.reasons))

    def test_a_weak_ap_is_low_confidence(self):
        s = grid_survey(rssi_at_1m=-70.0)
        (pos,) = positions_of(s)
        self.assertEqual(pos.confidence, sa.CONF_LOW)
        self.assertTrue(any("never heard stronger" in r for r in pos.reasons))

    def test_readings_spread_far_apart_are_low_confidence(self):
        s = survey(
            pt(2, 5, rd(1, -50)),
            pt(18, 5, rd(1, -50)),
            pt(10, 2, rd(1, -52)),
            pt(10, 8, rd(1, -52)),
            pt(1, 1, rd(2, -50)),
            pt(19, 9, rd(2, -50)),
            radius=2.0,
        )
        pos = next(p for p in positions_of(s) if p.points_used == 4)
        self.assertTrue(any("spread" in r for r in pos.reasons))
        self.assertEqual(pos.confidence, sa.CONF_LOW)

    def test_an_estimate_is_never_outside_the_walked_points(self):
        s = grid_survey(ap_xy=(40.0, 5.0))  # an AP far outside the walked area
        (pos,) = positions_of(s)
        xs = [p.x for p in s.points]
        self.assertLessEqual(pos.x, max(xs))
        self.assertTrue(pos.low)

    def test_the_basis_text_names_the_reasons_and_never_claims_certainty(self):
        low = sa.ApPosition(1, 1.0, 1.0, sa.SOURCE_ESTIMATE, sa.CONF_LOW, ("a reason",), 2, None)
        fair = sa.ApPosition(1, 1.0, 1.0, sa.SOURCE_ESTIMATE, sa.CONF_FAIR, (), 4, None)
        hand = sa.ApPosition(1, 1.0, 1.0, sa.SOURCE_MANUAL, "", (), 0, None)
        self.assertIn("estimate, low confidence: a reason", sa.basis_text(low))
        self.assertIn("estimate", sa.basis_text(fair))
        self.assertNotIn("high", sa.basis_text(fair))
        self.assertEqual(sa.basis_text(hand), "placed by hand")

    def test_the_demo_survey_gets_a_position_per_radio_and_is_deterministic(self):
        a, b = an.analyse(syn.demo_survey()), an.analyse(syn.demo_survey())
        self.assertEqual(a.positions, b.positions)
        self.assertEqual(len(a.positions), len(a.inventory))
        self.assertTrue(all(p.is_estimate for p in a.positions))


class ManualTests(unittest.TestCase):
    def test_a_hand_position_wins_and_keeps_the_estimate(self):
        s = grid_survey()
        est = positions_of(s)[0]
        s.set_ap_position("02:00:00:00:01:01", 100.0, 50.0)
        (pos,) = positions_of(s)
        self.assertEqual((pos.source, pos.x, pos.y), (sa.SOURCE_MANUAL, 100.0, 50.0))
        self.assertEqual(pos.confidence, "")
        self.assertEqual(pos.estimate, (est.x, est.y))
        self.assertFalse(pos.low)

    def test_a_hand_position_follows_the_radio_when_its_channel_changes(self):
        s = grid_survey()
        s.set_ap_position("02:00:00:00:01:01", 100.0, 50.0)
        moved = sm.Survey(s.plan, s.scale, [], radius_m=s.radius_m, ap_positions=s.ap_positions)
        for p in s.points:
            moved.points.append(
                sm.Point(
                    p.x,
                    p.y,
                    p.time,
                    tuple(
                        sm.Reading(r.bssid, r.ssid, r.rssi_dbm, 100, "5 GHz") for r in p.readings
                    ),
                )
            )
        (pos,) = positions_of(moved)
        self.assertEqual((pos.source, pos.x), (sa.SOURCE_MANUAL, 100.0))

    def test_a_position_for_an_ap_that_is_not_heard_is_ignored_but_kept(self):
        s = grid_survey()
        s.set_ap_position("02:99:99:99:99:01", 10.0, 10.0)
        self.assertEqual(len(positions_of(s)), 1)
        self.assertIn("02:99:99:99:99:01", s.ap_positions)

    def test_setting_and_clearing_marks_the_survey_changed_only_when_it_changes(self):
        s = survey()
        s.mark_clean()
        s.set_ap_position("02:00:00:00:01:01", 1.0, 2.0)
        self.assertTrue(s.dirty)
        s.mark_clean()
        s.set_ap_position("02:00:00:00:01:01", 1.0, 2.0)
        self.assertFalse(s.dirty)
        self.assertTrue(s.clear_ap_position("02:00:00:00:01:01"))
        self.assertFalse(s.clear_ap_position("02:00:00:00:01:01"))

    def test_a_hand_position_makes_an_earlier_result_out_of_date(self):
        s = grid_survey()
        t1 = an.survey_token(s)
        s.set_ap_position("02:00:00:00:01:01", 100.0, 50.0)
        self.assertNotEqual(an.survey_token(s), t1)
        self.assertEqual(an.snapshot_of(s).ap_positions, s.ap_positions)


class FileTests(unittest.TestCase):
    def doc(self, **extra):
        d = sf.survey_to_doc(grid_survey())
        d.update(extra)
        return d

    def test_positions_survive_a_save_and_open(self):
        s = grid_survey()
        s.set_ap_position("02:00:00:00:01:01", 123.5, 45.0)
        again = sf.loads(sf.dumps(s))
        self.assertEqual(again.ap_positions, {"02:00:00:00:01:01": (123.5, 45.0)})
        self.assertEqual(again, s)
        self.assertEqual(json.loads(sf.dumps(s))["schema"], sf.SCHEMA)

    def test_an_older_file_without_positions_still_opens(self):
        for schema in (1, 2):
            d = self.doc()
            d["schema"] = schema
            del d["ap_positions"]
            for key in ("walls", "virtual_aps", "wall_losses", "exponent_n", "sticky_gap_db"):
                del d[key]  # the planning fields came with schema 4, the active ones with 5
            for p in d["points"]:
                p.pop("active", None)
            if schema == 1:
                del d["requirement"], d["ap_names"]
            s = sf.survey_from_doc(d)
            self.assertEqual(s.ap_positions, {})

    def test_an_old_schema_with_the_new_field_is_refused(self):
        d = self.doc()
        d["schema"] = 2
        with self.assertRaises(sf.SurveyFileError):
            sf.survey_from_doc(d)

    def test_a_newer_schema_is_refused_with_a_clear_message(self):
        d = self.doc()
        d["schema"] = sf.SCHEMA + 1
        with self.assertRaisesRegex(sf.SurveyFileError, "newer version"):
            sf.survey_from_doc(d)

    def test_bad_positions_are_refused(self):
        good = {"x": 1.0, "y": 2.0}
        bssid = "02:00:00:00:01:01"
        bad = [
            {bssid: {"x": W + 1.0, "y": 2.0}},  # outside the plan
            {bssid: {"x": -1.0, "y": 2.0}},
            {bssid: {"x": 1.0}},  # missing
            {bssid: {**good, "z": 1}},  # unknown field
            {bssid: [1.0, 2.0]},
            {"not a bssid": good},
            {bssid: {"x": True, "y": 2.0}},
            {bssid: {"x": "1", "y": 2.0}},
            [good],
            "x",
        ]
        for value in bad:
            with self.assertRaises(sf.SurveyFileError, msg=repr(value)):
                sf.survey_from_doc(self.doc(ap_positions=value))

    def test_too_many_positions_are_refused(self):
        many = {
            f"02:00:00:00:{i >> 8:02x}:{i & 255:02x}": {"x": 1.0, "y": 1.0}
            for i in range(sm.MAX_AP_POSITIONS + 1)
        }
        with self.assertRaises(sf.SurveyFileError):
            sf.survey_from_doc(self.doc(ap_positions=many))

    def test_non_finite_numbers_are_refused_in_text(self):
        text = sf.dumps(grid_survey()).replace(
            '"ap_positions":{}', '"ap_positions":{"02:00:00:00:01:01":{"x":NaN,"y":1}}'
        )
        with self.assertRaises(sf.SurveyFileError):
            sf.loads(text)


if __name__ == "__main__":
    unittest.main()
