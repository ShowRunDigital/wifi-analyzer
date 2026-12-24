import ctypes
import struct
import sys
import unittest
from unittest import mock

import fake_wlan
from wifi_analyzer import synthetic as syn
from wifi_analyzer import wlan_api
from wifi_analyzer.wlan_api import WlanError, WlanSource

G1 = bytes(range(16))
B1 = bytes.fromhex("02aabbccdd01")


def _make(ifaces=None, bss=None):
    dll = fake_wlan.FakeDll()
    dll.iface_bytes = syn.build_interface_list(
        [(G1, "Test Adapter", 1)] if ifaces is None else ifaces
    )
    dll.bss_bytes = bss or syn.build_bss_list([syn.SynthBss(ssid=b"Net1"), syn.SynthBss()])
    dll.query_data[7] = syn.build_connection_attrs(
        state=1, ssid=b"Corp", bssid=B1, quality=80, rx=300000, tx=240000
    )
    dll.query_data[8] = (36).to_bytes(4, "little")
    dll.query_data[0x10000102] = (-61).to_bytes(4, "little", signed=True)
    clock = [1000.0]
    src = WlanSource(
        dll=dll, sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0]
    )
    return dll, src, clock


class CleanupMixin:
    def make(self, ifaces=None, bss=None):
        """Build a fake DLL and route ctypes.string_at through its bounds-checked reader."""
        dll, src, clock = _make(ifaces, bss)
        patcher = mock.patch.object(wlan_api.ctypes, "string_at", dll.string_at)
        patcher.start()
        self.addCleanup(patcher.stop)
        return dll, src, clock

    def assertClean(self, dll):
        self.assertEqual(dll.opened, dll.closed, "handle not closed")
        self.assertEqual(dll.leaked(), [], "WLAN buffer not freed")


class ScanTests(CleanupMixin, unittest.TestCase):
    def test_scan_success(self):
        dll, src, _ = self.make()
        res = src.scan()
        self.assertEqual([r.ssid for r in res.records], ["Net1", "TestNet"])
        self.assertEqual(dll.last_bss_type, 3)
        self.assertEqual(dll.last_guid, G1)
        self.assertEqual(dll.calls[:3], ["open", "enum", "free"])
        self.assertIn("scan", dll.calls)
        self.assertClean(dll)

    def test_waits_for_the_scan(self):
        waits = []
        dll, _, _ = self.make()
        src = WlanSource(dll=dll, sleep=waits.append)
        src.scan()
        self.assertEqual(waits, [4.0])

    def test_access_denied_on_scan(self):
        dll, src, _ = self.make()
        dll.codes["scan"] = 5
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "access_denied")
        self.assertIn("Location", str(cm.exception))
        self.assertClean(dll)

    def test_access_denied_on_bss_list(self):
        dll, src, _ = self.make()
        dll.codes["bsslist"] = 5
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "access_denied")
        self.assertClean(dll)

    def test_other_scan_failure_falls_back_to_cache_with_note(self):
        dll, src, _ = self.make()
        dll.codes["scan"] = 21
        res = src.scan()
        self.assertEqual(len(res.records), 2)
        self.assertIn("21", res.note)
        self.assertClean(dll)

    def test_other_bss_list_failure_is_plain_error(self):
        dll, src, _ = self.make()
        dll.codes["bsslist"] = 1168
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "windows_error")
        self.assertIn("1168", str(cm.exception))
        self.assertNotIn("Traceback", str(cm.exception))
        self.assertClean(dll)

    def test_open_handle_failure_means_service_problem(self):
        dll, src, _ = self.make()
        dll.codes["open"] = 1062
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "service_unavailable")
        self.assertIn("WLAN AutoConfig", str(cm.exception))
        self.assertEqual(dll.closed, 0)

    def test_no_adapter(self):
        dll, src, _ = self.make(ifaces=[])
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "no_adapter")
        self.assertClean(dll)

    def test_radio_off_when_adapter_not_ready(self):
        dll, src, _ = self.make(ifaces=[(G1, "Test Adapter", 0)])
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "radio_off")
        self.assertNotIn("scan", dll.calls)
        self.assertClean(dll)

    def test_prefers_connected_interface(self):
        g2 = bytes(range(16, 32))
        dll, src, _ = self.make(ifaces=[(G1, "A", 4), (g2, "B", 1)])
        src.scan()
        self.assertEqual(dll.last_guid, g2)

    def test_garbage_bss_list_is_handled_and_freed(self):
        dll, src, _ = self.make(bss=struct.pack("<II", 4, 0) + b"\0" * 8)
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "bad_data")
        self.assertClean(dll)

    def test_hostile_total_size_is_not_read_blindly(self):
        dll, src, _ = self.make(bss=struct.pack("<II", 0xFFFFFFF0, 1) + b"\0" * 16)
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "bad_data")
        self.assertClean(dll)

    def test_interface_count_is_bounded(self):
        dll, src, _ = self.make(ifaces=[(G1, "A", 1)])
        dll.iface_bytes = syn.build_interface_list([(G1, "A", 1)], count=0xFFFFFF)
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "bad_data")
        self.assertClean(dll)

    def test_scan_is_throttled(self):
        dll, src, clock = self.make()
        src.scan()
        clock[0] += 3
        with self.assertRaises(WlanError) as cm:
            src.scan()
        self.assertEqual(cm.exception.kind, "too_soon")
        clock[0] += 20
        src.scan()
        self.assertClean(dll)

    def test_never_connects_or_changes_anything(self):
        dll, src, _ = self.make()
        src.scan()
        src.connection()
        allowed = {"open", "close", "enum", "scan", "bsslist", "free", "query7", "query8"}
        allowed.add(f"query{0x10000102}")
        self.assertLessEqual(set(dll.calls), allowed)


class ConnectionTests(CleanupMixin, unittest.TestCase):
    def test_connected(self):
        dll, src, _ = self.make()
        s = src.connection()
        self.assertTrue(s.connected)
        self.assertEqual(s.ssid, "Corp")
        self.assertEqual(s.bssid, "02:aa:bb:cc:dd:01")
        self.assertEqual((s.quality, s.channel, s.rssi_dbm), (80, 36, -61))
        self.assertFalse(s.rssi_estimated)
        self.assertEqual((s.rx_kbps, s.tx_kbps), (300000, 240000))
        self.assertClean(dll)

    def test_interface_state_disconnected_skips_query(self):
        dll, src, _ = self.make(ifaces=[(G1, "A", 4)])
        s = src.connection()
        self.assertFalse(s.connected)
        self.assertNotIn("query7", dll.calls)
        self.assertClean(dll)

    def test_invalid_state_means_disconnected(self):
        dll, src, _ = self.make()
        dll.query_codes[7] = wlan_api.ERROR_INVALID_STATE
        self.assertFalse(src.connection().connected)
        self.assertClean(dll)

    def test_access_denied(self):
        dll, src, _ = self.make()
        dll.query_codes[7] = 5
        with self.assertRaises(WlanError) as cm:
            src.connection()
        self.assertEqual(cm.exception.kind, "access_denied")
        self.assertClean(dll)

    def test_optional_queries_failing_is_tolerated_and_rssi_estimated(self):
        dll, src, _ = self.make()
        dll.query_codes[8] = 87
        dll.query_codes[0x10000102] = 87
        s = src.connection()
        self.assertIsNone(s.channel)
        self.assertEqual(s.rssi_dbm, -60)  # quality 80 -> -100 + 80/2
        self.assertTrue(s.rssi_estimated)
        self.assertClean(dll)

    def test_optional_query_access_denied_propagates(self):
        dll, src, _ = self.make()
        dll.query_codes[8] = 5
        with self.assertRaises(WlanError):
            src.connection()
        self.assertClean(dll)

    def test_short_attribute_buffer(self):
        dll, src, _ = self.make()
        dll.query_data[7] = b"\x01" * 20
        with self.assertRaises(WlanError) as cm:
            src.connection()
        self.assertEqual(cm.exception.kind, "bad_data")
        self.assertClean(dll)

    def test_hostile_connection_ssid(self):
        dll, src, _ = self.make()
        dll.query_data[7] = syn.build_connection_attrs(
            state=1, ssid=b"a\x1b[2Jb", bssid=B1, quality=50, rx=1, tx=1
        )
        self.assertEqual(src.connection().ssid, "a[2Jb")

    def test_query_size_over_cap_is_refused_and_freed(self):
        dll, src, _ = self.make()
        dll.query_data[7] = bytes(wlan_api.MAX_QUERY_BYTES + 1)
        with self.assertRaises(WlanError) as cm:
            src.connection()
        self.assertEqual(cm.exception.kind, "bad_data")
        self.assertClean(dll)

    def test_query_size_at_cap_is_accepted(self):
        dll, src, _ = self.make()
        dll.query_data[7] = syn.build_connection_attrs() + bytes(wlan_api.MAX_QUERY_BYTES - 604)
        self.assertTrue(src.connection().connected)
        self.assertClean(dll)

    def test_invalid_state_constant(self):
        # UNVERIFIED value (the name is documented, 5023 is from memory): this pins the
        # number the code relies on so a change is deliberate.
        self.assertEqual(wlan_api.ERROR_INVALID_STATE, 5023)

    def test_no_adapter(self):
        _, src, _ = self.make(ifaces=[])
        with self.assertRaises(WlanError) as cm:
            src.connection()
        self.assertEqual(cm.exception.kind, "no_adapter")


class FakeSafetyTests(unittest.TestCase):
    def test_fake_reader_refuses_out_of_block_reads(self):
        dll = fake_wlan.FakeDll()
        addr = dll._alloc(b"abcd")
        self.assertEqual(dll.string_at(addr, 4), b"abcd")
        with self.assertRaises(AssertionError):
            dll.string_at(addr, 5)
        with self.assertRaises(AssertionError):
            dll.string_at(addr + 1, 1)
        dll.WlanFreeMemory(ctypes.c_void_p(addr))
        with self.assertRaises(AssertionError):
            dll.string_at(addr, 1)


class LoaderTests(unittest.TestCase):
    def test_not_windows(self):
        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaises(WlanError) as cm:
                wlan_api.load_wlanapi()
        self.assertEqual(cm.exception.kind, "unsupported_os")
        self.assertIn("--demo", str(cm.exception))

    def test_dll_missing(self):
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch("ctypes.WinDLL", side_effect=OSError("nope"), create=True):
                with self.assertRaises(WlanError) as cm:
                    wlan_api.load_wlanapi()
        self.assertEqual(cm.exception.kind, "api_missing")
        self.assertIn("wlanapi.dll", str(cm.exception))

    def test_open_location_settings(self):
        with mock.patch.object(wlan_api.os, "startfile", create=True) as sf:
            self.assertTrue(wlan_api.open_location_settings())
        sf.assert_called_once_with("ms-settings:privacy-location")

    def test_open_location_settings_failure_is_reported_not_raised(self):
        with mock.patch.object(wlan_api.os, "startfile", side_effect=OSError("x"), create=True):
            self.assertFalse(wlan_api.open_location_settings())

    def test_error_messages_are_plain(self):
        for kind in ("access_denied", "service_unavailable", "no_adapter", "radio_off"):
            msg = wlan_api.ERROR_HELP[kind]
            self.assertNotIn("Traceback", msg)
            self.assertGreater(len(msg), 20)


if __name__ == "__main__":
    unittest.main()
