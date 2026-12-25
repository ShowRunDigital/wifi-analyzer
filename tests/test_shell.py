"""The frame of the window: theme tokens, side menu, summary cards and the Networks page.

Qt runs on the offscreen platform. Nothing here waits on a clock: every state is reached by
feeding the window the same messages the worker threads send.
"""

import re
import time
import unittest
from dataclasses import replace
from unittest import mock

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QFocusEvent, QFontMetrics, QImage, QPainter, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QWidget,
)

from qt_env import ensure_app
from wifi_analyzer import heatmap as hm
from wifi_analyzer import shell, theme, ui
from wifi_analyzer import synthetic as syn
from wifi_analyzer.monitor import ConnectionSample
from wifi_analyzer.parse import ScanResult
from wifi_analyzer.survey_view import LegendWidget

APP = ensure_app()


def settle(n=6):
    for _ in range(n):
        APP.processEvents()


def demo_records():
    return syn.DemoSource().scan().records


def conn(rssi, **kw):
    return ConnectionSample(
        time=0.0, connected=True, ssid="Corp-Staff", bssid="02:00:5e:00:53:10", rssi_dbm=rssi, **kw
    )


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(self.win.close)

    def scan(self, records=None):
        self.win._handle(("scan", ScanResult(demo_records() if records is None else records)))

    def shown(self):
        return [r.ssid for r in self.win.model.rows]

    def shown_addresses(self):
        return [r.bssid for r in self.win.model.rows]


# ---------------------------------------------------------------------------- tokens
class ContrastTests(unittest.TestCase):
    def test_every_text_pair_meets_the_floor_in_both_themes(self):
        checked = 0
        for tokens in (theme.LIGHT, theme.DARK):
            for fg, bg in theme.TEXT_PAIRS:
                ratio = theme.token_contrast(tokens, fg, bg)
                self.assertGreaterEqual(ratio, theme.MIN_TEXT_CONTRAST, (tokens.name, fg, bg))
                checked += 1
        self.assertGreaterEqual(checked, 2 * 20)  # something was collected

    def test_the_check_bites_on_a_pair_that_is_too_faint(self):
        faint = replace(theme.LIGHT, mute="#B0B8C4")
        self.assertLess(theme.token_contrast(faint, "mute", "card"), theme.MIN_TEXT_CONTRAST)
        self.assertGreaterEqual(theme.token_contrast(theme.LIGHT, "mute", "card"), 4.5)

    def test_every_label_in_the_window_uses_a_vetted_pair(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        win._handle(("scan", syn.DemoSource().scan()))
        seen = set()
        for rssi in (-45, -70, -80, None):  # good, fair, weak, unknown
            win._handle(("conn", conn(rssi, quality=50)))
            for lb in win.findChildren(shell.TokenLabel):
                pair = (lb.token, background_token(lb))
                self.assertIn(pair, theme.TEXT_PAIRS, (lb.text(), pair))
                seen.add(pair)
        self.assertGreater(len(seen), 8)
        self.assertTrue({"good", "fair", "weak"} <= {fg for fg, _bg in seen})

    def test_the_guard_bites_on_a_label_with_an_unvetted_token(self):
        lb = shell.TokenLabel("x", "accent_hover")
        self.addCleanup(lb.deleteLater)
        self.assertNotIn((lb.token, background_token(lb)), theme.TEXT_PAIRS)


def ancestors(widget):
    w = widget.parentWidget()
    while w is not None:
        yield w
        w = w.parentWidget()


def background_token(widget):
    """The token a label's background is painted in: the nearest Surface, the side menu, or
    the window."""
    w = widget.parent()
    while w is not None:
        if isinstance(w, shell.Surface):
            return w.fill
        if isinstance(w, shell.SideMenu):
            return "nav_bg"
        w = w.parent()
    return "bg"


class StylesheetTests(unittest.TestCase):
    def test_the_stylesheet_uses_only_token_colours(self):
        for tokens in (theme.LIGHT, theme.DARK):
            values = {
                v.lower() for k, v in vars(tokens).items() if isinstance(v, str) and v[0] == "#"
            }
            used = set(re.findall(r"#[0-9a-fA-F]{6}\b", theme.stylesheet(tokens)))
            self.assertGreater(len(used), 5)
            self.assertEqual({u.lower() for u in used} - values, set(), tokens.name)

    def test_the_guard_bites_on_a_stray_colour(self):
        sheet = theme.stylesheet(theme.LIGHT) + "QLabel { color: #123456; }"
        used = {u.lower() for u in re.findall(r"#[0-9a-fA-F]{6}\b", sheet)}
        values = {v.lower() for v in vars(theme.LIGHT).values() if isinstance(v, str)}
        self.assertEqual(used - values, {"#123456"})

    def test_apply_scheme_switches_palette_and_stylesheet(self):
        self.addCleanup(ui.apply_scheme, APP, "system")
        for scheme, tokens in (("dark", theme.DARK), ("light", theme.LIGHT)):
            ui.apply_scheme(APP, scheme)
            self.assertEqual(theme.is_dark(APP.palette()), scheme == "dark")
            self.assertEqual(APP.palette().window().color().name().lower(), tokens.bg.lower())
            self.assertIn(tokens.accent, APP.styleSheet())

    def test_a_system_change_is_followed_only_in_system_mode(self):
        self.addCleanup(ui.apply_scheme, APP, "system")
        ui.apply_scheme(APP, "light")
        with mock.patch.object(theme, "system_is_dark", return_value=True):
            ui._follow_system(APP)
            self.assertFalse(theme.is_dark(APP.palette()), "a forced scheme stays")
            ui._SCHEME["mode"] = "system"
            ui._follow_system(APP)
        self.assertTrue(theme.is_dark(APP.palette()))

    def test_window_palette_roles_come_from_the_tokens(self):
        for tokens in (theme.LIGHT, theme.DARK):
            pal = theme.palette_for(tokens)
            self.assertEqual(pal.window().color().name().lower(), tokens.bg.lower())
            self.assertEqual(pal.base().color().name().lower(), tokens.card.lower())
            self.assertEqual(pal.highlight().color().name().lower(), tokens.accent.lower())
            self.assertIs(theme.tokens_for(pal), tokens)


class ThemeStyleTests(unittest.TestCase):
    def render(self, checked, focused=False, palette=None):
        box = QCheckBox("Mask names")
        self.addCleanup(box.deleteLater)
        box.setStyle(theme.ThemeStyle())
        box.setPalette(palette or theme.light_palette())
        box.setChecked(checked)
        box.resize(box.sizeHint())
        if focused:  # the style only draws a ring for a widget that really has the focus
            box.show()
            box.activateWindow()
            box.setFocus(Qt.FocusReason.TabFocusReason)
            settle()
            self.assertTrue(box.hasFocus(), "the box could not take the focus")
        return box.grab().toImage()

    @staticmethod
    def count(img, color):
        want = QColor(color).rgb()
        return sum(
            1 for x in range(img.width()) for y in range(img.height()) if img.pixel(x, y) == want
        )

    def test_a_checked_box_is_filled_with_the_accent_and_an_empty_one_is_not(self):
        for tokens in (theme.LIGHT, theme.DARK):
            pal = theme.palette_for(tokens)
            on = self.render(True, palette=pal)
            off = self.render(False, palette=pal)
            self.assertGreater(self.count(on, tokens.accent), 40, tokens.name)
            self.assertEqual(self.count(off, tokens.accent), 0, tokens.name)

    def widget_box(self, img):
        """The bounding box of the indicator: the first run of pixels unlike the background."""
        bg = img.pixel(img.width() - 1, img.height() // 2)
        xs = [x for x in range(17) for y in range(img.height()) if img.pixel(x, y) != bg]
        ys = [y for x in range(17) for y in range(img.height()) if img.pixel(x, y) != bg]
        self.assertTrue(xs, "nothing was drawn")
        return min(xs), min(ys), max(xs), max(ys), bg

    def draw_one(self, kind, tokens, state):
        box = (QRadioButton if kind == "radio" else QCheckBox)("x")
        self.addCleanup(box.deleteLater)
        box.setStyle(theme.ThemeStyle())
        box.setPalette(theme.palette_for(tokens))
        if state == "partial":
            box.setTristate(True)
            box.setCheckState(Qt.CheckState.PartiallyChecked)
        else:
            box.setChecked(state in ("on", "on-disabled"))
        box.setEnabled(not state.endswith("disabled"))
        box.resize(box.sizeHint())
        return box.grab().toImage()

    def test_check_boxes_are_square_and_radio_buttons_round_in_every_state_and_theme(self):
        seen = 0
        for tokens in (theme.LIGHT, theme.DARK):
            for state in ("off", "on", "partial", "off-disabled", "on-disabled"):
                x0, y0, x1, y1, bg = self.widget_box(self.draw_one("check", tokens, state))
                img = self.draw_one("check", tokens, state)
                for cx, cy in (
                    (x0 + 2, y0 + 2),
                    (x1 - 2, y0 + 2),
                    (x0 + 2, y1 - 2),
                    (x1 - 2, y1 - 2),
                ):
                    self.assertNotEqual(img.pixel(cx, cy), bg, (tokens.name, state, "corner"))
                seen += 1
            x0, y0, x1, y1, bg = self.widget_box(self.draw_one("radio", tokens, "on"))
            img = self.draw_one("radio", tokens, "on")
            self.assertEqual(
                img.pixel(x0 + 1, y0 + 1), bg, "a radio button is round: the corner is bare"
            )
        self.assertEqual(seen, 10)

    def test_a_checked_box_shows_a_check_mark_and_a_partial_one_a_dash(self):
        for tokens in (theme.LIGHT, theme.DARK):
            on = self.draw_one("check", tokens, "on")
            off = self.draw_one("check", tokens, "off")
            part = self.draw_one("check", tokens, "partial")
            self.assertGreater(self.count(on, tokens.onaccent), 4, tokens.name)
            self.assertNotEqual(on, part)
            self.assertGreater(self.count(part, tokens.onaccent), 4)
            self.assertEqual(self.count(off, tokens.accent), 0, "an empty box has no accent fill")
            self.assertNotEqual(on, off)

    def test_a_disabled_box_still_has_a_visible_edge(self):
        for tokens in (theme.LIGHT, theme.DARK):
            img = self.draw_one("check", tokens, "off-disabled")
            self.assertGreater(self.count(img, tokens.mute), 8, tokens.name)

    def test_focus_adds_an_accent_ring(self):
        plain = self.render(False)
        ring = self.render(False, focused=True)
        self.assertEqual(self.count(plain, theme.LIGHT.accent), 0)
        self.assertGreater(self.count(ring, theme.LIGHT.accent), 20)

    def test_the_proxy_reports_its_base_style_for_the_screenshot_info(self):
        self.assertEqual(theme.style_name(APP), "fusion")


# ------------------------------------------------------------------------------- icons
class IconTests(unittest.TestCase):
    def draw(self, name):
        img = QImage(24, 24, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        shell.draw_icon(p, name, img.rect().toRectF(), QColor("#ffffff"))
        p.end()
        return img

    def test_every_menu_icon_draws_something_and_each_is_different(self):
        images = {}
        for _key, _text, icon in shell.PAGES:
            img = self.draw(icon)
            inked = sum(1 for x in range(24) for y in range(24) if img.pixelColor(x, y).alpha())
            self.assertGreater(inked, 20, icon)
            images[icon] = img
        self.assertEqual(len(images), len(shell.PAGES))
        names = list(images)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                self.assertNotEqual(images[a], images[b], (a, b))

    def test_an_unknown_icon_name_draws_nothing(self):
        img = self.draw("no-such-icon")
        self.assertEqual(
            sum(1 for x in range(24) for y in range(24) if img.pixelColor(x, y).alpha()), 0
        )


# --------------------------------------------------------------------------- side menu
class MenuTests(WindowCase):
    def test_the_menu_lists_the_pages_in_order(self):
        texts = [b.text() for b in self.win.menu.buttons]
        self.assertEqual(texts, ["Networks", "Channels", "Connection", "Survey", "Controller"])
        self.assertEqual(texts, [self.win.tabs.tabText(i) for i in range(self.win.tabs.count())])
        self.assertEqual(
            ui.TAB_NAMES, ("networks", "channels", "connection", "survey", "controller")
        )

    def test_every_entry_has_an_accessible_name_and_a_tooltip_with_its_shortcut(self):
        for i, btn in enumerate(self.win.menu.buttons):
            self.assertEqual(btn.accessibleName(), btn.text())
            self.assertIn(f"Ctrl+{i + 1}", btn.toolTip())
            self.assertEqual(btn.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(self.win.menu.accessibleName(), "Main menu")

    def test_clicking_an_entry_opens_its_page_and_sets_the_title(self):
        for i, btn in enumerate(self.win.menu.buttons):
            btn.click()
            self.assertEqual(self.win.tabs.currentIndex(), i)
            self.assertEqual(self.win.page_title.text(), btn.text())
            self.assertTrue(btn.isChecked())
            self.assertEqual(sum(b.isChecked() for b in self.win.menu.buttons), 1)

    def test_changing_the_page_in_code_moves_the_highlight(self):
        self.win.tabs.setCurrentIndex(3)
        self.assertTrue(self.win.menu.buttons[3].isChecked())
        self.assertEqual(self.win.page_title.text(), "Survey")

    def test_arrow_keys_move_between_entries_and_open_the_page(self):
        first = self.win.menu.buttons[0]
        QTest.keyClick(first, Qt.Key.Key_Down)
        QTest.keyClick(self.win.menu.buttons[1], Qt.Key.Key_Down)
        self.assertEqual(self.win.tabs.currentIndex(), 2)
        QTest.keyClick(self.win.menu.buttons[2], Qt.Key.Key_Up)
        self.assertEqual(self.win.tabs.currentIndex(), 1)
        QTest.keyClick(first, Qt.Key.Key_Up)  # no entry above the first: stays
        self.assertEqual(self.win.tabs.currentIndex(), 1)

    def test_enter_opens_the_entry_that_has_the_focus(self):
        QTest.keyClick(self.win.menu.buttons[4], Qt.Key.Key_Return)
        self.assertEqual(self.win.tabs.currentIndex(), 4)

    def test_every_page_has_a_ctrl_number_shortcut(self):
        keys = sorted(s.key().toString() for s in self.win.findChildren(QShortcut))
        self.assertEqual(keys[:5], [f"Ctrl+{i}" for i in range(1, 6)])

    def paint(self, button):
        button.resize(button.sizeHint())
        return button.grab().toImage()

    def focus(self, button, reason):
        button.focusInEvent(QFocusEvent(QEvent.Type.FocusIn, reason))

    def test_the_focus_ring_is_visible_and_only_on_the_focused_entry(self):
        btn, other = self.win.menu.buttons[2], self.win.menu.buttons[3]
        plain = self.paint(btn)
        self.focus(btn, Qt.FocusReason.TabFocusReason)
        ring = self.paint(btn)
        self.assertNotEqual(plain, ring)
        white = QColor(theme.LIGHT.nav_active_text).rgb()
        edge = [ring.pixel(x, ring.height() // 2) for x in range(2)]
        self.assertIn(white, edge, "a ring along the left edge")
        self.assertNotIn(white, [plain.pixel(x, plain.height() // 2) for x in range(2)])
        self.assertFalse(other.ring)
        btn.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
        self.assertEqual(self.paint(btn), plain)

    def test_a_mouse_click_or_window_activation_shows_no_ring(self):
        btn = self.win.menu.buttons[1]
        plain = self.paint(btn)
        for reason in (Qt.FocusReason.MouseFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self.focus(btn, reason)
            self.assertEqual(self.paint(btn), plain, reason)
        self.focus(btn, Qt.FocusReason.BacktabFocusReason)
        self.assertNotEqual(self.paint(btn), plain, "Shift+Tab shows it")

    def test_the_current_page_is_filled_with_the_menu_accent(self):
        self.win.menu.buttons[0].setChecked(True)
        on = self.paint(self.win.menu.buttons[0])
        off = self.paint(self.win.menu.buttons[1])
        self.assertEqual(on.pixelColor(6, 20).name().lower(), theme.LIGHT.nav_active.lower())
        self.assertNotEqual(off.pixelColor(6, 20).name().lower(), theme.LIGHT.nav_active.lower())

    def test_a_narrow_window_moves_the_icons_into_the_header_and_a_wide_one_moves_them_back(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        settle()
        self.assertTrue(self.win.menu.isHidden())
        self.assertEqual(self.win.menu.width() if self.win.menu.isVisible() else 0, 0)
        header = self.win.header_brand.parentWidget()
        for btn in self.win.menu.buttons:
            self.assertIs(btn.parentWidget(), header, "the icons are in the header")
            self.assertTrue(btn.accessibleName() and btn.toolTip())
            self.assertTrue(btn.isVisible())
        self.assertFalse(self.win.header_brand.isHidden())
        self.win.menu.buttons[3].click()  # still works from the header
        self.assertEqual(self.win.tabs.currentIndex(), 3)
        self.win.resize(1200, 760)
        settle()
        self.assertFalse(self.win.menu.isHidden())
        self.assertEqual(self.win.menu.width(), shell.MENU_WIDTH)
        for btn in self.win.menu.buttons:
            self.assertIs(btn.parentWidget(), self.win.menu)
        self.assertEqual(
            [self.win.menu.col.indexOf(b) for b in self.win.menu.buttons],
            sorted(self.win.menu.col.indexOf(b) for b in self.win.menu.buttons),
            "back in order",
        )
        self.assertTrue(self.win.header_brand.isHidden())

    def test_left_and_right_arrows_move_between_the_header_icons(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        settle()
        QTest.keyClick(self.win.menu.buttons[0], Qt.Key.Key_Right)
        self.assertEqual(self.win.tabs.currentIndex(), 1)
        QTest.keyClick(self.win.menu.buttons[1], Qt.Key.Key_Left)
        self.assertEqual(self.win.tabs.currentIndex(), 0)

    def test_the_demo_label_and_version_are_in_the_menu(self):
        self.assertFalse(self.win.menu.demo_label.isHidden() and self.win.menu.demo)
        texts = [lb.text() for lb in self.win.menu.findChildren(shell.TokenLabel)]
        self.assertIn("Demo data (synthetic)", texts)
        self.assertTrue(any(t.startswith("Version ") for t in texts))
        live = shell.SideMenu("0.0.0", demo=False)
        self.addCleanup(live.deleteLater)
        self.assertTrue(live.demo_label.isHidden())


# ------------------------------------------------------------------- header and cards
class HeaderTests(WindowCase):
    def test_scan_status_follows_the_scan(self):
        self.assertEqual(self.win.scan_status.text(), "Waiting for the first scan")
        self.scan()
        self.assertRegex(self.win.scan_status.text(), r"^11 found, last scan \d\d:\d\d:\d\d$")
        self.win._handle(("error", "scan", "no_adapter", "No adapter"))
        self.assertEqual(self.win.scan_status.text(), "Last scan failed")

    def test_scan_now_is_the_primary_button_and_says_scanning(self):
        self.assertTrue(self.win.scan_btn.property("primary"))
        self.win._last_scan_started = -1e6  # long ago: the rate limit does not apply
        self.win.on_scan_now()
        self.assertEqual(self.win.scan_status.text(), "Scanning...")
        self.assertTrue(self.win._scan_now.is_set())

    def test_scan_now_inside_the_limit_does_not_claim_to_scan(self):
        self.scan()
        self.win._last_scan_started = time.monotonic()
        before = self.win.scan_status.text()
        self.win.on_scan_now()
        self.assertEqual(self.win.scan_status.text(), before)
        self.assertIn("limited", self.win.status_label.text())

    def test_signal_card_uses_the_tone_of_the_level(self):
        for rssi, token, word in (
            (-45, "good", "Good"),
            (-70, "fair", "Fair"),
            (-80, "weak", "Weak"),
        ):
            self.win._handle(("conn", conn(rssi, quality=40)))
            card = self.win.card
            self.assertEqual(card.values["signal"].token, token)
            self.assertEqual(card.notes["signal"].text(), f"{word}, 40%")
        self.win._handle(("conn", conn(-60, quality=90, rssi_estimated=True)))
        self.assertIn("(estimated)", self.win.card.notes["signal"].text())

    def test_page_title_and_status_survive_a_markup_name(self):
        self.win._handle(("conn", conn(-50)))
        self.win.latest = replace(self.win.latest, ssid="<b>x</b>")
        self.win.card.show_sample(self.win.latest, "5 GHz")
        self.assertEqual(self.win.card.ssid.text(), "<b>x</b>")


# ------------------------------------------------------------------------ Networks page
class FilterTests(WindowCase):
    def setUp(self):
        super().setUp()
        self.scan()

    def test_everything_is_shown_without_a_filter(self):
        self.assertEqual(len(self.win.model.rows), 11)
        self.assertEqual(self.win.count_label.text(), "11 networks")

    def test_filter_by_name_ignores_case(self):
        self.win.filter_edit.setText("GUEST")
        self.assertEqual(self.shown(), ["Corp-Guest", "Corp-Guest"])
        self.assertEqual(self.win.count_label.text(), "2 of 11 networks")

    def test_filter_by_address_with_or_without_separators(self):
        for text in ("53:13", "5313", "02-00-5E-00-53-13", "  53:13  "):
            self.win.filter_edit.setText(text)
            self.assertEqual(self.shown_addresses(), ["02:00:5e:00:53:13"], text)

    def test_a_filter_that_matches_nothing_says_so(self):
        self.win.filter_edit.setText("no such network")
        self.assertEqual(self.win.model.rows, [])
        self.assertEqual(self.win.table_empty.text(), "No networks match the filter.")
        self.assertIs(self.win.table_stack.currentWidget(), self.win.table_empty)
        self.win.filter_edit.clear()
        self.assertIs(self.win.table_stack.currentWidget(), self.win.table)
        self.assertEqual(len(self.win.model.rows), 11)

    def test_band_buttons_show_one_band_each(self):
        self.assertEqual(list(self.win.net_band_buttons), ["All", "2.4 GHz", "5 GHz", "6 GHz"])
        for band in ("2.4 GHz", "5 GHz", "6 GHz"):
            self.win.net_band_buttons[band].click()
            rows = self.win.model.rows
            self.assertGreater(len(rows), 0, band)
            self.assertEqual({r.band for r in rows}, {band})
            self.assertEqual(
                [b for b, btn in self.win.net_band_buttons.items() if btn.isChecked()], [band]
            )
        self.win.net_band_buttons["All"].click()
        self.assertEqual(len(self.win.model.rows), 11)

    def test_name_and_band_combine(self):
        self.win.filter_edit.setText("guest")
        self.win.net_band_buttons["5 GHz"].click()
        self.assertEqual(self.shown_addresses(), ["02:00:5e:00:53:14"])
        self.win.net_band_buttons["6 GHz"].click()
        self.assertEqual(self.win.model.rows, [])

    def test_the_filtered_rows_stay_in_the_current_sort_order(self):
        self.win.net_band_buttons["2.4 GHz"].click()
        sig = [r.rssi_dbm for r in self.win.model.rows]
        self.assertEqual(sig, sorted(sig, reverse=True))
        self.win.table.sortByColumn(ui.RSSI_COL, Qt.SortOrder.AscendingOrder)
        sig = [r.rssi_dbm for r in self.win.model.rows]
        self.assertEqual(sig, sorted(sig))
        self.assertEqual(len(sig), len([r for r in demo_records() if r.band == "2.4 GHz"]))

    def test_a_new_scan_keeps_the_filter(self):
        self.win.filter_edit.setText("guest")
        self.scan()
        self.assertEqual(self.shown(), ["Corp-Guest", "Corp-Guest"])

    def test_the_filter_function_alone(self):
        rec = demo_records()[0]
        self.assertTrue(ui.matches_filter(rec, "", ui.ALL_BANDS))
        self.assertTrue(ui.matches_filter(rec, rec.ssid.upper(), rec.band))
        self.assertFalse(ui.matches_filter(rec, "", "6 GHz" if rec.band != "6 GHz" else "5 GHz"))
        self.assertFalse(ui.matches_filter(rec, "zzz", ui.ALL_BANDS))
        self.assertFalse(
            ui.matches_filter(rec, ":-", ui.ALL_BANDS), "only separators match nothing"
        )

    def test_the_filter_box_is_labelled_for_screen_readers(self):
        self.assertEqual(self.win.filter_edit.accessibleName(), "Filter by name or BSSID")
        self.assertEqual(self.win.filter_edit.placeholderText(), "Filter by name or BSSID")
        for band, btn in self.win.net_band_buttons.items():
            self.assertTrue(btn.accessibleName(), band)


class ExportTests(WindowCase):
    def export(self):
        seen = []
        with (
            mock.patch.object(self.win, "_save_path", return_value="/path/to/x.csv"),
            mock.patch.object(ui.export, "scan_to_csv", lambda p, recs: seen.append(list(recs))),
        ):
            self.win.on_export_scan()
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_export_has_every_network_even_when_a_filter_hides_some(self):
        self.win.scan_btn.setFocus()
        self.win._handle(("scan", syn.DemoSource().scan()))
        self.win.filter_edit.setText("guest")
        self.assertEqual(len(self.win.model.rows), 2)
        self.assertEqual(len(self.export()), 11)

    def test_export_follows_the_table_sort_order(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        rows = self.export()
        sig = [r.rssi_dbm for r in rows]
        self.assertEqual(sig, sorted(sig, reverse=True))

    def test_the_button_tooltip_names_the_filter_only_when_one_is_active(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        tip = self.win.export_btn.toolTip()
        self.assertIn("all 11 networks", tip)
        self.assertNotIn("not only", tip)
        self.win.net_band_buttons["6 GHz"].click()
        tip = self.win.export_btn.toolTip()
        self.assertIn("all 11 networks", tip)
        self.assertIn("not only the", tip)
        self.win.net_band_buttons["All"].click()
        self.assertNotIn("not only", self.win.export_btn.toolTip())


class DetailPanelTests(WindowCase):
    def select(self, bssid):
        row = self.shown_addresses().index(bssid)
        self.win.table.selectRow(row)
        return next(r for r in self.win.records if r.bssid == bssid)

    def test_nothing_chosen_says_so(self):
        self.assertIn("Select a network", self.win.detail.empty.text())
        self.assertFalse(self.win.detail.empty.isHidden())
        self.assertTrue(self.win.detail.box.isHidden())

    def test_the_panel_shows_the_chosen_radio(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        rec = self.select("02:00:5e:00:53:14")
        d = self.win.detail
        self.assertEqual(d.name.text(), rec.ssid)
        self.assertEqual(d.bssid.text(), rec.bssid)
        self.assertEqual(d.signal.text(), f"{rec.rssi_dbm} dBm")
        self.assertEqual(d.fields["channel"].text(), str(rec.channel))
        self.assertEqual(d.fields["band"].text(), rec.band)
        self.assertEqual(d.fields["phy"].text(), rec.phy_type)
        self.assertTrue(d.empty.isHidden())

    def test_the_word_and_colour_follow_the_signal_thresholds(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        by_level = {}
        for rec in self.win.records:
            by_level.setdefault(theme.signal_tone(rec.rssi_dbm), rec)
        self.assertEqual(set(by_level), {"good", "fair", "weak"})
        for tone, rec in by_level.items():
            self.select(rec.bssid)
            self.assertEqual(self.win.detail.word.text(), theme.TONE_WORDS[tone])
            self.assertEqual(self.win.detail.signal.token, tone)

    def test_unknown_values_show_a_dash(self):
        base = demo_records()[0]
        rec = replace(base, utilisation_pct=None, station_count=None, channel=None)
        self.win._handle(("scan", ScanResult([rec])))
        self.win.table.selectRow(0)
        for key in ("util", "sta", "channel"):
            self.assertEqual(self.win.detail.fields[key].text(), "-", key)

    def test_the_first_scan_selects_the_strongest_network(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        strongest = max(self.win.records, key=lambda r: r.rssi_dbm)
        self.assertEqual(self.win.detail.bssid.text(), strongest.bssid)
        self.assertEqual(self.win._selected, strongest.bssid)

    def test_hostile_text_is_shown_literally(self):
        base = demo_records()[0]
        text = "<h1>x</h1>"
        self.win._handle(("scan", ScanResult([replace(base, ssid=text)])))
        self.assertEqual(self.win.detail.name.text(), text)
        self.assertEqual(self.win.detail.name.textFormat(), Qt.TextFormat.PlainText)


class SelectionAcrossRescanTests(WindowCase):
    def setUp(self):
        super().setUp()
        self.base = syn.DemoSource().scan().records
        self.win._handle(("scan", ScanResult(self.base)))
        self.target = "02:00:5e:00:53:14"

    def current_bssid(self):
        rows = self.win.table.selectionModel().selectedRows()
        return self.win.model.rows[rows[0].row()].bssid if rows else None

    def row_of(self, bssid):
        return self.shown_addresses().index(bssid)

    def test_the_same_radio_stays_selected_when_the_order_changes(self):
        self.win.table.selectRow(self.row_of(self.target))
        before = self.row_of(self.target)
        moved = [replace(r, rssi_dbm=-30) if r.bssid == self.target else r for r in self.base]
        self.win._handle(("scan", ScanResult(list(reversed(moved)))))
        self.assertNotEqual(self.row_of(self.target), before, "the radio changed position")
        self.assertEqual(self.current_bssid(), self.target)
        self.assertEqual(self.win.detail.signal.text(), "-30 dBm")
        self.assertEqual(self.win.detail.word.text(), "Good")

    def test_the_selection_is_by_address_not_by_row(self):
        self.win.table.selectRow(self.row_of(self.target))
        row = self.row_of(self.target)
        others = [r for r in self.base if r.bssid != self.target]
        self.win._handle(("scan", ScanResult(others)))  # the radio is gone
        self.assertIsNone(self.current_bssid(), "the row now holds another network")
        self.assertEqual(
            self.win.detail.empty.text(), "The selected network was not in the latest scan."
        )
        self.assertLess(row, len(self.win.model.rows))
        self.win._handle(("scan", ScanResult(self.base)))  # and back again
        self.assertEqual(self.current_bssid(), self.target)
        self.assertEqual(self.win.detail.bssid.text(), self.target)

    def test_a_filter_that_hides_the_radio_keeps_its_details(self):
        self.win.table.selectRow(self.row_of(self.target))
        self.win.filter_edit.setText("staff")
        self.assertIsNone(self.current_bssid())
        self.assertEqual(self.win.detail.bssid.text(), self.target)
        self.win.filter_edit.clear()
        self.assertEqual(self.current_bssid(), self.target)

    def test_clicking_another_row_changes_the_selection_and_the_panel(self):
        self.win.table.selectRow(self.row_of(self.target))
        other = "02:00:5e:00:53:10"
        self.win.table.selectRow(self.row_of(other))
        self.assertEqual(self.win._selected, other)
        self.assertEqual(self.win.detail.bssid.text(), other)
        self.win._handle(("scan", ScanResult(self.base)))
        self.assertEqual(self.current_bssid(), other)

    def test_rebuilding_the_table_is_not_taken_for_a_click(self):
        self.win.table.selectRow(self.row_of(self.target))
        for _ in range(3):
            self.win._handle(("scan", ScanResult(self.base)))
            self.win.filter_edit.setText("co")
            self.win.filter_edit.clear()
        self.assertEqual(self.win._selected, self.target)


class SortOrderTests(WindowCase):
    def test_default_order_is_strongest_first_with_the_sort_arrow_on_signal(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        sig = [r.rssi_dbm for r in self.win.model.rows]
        self.assertEqual(sig, sorted(sig, reverse=True))
        hdr = self.win.table.horizontalHeader()
        self.assertEqual(hdr.sortIndicatorSection(), ui.RSSI_COL)
        self.assertEqual(hdr.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)

    def test_name_sort_is_case_insensitive_and_unknown_values_go_last(self):
        base = demo_records()[0]
        recs = [
            replace(base, ssid="b", bssid="02:00:00:00:00:01", utilisation_pct=5.0),
            replace(base, ssid="A", bssid="02:00:00:00:00:02", utilisation_pct=None),
            replace(base, ssid="c", bssid="02:00:00:00:00:03", utilisation_pct=1.0),
        ]
        self.win._handle(("scan", ScanResult(recs)))
        self.win.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.shown(), ["A", "b", "c"])
        util = [i for i, c in enumerate(ui.COLUMNS) if c.id == "util"][0]
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            self.win.table.sortByColumn(util, order)
            self.assertEqual(self.shown()[-1], "A", "unknown utilisation is always last")

    def test_columns_have_the_design_headings(self):
        heads = [ui.COLUMNS[i].heading for i in range(len(ui.COLUMNS))]
        self.assertEqual(
            heads, ["Network", "Signal (dBm)", "Ch", "Band", "Util %", "Clients", "Standard"]
        )


class EmptyAndErrorStateTests(WindowCase):
    def test_before_the_first_scan(self):
        self.assertIn("Scanning", self.win.table_empty.text())
        self.assertEqual(self.win.count_label.text(), "")
        self.assertIn("Select a network", self.win.detail.empty.text())

    def test_a_scan_with_no_networks(self):
        self.scan([])
        self.assertEqual(self.win.table_empty.text(), "No networks found.")
        self.assertEqual(self.win.count_label.text(), "0 networks")
        self.assertEqual(self.win.scan_status.text()[:8], "0 found,")

    def test_a_failed_scan_points_at_the_banner(self):
        self.win._handle(("error", "scan", "access_denied", "Turn on Location"))
        self.assertEqual(self.win.table_empty.text(), "No scan results. See the message above.")
        self.assertFalse(self.win.banner.isHidden())

    def test_one_network_is_singular(self):
        self.scan(demo_records()[:1])
        self.assertEqual(self.win.count_label.text(), "1 network")
        self.assertIn("all 1 network ", self.win.export_btn.toolTip())


class TableDrawingTests(WindowCase):
    def grab_row(self, scheme_palette, row=0):
        self.win.resize(1120, 760)
        self.win.show()
        self.win.table.setPalette(scheme_palette)
        settle()
        img = self.win.table.viewport().grab().toImage()
        top = row * ui.ROW_HEIGHT
        return img, top

    @staticmethod
    def colors_in(img, top, bottom):
        return {
            img.pixelColor(x, y).name().lower()
            for x in range(img.width())
            for y in range(top, bottom)
        }

    def test_the_signal_bar_is_drawn_in_the_tone_colour_next_to_the_number(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        for tokens in (theme.LIGHT, theme.DARK):
            img, top = self.grab_row(theme.palette_for(tokens))
            first = self.win.model.rows[0]
            seen = self.colors_in(img, top, top + ui.ROW_HEIGHT)
            self.assertIn(getattr(tokens, theme.signal_tone(first.rssi_dbm)).lower(), seen)
            self.assertIn(tokens.track.lower(), seen)
            self.assertEqual(self.win.model.index(0, ui.RSSI_COL).data(), str(first.rssi_dbm))

    def test_the_selected_row_gets_the_selection_fill_and_an_accent_edge(self):
        self.win._handle(("scan", syn.DemoSource().scan()))
        self.win.table.selectRow(2)
        for tokens in (theme.LIGHT, theme.DARK):
            img, top = self.grab_row(theme.palette_for(tokens), row=2)
            mid = top + ui.ROW_HEIGHT // 2
            self.assertEqual(img.pixelColor(5, mid).name().lower(), tokens.sel.lower())
            self.assertEqual(img.pixelColor(1, mid).name().lower(), tokens.accent.lower())
            self.assertNotEqual(
                img.pixelColor(5, mid + 3 * ui.ROW_HEIGHT).name().lower(), tokens.sel.lower()
            )

    def test_narrow_tables_drop_the_least_important_columns_first(self):
        t = self.win.table
        self.assertEqual(t.shown_columns(2000), [c.id for c in ui.COLUMNS])
        narrow = t.shown_columns(456)
        self.assertNotIn("phy", narrow)
        self.assertEqual(narrow[:2], ["ssid", "rssi"])
        self.assertEqual(t.shown_columns(0), ["ssid", "rssi", "channel", "band"])
        widths = [len(t.shown_columns(w)) for w in range(0, 1400, 8)]
        self.assertEqual(widths, sorted(widths), "more room never shows fewer columns")


# ------------------------------------------------------------------------------ layout
class LayoutAtSmallestSizeTests(WindowCase):
    """960x640 is the smallest window. Nothing may be cut off or pushed outside it."""

    def open_at(self, size, page):
        self.size = size
        self.win.resize(size)
        self.win.show()
        self.win.tabs.setCurrentIndex(page)
        self.win._handle(("scan", syn.DemoSource().scan()))
        self.win._handle(("conn", syn.DemoSource().connection()))
        settle()

    def widgets(self):
        found = [
            w
            for w in self.win.centralWidget().findChildren(QWidget)
            if w.isVisible()
            and isinstance(w, QAbstractButton | QLineEdit | shell.TokenLabel)
            and not (isinstance(w, QLineEdit) and not w.hasFrame())  # a spin box's own editor
            and not any(isinstance(a, QScrollArea) for a in ancestors(w))  # scrolls, by design
        ]
        self.assertGreater(len(found), 12)  # something was collected
        return found

    def check_fits(self, label):
        win = self.win
        self.assertEqual(win.size(), self.size, f"{label}: the layout forced a bigger window")
        self.assertLessEqual(win.centralWidget().minimumSizeHint().width(), win.width(), label)
        self.assertLessEqual(win.centralWidget().minimumSizeHint().height(), win.height(), label)
        page = win.tabs.currentWidget()
        self.assertLessEqual(page.minimumSizeHint().width(), page.width(), label)
        self.assertLessEqual(page.minimumSizeHint().height(), page.height(), label)
        inside = win.rect()
        for w in self.widgets():
            if isinstance(w, shell.TokenLabel):
                self.assertLessEqual(
                    w.fontMetrics().horizontalAdvance(w.text()),
                    w.contentsRect().width(),
                    f"{label}: '{w.text()}' is cut off",
                )
            else:
                self.assertGreaterEqual(
                    w.width(),
                    w.minimumSizeHint().width(),
                    f"{label}: {w.text() if hasattr(w, 'text') else w}",
                )
                self.assertGreaterEqual(w.height(), w.minimumSizeHint().height(), label)
            top_left = w.mapTo(win, w.rect().topLeft())
            bottom_right = w.mapTo(win, w.rect().bottomRight())
            self.assertTrue(
                inside.contains(top_left) and inside.contains(bottom_right), f"{label}: {w}"
            )

    def buttons_clipped(self):
        """Check boxes and buttons narrower than their own text needs."""
        out = []
        for w in self.win.centralWidget().findChildren(QAbstractButton):
            if (
                w.isVisible()
                and w.width() < w.sizeHint().width()
                and not isinstance(w, shell.NavButton)
            ):
                out.append((w.text(), w.width(), w.sizeHint().width()))
        return out

    def test_no_check_box_or_button_text_is_clipped_on_any_page_at_960_by_640(self):
        pages = [(key, None) for key, _t, _i in shell.PAGES]
        for index, (key, _extra) in enumerate(pages):
            self.open_at(self.win.minimumSize(), index)
            self.assertEqual(self.buttons_clipped(), [], key)
        self.open_at(self.win.minimumSize(), 3)
        tab = self.win.survey_tab
        self.assertTrue(tab.set_planning(True))
        settle()
        names = [b.text() for b in self.win.centralWidget().findChildren(QAbstractButton)]
        self.assertIn("Compare with my walk", names, "the planning check box is on show")
        self.assertEqual(self.buttons_clipped(), [], "planning")
        tab.set_planning(False)
        tab.show_results()
        settle()
        self.assertEqual(self.buttons_clipped(), [], "results")

    def test_the_clipping_check_bites_on_a_squeezed_button(self):
        self.open_at(self.win.minimumSize(), 0)
        self.win.export_btn.setFixedWidth(30)
        settle()
        self.assertEqual([c[0] for c in self.buttons_clipped()], ["Export CSV..."])

    def test_every_page_fits_at_960_by_640(self):
        for index, (key, _text, _icon) in enumerate(shell.PAGES):
            self.open_at(self.win.minimumSize(), index)
            self.check_fits(f"{key} at 960x640")

    def test_every_page_fits_just_wide_enough_for_the_full_menu(self):
        size = QSize(ui.COMPACT_BELOW, 640)
        for index, (key, _text, _icon) in enumerate(shell.PAGES):
            self.open_at(size, index)
            self.assertEqual(self.win.menu.width(), shell.MENU_WIDTH)
            self.check_fits(f"{key} at {size.width()}x{size.height()}")

    def test_networks_table_shows_its_main_columns_without_a_side_scroll(self):
        self.open_at(self.win.minimumSize(), 0)
        table = self.win.table
        shown = [c.id for i, c in enumerate(ui.COLUMNS) if not table.isColumnHidden(i)]
        self.assertTrue({"ssid", "rssi", "channel", "band"} <= set(shown), shown)
        self.assertGreaterEqual(table.columnWidth(0), ui.NAME_MIN_WIDTH)
        self.assertFalse(table.horizontalScrollBar().isVisible())
        total = sum(
            table.columnWidth(i) for i in range(len(ui.COLUMNS)) if not table.isColumnHidden(i)
        )
        self.assertLessEqual(total, table.viewport().width() + 1)

    def test_the_toolbar_wraps_in_a_narrow_panel_and_is_one_row_in_a_wide_one(self):
        self.open_at(self.win.minimumSize(), 0)
        grid = self.win.toolbar_grid
        self.assertFalse(self.win.toolbar_wide)
        self.assertEqual(grid.getItemPosition(grid.indexOf(self.win.chips))[0], 1)
        self.win.resize(1400, 800)
        settle()
        self.assertTrue(self.win.toolbar_wide)
        self.assertEqual(grid.getItemPosition(grid.indexOf(self.win.chips))[0], 0)

    def test_the_check_would_notice_a_clipped_control(self):
        self.open_at(self.win.minimumSize(), 0)
        btn = self.win.export_btn
        btn.setFixedWidth(20)
        settle()
        self.assertLess(btn.width(), btn.minimumSizeHint().width())


class SurveyWidthTests(WindowCase):
    """At 960x640 the Survey page has as much width as it had before the shell (928 px)."""

    def test_the_page_is_as_wide_as_the_window_less_the_margins(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        self.win.tabs.setCurrentIndex(3)
        settle()
        self.assertGreaterEqual(self.win.tabs.width(), 960 - 32)

    def legend_need(self, legend):
        fm = QFontMetrics(legend.font())
        spec = legend.view.spec
        word = "nothing measured there" if spec.kind in hm.ACTIVE_KINDS else "not heard there"
        text = "Rings are measured points; hollow means " + word
        return 8 + hm.N_BANDS * 88 + 24 + fm.horizontalAdvance(text)

    def test_the_legend_text_is_not_cut_at_960_by_640(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        self.win.tabs.setCurrentIndex(3)
        settle()
        legends = self.win.survey_tab.findChildren(LegendWidget)
        self.assertEqual(len(legends), 1)
        legend = legends[0]
        self.assertTrue(legend.isVisible())
        self.assertGreaterEqual(legend.width(), self.legend_need(legend), "the legend is cut off")

    def test_the_check_bites_when_the_page_is_narrower(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        self.win.tabs.setCurrentIndex(3)
        settle()
        legend = self.win.survey_tab.findChildren(LegendWidget)[0]
        self.assertLess(legend.width() - 56, self.legend_need(legend), "56 px less would cut it")

    def test_every_survey_view_keeps_its_main_width_at_960(self):
        self.win.resize(self.win.minimumSize())
        self.win.show()
        self.win.tabs.setCurrentIndex(3)
        settle()
        tab = self.win.survey_tab
        for name in ("controller_tab",):
            self.win.tabs.setCurrentIndex(4)
            settle()
            self.assertGreaterEqual(getattr(self.win, name).width(), 960 - 32)
        self.win.tabs.setCurrentIndex(3)
        tab.show_results()
        settle()
        self.assertGreaterEqual(tab.results.width(), 960 - 32 - 2)


class NameTextTests(WindowCase):
    def one(self, ssid, rssi=-60):
        base = demo_records()[0]
        rec = replace(base, ssid=ssid, rssi_dbm=rssi)
        self.win._handle(("scan", ScanResult([rec])))
        self.win._handle(
            (
                "conn",
                ConnectionSample(
                    time=0.0, connected=True, ssid=ssid, bssid=rec.bssid, rssi_dbm=-50
                ),
            )
        )
        self.win.table.selectRow(0)
        return rec

    def test_an_empty_name_reads_the_same_everywhere(self):
        self.one("")
        cell = self.win.model.index(0, 0).data(Qt.ItemDataRole.DisplayRole)
        self.assertEqual(cell, shell.NO_NAME)
        self.assertEqual(self.win.detail.name.text(), shell.NO_NAME)
        self.assertEqual(self.win.card.ssid.text(), shell.NO_NAME)

    def test_control_characters_become_visible_marks_on_one_line(self):
        raw = "A\nB\x1b[31m\tC\u202eD\x7f"
        rec = self.one(raw)
        shown = shell.display_name(raw)
        self.assertNotIn("\n", shown)
        self.assertTrue(shown.isprintable(), repr(shown))
        self.assertIn("\u240a", shown)  # the newline picture
        self.assertIn("<U+202E>", shown)
        for text in (
            self.win.model.index(0, 0).data(Qt.ItemDataRole.DisplayRole),
            self.win.detail.name.text(),
            self.win.card.ssid.text(),
        ):
            self.assertEqual(text, shown)
        tip = self.win.model.index(0, 0).data(Qt.ItemDataRole.ToolTipRole)
        self.assertNotIn("\n", tip.replace("<br>", ""))
        self.assertEqual(self.win.model.rows[0].ssid, raw, "the stored name is unchanged")
        self.assertEqual(rec.ssid, raw)

    def test_export_keeps_the_original_name(self):
        raw = "A\nB"
        self.one(raw)
        seen = []
        with (
            mock.patch.object(self.win, "_save_path", return_value="/path/to/x.csv"),
            mock.patch.object(ui.export, "scan_to_csv", lambda p, recs: seen.append(list(recs))),
        ):
            self.win.on_export_scan()
        self.assertEqual(seen[0][0].ssid, raw)

    def test_the_display_function_leaves_ordinary_text_alone(self):
        for text in ("Corp-Staff", "Caf\u00e9 5G", "\u65e5\u672c\u8a9e", "<b>x</b>", "a b"):
            self.assertEqual(shell.display_name(text), text)
        self.assertEqual(shell.display_name(None), shell.NO_NAME)
        self.assertNotEqual(shell.display_name("a\x00b"), "a\x00b")  # the guard bites

    def test_a_long_name_in_the_panel_gets_a_tooltip_with_the_whole_name(self):
        name = "<b>" + "long network name " * 4
        self.one(name)
        label = self.win.detail.name
        label.resize(120, 24)
        label.refresh_tip()
        self.assertNotEqual(label.elided_text(), label.text())
        self.assertEqual(rendered_text(label.toolTip()), name)
        label.resize(900, 24)
        label.refresh_tip()
        self.assertEqual(label.toolTip(), "", "no tooltip when nothing is cut")


def rendered_text(tip):
    from PySide6.QtGui import QTextDocument

    doc = QTextDocument()
    doc.setHtml(tip)
    return doc.toPlainText()


class UnknownSignalTests(WindowCase):
    def feed(self):
        base = demo_records()
        recs = [replace(base[0], rssi_dbm=None), replace(base[1], rssi_dbm=-60)]
        # Straight to the table: parse never makes a record without a signal, and the
        # controller matching (not part of this page) does not take one.
        self.win.records = recs
        self.win.refresh_table()
        return recs

    def test_an_unknown_signal_is_a_dash_not_none(self):
        self.feed()
        self.win.table.sortByColumn(ui.RSSI_COL, Qt.SortOrder.AscendingOrder)
        self.assertIsNone(self.win.model.rows[-1].rssi_dbm, "unknown sorts last")
        self.win.table.sortByColumn(ui.RSSI_COL, Qt.SortOrder.DescendingOrder)
        self.assertIsNone(self.win.model.rows[-1].rssi_dbm)
        row = len(self.win.model.rows) - 1
        self.assertEqual(self.win.model.index(row, ui.RSSI_COL).data(), "-")
        self.win.table.selectRow(row)
        self.assertEqual(self.win.detail.signal.text(), "-")
        self.assertEqual(self.win.detail.word.text(), "Unknown")
        for lb in self.win.findChildren(QLabel):
            self.assertNotIn("None", lb.text(), lb.text())

    def test_painting_unknown_signals_does_not_crash(self):
        self.feed()
        self.win.resize(1200, 760)
        self.win.show()
        self.win.table.selectRow(1)
        settle()
        self.assertFalse(self.win.table.viewport().grab().isNull())
        self.assertFalse(self.win.detail.grab().isNull())

    def test_the_summary_card_with_no_signal_shows_dashes(self):
        self.win._handle(("conn", conn(None)))
        self.assertEqual(self.win.card.values["signal"].text(), "-")
        self.assertNotIn("None", self.win.card.notes["signal"].text())


class PagesTests(WindowCase):
    def test_pages_are_in_the_order_of_the_menu(self):
        self.assertEqual(self.win.tabs.count(), len(shell.PAGES))
        for i, (_key, text, _icon) in enumerate(shell.PAGES):
            self.assertEqual(self.win.tabs.tabText(i), text)

    def test_the_survey_and_controller_pages_are_the_same_widgets_as_before(self):
        self.assertIs(self.win.tabs.widget(3), self.win.survey_tab)
        self.assertIs(self.win.tabs.widget(4), self.win.controller_tab)

    def test_the_channels_page_still_has_its_band_buttons(self):
        self.win.tabs.setCurrentIndex(1)
        self.win.band_buttons["5 GHz"].click()
        self.assertEqual(self.win.channel_graph.band, "5 GHz")


class ButtonStyleTests(unittest.TestCase):
    def test_buttons_get_their_look_from_the_stylesheet(self):
        win = ui.MainWindow(syn.DemoSource(), demo=True, autostart=False)
        self.addCleanup(win.close)
        win.show()
        settle()
        primary = win.scan_btn.grab().toImage()
        plain = win.export_btn.grab().toImage()
        self.assertEqual(
            primary.pixelColor(primary.width() // 2, 3).name().lower(), theme.LIGHT.accent.lower()
        )
        self.assertEqual(
            plain.pixelColor(plain.width() // 2, 4).name().lower(), theme.LIGHT.card.lower()
        )
        self.assertIsInstance(win.filter_edit, QLineEdit)
        self.assertIsInstance(win.scan_btn, QPushButton)


if __name__ == "__main__":
    unittest.main()
