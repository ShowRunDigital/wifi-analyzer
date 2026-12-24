"""Survey model, file format, CSV export, measurement filtering and the viewport. No Qt."""

import base64
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wifi_analyzer import export, survey_file, survey_measure
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.parse import ScanResult
from wifi_analyzer.viewport import Viewport
from wifi_analyzer.wlan_api import WlanError

PKG = Path(sm.__file__).resolve().parent
BSSID = "02:00:00:00:00:0a"


def reading(ssid="Corp", rssi=-55, bssid=BSSID, channel=36, band="5 GHz"):
    return sm.Reading(bssid=bssid, ssid=ssid, rssi_dbm=rssi, channel=channel, band=band)


def sample_survey(with_image=True):
    plan = sm.Plan(120, 80, syn.simple_png(120, 80) if with_image else None)
    s = sm.Survey(plan=plan, scale=sm.Scale(20.0, "ft"), level_dbm=-70, radius_m=6.5)
    s.add_point(
        sm.Point(
            10.5,
            20.25,
            1700000000.5,
            (reading(), reading("Caf\u00e9", -71, "02:00:00:00:00:0b", None, "unknown")),
        )
    )
    s.add_point(sm.Point(100.0, 70.0, 1700000100.0, (), ignored_old=3, age_unknown=1))
    s.mark_clean()
    return s


class ScaleTests(unittest.TestCase):
    def test_two_clicks_and_a_distance(self):
        sc = sm.Scale.from_points((0, 0), (300, 400), 12.5, "m")  # 500 px
        self.assertAlmostEqual(sc.px_per_m, 40.0)
        self.assertAlmostEqual(sc.metres(200), 5.0)
        ft = sm.Scale.from_points((0, 0), (100, 0), 10, "ft")
        self.assertAlmostEqual(ft.px_per_m, 100 / 3.048)
        self.assertEqual(ft.unit, "ft")
        self.assertEqual(ft.format_length(3.048), "10.0 ft")

    def test_bad_input_is_refused(self):
        for p1, p2, d, u in [
            ((0, 0), (0, 0), 5, "m"),
            ((0, 0), (100, 0), 0, "m"),
            ((0, 0), (100, 0), -3, "m"),
            ((0, 0), (100, 0), float("nan"), "m"),
            ((0, 0), (100, 0), float("inf"), "m"),
            ((0, 0), (100, 0), 5, "yd"),
            ((0, 0), (float("nan"), 0), 5, "m"),
        ]:
            with self.assertRaises(ValueError, msg=(p1, p2, d, u)):
                sm.Scale.from_points(p1, p2, d, u)


class SurveyTests(unittest.TestCase):
    def test_add_undo_delete_and_dirty(self):
        s = sm.blank_survey()
        self.assertFalse(s.dirty)
        a, b = sm.Point(1, 1, 1.0, ()), sm.Point(2, 2, 2.0, ())
        s.add_point(a)
        s.add_point(b)
        self.assertTrue(s.dirty)
        self.assertEqual(s.points, [a, b])
        self.assertEqual(s.remove_point(0), a)
        self.assertEqual(s.points, [b])
        s.undo()  # puts the deleted point back where it was
        self.assertEqual(s.points, [a, b])
        s.undo()  # removes the last added
        self.assertEqual(s.points, [a])
        s.undo()
        self.assertEqual(s.points, [])
        self.assertIsNone(s.undo())
        s.mark_clean()
        self.assertFalse(s.dirty)

    def test_blank_grid_has_a_default_scale(self):
        s = sm.blank_survey()
        self.assertIsNone(s.plan.png)
        self.assertIsNotNone(s.scale.px_per_m)


class FileRoundTripTests(unittest.TestCase):
    def test_saving_then_opening_restores_everything_exactly(self):
        for with_image in (True, False):
            s = sample_survey(with_image)
            with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
                path = Path(d) / "site.wfsurvey"
                survey_file.save_survey(path, s)
                self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["site.wfsurvey"])
                back = survey_file.load_survey(path)
            self.assertEqual(back, s)
            self.assertEqual(back.plan.png, s.plan.png)
            self.assertEqual(back.points[0].x, 10.5)
            self.assertEqual(back.scale, sm.Scale(20.0, "ft"))
            self.assertFalse(back.dirty)

    def test_file_is_plain_json_with_a_version(self):
        doc = json.loads(survey_file.dumps(sample_survey()))
        self.assertEqual((doc["format"], doc["schema"]), ("wfsurvey", survey_file.SCHEMA))

    def test_saving_twice_gives_identical_bytes(self):
        s = sample_survey()
        self.assertEqual(survey_file.dumps(s), survey_file.dumps(s))

    def test_failed_save_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            path = Path(d) / "site.wfsurvey"
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(survey_file.SurveyFileError):
                    survey_file.save_survey(path, sample_survey())
            self.assertEqual(list(Path(d).iterdir()), [])


def doc_of(**changes):
    doc = json.loads(survey_file.dumps(sample_survey()))
    for key, value in changes.items():
        doc[key] = value
    return doc


def mutate(fn):
    doc = json.loads(survey_file.dumps(sample_survey()))
    fn(doc)
    return json.dumps(doc)


class HostileFileTests(unittest.TestCase):
    def refuse(self, text, why):
        with self.assertRaises(survey_file.SurveyFileError, msg=why) as cm:
            survey_file.loads(text)
        self.assertTrue(str(cm.exception), why)
        self.assertNotIn("Traceback", str(cm.exception))

    def test_things_that_are_not_surveys(self):
        self.refuse("", "empty")
        self.refuse("not json", "text")
        self.refuse("[]", "list")
        self.refuse("null", "null")
        self.refuse('{"format": "other", "schema": 1}', "wrong format")
        self.refuse('{"format": "wfsurvey"}', "no schema")
        self.refuse("[" * 200000, "deep nesting")
        self.refuse('{"format": "wfsurvey", "schema": NaN}', "NaN literal")

    def test_a_newer_schema_is_named_as_such(self):
        with self.assertRaises(survey_file.SurveyFileError) as cm:
            survey_file.loads(json.dumps(doc_of(schema=survey_file.SCHEMA + 1)))
        self.assertIn("newer", str(cm.exception))

    def test_bad_fields(self):
        cases = {
            "rssi string": lambda d: d["points"][0]["readings"][0].update(rssi_dbm="-50"),
            "rssi bool": lambda d: d["points"][0]["readings"][0].update(
                rssi_dbm=False
            ),  # 0 is in range
            "channel bool": lambda d: d["points"][0]["readings"][0].update(
                channel=True
            ),  # 1 is too
            "rssi float": lambda d: d["points"][0]["readings"][0].update(rssi_dbm=-50.5),
            "rssi range": lambda d: d["points"][0]["readings"][0].update(rssi_dbm=40),
            "x infinite": lambda d: d["points"][0].update(x=1e999),
            "x outside plan": lambda d: d["points"][0].update(x=121.0),
            "y negative": lambda d: d["points"][0].update(y=-0.5),
            "x string": lambda d: d["points"][0].update(x="1"),
            "time huge": lambda d: d["points"][0].update(time=1e30),
            "bssid shape": lambda d: d["points"][0]["readings"][0].update(bssid="zz"),
            "ssid too long": lambda d: d["points"][0]["readings"][0].update(ssid="x" * 500),
            "ssid not text": lambda d: d["points"][0]["readings"][0].update(ssid=5),
            "channel range": lambda d: d["points"][0]["readings"][0].update(channel=9999),
            "band": lambda d: d["points"][0]["readings"][0].update(band="9 GHz"),
            "unknown key": lambda d: d.update(extra=1),
            "unknown point key": lambda d: d["points"][0].update(extra=1),
            "points not list": lambda d: d.update(points={}),
            "scale zero": lambda d: d["scale"].update(px_per_m=0),
            "scale unit": lambda d: d["scale"].update(unit="yd"),
            "level range": lambda d: d.update(level_dbm=5),
            "radius range": lambda d: d.update(radius_m=1e6),
            "plan width": lambda d: d["plan"].update(width=0),
            "plan huge": lambda d: d["plan"].update(width=100000),
            "png not base64": lambda d: d["plan"].update(png_base64="!!!"),
            "png not a png": lambda d: d["plan"].update(
                png_base64=base64.b64encode(b"GIF89a" + bytes(40)).decode()
            ),
            "png size differs": lambda d: d["plan"].update(width=121),
            "reading missing": lambda d: d["points"][0]["readings"][0].pop("bssid"),
        }
        for why, fn in cases.items():
            self.refuse(mutate(fn), why)

    def test_huge_integers_in_any_number_field_are_a_clean_refusal(self):
        big = 10**400  # does not fit a float
        fields = {
            "x": lambda d: d["points"][0].update(x=big),
            "y": lambda d: d["points"][0].update(y=big),
            "time": lambda d: d["points"][0].update(time=big),
            "ignored_old": lambda d: d["points"][0].update(ignored_old=big),
            "age_unknown": lambda d: d["points"][0].update(age_unknown=big),
            "rssi": lambda d: d["points"][0]["readings"][0].update(rssi_dbm=big),
            "channel": lambda d: d["points"][0]["readings"][0].update(channel=big),
            "px_per_m": lambda d: d["scale"].update(px_per_m=big),
            "radius_m": lambda d: d.update(radius_m=big),
            "level_dbm": lambda d: d.update(level_dbm=big),
            "width": lambda d: d["plan"].update(width=big),
            "height": lambda d: d["plan"].update(height=big),
            "schema": lambda d: d.update(schema=big),
            "negative": lambda d: d["points"][0].update(x=-big),
        }
        for name, fn in fields.items():
            self.refuse(mutate(fn), name)

    def test_booleans_are_refused_in_number_fields_too(self):
        # True is 1 and False is 0: inside every range, so only a type check can refuse them
        fields = {
            "x": lambda d: d["points"][0].update(x=True),
            "y": lambda d: d["points"][0].update(y=False),
            "time": lambda d: d["points"][0].update(time=True),
            "px_per_m": lambda d: d["scale"].update(px_per_m=True),
            "radius_m": lambda d: d.update(radius_m=True),
            "level": lambda d: d.update(level_dbm=False),
            "ignored_old": lambda d: d["points"][0].update(ignored_old=True),
            "width": lambda d: d["plan"].update(width=True),
        }
        for name, fn in fields.items():
            self.refuse(mutate(fn), name)

    def test_nothing_but_survey_file_error_ever_escapes(self):
        import random

        rng = random.Random(11)
        doc = json.loads(survey_file.dumps(sample_survey()))
        junk = [
            None,
            True,
            False,
            0,
            -1,
            10**400,
            1e308,
            "",
            "x" * 70,
            [],
            {},
            [None],
            2.5,
            "02:00",
        ]

        def paths(node, prefix=()):
            yield prefix
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from paths(v, (*prefix, k))
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    yield from paths(v, (*prefix, i))

        all_paths = [p for p in paths(doc) if p]
        for _ in range(400):
            copy = json.loads(json.dumps(doc))
            path = rng.choice(all_paths)
            node = copy
            for step in path[:-1]:
                node = node[step]
            node[path[-1]] = rng.choice(junk)
            try:
                survey_file.loads(json.dumps(copy))
            except survey_file.SurveyFileError:
                pass  # refused cleanly; a few mutations are valid and load fine

    def test_too_many_points_and_readings(self):
        with mock.patch.object(survey_file, "MAX_POINTS", 1):
            self.refuse(survey_file.dumps(sample_survey()), "points")
        with mock.patch.object(survey_file, "MAX_READINGS_PER_POINT", 1):
            self.refuse(survey_file.dumps(sample_survey()), "readings")

    def test_big_png_and_big_file_are_refused(self):
        with mock.patch.object(survey_file, "MAX_PNG_BYTES", 10):
            self.refuse(survey_file.dumps(sample_survey()), "png bytes")
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            path = Path(d) / "big.wfsurvey"
            survey_file.save_survey(path, sample_survey())
            with mock.patch.object(survey_file, "MAX_FILE_BYTES", 100):
                with self.assertRaises(survey_file.SurveyFileError) as cm:
                    survey_file.load_survey(path)
            self.assertIn("too large", str(cm.exception))

    def test_bad_paths_and_bytes(self):
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            for target in (Path(d), Path(d) / "missing.wfsurvey"):
                with self.assertRaises(survey_file.SurveyFileError):
                    survey_file.load_survey(target)
            bad = Path(d) / "bad.wfsurvey"
            bad.write_bytes(b"\xff\xfe\x00{")
            with self.assertRaises(survey_file.SurveyFileError):
                survey_file.load_survey(bad)

    def test_text_from_the_file_is_cleaned(self):
        text = mutate(lambda d: d["points"][0]["readings"][0].update(ssid="a\u202eb\x1b[2Jc"))
        got = survey_file.loads(text)
        ssid = got.points[0].readings[0].ssid
        self.assertTrue(ssid.isprintable(), ascii(ssid))

    def test_no_dynamic_code_in_the_loader(self):
        for name in ("survey_file.py", "survey_model.py", "survey_measure.py", "heatmap.py"):
            src = (PKG / name).read_text(encoding="utf-8")
            for bad in ("eval(", "exec(", "pickle", "marshal", "yaml.load"):
                self.assertNotIn(bad, src, f"{name}: {bad}")
        self.assertIn("json.loads", (PKG / "survey_file.py").read_text(encoding="utf-8"))


class CsvTests(unittest.TestCase):
    def test_points_csv_has_one_row_per_reading_and_neutralises_formulas(self):
        s = sample_survey()
        s.add_point(sm.Point(5, 5, 1.0, (reading("=cmd|' /C calc'!A0", -60, "+bad"),)))
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            path = Path(d) / "points.csv"
            export.points_to_csv(path, s)
            with open(path, newline="", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
        self.assertEqual(rows[0], export.POINTS_HEADER)
        self.assertEqual(len(rows), 1 + 2 + 1 + 1)  # 2 readings + empty point + 1 reading
        col = export.POINTS_HEADER.index
        self.assertEqual(rows[1][col("ssid")], "Corp")
        self.assertEqual(rows[2][col("ssid")], "Caf\u00e9")
        self.assertEqual(rows[3][col("ssid")], "")  # point that heard nothing keeps its row
        self.assertEqual(rows[3][col("ignored_old_entries")], "3")
        self.assertTrue(rows[4][col("ssid")].startswith("'="))
        self.assertTrue(rows[4][col("bssid")].startswith("'+"))
        self.assertEqual(rows[1][col("point")], "1")
        self.assertAlmostEqual(float(rows[1][col("x_m")]), 10.5 / 20.0, delta=0.006)

    def test_csv_without_scale_leaves_metres_blank(self):
        s = sample_survey()
        s.scale = sm.Scale(None, "m")
        with tempfile.TemporaryDirectory(prefix="wf-survey-15-") as d:
            path = Path(d) / "points.csv"
            export.points_to_csv(path, s)
            with open(path, newline="", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
        self.assertEqual(rows[1][export.POINTS_HEADER.index("x_m")], "")


def rec(bssid=BSSID, ssid="Corp", rssi=-50, ts=0, ch=36):
    base = syn.DemoSource().scan().records[0]
    from dataclasses import replace

    return replace(base, bssid=bssid, ssid=ssid, rssi_dbm=rssi, host_timestamp=ts, channel=ch)


def filetime(epoch):
    return int(epoch * 1e7) + survey_measure.FILETIME_EPOCH_OFFSET


class FreshnessTests(unittest.TestCase):
    NOW = 1_700_000_100.0
    REQ = 1_700_000_090.0

    def test_entries_older_than_the_request_are_dropped_and_counted(self):
        fresh = rec("02:00:00:00:00:01", ts=filetime(self.REQ + 3))
        old = rec("02:00:00:00:00:02", ts=filetime(self.REQ - 60))
        unknown = rec("02:00:00:00:00:03", ts=0)
        absurd = rec("02:00:00:00:00:04", ts=2**62)
        got = survey_measure.readings_from_records(
            [fresh, old, unknown, absurd], self.REQ, self.NOW
        )
        self.assertEqual([r.bssid[-2:] for r in got.readings], ["01", "03", "04"])
        self.assertEqual((got.ignored_old, got.age_unknown), (1, 2))

    def test_slack_covers_clock_granularity_only(self):
        self.assertLessEqual(survey_measure.SLACK_S, 0.1)
        for ago, kept in ((0.05, 1), (0.5, 0), (1.0, 0)):
            old = rec(ts=filetime(self.REQ - ago))
            got = survey_measure.readings_from_records([old], self.REQ, self.NOW)
            self.assertEqual(len(got.readings), kept, ago)

    def test_duplicate_bssid_keeps_the_strongest(self):
        a, b = rec(rssi=-70), rec(rssi=-48)
        got = survey_measure.readings_from_records([a, b], self.REQ, self.NOW)
        self.assertEqual([r.rssi_dbm for r in got.readings], [-48])

    def test_text_in_readings_is_clean_and_bounded(self):
        got = survey_measure.readings_from_records([rec(ssid="x" * 100)], self.REQ, self.NOW)
        self.assertLessEqual(len(got.readings[0].ssid), sm.MAX_SSID_CHARS)


class MeasureTests(unittest.TestCase):
    def run_measure(self, scans, **kw):
        it = iter(scans)
        sleeps = []

        def scan():
            item = next(it)
            if isinstance(item, Exception):
                raise item
            return item

        clock = [0.0]

        def sleep(s):
            sleeps.append(s)
            clock[0] += s

        out = survey_measure.measure(
            scan,
            request_epoch=1000.0,
            now=lambda: 1005.0,
            sleep=sleep,
            monotonic=lambda: clock[0],
            **kw,
        )
        return out, sleeps

    def test_fresh_result(self):
        out, sleeps = self.run_measure([ScanResult([rec(ts=filetime(1002.0))])])
        self.assertEqual(len(out.readings), 1)
        self.assertEqual(sleeps, [])

    def test_waits_for_the_scan_gate_instead_of_starting_a_second_scan(self):
        soon = WlanError("too_soon")
        out, sleeps = self.run_measure([soon, soon, ScanResult([rec(ts=filetime(1002.0))])])
        self.assertEqual(len(out.readings), 1)
        self.assertEqual(len(sleeps), 2)

    def test_gives_up_waiting(self):
        soon = WlanError("too_soon")
        with self.assertRaises(WlanError) as cm:
            self.run_measure([soon] * 100, max_wait_s=5.0)
        self.assertEqual(cm.exception.kind, "too_soon")

    def test_cached_list_is_not_recorded(self):
        res = ScanResult([rec(ts=filetime(1002.0))], note="cached", fresh=False)
        with self.assertRaises(survey_measure.MeasureError) as cm:
            self.run_measure([res])
        self.assertIn("fresh scan", str(cm.exception))

    def test_only_old_entries_is_refused_but_an_empty_fresh_scan_is_recorded(self):
        old = ScanResult([rec(ts=filetime(900.0))])
        with self.assertRaises(survey_measure.MeasureError):
            self.run_measure([old])
        out, _ = self.run_measure([ScanResult([])])
        self.assertEqual((out.readings, out.ignored_old), ((), 0))

    def test_errors_propagate(self):
        for kind in ("access_denied", "no_adapter", "radio_off", "windows_error"):
            with self.assertRaises(WlanError) as cm:
                self.run_measure([WlanError(kind)])
            self.assertEqual(cm.exception.kind, kind)

    def test_stop_request_ends_the_wait(self):
        soon = WlanError("too_soon")
        with self.assertRaises(survey_measure.MeasureError):
            self.run_measure([soon] * 100, should_stop=lambda: True)


class ViewportTests(unittest.TestCase):
    def test_fit_shows_the_whole_plan_and_roundtrips_coordinates(self):
        vp = Viewport()
        vp.fit(1200, 800, 600, 600)
        for x, y in [(0, 0), (1200, 800), (600, 400)]:
            sx, sy = vp.to_screen(x, y)
            self.assertTrue(0 <= sx <= 600 and 0 <= sy <= 600, (x, y, sx, sy))
            bx, by = vp.to_plan(sx, sy)
            self.assertAlmostEqual(bx, x)
            self.assertAlmostEqual(by, y)

    def test_zoom_keeps_the_point_under_the_cursor(self):
        vp = Viewport()
        vp.fit(1200, 800, 600, 600)
        before = vp.to_plan(250, 300)
        vp.zoom_at(250, 300, 2.0)
        after = vp.to_plan(250, 300)
        self.assertAlmostEqual(before[0], after[0])
        self.assertAlmostEqual(before[1], after[1])
        self.assertGreater(vp.zoom, 0)

    def test_zoom_is_limited_and_pan_moves_the_plan(self):
        vp = Viewport()
        vp.fit(1200, 800, 600, 600)
        for _ in range(100):
            vp.zoom_at(0, 0, 2.0)
        self.assertLessEqual(vp.zoom, Viewport.MAX_ZOOM)
        for _ in range(100):
            vp.zoom_at(0, 0, 0.5)
        self.assertGreaterEqual(vp.zoom, Viewport.MIN_ZOOM)
        sx, sy = vp.to_screen(10, 10)
        vp.pan(15, -5)
        self.assertAlmostEqual(vp.to_screen(10, 10)[0], sx + 15)
        self.assertAlmostEqual(vp.to_screen(10, 10)[1], sy - 5)

    def test_fit_ignores_a_zero_sized_view(self):
        vp = Viewport()
        vp.fit(1200, 800, 0, 0)
        self.assertGreater(vp.zoom, 0)


class DemoDataTests(unittest.TestCase):
    def test_demo_survey_is_valid_and_survives_the_file_checks(self):
        s = syn.demo_survey()
        self.assertGreaterEqual(len(s.points), 40)
        self.assertFalse(s.dirty)
        self.assertEqual(survey_file.loads(survey_file.dumps(s)), s)
        self.assertTrue(syn.demo_plan_png().startswith(b"\x89PNG"))

    def test_demo_scan_at_depends_on_position_and_is_fresh(self):
        src = syn.DemoSource()
        a = src.scan_at(2.0, 2.0)
        b = src.scan_at(25.0, 14.0)
        self.assertTrue(a.fresh)
        self.assertNotEqual(
            sorted((r.bssid, r.rssi_dbm) for r in a.records),
            sorted((r.bssid, r.rssi_dbm) for r in b.records),
        )


if __name__ == "__main__":
    unittest.main()
