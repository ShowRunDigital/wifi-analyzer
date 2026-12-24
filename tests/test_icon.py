import contextlib
import importlib.util
import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "wifi_analyzer" / "assets" / "app.ico"


def load_generator():
    spec = importlib.util.spec_from_file_location("make_icon", ROOT / "tools" / "make_icon.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def entries(data: bytes) -> list[tuple[int, bytes]]:
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1), "not an ICO file"
    out = []
    for i in range(count):
        w, _h, _c, _r, _planes, _bpp, size, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
        )
        out.append((w or 256, data[offset : offset + size]))
    return out


class IconFileTests(unittest.TestCase):
    def test_committed_icon_has_the_five_sizes_as_png(self):
        found = entries(ICON.read_bytes())
        self.assertEqual(sorted(w for w, _ in found), [16, 24, 32, 48, 256])
        for width, png in found:
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"), width)
            self.assertEqual(struct.unpack(">II", png[16:24]), (width, width))

    def test_committed_icon_matches_the_generator(self):
        self.assertEqual(ICON.read_bytes(), load_generator().build_ico())

    def test_small_sizes_are_not_blank(self):
        gen = load_generator()
        for size in (16, 24):
            px = gen.render(size)
            self.assertEqual(len(px), size * (size * 4 + 1))
            rows = [px[r * (size * 4 + 1) + 1 : (r + 1) * (size * 4 + 1)] for r in range(size)]
            opaque = sum(1 for row in rows for a in row[3::4] if a == 255)
            self.assertGreater(opaque, size * size // 2, size)  # the tile fills most of the icon


class GeneratorCliTests(unittest.TestCase):
    def run_gen(self, *args):
        gen = load_generator()
        out, err = io.StringIO(), io.StringIO()
        fake = mock.patch.object(gen, "build_ico", return_value=b"ICO-FIXTURE")  # fast: no render
        with fake, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = gen.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory(prefix="wifi-icon-") as d:
            target = Path(d) / "sub" / "app.ico"
            code, out, _ = self.run_gen("--dry-run", "--out", str(target))
            self.assertEqual(code, 0)
            self.assertIn("dry run", out)
            self.assertFalse(target.parent.exists())

    def test_write_then_second_run_is_a_no_op(self):
        with tempfile.TemporaryDirectory(prefix="wifi-icon-") as d:
            target = Path(d) / "app.ico"
            self.assertEqual(self.run_gen("--out", str(target))[0], 0)
            first = target.stat().st_mtime_ns
            code, out, _ = self.run_gen("--out", str(target))
            self.assertEqual(code, 0)
            self.assertIn("nothing to do", out)
            self.assertEqual(target.stat().st_mtime_ns, first)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["app.ico"])

    def test_check_fails_for_a_stale_or_missing_icon(self):
        with tempfile.TemporaryDirectory(prefix="wifi-icon-") as d:
            target = Path(d) / "app.ico"
            self.assertEqual(self.run_gen("--check", "--out", str(target))[0], 1)  # missing
            target.write_bytes(b"stale")
            code, _, err = self.run_gen("--check", "--out", str(target))
            self.assertEqual(code, 1)
            self.assertIn("out of date", err)
            self.assertEqual(target.read_bytes(), b"stale")  # --check never writes


if __name__ == "__main__":
    unittest.main()
