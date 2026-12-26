import ast
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt_env import ensure_app
from wifi_analyzer import __main__ as cli
from wifi_analyzer import parse, selftest
from wifi_analyzer import synthetic as syn

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "wifi_analyzer"

NO_QT = (
    "import sys; sys.modules['PySide6'] = None; "
    "from wifi_analyzer.__main__ import main; raise SystemExit(main(sys.argv[1:]))"
)
QT_MODULES = {"PySide6"}


def run_without_qt(*args):
    return subprocess.run(
        [sys.executable, "-B", "-c", NO_QT, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def imports_qt(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            a.name.split(".")[0] in QT_MODULES for a in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in QT_MODULES:
            return True
    return False


class NoQtTests(unittest.TestCase):
    def test_help_without_qt(self):
        r = run_without_qt("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        for flag in ("--self-test", "--demo", "--screenshots"):
            self.assertIn(flag, r.stdout)

    def test_demo_without_qt_is_a_plain_error(self):
        r = run_without_qt("--demo")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PySide6", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_screenshots_without_qt_is_a_plain_error(self):
        r = run_without_qt("--screenshots", "unused")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PySide6", r.stderr)

    def test_only_the_ui_modules_import_qt(self):
        files = sorted(PKG.glob("*.py"))
        allowed = {
            "ui.py",
            "shell.py",
            "graphs.py",
            "theme.py",
            "survey_ui.py",
            "controller_ui.py",
            "survey_view.py",
            "survey_results.py",
            "survey_compare_view.py",
            "survey_plan_ui.py",
            "survey_plan_view.py",
            "report.py",
        }
        self.assertTrue(allowed <= {f.name for f in files})
        self.assertGreater(len(files), 8)
        offenders = [
            f.name
            for f in files
            if f.name not in allowed and imports_qt(f.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])
        for name in allowed:
            self.assertTrue(imports_qt((PKG / name).read_text(encoding="utf-8")), name)

    def test_no_tkinter_left_anywhere(self):
        hits = [
            f.name
            for f in sorted(PKG.glob("*.py")) + sorted((ROOT / "tests").glob("*.py"))
            if "tkinter" in f.read_text(encoding="utf-8").lower() and f.name != "test_cli.py"
        ]
        self.assertEqual(hits, [])

    def test_guard_detects_a_qt_import(self):
        self.assertTrue(imports_qt("import PySide6.QtCore"))
        self.assertTrue(imports_qt("from PySide6.QtWidgets import QLabel"))
        self.assertTrue(imports_qt("def f():\n    from PySide6 import QtGui"))
        self.assertFalse(imports_qt("import os\nx = 'PySide6'"))


class HeadlessTests(unittest.TestCase):
    def check(self, platform, env, expect_set):
        with (
            mock.patch.object(sys, "platform", platform),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            changed = cli.default_to_offscreen_if_headless()
            value = os.environ.get("QT_QPA_PLATFORM")
        self.assertEqual(changed, expect_set)
        self.assertEqual(value, "offscreen" if expect_set else env.get("QT_QPA_PLATFORM"))

    def test_linux_without_a_display_uses_offscreen(self):
        self.check("linux", {}, True)

    def test_linux_with_a_display_is_left_alone(self):
        self.check("linux", {"DISPLAY": ":0"}, False)
        self.check("linux", {"WAYLAND_DISPLAY": "wayland-0"}, False)

    def test_an_explicit_platform_wins(self):
        self.check("linux", {"QT_QPA_PLATFORM": "xcb"}, False)

    def test_windows_and_macos_are_left_alone(self):
        self.check("win32", {}, False)
        self.check("darwin", {}, False)

    def test_self_test_applies_it(self):
        with (
            mock.patch.object(cli, "default_to_offscreen_if_headless") as hook,
            mock.patch.object(selftest, "run", return_value=(True, ["PASS x"])),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cli.main(["--self-test"]), 0)
        hook.assert_called_once_with()


class HelpAndDocsTests(unittest.TestCase):
    def test_self_test_help_says_the_window_is_built(self):
        text = cli.build_parser().format_help().replace("\n", " ")
        self.assertIn("main window builds", " ".join(text.split()))
        self.assertNotIn("no window:", text)

    def test_readme_lint_commands_cover_the_tools_folder(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("ruff check wifi_analyzer tests tools wifi_analyzer_app.py", readme)
        self.assertIn("ruff format --check wifi_analyzer tests tools wifi_analyzer_app.py", readme)

    def test_readme_matches_the_ci_lint_paths(self):
        ci = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertIn("ruff check wifi_analyzer tests tools wifi_analyzer_app.py", ci)


class SelfTestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_app()  # the self-test builds the main window on the offscreen platform

    def test_window_check_reports_the_style_and_icon(self):
        ok, lines = selftest.run()
        window = [x for x in lines if "main window" in x]
        self.assertTrue(ok, lines)
        self.assertEqual(len(window), 1)
        self.assertTrue(window[0].startswith("PASS"), window)
        self.assertIn("style: fusion", window[0])  # the offscreen platform only has Fusion

    def test_window_check_fails_when_the_icon_is_missing(self):
        from wifi_analyzer import ui

        with mock.patch.object(ui, "ICON_PATH", Path("/path/to/missing.ico")):
            ok, lines = selftest.run()
        self.assertFalse(ok)
        self.assertTrue([x for x in lines if x.startswith("FAIL main window")], lines)

    def test_passes(self):
        ok, lines = selftest.run()
        self.assertTrue(ok, lines)
        self.assertGreaterEqual(len([x for x in lines if x.startswith("PASS")]), 5)
        self.assertFalse([x for x in lines if x.startswith("FAIL")])

    def test_fails_when_parsing_is_broken(self):
        with mock.patch.object(
            parse, "parse_bss_list", return_value=parse.ParseResult([], 0, False)
        ):
            ok, lines = selftest.run()
        self.assertFalse(ok)
        self.assertTrue([x for x in lines if x.startswith("FAIL")])

    def test_main_exit_codes_and_report(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            rep = Path(d) / "report.txt"
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--self-test", "--report", str(rep)]), 0)
            self.assertIn("PASS", rep.read_text(encoding="utf-8"))
            with mock.patch.object(selftest, "run", return_value=(False, ["FAIL x"])):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["--self-test", "--report", str(rep)]), 1)
            self.assertIn("FAIL x", rep.read_text(encoding="utf-8"))

    def test_works_when_stdout_is_none(self):
        # a --windowed exe has no console: sys.stdout is None
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            self.assertEqual(cli.main(["--self-test"]), 0)

    def test_help_with_no_console_exits_cleanly(self):
        # In a --windowed exe --help has nowhere to print; it must not crash.
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["--help"])
        self.assertEqual(cm.exception.code, 0)

    def test_bad_arguments_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["--no-such-flag"])
        self.assertEqual(cm.exception.code, 2)

    def test_report_without_self_test_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["--report", "x.txt"])
        self.assertEqual(cm.exception.code, 2)


class DemoDataTests(unittest.TestCase):
    def test_demo_scan_covers_all_bands_and_parses(self):
        src = syn.DemoSource()
        res = src.scan()
        bands = {r.band for r in res.records}
        self.assertEqual(bands, {"2.4 GHz", "5 GHz", "6 GHz"})
        self.assertTrue(any(r.hidden for r in res.records))
        self.assertTrue(any(r.station_count is not None for r in res.records))
        self.assertTrue(any(r.width_mhz for r in res.records))

    def test_demo_connection_roams_and_drops(self):
        from wifi_analyzer.monitor import History

        src = syn.DemoSource()
        h = History()
        for _ in range(80):
            h.add(src.connection())
        kinds = {e.kind for e in h.events}
        self.assertEqual(kinds, {"roam", "disconnect", "reconnect"})


if __name__ == "__main__":
    unittest.main()
