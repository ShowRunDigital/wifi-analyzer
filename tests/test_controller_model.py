"""Parsing what a controller sends (untrusted, shape not verified), matching to the scan, names."""

import copy
import unittest

from wifi_analyzer import controller_model as cm
from wifi_analyzer import synthetic as syn
from wifi_analyzer.parse import BssRecord

AP = "Cisco-IOS-XE-wireless-access-point-oper:"
RRM = "Cisco-IOS-XE-wireless-rrm-oper:"
MAC = "00:00:5e:00:53:a0"
BSSID = "02:00:5e:00:53:10"


def docs(**over):
    d = {
        "ap-name-mac-map": {
            AP + "ap-name-mac-map": [{"wtp-name": "AP-One", "wtp-mac": MAC, "eth-mac": "x"}]
        },
        "capwap-data": {
            AP + "capwap-data": [
                {
                    "wtp-mac": MAC,
                    "name": "AP-One-capwap",
                    "ip-addr": "192.0.2.10",
                    "device-detail": {"static-info": {"ap-models": {"model": "C9120AXI-B"}}},
                }
            ]
        },
        "radio-oper-data": {
            AP + "radio-oper-data": [
                {
                    "wtp-mac": MAC,
                    "radio-slot-id": 1,
                    "radio-type": "dot11-radio-type-5ghz",
                    "admin-state": "enabled",
                    "oper-state": "radio-up",
                    "radio-mode": "radio-mode-local",
                    "current-active-band": "dot11-5-ghz-band",
                    "phy-ht-cfg": {"cfg-data": {"curr-freq": 36, "chan-width": 80}},
                    "radio-band-info": [
                        {
                            "band-id": "dot11-5-ghz-band",
                            "phy-tx-pwr-lvl-cfg": {"cfg-data": {"curr-tx-power-in-dbm": 17}},
                        }
                    ],
                    "vap-oper-config": [
                        {"ap-vap-id": 0, "wlan-id": 1, "bssid-mac": BSSID, "ssid": "Corp"},
                        {
                            "ap-vap-id": 1,
                            "wlan-id": 2,
                            "bssid-mac": "02:00:5e:00:53:11",
                            "ssid": "Guest",
                        },
                    ],
                }
            ]
        },
        "rrm-measurement": {
            RRM + "rrm-measurement": [
                {
                    "wtp-mac": MAC,
                    "radio-slot-id": 1,
                    "load": {
                        "cca-util-percentage": 37,
                        "rx-util-percentage": 10,
                        "tx-util-percentage": 5,
                        "stations": 12,
                    },
                }
            ]
        },
    }
    d.update(over)
    return d


def only(snapshot):
    assert len(snapshot.radios) == 1, snapshot
    return snapshot.radios[0]


def radio_entry(d, **fields):
    d = copy.deepcopy(d)
    entry = d["radio-oper-data"][AP + "radio-oper-data"][0]
    entry.update(fields)
    return d


class ParseTests(unittest.TestCase):
    def test_a_full_radio(self):
        r = only(cm.parse_all(docs()))
        self.assertEqual(r.ap_name, "AP-One")  # the name map wins over the capwap name
        self.assertEqual(r.model, "C9120AXI-B")
        self.assertEqual((r.band, r.channel, r.width_mhz, r.power_dbm), ("5 GHz", 36, 80, 17))
        self.assertEqual((r.util_pct, r.clients, r.state), (37, 12, "up"))
        self.assertEqual(r.ssids, ("Corp", "Guest"))
        self.assertEqual([b for b, _ in r.bssids], [BSSID, "02:00:5e:00:53:11"])
        text = cm.cell_texts(r, None)
        self.assertEqual(text["width"], "80 MHz")
        self.assertEqual(text["power"], "17")
        self.assertEqual(text["ssids"], "Corp, Guest")

    def test_the_name_falls_back_to_the_capwap_name_then_unknown(self):
        d = docs()
        d["ap-name-mac-map"] = None
        self.assertEqual(only(cm.parse_all(d)).ap_name, "AP-One-capwap")
        d["capwap-data"] = None
        r = only(cm.parse_all(d))
        self.assertIsNone(r.ap_name)
        self.assertEqual(cm.cell_texts(r, None)["ap_name"], "unknown")
        self.assertEqual(cm.cell_texts(r, None)["model"], "unknown")

    def test_every_list_missing_gives_no_radios_and_no_error(self):
        snap = cm.parse_all({k: None for k in cm.LIST_NAMES})
        self.assertEqual(snap.radios, ())
        snap = cm.parse_all({})
        self.assertEqual(snap.radios, ())

    def test_missing_fields_are_unknown_never_invented(self):
        d = docs()
        d["radio-oper-data"] = {AP + "radio-oper-data": [{"wtp-mac": MAC, "radio-slot-id": 0}]}
        d["rrm-measurement"] = None
        r = only(cm.parse_all(d))
        t = cm.cell_texts(r, None)
        for col in ("band", "channel", "width", "power", "util", "clients", "state", "ssids"):
            self.assertEqual(t[col], "unknown", col)
        self.assertEqual(r.bssids, ())

    def test_unknown_fields_and_wrong_types_are_ignored(self):
        d = radio_entry(
            docs(),
            surprise={"a": [1, 2]},
            **{"phy-ht-cfg": ["not", "a", "dict"], "vap-oper-config": "nope"},
        )
        r = only(cm.parse_all(d))
        self.assertIsNone(r.channel)
        self.assertEqual(r.bssids, ())

    def test_whole_documents_of_the_wrong_shape_do_not_raise(self):
        for bad in (
            5,
            "x",
            [],
            [1, 2],
            {"a": 1},
            {AP + "capwap-data": 5},
            {AP + "capwap-data": [5]},
        ):
            snap = cm.parse_all({n: bad for n in cm.LIST_NAMES})
            self.assertIsInstance(snap.radios, tuple)

    def test_a_single_object_instead_of_a_list_is_accepted(self):
        d = docs()
        d["capwap-data"] = {AP + "capwap-data": d["capwap-data"][AP + "capwap-data"][0]}
        self.assertEqual(only(cm.parse_all(d)).model, "C9120AXI-B")

    def test_the_container_form_is_accepted(self):
        d = docs()
        inner = d["radio-oper-data"][AP + "radio-oper-data"]
        d["radio-oper-data"] = {AP + "access-point-oper-data": {"radio-oper-data": inner}}
        self.assertEqual(only(cm.parse_all(d)).channel, 36)

    def test_numbers_may_arrive_as_strings(self):
        d = radio_entry(
            docs(), **{"phy-ht-cfg": {"cfg-data": {"curr-freq": "44", "chan-width": "40"}}}
        )
        r = only(cm.parse_all(d))
        self.assertEqual((r.channel, r.width_mhz), (44, 40))

    def test_out_of_range_numbers_are_unknown(self):
        d = docs()
        load = d["rrm-measurement"][RRM + "rrm-measurement"][0]["load"]
        load["cca-util-percentage"] = 250
        load["stations"] = -3
        d = radio_entry(d, **{"phy-ht-cfg": {"cfg-data": {"curr-freq": 99999, "chan-width": 80}}})
        r = only(cm.parse_all(d))
        self.assertEqual((r.util_pct, r.clients, r.channel), (None, None, None))
        for junk in (True, None, float("inf"), "1e999", [1], {"a": 1}, 3.7e99):
            d = radio_entry(docs(), **{"phy-ht-cfg": {"cfg-data": {"curr-freq": junk}}})
            self.assertIsNone(only(cm.parse_all(d)).channel, junk)

    def test_width_is_mhz_only_for_the_known_values(self):
        for value in (20, 40, 80, 160, 320):
            d = radio_entry(
                docs(), **{"phy-ht-cfg": {"cfg-data": {"curr-freq": 1, "chan-width": value}}}
            )
            r = only(cm.parse_all(d))
            self.assertEqual(cm.cell_texts(r, None)["width"], f"{value} MHz")
        for value in (0, 1, 3, 5, 7, 99, "wide"):
            d = radio_entry(
                docs(), **{"phy-ht-cfg": {"cfg-data": {"curr-freq": 1, "chan-width": value}}}
            )
            r = only(cm.parse_all(d))
            self.assertIsNone(r.width_mhz, value)
            text = cm.cell_texts(r, None)["width"]
            self.assertEqual(text, f"{value} (unit unverified)")
            self.assertNotIn("MHz", text)

    def test_state_codes_are_the_yang_enum_values_only(self):
        def state(**kw):
            return cm.cell_texts(only(cm.parse_all(radio_entry(docs(), **kw))), None)["state"]

        self.assertEqual(state(**{"admin-state": 1, "oper-state": 0}), "up")  # enabled, radio-up
        self.assertEqual(state(**{"admin-state": 1, "oper-state": 1}), "down")  # radio-down
        self.assertEqual(state(**{"admin-state": 2}), "disabled")
        for bad in (0, 3, 99, -1, True, 1.0):
            self.assertEqual(state(**{"admin-state": bad, "oper-state": 0}), "unknown", bad)
        self.assertEqual(state(**{"oper-state": 5}), "unknown")

    def test_any_json_type_in_any_field_is_tolerated(self):
        hostile = [
            [],
            {},
            [1, "a"],
            {"a": [1]},
            None,
            True,
            False,
            1.5,
            -1,
            10**30,
            "x",
            "",
            "\x00",
        ]
        base = docs()
        count = 0

        def places(node, path=()):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from places(v, path + (k,))
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    yield from places(v, path + (i,))
            yield path

        for name, doc in base.items():
            for path in places(doc):
                if not path:
                    continue
                for value in hostile:
                    variant = copy.deepcopy(base)
                    node = variant[name]
                    for ref in path[:-1]:
                        node = node[ref]
                    node[path[-1]] = value
                    snap = cm.parse_all(variant)  # must not raise
                    self.assertIsInstance(snap.radios, tuple)
                    for radio in snap.radios:
                        cm.cell_texts(radio, None)
                        cm.filter_matches(radio, None, "x")
                    count += 1
        self.assertGreater(count, 500)

    def test_band_names(self):
        for raw, want in (
            ("dot11-2-dot-4-ghz-band", "2.4 GHz"),
            ("dot11-5-ghz-band", "5 GHz"),
            ("dot11-6-ghz-band", "6 GHz"),
            ("dot11-invalid-band", None),
            ("something-new", None),
            (7, None),
        ):
            r = only(cm.parse_all(radio_entry(docs(), **{"current-active-band": raw})))
            self.assertEqual(r.band, want, raw)
            if want is None:
                self.assertEqual(cm.cell_texts(r, None)["band"], "unknown")

    def test_state(self):
        def state(**kw):
            return cm.cell_texts(only(cm.parse_all(radio_entry(docs(), **kw))), None)["state"]

        self.assertEqual(state(), "up")
        self.assertEqual(state(**{"oper-state": "radio-down"}), "down")
        self.assertEqual(state(**{"admin-state": "disabled"}), "disabled")
        self.assertEqual(state(**{"radio-mode": "radio-mode-monitor"}), "up (monitor)")
        self.assertEqual(state(**{"radio-mode": "radio-mode-sniffer"}), "up (sniffer)")
        self.assertEqual(state(**{"admin-state": 2}), "disabled")  # the numbers in the model
        self.assertEqual(state(**{"oper-state": 1}), "down")
        self.assertEqual(state(**{"admin-state": None, "oper-state": None}), "unknown")
        self.assertEqual(state(**{"oper-state": "brand-new"}), "unknown")

    def test_power_is_taken_from_the_entry_of_the_active_band(self):
        info = [
            {
                "band-id": "dot11-2-dot-4-ghz-band",
                "phy-tx-pwr-lvl-cfg": {"cfg-data": {"curr-tx-power-in-dbm": 9}},
            },
            {
                "band-id": "dot11-5-ghz-band",
                "phy-tx-pwr-lvl-cfg": {"cfg-data": {"curr-tx-power-in-dbm": 17}},
            },
        ]
        r = only(cm.parse_all(radio_entry(docs(), **{"radio-band-info": info})))
        self.assertEqual(r.power_dbm, 17)
        r = only(
            cm.parse_all(
                radio_entry(docs(), **{"radio-band-info": info, "current-active-band": None})
            )
        )
        self.assertIsNone(r.power_dbm)  # two values and no way to tell which: unknown

    def test_hostile_text_is_cleaned_and_bounded(self):
        evil = "<b>AP</b>\x1b[2J\u202e=cmd|' /C calc'!A0" + "x" * 500
        d = docs()
        d["ap-name-mac-map"][AP + "ap-name-mac-map"][0]["wtp-name"] = evil
        d = radio_entry(
            d,
            **{
                "vap-oper-config": [
                    {"bssid-mac": BSSID, "ssid": "\x00" + "s" * 400},
                    {"bssid-mac": "not a mac", "ssid": "ignored"},
                ]
            },
        )
        r = only(cm.parse_all(d))
        self.assertTrue(r.ap_name.isprintable())
        self.assertLessEqual(len(r.ap_name), cm.MAX_TEXT)
        self.assertIn(
            "<b>AP</b>", r.ap_name
        )  # text is kept as text; the views draw it as plain text
        self.assertTrue(all(s.isprintable() and len(s) <= cm.MAX_TEXT for s in r.ssids))
        self.assertEqual([b for b, _ in r.bssids], [BSSID])

    def test_mac_forms(self):
        for raw in ("00-00-5E-00-53-A0", "00:00:5E:00:53:A0", "0000.5e00.53a0"):
            d = docs()
            d["radio-oper-data"][AP + "radio-oper-data"][0]["wtp-mac"] = raw
            r = only(cm.parse_all(d))
            self.assertEqual(r.ap_mac, MAC, raw)
            self.assertEqual(r.ap_name, "AP-One", raw)  # joined by the normalised MAC
        for raw in ("", "zz", 5, None, "00:00:5e:00:53"):
            d = docs()
            d["radio-oper-data"][AP + "radio-oper-data"][0]["wtp-mac"] = raw
            d["rrm-measurement"] = None
            snap = cm.parse_all(d)
            self.assertEqual(snap.radios, (), raw)

    def test_limits(self):
        entries = [
            {"wtp-mac": f"00:00:5e:00:{i // 256:02x}:{i % 256:02x}", "radio-slot-id": 0}
            for i in range(cm.MAX_ENTRIES + 10)
        ]
        snap = cm.parse_all({"radio-oper-data": {AP + "radio-oper-data": entries}})
        self.assertEqual(len(snap.radios), cm.MAX_ENTRIES)
        self.assertTrue(any("limit" in n for n in snap.notes))
        many = [{"bssid-mac": f"02:00:5e:00:00:{i:02x}", "ssid": f"s{i}"} for i in range(200)]
        r = only(cm.parse_all(radio_entry(docs(), **{"vap-oper-config": many})))
        self.assertEqual(len(r.bssids), cm.MAX_VAPS)

    def test_a_radio_only_in_the_load_list_is_still_shown(self):
        d = docs()
        d["radio-oper-data"] = None
        r = only(cm.parse_all(d))
        self.assertEqual((r.clients, r.util_pct, r.channel), (12, 37, None))

    def test_duplicates_keep_the_first_and_say_so(self):
        d = docs()
        entries = d["radio-oper-data"][AP + "radio-oper-data"]
        dup = copy.deepcopy(entries[0])
        dup["phy-ht-cfg"]["cfg-data"]["curr-freq"] = 149
        entries.append(dup)
        snap = cm.parse_all(d)
        self.assertEqual(only(snap).channel, 36)
        self.assertTrue(any("twice" in n for n in snap.notes))

    def test_the_demo_documents_parse(self):
        snap = cm.parse_all(syn.demo_controller_docs())
        self.assertGreaterEqual(len(snap.radios), 7)
        self.assertTrue(all(r.ap_name for r in snap.radios))


def rec(bssid, rssi, ssid="Corp"):
    return BssRecord(
        ssid, False, bssid, rssi, 50, 5180, 36, "5 GHz", 80, "80", None, None, None, "802.11ax"
    )


class MatchTests(unittest.TestCase):
    def test_exact_match_and_the_strongest_signal(self):
        snap = cm.parse_all(docs())
        scan = [rec(BSSID, -70), rec("02:00:5e:00:53:11", -55), rec("02:00:5e:00:53:99", -40)]
        m = cm.match_scan(snap.radios, scan)
        got = m[snap.radios[0].key]
        self.assertEqual(got.rssi_dbm, -55)
        self.assertEqual(sorted(got.bssids), [BSSID, "02:00:5e:00:53:11"])
        self.assertEqual(cm.cell_texts(snap.radios[0], got)["heard"], "-55")

    def test_no_guessing_a_near_match_is_not_a_match(self):
        snap = cm.parse_all(docs())
        # the same AP one digit off, the radio MAC itself and a different case are not guessed
        scan = [rec("02:00:5e:00:53:12", -50), rec(MAC, -50)]
        self.assertEqual(cm.match_scan(snap.radios, scan), {})
        self.assertEqual(cm.cell_texts(snap.radios[0], None)["heard"], "-")
        self.assertEqual(cm.cell_texts(snap.radios[0], cm.NOT_HEARD)["heard"], "not heard")

    def test_the_case_of_a_scanned_bssid_does_not_matter(self):
        snap = cm.parse_all(docs())
        m = cm.match_scan(snap.radios, [rec(BSSID.upper().replace(":", "-"), -61)])
        self.assertEqual(m[snap.radios[0].key].rssi_dbm, -61)

    def test_counts(self):
        snap = cm.parse_all(syn.demo_controller_docs())
        scan = syn.DemoSource().scan().records
        m = cm.match_scan(snap.radios, scan)
        self.assertTrue(0 < len(m) < len(snap.radios))
        self.assertGreater(cm.scan_only_count(snap.radios, scan), 0)


class NamesTests(unittest.TestCase):
    def test_names_for_the_survey(self):
        snap = cm.parse_all(docs())
        names, skipped = cm.survey_names(snap.radios)
        self.assertEqual(names, {BSSID: "AP-One", "02:00:5e:00:53:11": "AP-One"})
        self.assertEqual(skipped, 0)

    def test_an_unknown_name_gives_no_name(self):
        d = docs()
        d["ap-name-mac-map"] = None
        d["capwap-data"] = None
        names, _ = cm.survey_names(cm.parse_all(d).radios)
        self.assertEqual(names, {})

    def test_a_bssid_claimed_by_two_names_is_left_out(self):
        d = docs()
        entries = d["radio-oper-data"][AP + "radio-oper-data"]
        other = copy.deepcopy(entries[0])
        other["wtp-mac"] = "00:00:5e:00:53:a1"
        other["radio-slot-id"] = 0
        entries.append(other)
        d["ap-name-mac-map"][AP + "ap-name-mac-map"].append(
            {"wtp-name": "AP-Two", "wtp-mac": "00:00:5e:00:53:a1"}
        )
        names, skipped = cm.survey_names(cm.parse_all(d).radios)
        self.assertEqual(names, {})
        self.assertEqual(skipped, 2)


class CsvRowsTests(unittest.TestCase):
    def test_header_and_rows_line_up(self):
        snap = cm.parse_all(docs())
        header, rows = cm.csv_table(snap.radios, {})
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(header), len(rows[0]))
        self.assertIn("bssids", header)
        self.assertIn("02:00:5e:00:53:10", rows[0][header.index("bssids")])


if __name__ == "__main__":
    unittest.main()
