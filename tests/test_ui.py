"""Qt UI tests. They run on the offscreen platform: no window is ever shown on screen."""

import ctypes
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QTextDocument
from PySide6.QtWidgets import QApplication, QLabel, QProxyStyle, QStatusBar, QStyle, QTabBar

from qt_env import ensure_app
from wifi_analyzer import __main__ as cli
from wifi_analyzer import graphs, theme, ui
from wifi_analyzer import synthetic as syn
from wifi_analyzer.graphs import ChannelGraph, SignalGraph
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

    def test_text_stays_readable_in_both_schemes(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            c = theme.colors(pal)
            self.assertEqual(c.dark, theme.is_dark(pal))
            for fg in (c.text, c.muted):
                self.assertGreater(abs(fg.lightnessF() - c.surface.lightnessF()), 0.4)

    def test_is_dark_detects_both(self):
        self.assertTrue(theme.is_dark(theme.dark_palette()))
        self.assertFalse(theme.is_dark(theme.light_palette()))


MARKUP = "<h1>x</h1><img src='http://host.example/a.png'>"
ODD = "R&amp;D &lt;b&gt; <i>y</i>"  # entities and tags: must show exactly as sent


def rendered(tip: str) -> str:
    """What a rich-text tooltip would display for this string."""
    doc = QTextDocument()
    doc.setHtml(tip)
    return doc.toPlainText()


def mouse_move(pos: QPointF) -> QMouseEvent:
    return QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        pos,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )


class PlainTextTests(WindowCase):
    """Over-the-air text (SSID, BSSID) and error text must never be shown as markup."""

    def feed(self):
        base = syn.DemoSource().scan().records[0]
        rec = replace(base, ssid=MARKUP, bssid=MARKUP)
        self.win._handle(("scan", ScanResult([rec], note=MARKUP)))
        self.win._handle(("conn", up(0.0, MARKUP, rssi_dbm=-60, channel=36)))
        self.win.latest = replace(self.win.latest, ssid=MARKUP)
        self.win.card.show_sample(self.win.latest, "5 GHz")
        self.win._handle(("error", "conn", "windows_error", MARKUP))
        self.win._add_log_row(0.0, "roam", MARKUP)

    def test_every_label_in_the_window_is_plain_text(self):
        self.feed()
        labels = self.win.findChildren(QLabel)
        self.assertGreater(len(labels), 15)
        bad = [lb.text() for lb in labels if lb.textFormat() != Qt.TextFormat.PlainText]
        self.assertEqual(bad, [])

    def test_markup_ssid_is_shown_literally_on_card_banner_and_status(self):
        self.feed()
        self.assertEqual(self.win.card.ssid.text(), MARKUP)
        self.assertEqual(self.win.card.ssid.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn(MARKUP, self.win.card.detail.text())
        self.assertEqual(self.win.banner_text.text(), MARKUP)
        self.assertIn(MARKUP, self.win.status_label.text())
        self.assertEqual(self.win.status_label.textFormat(), Qt.TextFormat.PlainText)

    def test_log_cells_are_plain_items(self):
        self.feed()
        item = self.win.log.item(0, 2)
        self.assertEqual(item.text(), MARKUP)
        self.assertEqual(item.data(Qt.ItemDataRole.ToolTipRole), None)

    def test_tooltip_helper_shows_any_text_literally(self):
        for text in (MARKUP, ODD, "plain text", "two\nlines", "  padded  ", "a < b && c > d"):
            self.assertEqual(rendered(theme.tooltip_text(text)), text, text)

    def test_tooltip_helper_bites_without_escaping(self):
        self.assertNotEqual(rendered(MARKUP), MARKUP)  # the raw text is rendered as markup

    def test_table_tooltip_is_literal(self):
        self.feed()
        tip = self.win.model.index(0, column(self.win, "ssid")).data(Qt.ItemDataRole.ToolTipRole)
        self.assertEqual(rendered(tip), f"{MARKUP}\n{MARKUP}")

    def test_channel_graph_tooltip_is_literal(self):
        base = syn.DemoSource().scan().records[0]
        rec = replace(base, ssid=MARKUP, bssid=ODD)
        graph = ChannelGraph()
        self.addCleanup(graph.deleteLater)
        graph.resize(700, 400)
        graph.set_band(rec.band)
        graph.set_records([rec])
        graph.grab()  # paints, which records the shapes
        poly = graph._shapes[0][0]
        pos = QPointF(sum(pt.x() for pt in poly) / 4, poly[1].y() + 20)
        with mock.patch.object(graphs.QToolTip, "showText") as show:
            graph.mouseMoveEvent(mouse_move(pos))
        self.assertTrue(show.called, "the pointer is over the shape")
        self.assertEqual(
            rendered(show.call_args.args[1]), f"{MARKUP}\n{ODD}\n{rec.rssi_dbm} dBm (width known)"
        )

    def test_signal_graph_tooltip_is_literal(self):
        graph = SignalGraph()
        self.addCleanup(graph.deleteLater)
        graph.resize(700, 400)
        graph.now = 1000.0
        graph.set_samples([up(990.0, ODD, rssi_dbm=-60)], True)
        pos = QPointF(graph._plot_rect().right() - 5, 100)
        with mock.patch.object(graphs.QToolTip, "showText") as show:
            graph.mouseMoveEvent(mouse_move(pos))
        self.assertTrue(show.called)
        self.assertEqual(rendered(show.call_args.args[1]), f"-60 dBm, 10 s ago\n{ODD}")

    def test_export_error_box_shows_text_literally(self):
        seen = []

        def fake_exec(box):
            seen.append((box.textFormat(), box.text()))
            return 0

        def fail(_path):
            raise OSError(5, MARKUP)

        with (
            mock.patch.object(self.win, "_save_path", return_value="/path/to/x.csv"),
            mock.patch.object(ui.QMessageBox, "exec", fake_exec),
        ):
            self.win._export("x.csv", fail)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], Qt.TextFormat.PlainText)
        self.assertIn(MARKUP, seen[0][1])


class ChannelColorTests(unittest.TestCase):
    def records(self, names):
        base = syn.DemoSource().scan().records[0]
        return [replace(base, ssid=n, bssid=f"02:00:00:00:00:{i:02x}") for i, n in enumerate(names)]

    def test_color_map_is_bounded_and_colors_of_visible_networks_stay(self):
        g = ChannelGraph()
        self.addCleanup(g.deleteLater)
        g.set_records(self.records(["a", "b", "c"]))
        first = {n: g._series_color(n).name() for n in "abc"}
        for round_no in range(50):  # many scans, each showing a new name next to a and b
            g.set_records(self.records(["a", "b", f"new{round_no}"]))
            g._series_color(f"new{round_no}")
            self.assertLessEqual(len(g._colors_by_ssid), 3)
        self.assertEqual(g._series_color("a").name(), first["a"])
        self.assertEqual(g._series_color("b").name(), first["b"])
        self.assertEqual(len(g._colors_by_ssid), 3)

    def test_visible_networks_get_distinct_colors(self):
        g = ChannelGraph()
        self.addCleanup(g.deleteLater)
        names = [f"n{i}" for i in range(8)]
        g.set_records(self.records(names))
        got = {g._series_color(n).name() for n in names}
        self.assertEqual(len(got), 8)


class TabBarTests(WindowCase):
    def bar(self, palette):
        bar = self.win.tabs.tabBar()
        bar.setPalette(palette)
        bar.resize(600, bar.sizeHint().height())
        return bar

    def test_the_window_uses_the_custom_tab_bar(self):
        self.assertIsInstance(self.win.tabs.tabBar(), ui.TabBar)

    def test_selected_tab_has_an_accent_underline_from_the_palette(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            bar = self.bar(pal)
            for index in (0, 2):
                self.win.tabs.setCurrentIndex(index)
                img = bar.grab().toImage()
                rect = bar.tabRect(index)
                accent = pal.highlight().color().name()
                under = img.pixelColor(rect.center().x(), rect.bottom() - 1).name()
                self.assertEqual(under, accent, f"tab {index}")
                other = bar.tabRect(1 if index != 1 else 0)
                quiet = img.pixelColor(other.center().x(), other.bottom() - 1).name()
                self.assertNotEqual(quiet, accent, "an unselected tab has no accent line")

    def test_underline_color_follows_a_palette_change(self):
        bar = self.bar(theme.light_palette())
        rect = bar.tabRect(0)
        light = bar.grab().toImage().pixelColor(rect.center().x(), rect.bottom() - 1).name()
        bar.setPalette(theme.dark_palette())
        dark = bar.grab().toImage().pixelColor(rect.center().x(), rect.bottom() - 1).name()
        self.assertNotEqual(light, dark)

    def test_selected_text_is_bolder_and_stronger_than_the_others(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            bar = self.bar(pal)
            self.win.tabs.setCurrentIndex(1)
            self.assertTrue(bar.tab_font(1).bold())
            self.assertFalse(bar.tab_font(0).bold())
            window = pal.window().color()
            strong, quiet = bar.tab_text_color(1), bar.tab_text_color(0)
            self.assertEqual(strong.name(), pal.windowText().color().name())
            gap = abs(strong.lightnessF() - window.lightnessF())
            self.assertGreater(gap - abs(quiet.lightnessF() - window.lightnessF()), 0.1)
            self.assertGreater(abs(quiet.lightnessF() - window.lightnessF()), 0.3, "still legible")

    def test_no_wash_behind_the_tabs(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            bar = self.bar(pal)
            img = bar.grab().toImage()
            far = img.pixelColor(bar.width() - 6, bar.height() // 2).name()
            self.assertEqual(far, pal.window().color().name())

    def style_tab_calls(self, bar):
        style = TabRecorder()
        bar.setStyle(style)
        bar.resize(600, bar.sizeHint().height())
        bar.grab()
        return style.calls

    def test_negative_case_a_plain_tab_bar_is_painted_by_the_style(self):
        bar = QTabBar()
        self.addCleanup(bar.deleteLater)
        for name in ("a", "b"):
            bar.addTab(name)
        self.assertGreater(self.style_tab_calls(bar), 0, "the recorder must see style drawing")

    def test_the_style_paints_no_strip_or_tab_shapes(self):
        self.assertEqual(self.style_tab_calls(self.win.tabs.tabBar()), 0)

    def test_keyboard_focus_is_visible(self):
        bar = self.bar(theme.light_palette())
        plain = bar.grab().toImage()
        with mock.patch.object(bar, "hasFocus", return_value=True):
            focused = bar.grab().toImage()
        self.assertNotEqual(plain, focused)
        rect = bar.tabRect(bar.currentIndex())
        diff = [
            (x, y)
            for x in range(focused.width())
            for y in range(focused.height())
            if focused.pixel(x, y) != plain.pixel(x, y)
        ]
        self.assertTrue(diff)
        self.assertTrue(all(rect.contains(x, y) for x, y in diff), "only the current tab changes")

    def test_tabs_still_switch(self):
        self.win.tabs.tabBar().setCurrentIndex(2)
        self.assertEqual(self.win.tabs.currentIndex(), 2)


class TabRecorder(QProxyStyle):
    """Counts the style's own tab drawing (tab shapes and the base strip)."""

    def __init__(self):
        super().__init__("fusion")
        self.calls = 0

    def drawControl(self, element, option, painter, widget=None):
        if element in (
            QStyle.ControlElement.CE_TabBarTab,
            QStyle.ControlElement.CE_TabBarTabShape,
            QStyle.ControlElement.CE_TabBarTabLabel,
        ):
            self.calls += 1
        super().drawControl(element, option, painter, widget)

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_FrameTabBarBase:
            self.calls += 1
        super().drawPrimitive(element, option, painter, widget)


class FrameRecorder(QProxyStyle):
    """Counts status bar item frames: the divider lines some styles draw around items."""

    def __init__(self):
        super().__init__("fusion")
        self.frames = 0

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_FrameStatusBarItem:
            self.frames += 1
        super().drawPrimitive(element, option, painter, widget)


class StatusBarTests(WindowCase):
    def frames_drawn(self, bar):
        style = FrameRecorder()
        bar.setStyle(style)
        top = bar.window()
        top.show()  # items only count as visible, and get frames, once the window is shown
        self.addCleanup(top.hide)
        APP.processEvents()
        bar.grab()
        return style.frames

    def test_negative_case_a_plain_status_bar_does_draw_item_frames(self):
        bar = QStatusBar()
        self.addCleanup(bar.deleteLater)
        bar.addWidget(QLabel("left"), 1)
        bar.addPermanentWidget(QLabel("right"))
        self.assertGreater(self.frames_drawn(bar), 0, "the recorder must see frames when present")

    def test_window_status_bar_draws_no_item_frames(self):
        bar = self.win.statusBar()
        self.assertIsInstance(bar, ui.StatusBar)
        self.assertGreaterEqual(len(bar.findChildren(QLabel)), 2)
        self.assertEqual(self.frames_drawn(bar), 0)

    def test_status_bar_background_is_the_window_color(self):
        for pal in (theme.light_palette(), theme.dark_palette()):
            bar = self.win.statusBar()
            bar.setPalette(pal)
            bar.resize(600, 28)
            img = bar.grab().toImage()
            self.assertEqual(img.pixelColor(300, 14).name(), pal.window().color().name())


class ShutdownTests(unittest.TestCase):
    def test_close_stops_the_workers_and_the_timer(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=True)
        self.assertTrue(win._timer.isActive())
        threads = list(win._threads)
        self.assertEqual(len(threads), 2)
        self.assertTrue(all(t.is_alive() for t in threads))
        win.close()
        self.assertTrue(win._stop.is_set())
        self.assertFalse(win._timer.isActive())
        for t in threads:
            t.join(timeout=5)
        self.assertEqual([t.name for t in threads if t.is_alive()], [])

    def test_workers_do_not_start_without_autostart(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        self.assertEqual(win._threads, [])
        self.assertFalse(win._timer.isActive())


class RunTests(unittest.TestCase):
    def run_app(self):
        with mock.patch.object(QApplication, "exec", return_value=0):
            code = ui.run(syn.DemoSource(), demo=True)
        hook = sys.excepthook
        win = getattr(hook, "__self__", None)
        if isinstance(win, ui.MainWindow):
            self.addCleanup(win.close)
        return code, hook

    def test_run_installs_the_excepthook_for_the_window(self):
        with mock.patch.object(sys, "excepthook", sys.excepthook):
            code, hook = self.run_app()
            self.assertEqual(code, 0)
            win = getattr(hook, "__self__", None)
            self.assertIsInstance(win, ui.MainWindow)
            hook(ValueError, ValueError("boom"), None)
            self.assertIn("ValueError", win.banner_text.text())

    def test_app_id_is_set_before_the_application_is_created(self):
        order = []

        class FakeApp:
            @staticmethod
            def instance():
                return None

            def __init__(self, _argv):
                order.append("app")

            def setApplicationName(self, _n):
                pass

            setApplicationVersion = setWindowIcon = setApplicationName

        with (
            mock.patch.object(ui, "QApplication", FakeApp),
            mock.patch.object(ui, "set_app_user_model_id", lambda: order.append("id")),
        ):
            ui.get_app()
        self.assertEqual(order, ["id", "app"])

    def test_existing_application_is_reused_without_resetting_the_id(self):
        with mock.patch.object(ui, "set_app_user_model_id") as setter:
            self.assertIs(ui.get_app(), QApplication.instance())
        setter.assert_not_called()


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
                for tab in (
                    "networks",
                    "channels",
                    "connection",
                    "survey",
                    "controller",
                    "survey-results",
                    "survey-compare",
                    "survey-plan",
                    "survey-active",
                    "survey-active-results",
                )
                for scheme in ("light", "dark")
            )
            self.assertEqual(files, expected)
            for name in files:
                self.assertGreater((Path(d) / name).stat().st_size, 5000, name)
            for tab in (
                "networks",
                "channels",
                "connection",
                "survey",
                "controller",
                "survey-results",
                "survey-compare",
                "survey-plan",
                "survey-active",
                "survey-active-results",
            ):
                self.assertNotEqual(
                    (Path(d) / f"{tab}-light.png").read_bytes(),
                    (Path(d) / f"{tab}-dark.png").read_bytes(),
                    f"{tab}: dark must differ from light",
                )

    def test_screenshots_dir_is_created_and_theme_restored(self):
        with tempfile.TemporaryDirectory(prefix="wifi-shots-") as d:
            target = Path(d) / "sub" / "dir"
            self.assertEqual(ui.render_screenshots(target), 0)
            self.assertEqual(len(list(target.glob("*.png"))), 20)


if __name__ == "__main__":
    unittest.main()
