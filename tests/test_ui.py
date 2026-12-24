"""Qt UI tests. They run on the offscreen platform: no window is ever shown on screen."""

import ctypes
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QEvent, Qt

from qt_env import ensure_app
from wifi_analyzer import __main__ as cli
from wifi_analyzer import synthetic as syn
from wifi_analyzer import theme, ui
from wifi_analyzer.graphs import ChannelGraph
from wifi_analyzer.monitor import ConnectionSample, History
from wifi_analyzer.parse import ScanResult

APP = ensure_app()


def column(window, cid):
    return [c.id for c in ui.COLUMNS].index(cid)


def texts(window, cid):
    model = window.model
    col = column(window, cid)
    return [model.index(r, col).data(Qt.ItemDataRole.DisplayRole) for r in range(model.rowCount())]


def up(t, bssid="02:00:00:00:00:0a", **kw):
    return ConnectionSample(time=t, connected=True, ssid="Corp-Staff", bssid=bssid, **kw)


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(self.win.close)


class TableSortTests(WindowCase):
    def setUp(self):
        super().setUp()
        base = syn.DemoSource().scan().records[0]
        recs = [
            replace(base, ssid="a", bssid="02:00:00:00:00:01", channel=36, utilisation_pct=9.0),
            replace(base, ssid="b", bssid="02:00:00:00:00:02", channel=6, utilisation_pct=10.0),
            replace(base, ssid="c", bssid="02:00:00:00:00:03", channel=149, utilisation_pct=None),
            replace(base, ssid="d", bssid="02:00:00:00:00:04", channel=None, utilisation_pct=100.0),
        ]
        self.win._handle(("scan", ScanResult(recs)))

    def test_channel_sorts_numerically_not_as_text(self):
        self.win.table.sortByColumn(column(self.win, "channel"), Qt.SortOrder.AscendingOrder)
        self.assertEqual(texts(self.win, "channel"), ["6", "36", "149", "-"])
        self.win.table.sortByColumn(column(self.win, "channel"), Qt.SortOrder.DescendingOrder)
        self.assertEqual(texts(self.win, "channel"), ["149", "36", "6", "-"])

    def test_utilisation_sorts_numerically_with_unknown_last(self):
        self.win.table.sortByColumn(column(self.win, "util"), Qt.SortOrder.AscendingOrder)
        self.assertEqual(texts(self.win, "util"), ["9.0", "10.0", "100.0", "-"])

    def test_default_sort_is_strongest_signal_first(self):
        sig = [r.rssi_dbm for r in self.win.model.rows]
        self.assertEqual(sig, sorted(sig, reverse=True))

    def test_sorting_survives_a_new_scan(self):
        self.win.table.sortByColumn(column(self.win, "channel"), Qt.SortOrder.AscendingOrder)
        self.win._handle(("scan", syn.DemoSource().scan()))
        chans = [r.channel for r in self.win.model.rows]
        self.assertEqual(chans, sorted(chans))


class BannerTests(WindowCase):
    def test_access_denied_shows_message_and_settings_button(self):
        self.win._handle(("error", "scan", "access_denied", "Turn on Location"))
        self.assertFalse(self.win.banner.isHidden())
        self.assertEqual(self.win.banner_text.text(), "Turn on Location")
        self.assertFalse(self.win.banner_btn.isHidden())

    def test_button_opens_location_settings(self):
        self.win._handle(("error", "scan", "access_denied", "Turn on Location"))
        with mock.patch.object(ui, "open_location_settings") as opener:
            self.win.banner_btn.click()
        opener.assert_called_once_with()

    def test_other_errors_show_no_button(self):
        self.win._handle(("error", "scan", "no_adapter", "No adapter"))
        self.assertFalse(self.win.banner.isHidden())
        self.assertTrue(self.win.banner_btn.isHidden())

    def test_location_message_wins_over_other_errors(self):
        self.win._handle(("error", "scan", "windows_error", "Some other problem"))
        self.win._handle(("error", "conn", "access_denied", "Turn on Location"))
        self.assertEqual(self.win.banner_text.text(), "Turn on Location")
        self.assertFalse(self.win.banner_btn.isHidden())

    def test_banner_hides_when_a_scan_succeeds_again(self):
        self.win._handle(("error", "scan", "no_adapter", "No adapter"))
        self.win._handle(("scan", syn.DemoSource().scan()))
        self.assertTrue(self.win.banner.isHidden())


class DrainTests(WindowCase):
    def test_error_in_a_handler_does_not_stop_polling_or_other_messages(self):
        self.win._timer.start()
        self.win._q.put(("scan", object()))  # no .records: the handler raises
        self.win._q.put(("conn", up(0)))
        self.win._drain()
        self.assertTrue(self.win._timer.isActive(), "the poll timer must keep running")
        self.assertEqual(len(self.win.history.samples), 1, "later message still handled")
        shown = self.win.banner_text.text()
        self.assertIn("Internal error", shown)
        self.assertIn("AttributeError", shown)

    def test_internal_error_clears_when_that_message_kind_works_again(self):
        self.win._q.put(("conn", object()))
        self.win._drain()
        self.assertTrue(any(k.startswith("ui-") for k in self.win.errors))
        self.win._q.put(("conn", up(0)))
        self.win._drain()
        self.assertFalse(any(k.startswith("ui-") for k in self.win.errors))
        self.assertTrue(self.win.banner.isHidden())

    def test_unexpected_exception_hook_shows_banner_without_traceback(self):
        with mock.patch.object(sys, "stderr", None):
            self.win._on_callback_exception(ValueError, ValueError("bad thing"), None)
        self.assertIn("ValueError", self.win.banner_text.text())
        self.assertNotIn("Traceback", self.win.banner_text.text())
        self.assertNotIn("bad thing", self.win.banner_text.text())


class LogTests(WindowCase):
    def test_log_is_capped_like_history_events(self):
        cap = History().events.maxlen
        self.assertEqual(ui.MAX_LOG_ROWS, cap)
        for i in range(cap + 25):
            self.win._add_log_row(float(i), "roam", f"detail {i}")
        self.assertEqual(self.win.log.rowCount(), cap)
        self.assertIn(f"detail {cap + 24}", self.win.log.item(0, 2).text())  # newest on top

    def test_empty_log_shows_a_message_then_the_rows(self):
        self.assertIn("No roams", self.win.log_empty.text())
        self.assertFalse(self.win.log_stack.currentWidget() is self.win.log)
        self.win._add_log_row(0.0, "roam", "x")
        self.assertTrue(self.win.log_stack.currentWidget() is self.win.log)


class ConnectionCardTests(WindowCase):
    def test_card_shows_the_current_connection(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        s = syn.DemoSource().connection()
        self.win._handle(("conn", s))
        card = self.win.card
        self.assertEqual(card.ssid.text(), "Corp-Staff")
        self.assertIn("dBm", card.values["signal"].text())
        self.assertEqual(card.values["channel"].text(), "36")
        self.assertEqual(card.values["band"].text(), "5 GHz")  # from the scan, by BSSID
        self.assertIn("Mbps", card.values["rx"].text())
        self.assertIn("unverified", card.captions["rx"].text())

    def test_disconnected_state(self):
        self.win._handle(("conn", ConnectionSample(time=1.0, connected=False, note="radio off")))
        self.assertEqual(self.win.card.ssid.text(), "Not connected")
        self.assertEqual(self.win.card.values["signal"].text(), "-")

    def test_empty_networks_message(self):
        self.assertIn("Scanning", self.win.table_empty.text())
        self.win._handle(("scan", ScanResult([])))
        self.assertIn("No networks", self.win.table_empty.text())


class PaletteTests(WindowCase):
    def surface_pixel(self, widget):
        widget.resize(400, 300)
        img = widget.grab().toImage()
        return img.pixelColor(2, 2).name()

    def test_graphs_follow_a_palette_change(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        for graph in (self.win.channel_graph, self.win.signal_graph):
            graph.setPalette(theme.light_palette())
            light = self.surface_pixel(graph)
            graph.setPalette(theme.dark_palette())
            dark = self.surface_pixel(graph)
            self.assertEqual(light, theme.light_palette().base().color().name(), graph)
            self.assertEqual(dark, theme.dark_palette().base().color().name(), graph)

    def test_palette_change_event_schedules_a_repaint(self):
        graph = ChannelGraph()  # top-level, so show() really makes it visible
        self.addCleanup(graph.deleteLater)
        graph.resize(300, 200)
        graph.show()
        self.addCleanup(graph.hide)
        APP.processEvents()
        before = graph.paint_count
        graph.setPalette(theme.dark_palette())
        APP.sendEvent(graph, QEvent(QEvent.Type.PaletteChange))
        APP.processEvents()
        self.assertGreater(graph.paint_count, before)

    def test_text_stays_readable_in_both_schemes(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            c = theme.colors(pal)
            self.assertEqual(c.dark, theme.is_dark(pal))
            for fg in (c.text, c.muted):
                self.assertGreater(abs(fg.lightnessF() - c.surface.lightnessF()), 0.4)

    def test_is_dark_detects_both(self):
        self.assertTrue(theme.is_dark(theme.dark_palette()))
        self.assertFalse(theme.is_dark(theme.light_palette()))


class IconAndAppIdTests(unittest.TestCase):
    def test_icon_loads_and_window_uses_it(self):
        icon = ui.load_icon()
        self.assertFalse(icon.isNull())
        self.assertFalse(icon.pixmap(16, 16).isNull())
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        self.assertFalse(win.windowIcon().isNull())

    def test_app_id_is_set_on_windows_only(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(ui.set_app_user_model_id())
        fake = mock.MagicMock()
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(ctypes, "windll", fake, create=True),
        ):
            self.assertTrue(ui.set_app_user_model_id())
        arg = fake.shell32.SetCurrentProcessExplicitAppUserModelID.call_args.args[0]
        self.assertNotIn(" ", arg)
        self.assertEqual(arg, ui.APP_USER_MODEL_ID)


class ScreenshotTests(unittest.TestCase):
    def test_screenshots_for_every_tab_in_light_and_dark(self):
        with tempfile.TemporaryDirectory(prefix="wifi-shots-") as d:
            self.assertEqual(cli.main(["--screenshots", d]), 0)
            files = sorted(p.name for p in Path(d).glob("*.png"))
            expected = sorted(
                f"{tab}-{scheme}.png"
                for tab in ("networks", "channels", "connection")
                for scheme in ("light", "dark")
            )
            self.assertEqual(files, expected)
            for name in files:
                self.assertGreater((Path(d) / name).stat().st_size, 5000, name)
            for tab in ("networks", "channels", "connection"):
                self.assertNotEqual(
                    (Path(d) / f"{tab}-light.png").read_bytes(),
                    (Path(d) / f"{tab}-dark.png").read_bytes(),
                    f"{tab}: dark must differ from light",
                )

    def test_screenshots_dir_is_created_and_theme_restored(self):
        with tempfile.TemporaryDirectory(prefix="wifi-shots-") as d:
            target = Path(d) / "sub" / "dir"
            self.assertEqual(ui.render_screenshots(target), 0)
            self.assertEqual(len(list(target.glob("*.png"))), 6)


if __name__ == "__main__":
    unittest.main()
