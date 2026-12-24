"""The Controller tab on the offscreen platform. No dialog is shown (Prompts is replaced), no
socket is opened (a fake TLS layer answers), and the password is looked for everywhere."""

import csv
import json
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit

from fake_controller import PATH_OF, FakeHttps, reply
from qt_env import ensure_app
from wifi_analyzer import controller_client as cc
from wifi_analyzer import controller_model as cm
from wifi_analyzer import synthetic as syn
from wifi_analyzer import ui
from wifi_analyzer.controller_ui import ControllerPrompts, ControllerTab, MemoryStore
from wifi_analyzer.survey_ui import Prompts, SurveyTab

APP = ensure_app()
PASSWORD = "pw-" + secrets.token_hex(8)  # random per run: a test value, not a credential
AP = "Cisco-IOS-XE-wireless-access-point-oper:"


class FakePrompts(ControllerPrompts):
    def __init__(self):
        self.errors = []
        self.confirms = []
        self.confirm_answer = True
        self.ca = None
        self.capture = None
        self.csv = None

    def open_ca(self, parent):
        return self.ca

    def open_capture(self, parent):
        return self.capture

    def save_capture(self, parent, suggested):
        return self.capture

    def save_csv(self, parent, suggested):
        return self.csv

    def confirm(self, parent, title, text):
        self.confirms.append((title, text))
        return self.confirm_answer

    def error(self, parent, title, text):
        self.errors.append((title, text))


class SurveyPrompts(Prompts):
    def error(self, parent, title, text):
        pass


def routes_from(docs):
    return {PATH_OF[n]: (reply(docs[n]) if docs[n] is not None else reply(b"", 404)) for n in docs}


def live_tab(routes=None, **kw):
    """A non-demo tab whose clients talk to a fake TLS layer."""
    fake = FakeHttps(routes if routes is not None else routes_from(syn.demo_controller_docs()))
    clock = kw.pop("clock", None) or Clock()

    def factory(settings, password):
        return cc.Client(settings, password, https_handler=fake)

    tab = ControllerTab(
        demo=False,
        store=kw.pop("store", MemoryStore()),
        prompts=kw.pop("prompts", FakePrompts()),
        client_factory=factory,
        clock=clock,
        **kw,
    )
    tab.fake, tab.clock = fake, clock
    return tab


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pump(tab, safety=30.0):
    end = time.monotonic() + safety
    while time.monotonic() < end:
        APP.processEvents()
        tab.poll()
        if not tab.runner.busy():
            tab.poll()
            return
        time.sleep(0.001)
    raise AssertionError("the fetch did not finish")


def fill(tab, host="controller.example", user="reader", password=PASSWORD):
    tab.host_edit.setText(host)
    tab.user_edit.setText(user)
    tab.password_edit.setText(password)


def rows(tab):
    return [
        [tab.proxy.index(r, c).data() for c in range(tab.proxy.columnCount())]
        for r in range(tab.proxy.rowCount())
    ]


def column(tab, heading):
    for c in range(tab.proxy.columnCount()):
        if tab.proxy.headerData(c, Qt.Orientation.Horizontal) == heading:
            return c
    raise AssertionError(heading)


def everything_the_tab_can_say(tab) -> str:
    parts = [repr(tab), tab.status_label.text(), tab.summary_label.text(), tab.notice.text()]
    parts += [str(rows(tab)), repr(tab.store.dump()), repr(tab.prompts.errors)]
    return "\n".join(parts)


class DemoTabTests(unittest.TestCase):
    def setUp(self):
        self.tab = ControllerTab(demo=True, store=MemoryStore(), prompts=FakePrompts())
        self.addCleanup(self.tab.shutdown)

    def test_demo_data_is_shown_and_marked_synthetic(self):
        self.assertEqual(len(rows(self.tab)), 11)
        self.assertIn("synthetic", self.tab.status_label.text().lower())
        self.assertIn("AP-Lobby", [r[0] for r in rows(self.tab)])
        self.assertFalse(self.tab.host_edit.isEnabled())

    def test_columns(self):
        heads = [
            self.tab.proxy.headerData(c, Qt.Orientation.Horizontal)
            for c in range(self.tab.proxy.columnCount())
        ]
        self.assertEqual(
            heads[:10],
            ["AP name", "Model", "Band", "Channel", "Width", "Power (dBm)", "Util %", "Clients",
             "State", "SSIDs"],
        )  # fmt: skip
        self.assertIn("Heard (dBm)", heads)

    def test_the_laptops_scan_is_matched_exactly(self):
        self.tab.set_scan(syn.DemoSource().scan().records)
        col = column(self.tab, "Heard (dBm)")
        heard = {r[0] + "/" + r[2]: r[col] for r in rows(self.tab)}
        self.assertRegex(heard["AP-Lobby/5 GHz"], r"^-\d+$")
        self.assertEqual(heard["AP-Annex/5 GHz"], "not heard")
        self.assertIn("heard", self.tab.summary_label.text())
        self.assertIn("not on the controller", self.tab.summary_label.text())

    def test_before_any_scan_nothing_claims_to_be_heard_or_not(self):
        col = column(self.tab, "Heard (dBm)")
        self.assertEqual({r[col] for r in rows(self.tab)}, {"-"})

    def test_filter(self):
        self.tab.filter_edit.setText("lobby")
        self.assertEqual(len(rows(self.tab)), 2)
        self.tab.filter_edit.setText("C9136")
        self.assertEqual({r[0] for r in rows(self.tab)}, {"AP-Roof"})
        self.tab.filter_edit.setText("02:00:5e:00:53:10")
        self.assertEqual({r[0] for r in rows(self.tab)}, {"AP-Lobby"})
        self.tab.filter_edit.setText("no such thing")
        self.assertEqual(rows(self.tab), [])
        self.tab.filter_edit.setText("")
        self.assertEqual(len(rows(self.tab)), 11)

    def test_sorting_puts_unknown_last_either_way(self):
        col = column(self.tab, "Power (dBm)")
        self.tab.table.sortByColumn(col, Qt.SortOrder.AscendingOrder)
        values = [r[col] for r in rows(self.tab)]
        nums = [float(v) for v in values if v != "unknown"]
        self.assertEqual(nums, sorted(nums))
        self.tab.table.sortByColumn(col, Qt.SortOrder.DescendingOrder)
        nums = [float(r[col]) for r in rows(self.tab) if r[col] != "unknown"]
        self.assertEqual(nums, sorted(nums, reverse=True))

    def test_get_demo_data_refreshes_off_the_ui_thread(self):
        before = rows(self.tab)
        self.tab.on_get()
        pump(self.tab)
        after = rows(self.tab)
        self.assertEqual(len(after), len(before))
        self.assertNotEqual(after, before)  # the utilisation moved
        self.assertIn("synthetic", self.tab.status_label.text().lower())

    def test_the_notice_says_what_the_user_must_know(self):
        text = self.tab.notice.text().lower()
        for phrase in ("privilege-15", "dedicated account", "only reads", "change the controller"):
            self.assertIn(phrase, text)

    def test_the_tab_fits_the_smallest_window(self):
        self.assertLessEqual(self.tab.minimumSizeHint().width(), 940)

    def test_hostile_text_is_shown_as_text(self):
        docs = syn.demo_controller_docs()
        docs["ap-name-mac-map"][AP + "ap-name-mac-map"][0]["wtp-name"] = "<b>x</b>&amp;"
        self.tab.show_docs(docs, "demo")
        self.assertIn("<b>x</b>&amp;", [r[0] for r in rows(self.tab)])
        tip = self.tab.proxy.index(0, 0).data(Qt.ItemDataRole.ToolTipRole)
        self.assertNotIn("<b>x</b>", tip)
        self.assertEqual(self.tab.notice.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(self.tab.status_label.textFormat(), Qt.TextFormat.PlainText)

    def test_csv_export_neutralises_formulas(self):
        docs = syn.demo_controller_docs()
        docs["ap-name-mac-map"][AP + "ap-name-mac-map"][0]["wtp-name"] = "=cmd|' /C calc'!A0"
        self.tab.show_docs(docs, "demo")
        self.tab.set_scan(syn.DemoSource().scan().records)
        with tempfile.TemporaryDirectory(prefix="wifi-ctrl-test-") as d:
            path = Path(d) / "radios.csv"
            self.assertTrue(self.tab.export_csv(path))
            with open(path, newline="", encoding="utf-8-sig") as fh:
                table = list(csv.reader(fh))
            self.assertEqual(len(table), 12)
            self.assertIn("'=cmd|' /C calc'!A0", [r[0] for r in table])
            heard = table[0].index("heard")
            values = {r[heard] for r in table[1:]}
            self.assertTrue(any(v.startswith("-") and v[1:].isdigit() for v in values), values)
            self.assertFalse(any(v.startswith("'") for v in values), values)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["radios.csv"])

    def test_save_capture_is_sanitised_and_loads_back_offline(self):
        with tempfile.TemporaryDirectory(prefix="wifi-ctrl-test-") as d:
            path = Path(d) / "capture.json"
            self.tab.prompts.capture = str(path)
            self.tab.on_save_capture()
            text = path.read_text(encoding="utf-8")
            for secret in ("AP-Lobby", "Corp-Staff", "192.0.2.21", "02:00:5e:00:53:10"):
                self.assertNotIn(secret, text)
            other = ControllerTab(demo=False, store=MemoryStore(), prompts=FakePrompts())
            self.addCleanup(other.shutdown)
            self.assertTrue(other.load_capture(path))
            self.assertEqual(len(rows(other)), 11)
            self.assertIn("offline", other.status_label.text().lower())
            self.assertIn("capture", other.status_label.text().lower())
            self.assertNotIn("AP-Lobby", [r[0] for r in rows(other)])

    def test_a_bad_capture_changes_nothing_and_says_why(self):
        with tempfile.TemporaryDirectory(prefix="wifi-ctrl-test-") as d:
            path = Path(d) / "bad.json"
            path.write_text("{", encoding="utf-8")
            before = rows(self.tab)
            self.assertFalse(self.tab.load_capture(path))
            self.assertEqual(rows(self.tab), before)
            self.assertEqual(len(self.tab.prompts.errors), 1)


class LiveTabTests(unittest.TestCase):
    def tab(self, **kw):
        tab = live_tab(**kw)
        self.addCleanup(tab.shutdown)
        return tab

    def test_the_password_field_hides_what_is_typed(self):
        tab = self.tab()
        self.assertEqual(tab.password_edit.echoMode(), QLineEdit.EchoMode.Password)
        self.assertEqual(tab.password_edit.text(), "")

    def test_a_fetch_shows_the_radios(self):
        tab = self.tab()
        fill(tab)
        tab.on_get()
        pump(tab)
        self.assertEqual(len(rows(tab)), 11)
        self.assertIn("controller.example", tab.status_label.text())
        self.assertEqual({m for m, *_ in tab.fake.requests}, {"GET"})
        self.assertEqual(len(tab.fake.requests), 4)

    def test_missing_input_is_asked_for_before_anything_is_sent(self):
        tab = self.tab()
        for host, user, pw in (("", "u", "p"), ("h.example", "", "p"), ("h.example", "u", ""),
                               ("https://h.example", "u", "p")):  # fmt: skip
            fill(tab, host, user, pw)
            tab.on_get()
            self.assertFalse(tab.runner.busy())
        self.assertEqual(tab.fake.requests, [])
        self.assertTrue(tab.status_label.text())

    def test_the_password_is_nowhere_after_success_or_failure(self):
        for status in (200, 401, 403, 500):
            routes = routes_from(syn.demo_controller_docs())
            if status != 200:
                routes = {p: reply(b"", status) for p in routes}
            tab = self.tab(routes=routes)
            fill(tab)
            tab.on_get()
            pump(tab)
            self.assertNotIn(PASSWORD, everything_the_tab_can_say(tab), status)

    def test_a_login_failure_is_reported_and_keeps_the_old_table(self):
        tab = self.tab()
        fill(tab)
        tab.on_get()
        pump(tab)
        first = rows(tab)
        tab.fake.routes = {p: reply(b"", 401) for p in tab.fake.routes}
        tab.clock.t += 5
        tab.password_edit.setText(PASSWORD)  # a manual fetch cleared it
        tab.on_get()
        pump(tab)
        self.assertIn("rejected", tab.status_label.text())
        self.assertEqual(rows(tab), first)

    def test_a_failed_certificate_check_says_how_to_fix_it(self):
        import ssl
        import urllib.error

        err = ssl.SSLCertVerificationError(1, "x")
        err.verify_message = "self-signed certificate"
        routes = {p: urllib.error.URLError(err) for p in routes_from(syn.demo_controller_docs())}
        tab = self.tab(routes=routes)
        fill(tab)
        tab.on_get()
        pump(tab)
        text = tab.status_label.text()
        self.assertIn("certificate", text)
        self.assertIn("CA", text)
        self.assertEqual(rows(tab), [])

    def test_changing_the_host_while_a_run_is_going_drops_its_result(self):
        release = threading.Event()
        entered = threading.Event()
        docs = syn.demo_controller_docs()

        class Slow(FakeHttps):
            def https_open(self, req):
                entered.set()
                assert release.wait(30)
                return super().https_open(req)

        fake = Slow(routes_from(docs))
        tab = ControllerTab(
            demo=False,
            store=MemoryStore(),
            prompts=FakePrompts(),
            client_factory=lambda s, p: cc.Client(s, p, https_handler=fake),
            clock=Clock(),
        )
        self.addCleanup(tab.shutdown)
        fill(tab)
        tab.on_get()
        self.assertTrue(entered.wait(30))
        tab.host_edit.setText("other.example")  # the run was for another controller
        release.set()
        pump(tab)
        self.assertEqual(rows(tab), [])
        self.assertNotIn("controller.example", tab.status_label.text())

    def test_remember_is_off_by_default_and_stores_only_host_and_user(self):
        tab = self.tab()
        self.assertFalse(tab.remember_box.isChecked())
        fill(tab)
        tab.on_get()
        pump(tab)
        self.assertEqual(tab.store.dump(), {})
        tab.remember_box.setChecked(True)
        tab.clock.t += 5
        tab.password_edit.setText(PASSWORD)
        tab.on_get()
        pump(tab)
        self.assertEqual(tab.store.dump(), {"host": "controller.example", "user": "reader"})
        self.assertNotIn(PASSWORD, repr(tab.store.dump()))
        tab.remember_box.setChecked(False)
        self.assertEqual(tab.store.dump(), {})

    def test_remembered_values_come_back_but_never_a_password(self):
        store = MemoryStore()
        store.save("saved.example", "saved-user")
        tab = self.tab(store=store)
        self.assertEqual(tab.host_edit.text(), "saved.example")
        self.assertEqual(tab.user_edit.text(), "saved-user")
        self.assertTrue(tab.remember_box.isChecked())
        self.assertEqual(tab.password_edit.text(), "")

    def test_nothing_is_written_to_disk_by_a_fetch(self):
        import os

        with tempfile.TemporaryDirectory(prefix="wifi-ctrl-test-") as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                tab = self.tab()
                fill(tab)
                tab.on_get()
                pump(tab)
                tab.shutdown()
                self.assertEqual(list(Path(d).iterdir()), [])
            finally:
                os.chdir(old)

    def test_the_auto_refresh_choices_are_manual_or_at_least_30_seconds(self):
        tab = self.tab()
        self.assertEqual(tab.auto_combo.currentData(), 0)  # manual by default
        values = [tab.auto_combo.itemData(i) for i in range(tab.auto_combo.count())]
        self.assertEqual(values[0], 0)
        self.assertTrue(all(v >= 30 for v in values[1:]), values)

    def test_auto_refresh_runs_only_after_a_good_fetch_and_stops_on_change(self):
        tab = self.tab()
        fill(tab)
        self.assertFalse(tab.auto_timer.isActive())
        tab.auto_combo.setCurrentIndex(1)
        self.assertFalse(tab.auto_timer.isActive())  # nothing fetched yet
        tab.on_get()
        pump(tab)
        self.assertTrue(tab.auto_timer.isActive())
        self.assertGreaterEqual(tab.auto_timer.interval(), 30_000)
        tab.user_edit.setText("someone-else")
        self.assertFalse(tab.auto_timer.isActive())
        tab.auto_combo.setCurrentIndex(0)

    def test_an_auto_refresh_that_comes_too_soon_is_not_sent(self):
        tab = self.tab()
        fill(tab)
        tab.auto_combo.setCurrentIndex(1)
        tab.on_get()
        pump(tab)
        count = len(tab.fake.requests)
        tab.clock.t += 10
        tab.on_auto_tick()
        pump(tab)
        self.assertEqual(len(tab.fake.requests), count)
        tab.clock.t += 25
        tab.on_auto_tick()
        pump(tab)
        self.assertEqual(len(tab.fake.requests), count + 4)

    def test_the_password_is_cleared_after_a_manual_fetch_and_kept_for_auto_refresh(self):
        tab = self.tab()
        fill(tab)
        tab.on_get()
        pump(tab)
        self.assertEqual(tab.password_edit.text(), "")  # manual: asked for again next time
        fill(tab)
        tab.auto_combo.setCurrentIndex(1)
        tab.clock.t += 5
        tab.on_get()
        pump(tab)
        self.assertEqual(tab.password_edit.text(), PASSWORD)  # auto refresh needs it
        tab.auto_combo.setCurrentIndex(0)
        self.assertEqual(tab.password_edit.text(), "")  # and no longer when it is turned off

    def test_unreadable_data_leaves_the_previous_state_and_says_so(self):
        from unittest import mock

        tab = self.tab()
        fill(tab)
        tab.on_get()
        pump(tab)
        before, status = rows(tab), tab.snapshot
        with mock.patch.object(cm, "parse_all", side_effect=TypeError("boom")):
            self.assertFalse(tab.show_docs({}, "live", "x"))
        self.assertEqual(rows(tab), before)
        self.assertIs(tab.snapshot, status)
        self.assertIn("could not be read", tab.status_label.text())
        self.assertIn("TypeError", tab.status_label.text())
        self.assertNotIn("boom", tab.status_label.text())

    def test_shutdown_clears_the_password_and_stops_everything(self):
        tab = self.tab()
        fill(tab)
        tab.auto_combo.setCurrentIndex(1)
        tab.on_get()
        pump(tab)
        self.assertEqual(tab.password_edit.text(), PASSWORD)
        tab.shutdown()
        self.assertEqual(tab.password_edit.text(), "")
        self.assertFalse(tab.auto_timer.isActive())

    def test_a_ca_file_is_chosen_not_typed_over_a_toggle(self):
        tab = self.tab()
        tab.prompts.ca = "/path/to/ca.pem"
        tab.on_browse_ca()
        self.assertEqual(tab.ca_edit.text(), "/path/to/ca.pem")
        self.assertFalse(hasattr(tab, "verify_box"))  # there is no switch to turn checking off


class NamesTests(unittest.TestCase):
    def make(self, survey):
        survey_tab = SurveyTab(lambda *a: None, prompts=SurveyPrompts(), survey=survey)
        self.addCleanup(survey_tab.close)
        tab = ControllerTab(
            demo=True, store=MemoryStore(), prompts=FakePrompts(), survey=survey_tab
        )
        self.addCleanup(tab.shutdown)
        return tab, survey_tab

    def test_controller_names_go_into_the_survey_after_a_confirmation(self):
        tab, survey_tab = self.make(syn.demo_survey())
        survey_tab.survey.ap_names = {"02:00:5e:00:53:10": "Old name", "02:00:00:00:00:99": "Keep"}
        tab.on_use_names()
        ((title, text),) = tab.prompts.confirms
        self.assertIn("5", text)  # five BSSIDs of the demo walk are on the controller
        self.assertIn("1", text)  # one existing name is replaced
        names = survey_tab.survey.ap_names
        self.assertEqual(names["02:00:5e:00:53:10"], "AP-Lobby")
        self.assertEqual(names["02:00:5e:00:53:13"], "AP-Warehouse")
        self.assertEqual(names["02:00:00:00:00:99"], "Keep")
        self.assertNotIn("02:00:5e:00:53:30", names)  # a radio the survey never heard

    def test_declining_changes_nothing(self):
        tab, survey_tab = self.make(syn.demo_survey())
        tab.prompts.confirm_answer = False
        tab.on_use_names()
        self.assertEqual(survey_tab.survey.ap_names, {})

    def test_a_survey_that_heard_none_of_them_is_left_alone(self):
        from wifi_analyzer import survey_model as sm

        tab, survey_tab = self.make(sm.blank_survey())
        tab.on_use_names()
        self.assertEqual(survey_tab.survey.ap_names, {})
        self.assertEqual(tab.prompts.confirms, [])
        self.assertIn("not heard", tab.status_label.text())

    def test_no_survey_no_names(self):
        tab = ControllerTab(demo=True, store=MemoryStore(), prompts=FakePrompts())
        self.addCleanup(tab.shutdown)
        tab.on_use_names()
        self.assertEqual(tab.prompts.confirms, [])


class WindowTests(unittest.TestCase):
    def test_the_window_has_the_tab_and_feeds_it_the_scan(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        self.assertEqual(win.tabs.count(), 5)
        self.assertEqual(ui.TAB_NAMES[-1], "controller")
        self.assertEqual(win.tabs.tabText(4), "Controller")
        win._handle(("scan", syn.DemoSource().scan()))
        col = column(win.controller_tab, "Heard (dBm)")
        self.assertTrue(
            any(r[col].startswith("-") and r[col] != "-" for r in rows(win.controller_tab))
        )

    def test_closing_the_window_clears_the_password(self):
        win = ui.MainWindow(syn.DemoSource(), demo=False, autostart=False)
        win.controller_tab.password_edit.setText(PASSWORD)
        win.close()
        self.assertEqual(win.controller_tab.password_edit.text(), "")


class NoSecretsInOutputTests(unittest.TestCase):
    def test_a_capture_and_a_csv_made_after_a_live_fetch_hold_no_password_or_host(self):
        tab = live_tab()
        self.addCleanup(tab.shutdown)
        fill(tab)
        tab.on_get()
        pump(tab)
        with tempfile.TemporaryDirectory(prefix="wifi-ctrl-test-") as d:
            cap, out = Path(d) / "c.json", Path(d) / "r.csv"
            tab.prompts.capture, tab.prompts.csv = str(cap), str(out)
            tab.on_save_capture()
            tab.on_export_csv()
            for path in (cap, out):
                text = path.read_text(encoding="utf-8-sig")
                self.assertNotIn(PASSWORD, text)
                self.assertNotIn("controller.example", text)
                self.assertNotIn("reader", json.dumps(text))
            self.assertNotIn("AP-Lobby", cap.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
