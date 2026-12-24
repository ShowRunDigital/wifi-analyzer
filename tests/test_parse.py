import struct
import unittest

from wifi_analyzer import parse
from wifi_analyzer import synthetic as syn
from wifi_analyzer import wlan_structs as S

BSSID_A = bytes.fromhex("02aabbccdd01")


def one(item, **kw):
    res = parse.parse_bss_list(syn.build_bss_list([item], **kw))
    return res


class SsidTests(unittest.TestCase):
    def test_normal(self):
        r = one(syn.SynthBss(ssid=b"Guest-WiFi", bssid=BSSID_A)).records[0]
        self.assertEqual(r.ssid, "Guest-WiFi")
        self.assertFalse(r.hidden)
        self.assertEqual(r.bssid, "02:aa:bb:cc:dd:01")

    def test_hidden_empty_and_nul(self):
        for raw, length in ((b"", 0), (b"\x00" * 5, 5)):
            r = one(syn.SynthBss(ssid=raw, ssid_len=length)).records[0]
            self.assertEqual(r.ssid, "<hidden>")
            self.assertTrue(r.hidden)

    def test_non_utf8_does_not_crash(self):
        r = one(syn.SynthBss(ssid=b"\xff\xfecafe\x80")).records[0]
        self.assertIn("cafe", r.ssid)
        self.assertTrue(r.ssid.isprintable())

    def test_hostile_ssid_is_sanitised(self):
        raw = b"ev\x1b[31mil\r\nna\x00me\xe2\x80\xae"  # ESC, CR LF, NUL, RLO
        r = one(syn.SynthBss(ssid=raw)).records[0]
        self.assertTrue(r.ssid.isprintable(), repr(r.ssid))
        self.assertNotIn("\u202e", r.ssid)
        self.assertNotIn("\x1b", r.ssid)

    def test_ssid_length_over_32_is_clamped(self):
        r = one(syn.SynthBss(ssid=b"A" * 32, ssid_len=0xFFFFFFFF)).records[0]
        self.assertEqual(r.ssid, "A" * 32)

    def test_sanitize_text(self):
        self.assertEqual(parse.sanitize_text("a\tb\nc\x7fd\u2028e"), "abcde")

    def test_ssid_only_control_chars_not_hidden(self):
        text, hidden = parse.decode_ssid(b"\x01\x02")
        self.assertFalse(hidden)
        self.assertEqual(text, "<invalid>")


class ListBoundsTests(unittest.TestCase):
    def test_empty_and_short_buffers(self):
        for buf in (b"", b"\x00" * 7, struct.pack("<II", 8, 0)):
            res = parse.parse_bss_list(buf)
            self.assertEqual(res.records, [])

    def test_truncated_second_entry(self):
        data = syn.build_bss_list([syn.SynthBss(), syn.SynthBss(ssid=b"Two")])
        # cut in the middle of entry 2 (and its IE area)
        cut = data[: 8 + 360 + 100]
        res = parse.parse_bss_list(cut)
        self.assertEqual(len(res.records), 1)
        self.assertTrue(res.truncated)

    def test_total_size_limits_entries(self):
        data = syn.build_bss_list([syn.SynthBss(), syn.SynthBss()], total_size=8 + 360)
        res = parse.parse_bss_list(data)
        self.assertEqual(len(res.records), 1)
        self.assertTrue(res.truncated)

    def test_total_size_larger_than_buffer(self):
        data = syn.build_bss_list([syn.SynthBss()], total_size=10_000_000)
        self.assertEqual(len(parse.parse_bss_list(data).records), 1)

    def test_huge_count_is_bounded(self):
        data = syn.build_bss_list([syn.SynthBss()], count=0xFFFFFFFF)
        res = parse.parse_bss_list(data)
        self.assertEqual(len(res.records), 1)
        self.assertTrue(res.truncated)
        self.assertEqual(res.declared, 0xFFFFFFFF)

    def test_oversized_total_size_rejected(self):
        data = struct.pack("<II", parse.MAX_LIST_BYTES + 1, 1) + b"\x00" * 400
        self.assertEqual(parse.parse_bss_list(data).records, [])

    def test_ie_offset_outside_buffer_keeps_entry_without_ies(self):
        ies = syn.bss_load_ie(5, 100)
        for off in (10**9, 0, 100):
            r = one(syn.SynthBss(ies=ies, ie_offset=off)).records[0]
            self.assertIsNone(r.station_count, off)

    def test_ie_offset_minimum_is_the_entry_size(self):
        ies = syn.bss_load_ie(5, 100)
        # offset 358: the two trailing bytes of the entry are 00 00 (an empty element 0), so
        # without the minimum the BSS Load element after them would be found.
        inside = one(
            syn.SynthBss(ies=ies, ie_offset=S.ENTRY_SIZE - 2, ie_size=len(ies) + 2)
        ).records[0]
        self.assertIsNone(inside.station_count)
        at_min = one(syn.SynthBss(ies=ies, ie_offset=S.ENTRY_SIZE)).records[0]
        self.assertEqual(at_min.station_count, 5)

    def test_ie_size_too_big(self):
        ies = syn.bss_load_ie(5, 100)
        for size in (2325, 0xFFFFFFFF):
            r = one(syn.SynthBss(ies=ies, ie_size=size)).records[0]
            self.assertIsNone(r.station_count)

    def test_ie_size_past_end(self):
        ies = syn.bss_load_ie(5, 100)
        r = one(syn.SynthBss(ies=ies, ie_size=len(ies) + 50)).records[0]
        self.assertIsNone(r.station_count)

    def test_truncated_element_keeps_earlier_ones(self):
        ies = syn.bss_load_ie(7, 51) + bytes([200, 50, 1, 2, 3])
        r = one(syn.SynthBss(ies=ies)).records[0]
        self.assertEqual(r.station_count, 7)

    def test_element_len_zero_and_one_byte_tail(self):
        elems = list(parse.iter_elements(bytes([0, 0, 1, 0, 9])))
        self.assertEqual(elems, [(0, b""), (1, b"")])

    def test_two_entries_each_get_own_ies(self):
        a = syn.SynthBss(ssid=b"A", ies=syn.bss_load_ie(1, 0))
        b = syn.SynthBss(ssid=b"B", ies=syn.bss_load_ie(2, 255))
        recs = parse.parse_bss_list(syn.build_bss_list([a, b])).records
        self.assertEqual([r.station_count for r in recs], [1, 2])


class ChannelTests(unittest.TestCase):
    def test_mapping_edges(self):
        cases = {
            2412: ("2.4 GHz", 1),
            2472: ("2.4 GHz", 13),
            2484: ("2.4 GHz", 14),
            2477: ("2.4 GHz", None),
            2400: ("2.4 GHz", None),
            2500: ("2.4 GHz", None),
            2501: ("unknown", None),
            5180: ("5 GHz", 36),
            5150: ("5 GHz", 30),
            5149: ("unknown", None),
            5182: ("5 GHz", None),
            5895: ("5 GHz", 179),
            5896: ("unknown", None),
            5925: ("6 GHz", None),
            5935: ("6 GHz", 2),
            5955: ("6 GHz", 1),
            7115: ("6 GHz", 233),
            7125: ("6 GHz", None),
            7126: ("unknown", None),
            0: ("unknown", None),
            -5: ("unknown", None),
        }
        for mhz, want in cases.items():
            self.assertEqual(parse.channel_from_freq_mhz(mhz), want, mhz)

    def test_unknown_frequency_is_not_guessed(self):
        r = one(syn.SynthBss(freq_khz=0)).records[0]
        self.assertEqual((r.band, r.channel, r.freq_mhz), ("unknown", None, None))

    def test_record_channel_and_band(self):
        r = one(syn.SynthBss(freq_khz=2437000)).records[0]
        self.assertEqual((r.band, r.channel, r.freq_mhz), ("2.4 GHz", 6, 2437))


class WidthTests(unittest.TestCase):
    def rec(self, freq_khz, ies):
        return one(syn.SynthBss(freq_khz=freq_khz, ies=ies)).records[0]

    def test_no_elements_means_unknown_width(self):
        r = self.rec(2437000, b"")
        self.assertIsNone(r.width_mhz)

    def test_ht20(self):
        r = self.rec(2437000, syn.ht_op_ie(6, 0))
        self.assertEqual((r.width_mhz, r.center_mhz), (20, 2437))

    def test_ht40_above_and_below(self):
        r = self.rec(2437000, syn.ht_op_ie(6, 0b101))
        self.assertEqual((r.width_mhz, r.center_mhz), (40, 2447))
        r = self.rec(5200000, syn.ht_op_ie(40, 0b111))
        self.assertEqual((r.width_mhz, r.center_mhz), (40, 5190))

    def test_ht40_flag_without_offset_is_unknown(self):
        r = self.rec(5200000, syn.ht_op_ie(40, 0b100))
        self.assertIsNone(r.width_mhz)

    def test_vht80(self):
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(1, 42, 0))
        self.assertEqual((r.width_mhz, r.center_mhz), (80, 5210))

    def test_vht160(self):
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(2, 50, 0))
        self.assertEqual((r.width_mhz, r.center_mhz), (160, 5250))

    def test_vht_80_plus_80_and_seg1(self):
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(3, 42, 155))
        self.assertIsNone(r.width_mhz)
        self.assertEqual(r.width_label, "80+80")
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(1, 42, 50))
        self.assertIsNone(r.width_mhz)

    def test_vht_width_zero_uses_ht(self):
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(0, 0, 0))
        self.assertEqual(r.width_mhz, 40)

    def test_vht_inconsistent_centre_is_unknown(self):
        r = self.rec(5180000, syn.ht_op_ie(36, 0b101) + syn.vht_op_ie(1, 200, 0))
        self.assertIsNone(r.width_mhz)

    def test_vht_ignored_outside_5ghz(self):
        r = self.rec(2437000, syn.ht_op_ie(6, 0) + syn.vht_op_ie(1, 42, 0))
        self.assertEqual(r.width_mhz, 20)

    def test_short_elements_ignored(self):
        r = self.rec(5180000, bytes([61, 1, 36]) + bytes([192, 2, 1, 42]))
        self.assertIsNone(r.width_mhz)

    def test_6ghz_he_operation_gives_unknown_width(self):
        he = syn.ie(255, bytes([36]) + bytes(12))
        r = self.rec(5955000, he)
        self.assertEqual((r.band, r.channel), ("6 GHz", 1))
        self.assertIsNone(r.width_mhz)


class BssLoadTests(unittest.TestCase):
    def test_values(self):
        r = one(syn.SynthBss(ies=syn.bss_load_ie(12, 255))).records[0]
        self.assertEqual((r.station_count, r.utilisation_pct), (12, 100.0))
        r = one(syn.SynthBss(ies=syn.bss_load_ie(0, 0))).records[0]
        self.assertEqual((r.station_count, r.utilisation_pct), (0, 0.0))
        r = one(syn.SynthBss(ies=syn.bss_load_ie(65535, 128))).records[0]
        self.assertEqual((r.station_count, r.utilisation_pct), (65535, 50.2))

    def test_absent_or_short(self):
        r = one(syn.SynthBss()).records[0]
        self.assertIsNone(r.station_count)
        self.assertIsNone(r.utilisation_pct)
        r = one(syn.SynthBss(ies=syn.ie(11, b"\x01\x00\x10"))).records[0]
        self.assertIsNone(r.station_count)


class MiscTests(unittest.TestCase):
    def test_phy_names(self):
        self.assertEqual(parse.phy_name(8), "VHT (802.11ac)")
        self.assertEqual(parse.phy_name(10), "HE (802.11ax)")
        self.assertEqual(parse.phy_name(11), "EHT (802.11be)")
        self.assertEqual(parse.phy_name(99), "unknown (99)")

    def test_signal_fields(self):
        r = one(syn.SynthBss(rssi=-71, quality=300)).records[0]
        self.assertEqual(r.rssi_dbm, -71)
        self.assertEqual(r.link_quality, 100)

    def test_format_bssid(self):
        self.assertEqual(parse.format_bssid(bytes(range(6))), "00:01:02:03:04:05")

    def test_entry_struct_matches_builder(self):
        self.assertEqual(S.ENTRY_SIZE, 360)


if __name__ == "__main__":
    unittest.main()
