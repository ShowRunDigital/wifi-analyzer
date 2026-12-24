"""Command line entry. --help never imports Qt; the window needs PySide6."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__, selftest
from . import synthetic as syn


def _write(stream, text: str) -> None:
    """Write to a stream that may be None (a --windowed exe has no console)."""
    if stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except OSError:
        pass


def default_to_offscreen_if_headless() -> bool:
    """On Linux with no display, let Qt use its offscreen platform instead of aborting.

    Only for runs that never show a window (--self-test). An explicit QT_QPA_PLATFORM wins.
    Returns True if it set the variable.
    """
    if sys.platform in ("win32", "darwin") or os.environ.get("QT_QPA_PLATFORM"):
        return False
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return False
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    return True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wifi_analyzer",
        description=(
            "Windows Wi-Fi analyzer: nearby networks, channel overlap, connection history and "
            "a walk survey with heatmaps. Read-only: it never connects, disconnects or "
            "changes profiles."
        ),
    )
    p.add_argument(
        "--demo", action="store_true", help="run the full UI from synthetic data (any OS)"
    )
    p.add_argument(
        "--self-test",
        action="store_true",
        help=(
            "check parsing, export, monitoring, heatmaps, the survey file, the requirement "
            "results, a PDF report (a small one is written to a temporary folder and read "
            "back) and that the main window builds (it is not shown), on synthetic data; "
            "exit 0 or 1"
        ),
    )
    p.add_argument(
        "--report",
        metavar="FILE",
        help="with --self-test: also write the result lines to FILE (useful for a windowed exe)",
    )
    p.add_argument(
        "--screenshots",
        metavar="DIR",
        help="no interaction: render each tab from demo data to PNG (light and dark) in DIR",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.report and not args.self_test:
        parser.error("--report only works together with --self-test")
    if args.screenshots and (args.self_test or args.demo):
        parser.error("--screenshots cannot be combined with --self-test or --demo")

    if args.self_test:
        default_to_offscreen_if_headless()
        ok, lines = selftest.run()
        text = "\n".join(lines) + "\n"
        _write(sys.stdout, text)
        if args.report:
            try:
                Path(args.report).write_text(text, encoding="utf-8")
            except OSError as exc:
                _write(sys.stderr, f"Could not write the report file: {exc.strerror or exc}\n")
                return 1
        return 0 if ok else 1

    try:
        from . import ui
    except ImportError as exc:
        _write(
            sys.stderr,
            "The window needs PySide6, which is not available in this Python "
            f"({exc.name or exc}). Install PySide6-Essentials, or use the packaged exe.\n",
        )
        return 1

    if args.screenshots:
        return ui.render_screenshots(args.screenshots)
    if args.demo:
        source = syn.DemoSource()
    else:
        from .wlan_api import WlanSource

        source = WlanSource()
    return ui.run(source, demo=args.demo)


if __name__ == "__main__":
    raise SystemExit(main())
