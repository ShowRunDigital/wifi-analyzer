"""UI logic tests against a stub tkinter (the real one is not needed or used)."""

import importlib
import queue
import sys
import threading
import types
import unittest
from unittest import mock

import wifi_analyzer
from wifi_analyzer.monitor import ConnectionSample, History


class FakeRoot:
    def __init__(self):
        self.after_calls = []
        self.report_callback_exception = None

    def after(self, ms, fn):
        self.after_calls.append((ms, fn))

    def protocol(self, *_a):
        pass


class FakeLog:
    def __init__(self):
        self.rows = []

    def insert(self, _parent, index, values=()):
        self.rows.insert(0 if index == 0 else len(self.rows), values)
        return len(self.rows)

    def get_children(self):
        return tuple(range(len(self.rows)))

    def delete(self, *ids):
        for i in sorted(ids, reverse=True):
            del self.rows[i]


def load_ui(case):
    tk = types.ModuleType("tkinter")
    tk.Tk = object
    tk.TclError = type("TclError", (Exception,), {})
    tk.filedialog = mock.MagicMock(name="filedialog")
    tk.messagebox = mock.MagicMock(name="messagebox")
    tk.ttk = mock.MagicMock(name="ttk")
    patcher = mock.patch.dict(sys.modules, {"tkinter": tk})
    patcher.start()
    case.addCleanup(patcher.stop)
    sys.modules.pop("wifi_analyzer.ui", None)
    ui = importlib.import_module("wifi_analyzer.ui")

    def forget():
        sys.modules.pop("wifi_analyzer.ui", None)
        if hasattr(wifi_analyzer, "ui"):
            delattr(wifi_analyzer, "ui")

    case.addCleanup(forget)
    return ui


def bare_app(ui):
    app = ui.App.__new__(ui.App)
    app.root = FakeRoot()
    app.errors = {}
    app._q = queue.Queue()
    app._stop = threading.Event()
    app.history = History()
    app.log = FakeLog()
    app.status = mock.Mock()
    app.banner = mock.Mock()
    app.banner_text = mock.Mock()
    app.banner_btn = mock.Mock()
    app.notebook = mock.Mock()
    app.latest = None
    app.update_connection = mock.Mock()
    app.draw_signal = mock.Mock()
    return app


def up(t, bssid):
    return ConnectionSample(time=t, connected=True, ssid="s", bssid=bssid, rssi_dbm=-60)


class DrainTests(unittest.TestCase):
    def setUp(self):
        self.ui = load_ui(self)
        self.app = bare_app(self.ui)

    def test_error_in_a_handler_does_not_stop_the_loop_or_other_messages(self):
        self.app._q.put(("scan", object()))  # no .records: the handler raises
        self.app._q.put(("conn", up(0, "02:00:00:00:00:0a")))
        self.app._drain()
        self.assertEqual(len(self.app.root.after_calls), 1, "after() must be rescheduled")
        self.assertEqual(len(self.app.history.samples), 1, "later message still handled")
        shown = self.app.banner_text.configure.call_args.kwargs["text"]
        self.assertIn("Internal error", shown)
        self.assertIn("AttributeError", shown)

    def test_reschedule_even_if_showing_the_banner_raises(self):
        self.app._q.put(("scan", object()))
        self.app.banner_text.configure.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self.app._drain()
        self.assertEqual(len(self.app.root.after_calls), 1)

    def test_no_reschedule_after_stop(self):
        self.app._stop.set()
        self.app._drain()
        self.assertEqual(self.app.root.after_calls, [])

    def test_internal_error_clears_when_that_message_kind_works_again(self):
        self.app._q.put(("conn", object()))
        self.app._drain()
        self.assertTrue(any(k.startswith("ui-") for k in self.app.errors))
        self.app._q.put(("conn", up(0, "02:00:00:00:00:0a")))
        self.app._drain()
        self.assertFalse(any(k.startswith("ui-") for k in self.app.errors))

    def test_callback_exception_handler_shows_a_dialog_without_traceback(self):
        with mock.patch.object(self.ui.traceback, "print_exception"):
            self.app._on_callback_exception(ValueError, ValueError("bad thing"), None)
        args = self.ui.messagebox.showerror.call_args.args
        self.assertIn("ValueError", args[1])
        self.assertNotIn("Traceback", args[1])

    def test_callback_exception_handler_is_installed(self):
        app = self.app
        app._install_exception_handler()
        self.assertEqual(app.root.report_callback_exception, app._on_callback_exception)


class BannerTests(unittest.TestCase):
    def setUp(self):
        self.ui = load_ui(self)
        self.app = bare_app(self.ui)

    def test_location_button_sits_beside_the_location_message(self):
        self.app.errors = {
            "scan": ("windows_error", "Some other problem"),
            "conn": ("access_denied", "Turn on Location"),
        }
        self.app.show_errors()
        self.assertEqual(
            self.app.banner_text.configure.call_args.kwargs["text"], "Turn on Location"
        )
        self.app.banner_btn.pack.assert_called()

    def test_no_button_for_other_errors(self):
        self.app.errors = {"scan": ("no_adapter", "No adapter")}
        self.app.show_errors()
        self.app.banner_btn.pack_forget.assert_called()
        self.app.banner_btn.pack.assert_not_called()

    def test_no_errors_hides_banner(self):
        self.app.show_errors()
        self.app.banner.pack_forget.assert_called()


class LogCapTests(unittest.TestCase):
    def test_roam_log_is_capped_like_history_events(self):
        ui = load_ui(self)
        app = bare_app(ui)
        cap = History().events.maxlen
        self.assertEqual(ui.MAX_LOG_ROWS, cap)
        for i in range(cap + 25):
            app._add_log_row(float(i), "roam", f"detail {i}")
        self.assertEqual(len(app.log.rows), cap)
        self.assertIn(f"detail {cap + 24}", app.log.rows[0][2])  # newest on top


if __name__ == "__main__":
    unittest.main()
