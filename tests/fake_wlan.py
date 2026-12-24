"""A fake wlanapi.dll for tests. Works on any OS: it speaks ctypes pointers."""

from __future__ import annotations

import ctypes


class FakeDll:
    """Records every call; allocates buffers like WlanAlloc and checks they are freed once."""

    HANDLE = 0x1234

    def __init__(self) -> None:
        self.codes: dict[str, int] = {}
        self.query_codes: dict[int, int] = {}
        self.query_data: dict[int, bytes] = {}
        self.iface_bytes = b""
        self.bss_bytes = b""
        self.calls: list[str] = []
        self.opened = 0
        self.closed = 0
        self.freed: list[int] = []
        self.allocated: dict[int, ctypes.Array] = {}
        self.sizes: dict[int, int] = {}

    # -- helpers
    def _alloc(self, data: bytes) -> int:
        buf = ctypes.create_string_buffer(data, max(len(data), 1))
        addr = ctypes.addressof(buf)
        self.allocated[addr] = buf
        self.sizes[addr] = len(data)
        return addr

    def string_at(self, addr, size=-1):
        """Stand-in for ctypes.string_at that never touches memory outside a live block.

        A missing bounds guard or a read after free becomes an AssertionError, not a
        native crash.
        """
        assert addr in self.allocated, f"read from an address that was never allocated: {addr}"
        assert addr not in self.freed, "read after free"
        assert 0 <= size <= self.sizes[addr], (
            f"read of {size} bytes from a {self.sizes[addr]}-byte block"
        )
        return bytes(self.allocated[addr].raw[:size])

    def leaked(self) -> list[int]:
        return sorted(set(self.allocated) - set(self.freed))

    # -- the WLAN API surface
    def WlanOpenHandle(self, version, reserved, p_negotiated, p_handle):
        self.calls.append("open")
        code = self.codes.get("open", 0)
        if code:
            return code
        p_negotiated.contents.value = 2
        p_handle.contents.value = self.HANDLE
        self.opened += 1
        return 0

    def WlanCloseHandle(self, handle, reserved):
        self.calls.append("close")
        assert handle.value == self.HANDLE
        self.closed += 1
        return 0

    def WlanEnumInterfaces(self, handle, reserved, p_list):
        self.calls.append("enum")
        code = self.codes.get("enum", 0)
        if code:
            return code
        p_list.contents.value = self._alloc(self.iface_bytes)
        return 0

    def WlanScan(self, handle, p_guid, a, b, c):
        self.calls.append("scan")
        self.last_guid = bytes(p_guid.contents)
        return self.codes.get("scan", 0)

    def WlanGetNetworkBssList(self, handle, p_guid, ssid, bss_type, secure, reserved, p_list):
        self.calls.append("bsslist")
        self.last_bss_type = bss_type
        code = self.codes.get("bsslist", 0)
        if code:
            return code
        p_list.contents.value = self._alloc(self.bss_bytes)
        return 0

    def WlanQueryInterface(self, handle, p_guid, opcode, reserved, p_size, p_data, p_type):
        self.calls.append(f"query{opcode}")
        code = self.query_codes.get(opcode, 0)
        if code:
            return code
        data = self.query_data[opcode]
        p_size.contents.value = len(data)
        p_data.contents.value = self._alloc(data)
        return 0

    def WlanFreeMemory(self, ptr):
        self.calls.append("free")
        addr = ptr.value
        assert addr in self.allocated, "freeing memory that was never allocated"
        assert addr not in self.freed, "double free"
        self.freed.append(addr)
