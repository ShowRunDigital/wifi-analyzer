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

from wifi_analyzer import __main__ as cli
from wifi_analyzer import parse, selftest
from wifi_analyzer import synthetic as syn

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "wifi_analyzer"

NO_TK = (
    "import sys; sys.modules['tkinter'] = None; "
    "from wifi_analyzer.__main__ import main; raise SystemExit(main(sys.argv[1:]))"
)


def run_without_tkinter(*args):
    return subprocess.run(
        [sys.executable, "-B", "-c", NO_TK, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def imports_tkinter(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            a.name.split(".")[0] == "tkinter" for a in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "tkinter":
            return True
    return False


class NoTkinterTests(unittest.TestCase):
    def test_help_without_tkinter(self):
        r = run_without_tkinter("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--self-test", r.stdout)
        self.assertIn("--demo", r.stdout)

    def test_self_test_without_tkinter(self):
        r = run_without_tkinter("--self-test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS", r.stdout)

    def test_demo_without_tkinter_is_a_plain_error(self):
        r = run_without_tkinter("--demo")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tkinter", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_only_ui_imports_tkinter(self):
        files = sorted(PKG.glob("*.py"))
        self.assertIn(PKG / "ui.py", files)
        self.assertGreater(len(files), 5)
        offenders = [
            f.name
            for f in files
            if f.name != "ui.py" and imports_tkinter(f.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])
        self.assertTrue(imports_tkinter((PKG / "ui.py").read_text(encoding="utf-8")))

    def test_guard_detects_a_tkinter_import(self):
        self.assertTrue(imports_tkinter("import tkinter as tk"))
        self.assertTrue(imports_tkinter("from tkinter import ttk"))
        self.assertTrue(imports_tkinter("def f():\n    import tkinter.messagebox"))
        self.assertFalse(imports_tkinter("import os\nx = 'tkinter'"))

    def test_ui_compiles(self):
        compile((PKG / "ui.py").read_text(encoding="utf-8"), "ui.py", "exec")


class SelfTestTests(unittest.TestCase):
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
