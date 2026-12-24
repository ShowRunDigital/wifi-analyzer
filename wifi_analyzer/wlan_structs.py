"""ctypes layouts of the WLAN API structures used by this tool.

Every structure is packed (``_pack_ = 1``) with explicit padding fields that
reproduce the natural C alignment on Windows. That makes the layout identical
on every OS, so the offsets can be unit-tested anywhere. Field types are
fixed-width (c_uint32 for DWORD/ULONG, c_int32 for LONG, c_uint16 for
USHORT/WCHAR).

Layouts come from the Microsoft Learn pages listed in the README. The value
256 for WLAN_MAX_NAME_LENGTH is inferred, not read from a header.
"""

from __future__ import annotations

import ctypes as C

NAME_LEN = 256  # WLAN_MAX_NAME_LENGTH (INFERRED)
SSID_MAX = 32
RATE_SET_MAX = 126


class GUID(C.Structure):
    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [
        ("Data1", C.c_uint32),
        ("Data2", C.c_uint16),
        ("Data3", C.c_uint16),
        ("Data4", C.c_uint8 * 8),
    ]


class DOT11_SSID(C.Structure):
    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [("uSSIDLength", C.c_uint32), ("ucSSID", C.c_uint8 * SSID_MAX)]


class WLAN_RATE_SET(C.Structure):
    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [("uRateSetLength", C.c_uint32), ("usRateSet", C.c_uint16 * RATE_SET_MAX)]


class WLAN_BSS_ENTRY(C.Structure):
    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [
        ("dot11Ssid", DOT11_SSID),
        ("uPhyId", C.c_uint32),
        ("dot11Bssid", C.c_uint8 * 6),
        ("_pad0", C.c_uint8 * 2),
        ("dot11BssType", C.c_uint32),
        ("dot11BssPhyType", C.c_uint32),
        ("lRssi", C.c_int32),
        ("uLinkQuality", C.c_uint32),
        ("bInRegDomain", C.c_uint8),
        ("_pad1", C.c_uint8),
        ("usBeaconPeriod", C.c_uint16),
        ("_pad2", C.c_uint8 * 4),
        ("ullTimestamp", C.c_uint64),
        ("ullHostTimestamp", C.c_uint64),
        ("usCapabilityInformation", C.c_uint16),
        ("_pad3", C.c_uint8 * 2),
        ("ulChCenterFrequency", C.c_uint32),  # kHz
        ("wlanRateSet", WLAN_RATE_SET),
        ("ulIeOffset", C.c_uint32),  # from the start of this entry
        ("ulIeSize", C.c_uint32),
    ]


class WLAN_BSS_LIST_HEADER(C.Structure):
    """The fixed part of WLAN_BSS_LIST; entries follow at offset 8."""

    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [("dwTotalSize", C.c_uint32), ("dwNumberOfItems", C.c_uint32)]


class WLAN_INTERFACE_INFO(C.Structure):
    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [
        ("InterfaceGuid", GUID),
        ("strInterfaceDescription", C.c_uint16 * NAME_LEN),
        ("isState", C.c_uint32),
    ]


class WLAN_INTERFACE_INFO_LIST_HEADER(C.Structure):
    """dwNumberOfItems, dwIndex; items follow at offset 8."""

    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [("dwNumberOfItems", C.c_uint32), ("dwIndex", C.c_uint32)]


class WLAN_CONNECTION_ATTRIBUTES(C.Structure):
    """WLAN_CONNECTION_ATTRIBUTES with WLAN_ASSOCIATION_ATTRIBUTES flattened in."""

    _pack_ = 1
    _layout_ = "ms"  # explicit; the implicit default is deprecated in Python 3.14+
    _fields_ = [
        ("isState", C.c_uint32),
        ("wlanConnectionMode", C.c_uint32),
        ("strProfileName", C.c_uint16 * NAME_LEN),
        ("ssidLength", C.c_uint32),
        ("ssid", C.c_uint8 * SSID_MAX),
        ("dot11BssType", C.c_uint32),
        ("bssid", C.c_uint8 * 6),
        ("_pad0", C.c_uint8 * 2),
        ("dot11PhyType", C.c_uint32),
        ("uDot11PhyIndex", C.c_uint32),
        ("signalQuality", C.c_uint32),
        ("rxRate", C.c_uint32),
        ("txRate", C.c_uint32),
        ("securityEnabled", C.c_uint32),
        ("oneXEnabled", C.c_uint32),
        ("authAlgorithm", C.c_uint32),
        ("cipherAlgorithm", C.c_uint32),
    ]


ENTRY_SIZE = C.sizeof(WLAN_BSS_ENTRY)
BSS_LIST_HEADER_SIZE = C.sizeof(WLAN_BSS_LIST_HEADER)
INTERFACE_INFO_SIZE = C.sizeof(WLAN_INTERFACE_INFO)
INTERFACE_LIST_HEADER_SIZE = C.sizeof(WLAN_INTERFACE_INFO_LIST_HEADER)
CONNECTION_ATTRS_SIZE = C.sizeof(WLAN_CONNECTION_ATTRIBUTES)

# WLAN_INTERFACE_STATE
STATE_NOT_READY = 0
STATE_CONNECTED = 1
STATE_NAMES = {
    0: "not ready",
    1: "connected",
    2: "ad hoc",
    3: "disconnecting",
    4: "disconnected",
    5: "associating",
    6: "discovering",
    7: "authenticating",
}
