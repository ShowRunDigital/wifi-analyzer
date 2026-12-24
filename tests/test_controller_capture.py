"""Saving the four responses with every identifying value replaced, and loading them back."""

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wifi_analyzer import controller_capture as cap
from wifi_analyzer import controller_client as cc
from wifi_analyzer import controller_model as cm
from wifi_analyzer import synthetic as syn

AP = "Cisco-IOS-XE-wireless-access-point-oper:"
RRM = "Cisco-IOS-XE-wireless-rrm-oper:"
SECRETS = (
    "Springfield-HQ-Lobby",  # an AP name
    "AA-BB-CC-11-22-33",  # a MAC, upper case with dashes
    "aa:bb:cc:11:22:44",
    "aabb.cc11.2255",
    "10.20.30.40",
    "fd00:1234::7",
    "Springfield Guest WiFi",  # an SSID
    "Building 7, room 12, rack B",  # an unknown text field
    "jane.doe@corp.invalid",
    "serial-FOC1234ABCD",
)


def real_docs():
    return {
        "ap-name-mac-map": {
            AP + "ap-name-mac-map": [
                {"wtp-name": SECRETS[0], "wtp-mac": SECRETS[2], "eth-mac": SECRETS[3]},
                {"wtp-name": "Other-AP", "wtp-mac": SECRETS[1], "eth-mac": "x"},
            ]
        },
        "capwap-data": {
            AP + "capwap-data": [
                {
                    "wtp-mac": SECRETS[2],
                    "name": SECRETS[0],
                    "ip-addr": SECRETS[4],
                    "location": SECRETS[7],
                    "contact": SECRETS[8],
                    "device-detail": {
                        "static-info": {
                            "ap-models": {"model": "C9120AXI-B"},
                            "serial": SECRETS[9],
                        }
                    },
                    "extra-list": [SECRETS[5], 5, True, None],
                    "12345": {"odd key with spaces": "v"},
                }
            ]
        },
        "radio-oper-data": {
            AP + "radio-oper-data": [
                {
                    "wtp-mac": SECRETS[2],
                    "radio-slot-id": 1,
                    "admin-state": "enabled",
                    "oper-state": "radio-up",
                    "current-active-band": "dot11-5-ghz-band",
                    "phy-ht-cfg": {"cfg-data": {"curr-freq": 36, "chan-width": 80}},
                    "vap-oper-config": [
                        {"bssid-mac": SECRETS[1], "ssid": SECRETS[6], "wlan-id": 1},
                        {"bssid-mac": SECRETS[2], "ssid": SECRETS[6], "wlan-id": 2},
                    ],
                    "free-text": "Some Hostile \x1b[2J text",
                    "big": "1234567890123",
                }
            ]
        },
        "rrm-measurement": {
            RRM + "rrm-measurement": [
                {
                    "wtp-mac": SECRETS[2],
                    "radio-slot-id": 1,
                    "load": {"cca-util-percentage": 40, "stations": 9},
                }
            ]
        },
    }


def leaks(blob: str, secrets=SECRETS) -> list[str]:
    return [s for s in secrets if s.lower() in blob.lower()]


class SanitiseTests(unittest.TestCase):
    def test_nothing_identifying_survives(self):
        out = json.dumps(cap.sanitise(real_docs()))
        self.assertEqual(leaks(out), [])
        for piece in ("Springfield", "corp.invalid", "FOC1234", "Building", "Hostile"):
            self.assertNotIn(piece, out)

    def test_the_check_bites_on_an_unsanitised_copy(self):
        self.assertTrue(leaks(json.dumps(real_docs())))

    def test_values_are_replaced_consistently_and_one_to_one(self):
        out = cap.sanitise(real_docs())
        names = out["ap-name-mac-map"][AP + "ap-name-mac-map"]
        capwap = out["capwap-data"][AP + "capwap-data"][0]
        radio = out["radio-oper-data"][AP + "radio-oper-data"][0]
        self.assertEqual(names[0]["wtp-name"], capwap["name"])  # the same AP name
        self.assertNotEqual(names[0]["wtp-name"], names[1]["wtp-name"])
        self.assertEqual(names[0]["wtp-mac"], capwap["wtp-mac"])
        self.assertEqual(names[0]["wtp-mac"], radio["wtp-mac"])
        self.assertEqual(names[0]["wtp-mac"], radio["vap-oper-config"][1]["bssid-mac"])
        self.assertNotEqual(names[0]["wtp-mac"], names[1]["wtp-mac"])
        ssids = {v["ssid"] for v in radio["vap-oper-config"]}
        self.assertEqual(len(ssids), 1)  # the same SSID twice stays one SSID

    def test_the_same_mac_written_two_ways_is_one_replacement(self):
        docs = {
            "ap-name-mac-map": [{"wtp-mac": "AA-BB-CC-11-22-33"}, {"wtp-mac": "aa:bb:cc:11:22:33"}]
        }
        a, b = cap.sanitise(docs)["ap-name-mac-map"]
        self.assertEqual(cm.normalise_mac(a["wtp-mac"]), cm.normalise_mac(b["wtp-mac"]))
        self.assertEqual(a["wtp-mac"], "00-00-5E-00-53-01")  # the original's style is kept
        self.assertEqual(b["wtp-mac"], "00:00:5e:00:53:01")

    def test_replacements_are_documentation_values(self):
        out = cap.sanitise(real_docs())
        radio = out["radio-oper-data"][AP + "radio-oper-data"][0]
        self.assertTrue(radio["wtp-mac"].startswith("00:00:5e:00:53:"))
        capwap = out["capwap-data"][AP + "capwap-data"][0]
        self.assertTrue(capwap["ip-addr"].startswith("192.0.2."))
        extra = next(v for k, v in capwap.items() if k.startswith("key-") and isinstance(v, list))
        self.assertTrue(extra[0].startswith("text-"))  # an unknown field: never an address
        self.assertTrue(
            cm.normalise_mac(radio["vap-oper-config"][0]["bssid-mac"]).startswith("00:00:5e:00:53:")
        )
        out_text = json.dumps(out)
        self.assertNotIn("2001:db8", out_text)  # no IPv6 was in a known field

    def test_shapes_survive(self):
        out = cap.sanitise(real_docs())
        radio = out["radio-oper-data"][AP + "radio-oper-data"][0]
        self.assertEqual(radio["admin-state"], "enabled")
        self.assertEqual(radio["oper-state"], "radio-up")
        self.assertEqual(radio["current-active-band"], "dot11-5-ghz-band")
        self.assertEqual(radio["phy-ht-cfg"], {"cfg-data": {"curr-freq": 36, "chan-width": 80}})
        self.assertEqual(radio["radio-slot-id"], 1)
        capwap = out["capwap-data"][AP + "capwap-data"][0]
        self.assertEqual(capwap["device-detail"]["static-info"]["ap-models"]["model"], "C9120AXI-B")
        self.assertIn(AP + "capwap-data", out["capwap-data"])  # the module-qualified key

    def test_unknown_fields_keep_their_shape_but_none_of_their_text_or_numbers(self):
        capwap = cap.sanitise(real_docs())["capwap-data"][AP + "capwap-data"][0]
        unknown = [v for k, v in capwap.items() if k.startswith("key-")]
        self.assertGreaterEqual(len(unknown), 4)
        for value in unknown:
            self.assertNotIn("Springfield", json.dumps(value))
        extra = next(v for v in unknown if isinstance(v, list))
        self.assertEqual(extra[1:], [0, True, None])
        self.assertTrue(extra[0].startswith("text-"))

    def test_unknown_string_fields_are_replaced_not_passed_through(self):
        out = cap.sanitise(real_docs())
        text = json.dumps(out)
        for name in ("location", "contact", "serial", "free-text", "odd key with spaces", "12345"):
            self.assertNotIn(name, text)

    def test_object_keys_are_an_allow_list(self):
        for key in (
            "aa:bb:cc:11:22:33",
            "AA-BB-CC-11-22-33",
            "10.20.30.40",
            "Springfield-HQ-Lobby",
            "wtp-name-extra",
            "serial",
        ):
            out = cap.sanitise({"capwap-data": [{key: {"wtp-name": "x"}, "name": "y"}]})
            self.assertNotIn(key, json.dumps(out), key)
            self.assertEqual(list(out["capwap-data"][0])[0][:4], "key-")
        out = cap.sanitise({"capwap-data": [{"wtp-name": "x"}]})
        self.assertIn("wtp-name", out["capwap-data"][0])

    def test_known_fields_keep_only_what_they_can_hold(self):
        cases = [
            ("model", "FOC1234ABCD", None),
            ("model", "C9120AXI-B", "C9120AXI-B"),
            ("model", "CW9166I", "CW9166I"),
            ("model", "AIR-AP3802I-B-K9", "AIR-AP3802I-B-K9"),
            ("model", "C9120AXI-B 123456789012", None),
            ("stations", 123456789012, None),
            ("stations", "123456789012", None),
            ("stations", 12, 12),
            ("stations", "12", "12"),
            ("stations", -1, None),
            ("stations", 1.5, None),
            ("cca-util-percentage", 101, None),
            ("radio-slot-id", 99, None),
            ("curr-freq", 36, 36),
            ("admin-state", "enabled", "enabled"),
            ("admin-state", "springfield", None),
            ("admin-state", 7, None),
            ("oper-state", 0, 0),
            ("oper-state", "radio-sideways", None),
            ("current-active-band", "dot11-5-ghz-band", "dot11-5-ghz-band"),
            ("current-active-band", "dot11-secret-band", None),
            ("radio-mode", "radio-mode-monitor", "radio-mode-monitor"),
            ("radio-mode", "radio-mode-springfield", None),
            ("wtp-mac", "not a mac", None),
            ("ip-addr", "not an ip", None),
        ]
        for key, value, kept in cases:
            out = cap.sanitise({"radio-oper-data": [{key: value}]})["radio-oper-data"][0][key]
            if kept is None:
                self.assertNotEqual(out, value, (key, value))
                self.assertTrue(out is None or str(out).startswith("text-"), (key, value, out))
            else:
                self.assertEqual(out, kept, (key, value))

    def test_the_input_is_not_changed(self):
        docs = real_docs()
        before = copy.deepcopy(docs)
        cap.sanitise(docs)
        self.assertEqual(docs, before)

    def test_deep_and_wide_input_is_bounded(self):
        deep: object = "leak-me"
        for _ in range(500):
            deep = {"a": deep}
        out = json.dumps(cap.sanitise({"capwap-data": deep}))
        self.assertNotIn("leak-me", out)

    def test_a_sanitised_capture_still_parses_to_the_same_radios(self):
        for docs in (real_docs(), syn.demo_controller_docs()):
            before = cm.parse_all(docs)
            after = cm.parse_all(cap.sanitise(docs))
            self.assertEqual(len(before.radios), len(after.radios))
            self.assertTrue(after.radios)

            def facts(snap):  # the order may change: it sorts by the (replaced) names
                return sorted(
                    (r.slot, r.band, r.channel, r.width_mhz, r.power_dbm, r.util_pct, r.clients,
                     r.state, r.ap_name is None, len(r.bssids), len(r.ssids))
                    for r in snap.radios
                )  # fmt: skip

            self.assertEqual(facts(before), facts(after))
            blob = json.dumps(cap.sanitise(docs))
            self.assertNotIn("AP-Lobby", blob)
            self.assertNotIn("Corp-Staff", blob)
            self.assertNotIn("02:00:5e:00:53:10", blob)

    def test_the_demo_documents_leak_nothing(self):
        blob = json.dumps(cap.sanitise(syn.demo_controller_docs()))
        for text in (
            "AP-Lobby",
            "Corp-Staff",
            "Corp-Guest",
            "Lab",
            "192.0.2.21",
            "00:00:5e:00:53:a0",
        ):
            self.assertNotIn(text, blob)


SEEDS = (
    "Springfield-HQ-Lobby",  # a name
    "aa:bb:cc:11:22:77",  # a MAC
    "AA-BB-CC-11-22-78",
    "10.77.88.99",  # an address
    "fd00:77::9",
    "FOC7788XYZ12",  # a serial number
    "7788990011223344",  # a numeric serial, as text
)
NUMERIC_SEED = 7788990011223344


def positions(node, path=()):
    """Every place an identifier could sit: each object key and each scalar value."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield path + (("key", k),)
            yield from positions(v, path + (("val", k),))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from positions(v, path + (("idx", i),))
    else:
        yield path


def seeded(doc, path, seed):
    """A copy of doc with `seed` written at one position (as a key, or as the value there)."""
    root = {"r": copy.deepcopy(doc)}
    node = root
    steps = [("val", "r"), *path]
    for _kind, ref in steps[:-1]:
        node = node[ref]
    kind, ref = steps[-1]
    if kind == "key":
        node[str(seed)] = node.pop(ref)
    else:
        node[ref] = seed
    return root["r"]


def survives(blob: str, seed) -> bool:
    if isinstance(seed, int):
        return re.search(rf"(?<![0-9]){seed}(?![0-9])", blob) is not None
    return seed.lower() in blob.lower()


class SeededIdentifierTests(unittest.TestCase):
    """Property-style: an identifier written into ANY position of the responses (as a key, or
    as a value of any known or unknown field) must not come out in the capture."""

    def check(self, docs):
        count = 0
        for name, doc in docs.items():
            for path in positions(doc):
                if not path:
                    continue
                for seed in (*SEEDS, NUMERIC_SEED):
                    variant = {**docs, name: seeded(doc, path, seed)}
                    blob = json.dumps(cap.sanitise(variant))
                    self.assertFalse(survives(blob, seed), f"{seed!r} survived at {name}:{path}")
                    count += 1
        return count

    def test_no_seeded_identifier_survives_anywhere(self):
        total = self.check(real_docs()) + self.check(syn.demo_controller_docs())
        self.assertGreater(total, 1500)  # it really visited every position with every seed

    def test_the_checker_bites(self):
        docs = real_docs()
        path = next(p for p in positions(docs["capwap-data"]) if p and p[-1][0] == "val")
        variant = seeded(docs["capwap-data"], path, SEEDS[0])
        self.assertTrue(survives(json.dumps(variant), SEEDS[0]))  # an unsanitised copy leaks
        self.assertFalse(survives(json.dumps(cap.sanitise({"capwap-data": variant})), SEEDS[0]))
        self.assertTrue(survives("x 7788990011223344 y", NUMERIC_SEED))
        self.assertFalse(survives("x 17788990011223344 y", NUMERIC_SEED))


class FileTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="wifi-capture-test-")
        self.addCleanup(self._dir.cleanup)
        self.dir = Path(self._dir.name)

    def test_save_and_load_round_trip(self):
        path = self.dir / "controller.json"
        cap.save_capture(path, real_docs())
        text = path.read_text(encoding="utf-8")
        self.assertEqual(leaks(text), [])
        doc = json.loads(text)
        self.assertEqual(doc["format"], cap.FORMAT)
        self.assertTrue(doc["sanitised"])
        loaded = cap.load_capture(path)
        self.assertEqual(loaded, cap.sanitise(real_docs()))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["controller.json"])

    def test_the_file_names_no_host_user_or_password(self):
        path = self.dir / "c.json"
        cap.save_capture(path, real_docs())
        text = path.read_text(encoding="utf-8")
        for word in ("host", "user", "password", "Authorization", "token"):
            self.assertNotIn(word, text.lower().replace("hostile", ""), word)

    def test_a_failed_write_leaves_nothing_behind(self):
        target = self.dir / "missing-dir" / "c.json"
        with self.assertRaises(OSError):
            cap.save_capture(target, real_docs())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_missing_lists_are_kept_as_missing(self):
        path = self.dir / "c.json"
        docs = real_docs()
        docs["rrm-measurement"] = None
        cap.save_capture(path, docs)
        self.assertIsNone(cap.load_capture(path)["rrm-measurement"])

    def test_bad_files_are_refused_with_words(self):
        good = {"format": cap.FORMAT, "version": 1, "sanitised": True, "responses": {}}
        bad = {
            "not json": "{",
            "a list": "[1]",
            "wrong format": json.dumps({**good, "format": "other"}),
            "wrong version": json.dumps({**good, "version": 99}),
            "responses not an object": json.dumps({**good, "responses": []}),
            "unknown list": json.dumps({**good, "responses": {"../x": {}}}),
            "list of wrong type": json.dumps({**good, "responses": {"capwap-data": 5}}),
            "nan": '{"format": "'
            + cap.FORMAT
            + '", "version": 1, "responses": {"capwap-data": {"a": NaN}}}',
        }
        for name, text in bad.items():
            path = self.dir / "bad.json"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(cap.CaptureError, msg=name) as ctx:
                cap.load_capture(path)
            self.assertTrue(str(ctx.exception), name)
        (self.dir / "bin.json").write_bytes(b"\xff\xfe\x00")
        with self.assertRaises(cap.CaptureError):
            cap.load_capture(self.dir / "bin.json")
        with self.assertRaises(cap.CaptureError):
            cap.load_capture(self.dir / "nothing.json")
        with self.assertRaises(cap.CaptureError):
            cap.load_capture(self.dir)

    def test_a_file_over_the_limit_is_refused(self):
        path = self.dir / "big.json"
        self.assertGreaterEqual(cap.MAX_FILE_BYTES, 1024 * 1024)
        with mock.patch.object(cap, "MAX_FILE_BYTES", 1000):
            path.write_bytes(b" " * 1001)
            with self.assertRaises(cap.CaptureError):
                cap.load_capture(path)
            path.write_text('{"format": "x"}' + " " * 900, encoding="utf-8")
            with self.assertRaises(cap.CaptureError) as ctx:  # under the limit: read, then refused
                cap.load_capture(path)
            self.assertNotIn("large", str(ctx.exception))


class ListNamesTests(unittest.TestCase):
    def test_the_model_and_the_client_agree_on_the_lists(self):
        self.assertEqual(tuple(cc.LIST_PATHS), cm.LIST_NAMES)
        self.assertEqual(tuple(cap.LIST_NAMES), cm.LIST_NAMES)


if __name__ == "__main__":
    unittest.main()
