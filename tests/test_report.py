"""The PDF report, offscreen. Only temporary directories and synthetic data."""

import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from qt_env import ensure_app
from wifi_analyzer import analysis as an
from wifi_analyzer import heatmap as hm
from wifi_analyzer import report
from wifi_analyzer import survey_model as sm
from wifi_analyzer import synthetic as syn

APP = ensure_app()
ROOT = Path(__file__).resolve().parent.parent
HOSTILE = "<b>bold</b> &amp; <img src='http://host.example/x.png'>"
PAGE = re.compile(rb"/Type\s*/Page(?![s\w])")


def pages_in(data: bytes) -> int:
    return len(PAGE.findall(data))


def hostile_survey():
    s = syn.demo_survey()
    pts = list(s.points)
    extra = (
        sm.Reading("02:99:00:00:00:01", HOSTILE, -60, 3, "2.4 GHz"),
        sm.Reading("02:98:00:00:00:01", "=cmd|' /C calc'!A0", -61, 36, "5 GHz"),
        sm.Reading("02:98:00:00:01:01", "W" * 64, -62, 36, "5 GHz"),
    )
    pts[0] = replace(pts[0], readings=pts[0].readings + extra)
    out = replace(s, points=pts)
    out.ap_names = {"02:99:00:00:00:01": "Lobby <i>AP</i>"}
    return out


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wf-report-16-")
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(hm.set_ap_names, {})

    def make(self, survey=None, **options):
        a = an.analyse(survey or hostile_survey())
        path = self.dir / "r.pdf"
        cap = []
        pages = report.write_pdf(
            path, a, report.ReportOptions(now=1_800_000_000.0, **options), capture=cap
        )
        return a, path, pages, cap


class PdfFileTests(ReportCase):
    def test_a_real_a4_pdf_with_the_pages_it_says_it_has(self):
        a, path, pages, cap = self.make()
        data = path.read_bytes()
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertEqual(pages_in(data), pages)
        self.assertGreaterEqual(pages, 4)  # result, findings, three maps, inventory, limits
        for box in re.findall(rb"/MediaBox\s*\[([^\]]*)\]", data):
            w, h = (float(x) for x in box.split()[2:4])
            self.assertTrue(abs(w - 595) < 1 and abs(h - 842) < 1, box)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["r.pdf"])

    def test_it_has_every_section_the_task_lists(self):
        _a, _p, _n, cap = self.make()
        text = "\n".join(cap)
        for needle in (
            "Wi-Fi survey report",
            "Report date: 2027-01-15",
            "Survey settings",
            "Result",
            "Findings",
            "Map: Strongest AP",
            "Map: Second-strongest AP",
            "Access point inventory",
            "Limits of this report",
            "Laptop adapter only",
            "noise",
            "grouped by an assumption",
            "not been verified",
            "project's choices",
        ):
            self.assertIn(needle, text, needle)

    def test_the_results_in_the_report_are_the_analysis(self):
        a, _p, _n, cap = self.make()
        text = "\n".join(cap)
        self.assertIn("FAIL", text)
        for c in a.checks:
            self.assertIn(f"{c.share_pct:.1f} %", text)
        for f in a.findings:
            self.assertIn(f.title, text)
            self.assertIn(f.where, text)

    def test_a_pass_says_pass(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        for x in (3, 8, 13):
            s.points.append(
                sm.Point(
                    x * 40.0,
                    200.0,
                    1.7e9,
                    (
                        sm.Reading("02:00:00:00:01:01", "Corp", -50, 36, "5 GHz"),
                        sm.Reading("02:00:00:00:02:01", "Corp", -55, 149, "5 GHz"),
                    ),
                )
            )
        _a, _p, _n, cap = self.make(s)
        text = "\n".join(cap)
        self.assertIn("PASS: every measured area meets the requirement", text)
        self.assertIn("No findings in the measured area", text)

    def test_nothing_to_judge_still_gives_a_report_without_maps(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(None, "m"))
        _a, path, pages, cap = self.make(s)
        text = "\n".join(cap)
        self.assertIn("Not judged", text)
        self.assertNotIn("Map: Strongest AP", text)
        self.assertEqual(pages_in(path.read_bytes()), pages)

    def test_a_big_inventory_runs_over_pages_and_repeats_the_header(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        readings = tuple(
            sm.Reading(
                f"02:00:{i >> 8:02x}:{i & 255:02x}:00:01", f"net {i}", -50 - i % 40, 36, "5 GHz"
            )
            for i in range(300)
        )
        s.points.append(sm.Point(200.0, 200.0, 1.7e9, readings))
        _a, path, pages, cap = self.make(s)
        self.assertGreater(pages, 6)
        self.assertEqual(pages_in(path.read_bytes()), pages)
        self.assertGreater(cap.count("Address (BSSID)"), 3)  # the title row of each page

    def test_a_long_name_without_spaces_wraps_inside_its_column(self):
        path = self.dir / "w.pdf"
        from PySide6.QtGui import QPainter, QPdfWriter

        writer = QPdfWriter(str(path))
        writer.setResolution(1200)
        p = QPainter(writer)
        try:
            d = report._Doc(writer, p, None, "x")
            lines = d.wrap("W" * 64 + " tail", 8, False, 60.0)
            self.assertGreater(len(lines), 3)
            fm = d.metrics(8, False)
            for line in lines:
                self.assertLessEqual(fm.horizontalAdvance(line) / d.scale, 60.0 + 0.01, line)
            self.assertEqual("".join(lines).replace(" ", ""), "W" * 64 + "tail")
        finally:
            p.end()


class MapImageTests(ReportCase):
    def image(self, **kw):
        from wifi_analyzer.survey_view import render_map_image

        a = an.analyse(syn.demo_survey())
        return render_map_image(
            a.snapshot, None, a.grids["primary"], a.specs["primary"], a.values["primary"], 900, **kw
        )

    def test_numbers_and_the_scale_bar_are_options_and_the_scale_bar_is_off(self):
        plain = self.image(numbers=False)
        numbered = self.image(numbers=True)
        barred = self.image(numbers=False, scale_bar=True)
        self.assertEqual(plain.width(), 900)
        self.assertNotEqual(plain, numbered)
        self.assertNotEqual(plain, barred)
        corner = (slice(plain.height() - 80, plain.height()), slice(0, 200))
        self.assertEqual(self.crop(plain, corner), self.crop(self.image(numbers=False), corner))

    @staticmethod
    def crop(img, box):
        rows, cols = box
        return [
            img.pixel(x, y)
            for y in range(rows.start, rows.stop, 4)
            for x in range(cols.start, cols.stop, 4)
        ]


class HostileTextTests(ReportCase):
    def test_a_hostile_network_name_is_drawn_as_the_characters_it_is(self):
        a, path, _n, cap = self.make()
        self.assertIn(HOSTILE, " ".join(cap))
        self.assertTrue(any(HOSTILE in c for c in cap))
        self.assertIn("Lobby <i>AP</i>", " ".join(cap))
        self.assertIn("=cmd|' /C calc'!A0", " ".join(cap))
        self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
        self.assertTrue(any(e.ssids and HOSTILE in e.ssids for e in a.inventory))

    def test_control_and_bidi_characters_are_removed_before_drawing(self):
        self.assertEqual(report.clean("a\u202eb\x1b[2Jc\nd"), "ab[2Jc d")
        self.assertEqual(len(report.clean("x" * 5000)), 5000)  # never cut short

    def test_the_report_code_never_builds_rich_text(self):
        banned = re.compile(
            r"QTextDocument|setHtml|toHtml|QTextBrowser|QTextEdit|RichText|AutoText|"
            r"drawStaticText|QLabel|setMarkdown|QWebEngine",
        )
        for name in ("report.py",):
            source = (ROOT / "wifi_analyzer" / name).read_text(encoding="utf-8")
            code = re.sub(r'"""[\s\S]*?"""', "", source)  # the docstring may name them
            self.assertEqual(banned.findall(code), [], name)

    def test_the_guard_bites(self):
        banned = re.compile(r"QTextDocument|setHtml")
        self.assertTrue(banned.search("doc = QTextDocument(); doc.setHtml(ssid)"))

    def test_the_results_page_shows_text_as_plain_text(self):
        source = (ROOT / "wifi_analyzer" / "survey_results.py").read_text(encoding="utf-8")
        self.assertNotRegex(
            source, r"setHtml|setMarkdown|RichText|AutoText|QTextBrowser|QEventLoop"
        )
        self.assertIn("TextFormat.PlainText", source)
        self.assertIn("QPlainTextEdit", source)


class MaskTests(ReportCase):
    def real_values(self, a):
        values = set()
        for e in a.inventory:
            values.update(e.bssids)
            values.update(e.ssids)
        return values

    def test_masking_is_off_by_default_and_the_report_warns_about_real_data(self):
        self.assertFalse(report.ReportOptions().mask)
        a, _p, _n, cap = self.make()
        text = "\n".join(cap)
        self.assertIn(report.PRIVACY_NOTE, text)
        self.assertNotIn(report.MASK_NOTE, text)
        for value in ("02:00:5e:00:53:13", "Corp-Staff"):
            self.assertIn(value, text)

    def test_masked_report_has_no_ssid_or_bssid_anywhere(self):
        a, path, _n, cap = self.make(mask=True)
        text = "\n".join(cap)
        self.assertIn(report.MASK_NOTE, text)
        self.assertNotIn(report.PRIVACY_NOTE, text)
        values = self.real_values(a)
        self.assertGreater(len(values), 6)
        for value in values:
            self.assertNotIn(value, text, value)
        self.assertIn("SSID 1", text)
        self.assertIn(report.MASKED_BSSID, text)
        for needle in ("02:00:5e", "Corp", "Lab"):
            self.assertNotIn(needle, text, needle)

    def test_masking_keeps_the_numbers_the_findings_use(self):
        a, _p, _n, cap = self.make(mask=True)
        text = "\n".join(cap)
        for f in a.findings:
            self.assertIn(f.title, text)
        self.assertIn("-42 (pt 5)", text)

    def test_the_findings_never_contain_an_ssid_or_bssid_to_mask(self):
        a = an.analyse(hostile_survey())
        blob = " ".join(f.title + f.detail + f.where + f.next_step for f in a.findings)
        for value in self.real_values(a):
            self.assertNotIn(value, blob, value)

    NAME = "Lobby <i>AP</i>"

    def test_masked_report_has_no_ap_name_on_any_path_to_the_pdf(self):
        a, path, _n, cap = self.make(mask=True)
        self.assertTrue(any(e.name == self.NAME for e in a.inventory))
        text = "\n".join(cap)
        for needle in ("Lobby", "<i>", "AP</i>"):
            self.assertNotIn(needle, text, needle)
        self.assertIn("AP name 1", text)
        data = path.read_bytes()  # what is readable in the file itself: metadata, not the text
        for needle in (b"Lobby", b"02:99:00", b"Corp-"):
            self.assertNotIn(needle, data, needle)
        self.assertIn(b"/Title", data)  # the title is a fixed string (UTF-16, so not greppable)
        # unmasked, the same name is there
        _a, _p, _n, cap2 = self.make()
        self.assertIn(self.NAME, "\n".join(cap2))

    def test_the_mask_note_says_what_masking_does_not_cover(self):
        _a, _p, _n, cap = self.make(mask=True)
        note = [c for c in cap if c.startswith("Network names")][0]
        for part in ("AP names", "floor-plan picture", "times of the points", "size of the plan"):
            self.assertIn(part, note)

    def test_the_default_file_name_and_the_title_hold_nothing_from_the_survey(self):
        from wifi_analyzer.survey_results import PRIVACY_HINT

        source = (ROOT / "wifi_analyzer" / "survey_results.py").read_text(encoding="utf-8")
        self.assertIn('"survey-report.pdf"', source)
        self.assertIn("AP names", PRIVACY_HINT)
        self.assertIn("floor-plan picture", PRIVACY_HINT)

    def test_the_masker_alone(self):
        m = report.Masker(True, ["b", "a", "a", parse_hidden()])
        self.assertEqual((m.ssid("a"), m.ssid("b")), ("SSID 1", "SSID 2"))
        self.assertEqual(m.ssid(parse_hidden()), parse_hidden())
        self.assertEqual(m.bssid("02:00:00:00:00:01"), report.MASKED_BSSID)
        named = report.Masker(True, [], ["zed", "alpha", "", "alpha"])
        self.assertEqual((named.name("alpha"), named.name("zed")), ("AP name 1", "AP name 2"))
        self.assertEqual(report.Masker(False, [], ["alpha"]).name("alpha"), "alpha")
        off = report.Masker(False, ["a"])
        self.assertEqual(
            (off.ssid("a"), off.bssid("02:00:00:00:00:01")), ("a", "02:00:00:00:00:01")
        )


def parse_hidden():
    from wifi_analyzer import parse

    return parse.HIDDEN_LABEL


class NothingIsCutOff(ReportCase):
    def test_a_finding_longer_than_a_page_is_paginated_whole(self):
        a = an.analyse(syn.demo_survey())
        words = " ".join(f"word{i}" for i in range(6000))
        long = replace(a.findings[0], detail=words)
        a = replace(a, findings=(long, *a.findings[1:]))
        cap = []
        pages = report.write_pdf(self.dir / "r.pdf", a, capture=cap)
        self.assertIn(words, cap)  # the whole paragraph was drawn, not its first 2000 characters
        self.assertGreater(pages, 8)
        self.assertEqual(pages_in((self.dir / "r.pdf").read_bytes()), pages)

    def test_many_ssids_on_one_radio_are_counted_not_cut_in_the_middle(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        rs = tuple(
            sm.Reading("02:00:00:00:01:01", f"net-{i:02d}", -50, 36, "5 GHz") for i in range(20)
        )
        s.points.append(sm.Point(200.0, 200.0, 1.7e9, rs))
        _a, _p, _n, cap = self.make(s)
        cell = [c for c in cap if c.startswith("net-00")][0]
        self.assertTrue(cell.endswith("and 14 more (see the inventory CSV)"), cell)

    def test_the_ssid_cap_starts_exactly_above_the_limit(self):
        limit = report.MAX_SSIDS_PER_CELL
        for n, more in ((limit, None), (limit + 1, 1)):
            s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
            rs = tuple(
                sm.Reading("02:00:00:00:01:01", f"net-{i:02d}", -50, 36, "5 GHz") for i in range(n)
            )
            s.points.append(sm.Point(200.0, 200.0, 1.7e9, rs))
            _a, _p, _n, cap = self.make(s)
            cell = [c for c in cap if c.startswith("net-00")][0]
            self.assertEqual(cell.count("net-"), limit, n)
            if more is None:
                self.assertNotIn("more", cell)
            else:
                self.assertTrue(cell.endswith("and 1 more (see the inventory CSV)"), cell)

    def test_a_partly_judged_survey_says_so_in_the_report(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        s.points.append(
            sm.Point(
                200.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, None, "unknown"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        a, _p, _n, cap = self.make(s)
        self.assertIsNone(a.passed)
        text = "\n".join(cap)
        self.assertIn("NOT FULLY JUDGED", text)
        self.assertIn("NOT JUDGED", cap)
        self.assertIn("not judged at 1 point", text)
        self.assertIn("Co-channel crowding not judged", text)

    def test_a_check_with_a_gap_never_reads_pass_in_the_report(self):
        s = sm.Survey(sm.Plan(800, 600, None), sm.Scale(40.0, "m"), radius_m=8.0)
        s.points.append(
            sm.Point(
                60.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, None, "unknown"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        s.points.append(
            sm.Point(
                740.0,
                200.0,
                1.7e9,
                (
                    sm.Reading("02:00:00:00:01:01", "A", -50, 36, "5 GHz"),
                    sm.Reading("02:00:00:00:02:01", "B", -55, 149, "5 GHz"),
                ),
            )
        )
        a, _p, _n, cap = self.make(s)
        co = a.checks[2]
        self.assertIsNone(co.passed)
        self.assertEqual(co.verdict, "NOT FULLY JUDGED")
        self.assertIsNone(a.passed)
        self.assertGreater(co.measured_m2, 0)
        self.assertIn("NOT FULLY JUDGED", cap)  # the table cell, drawn on its own
        self.assertEqual(cap.count("PASS"), 2)  # the other two requirements, nothing more
        self.assertFalse(any(t.startswith("PASS:") for t in cap))  # not the headline either


class WriteSafetyTests(ReportCase):
    def test_a_failed_write_leaves_no_partial_file_and_keeps_an_existing_report(self):
        a = an.analyse(syn.demo_survey())
        target = self.dir / "keep.pdf"
        target.write_bytes(b"old report")
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(report.ReportError):
                report.write_pdf(target, a)
        self.assertEqual(target.read_bytes(), b"old report")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["keep.pdf"])

    def test_a_missing_folder_is_a_plain_error(self):
        a = an.analyse(syn.demo_survey())
        with self.assertRaises(report.ReportError) as cm:
            report.write_pdf(self.dir / "no" / "such" / "r.pdf", a)
        self.assertNotIn("Traceback", str(cm.exception))

    def test_a_file_that_is_not_a_pdf_never_replaces_the_target(self):
        a = an.analyse(syn.demo_survey())
        target = self.dir / "r.pdf"
        with mock.patch.object(
            report, "_render", side_effect=lambda t, *args: Path(t).write_bytes(b"junk") or 1
        ):
            with self.assertRaises(report.ReportError):
                report.write_pdf(target, a)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_writing_twice_replaces_the_report_with_an_equally_valid_one(self):
        a = an.analyse(syn.demo_survey())
        target = self.dir / "r.pdf"
        n1 = report.write_pdf(target, a, report.ReportOptions(now=1.8e9))
        n2 = report.write_pdf(target, a, report.ReportOptions(now=1.8e9))
        self.assertEqual(n1, n2)
        self.assertEqual(pages_in(target.read_bytes()), n2)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["r.pdf"])

    def test_the_report_is_written_from_the_results_own_copy_of_the_survey(self):
        s = syn.demo_survey()
        a = an.analyse(s)
        s.points.clear()  # the live survey changes after the results were made
        cap = []
        report.write_pdf(self.dir / "r.pdf", a, capture=cap)
        self.assertIn("51", " ".join(cap))  # still the 51 measured points
        self.assertNotIn("no points measured", " ".join(cap))


if __name__ == "__main__":
    unittest.main()
