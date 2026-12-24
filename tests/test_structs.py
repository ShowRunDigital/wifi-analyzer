import ctypes
import unittest

from wifi_analyzer import wlan_structs as S


class StructLayoutTests(unittest.TestCase):
    def test_bss_entry_size_and_offsets(self):
        E = S.WLAN_BSS_ENTRY
        self.assertEqual(ctypes.sizeof(E), 360)
        expected = {
            "dot11Ssid": 0,
            "uPhyId": 36,
            "dot11Bssid": 40,
            "dot11BssType": 48,
            "dot11BssPhyType": 52,
            "lRssi": 56,
            "uLinkQuality": 60,
            "bInRegDomain": 64,
            "usBeaconPeriod": 66,
            "ullTimestamp": 72,
            "ullHostTimestamp": 80,
            "usCapabilityInformation": 88,
            "ulChCenterFrequency": 92,
            "wlanRateSet": 96,
            "ulIeOffset": 352,
            "ulIeSize": 356,
        }
        for name, off in expected.items():
            self.assertEqual(getattr(E, name).offset, off, name)

    def test_bss_list_header(self):
        self.assertEqual(S.BSS_LIST_HEADER_SIZE, 8)
        self.assertEqual(S.WLAN_BSS_LIST_HEADER.dwNumberOfItems.offset, 4)

    def test_interface_info(self):
        self.assertEqual(ctypes.sizeof(S.WLAN_INTERFACE_INFO), 16 + 512 + 4)
        self.assertEqual(S.WLAN_INTERFACE_INFO.strInterfaceDescription.offset, 16)
        self.assertEqual(S.WLAN_INTERFACE_INFO.isState.offset, 528)
        self.assertEqual(S.INTERFACE_LIST_HEADER_SIZE, 8)

    def test_connection_attributes(self):
        C = S.WLAN_CONNECTION_ATTRIBUTES
        self.assertEqual(ctypes.sizeof(C), 604)
        self.assertEqual(C.strProfileName.offset, 8)
        self.assertEqual(C.ssidLength.offset, 520)
        self.assertEqual(C.bssid.offset, 560)
        self.assertEqual(C.signalQuality.offset, 576)
        self.assertEqual(C.rxRate.offset, 580)
        self.assertEqual(C.txRate.offset, 584)

    def test_guid_is_16_bytes(self):
        self.assertEqual(ctypes.sizeof(S.GUID), 16)


if __name__ == "__main__":
    unittest.main()
