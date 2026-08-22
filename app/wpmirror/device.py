"""Detection of Windows-Phone-8.1 USB projection devices.

Port of reference FindUsbDev.cpp: enumerate devices presenting the Microsoft
OS-descriptor WinUSB interface GUID used by WP8.1 "project my screen":

    {31648E59-6FCB-4D81-9C97-D00999B0459A}

Pure ctypes against setupapi.dll — works with or without a phone attached.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import dataclass

PROJECTION_GUID = "{31648E59-6FCB-4D81-9C97-D00999B0459A}"

_DIGCF_PRESENT = 0x00000002
_DIGCF_DEVICEINTERFACE = 0x00000010

# DEVPKEY_Device_BusReportedDeviceDesc  {A45C254E-DF1C-4EFD-8020-67D146A850E0}, pid 14
# (built inline in _bus_reported_desc below)

# Build DEVPROPKEY properly instead (fmtid is a GUID struct).
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(s: str) -> _GUID:
    s = s.strip("{}")
    p = s.split("-")
    g = _GUID()
    g.Data1 = int(p[0], 16)
    g.Data2 = int(p[1], 16)
    g.Data3 = int(p[2], 16)
    rest = p[3] + p[4]
    for i in range(8):
        g.Data4[i] = int(rest[i * 2:i * 2 + 2], 16)
    return g


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", _GUID),
                ("Flags", wt.DWORD), ("Reserved", ctypes.POINTER(wt.ULONG))]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("ClassGuid", _GUID), ("DevInst", wt.DWORD),
                ("Reserved", ctypes.POINTER(wt.ULONG))]


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", wt.DWORD)]


@dataclass
class ProjectionDevice:
    device_path: str      # what CreateFileW wants
    description: str      # bus-reported description (e.g. "RM-875|...")
    index: int

    def __str__(self) -> str:
        return f"[{self.index}] {self.description or '<unnamed>'}\n    {self.device_path}"


def _setupapi():
    setupapi = ctypes.WinDLL("setupapi.dll")
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                     ctypes.POINTER(_GUID), wt.DWORD,
                                                     ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p,
                                                          ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                          ctypes.c_void_p, wt.DWORD,
                                                          ctypes.POINTER(wt.DWORD),
                                                          ctypes.POINTER(SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)]
    setupapi.SetupDiGetDevicePropertyW.restype = wt.BOOL
    setupapi.SetupDiGetDevicePropertyW.argtypes = [ctypes.c_void_p,
                                                   ctypes.POINTER(SP_DEVINFO_DATA),
                                                   ctypes.POINTER(DEVPROPKEY),
                                                   ctypes.POINTER(wt.DWORD),
                                                   ctypes.c_void_p, wt.DWORD,
                                                   ctypes.POINTER(wt.DWORD), wt.DWORD]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    return setupapi


def enumerate_projection_devices() -> list[ProjectionDevice]:
    """List present devices exposing the WP8.1 projection interface. Empty list
    when nothing is plugged in (or projection not enabled on the phone)."""
    setupapi = _setupapi()
    guid = _guid(PROJECTION_GUID)
    hinfo = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                          _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE)
    if not hinfo:
        return []
    found: list[ProjectionDevice] = []
    try:
        idx = 0
        while True:
            di = SP_DEVICE_INTERFACE_DATA()
            di.cbSize = ctypes.sizeof(di)
            if not setupapi.SetupDiEnumDeviceInterfaces(hinfo, None, ctypes.byref(guid), idx, ctypes.byref(di)):
                break  # ERROR_NO_MORE_ITEMS -> done
            dev = SP_DEVINFO_DATA()
            dev.cbSize = ctypes.sizeof(dev)
            setupapi.SetupDiEnumDeviceInfo(hinfo, idx, ctypes.byref(dev))

            needed = wt.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(hinfo, ctypes.byref(di), None, 0,
                                                      ctypes.byref(needed), None)
            if needed.value == 0:
                idx += 1
                continue
            buf = (ctypes.c_char * needed.value)()
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W: DWORD cbSize + WCHAR path[1].
            # Required cbSize is 6 on x86, 8 on x64 (struct alignment) — getting
            # this wrong makes the call fail and the device silently vanish.
            cbsize = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.memmove(buf, ctypes.byref(wt.DWORD(cbsize)), 4)
            ok = setupapi.SetupDiGetDeviceInterfaceDetailW(hinfo, ctypes.byref(di), buf,
                                                           needed.value, None, ctypes.byref(dev))
            path = ""
            if ok:
                # path starts right after the DWORD cbSize field
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4).split("\x00")[0]

            desc = _bus_reported_desc(setupapi, hinfo, dev)
            if path:
                found.append(ProjectionDevice(device_path=path, description=desc, index=idx))
            idx += 1
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hinfo)
    return found


def _bus_reported_desc(setupapi, hinfo, dev: SP_DEVINFO_DATA) -> str:
    key = DEVPROPKEY(_guid("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)

    proptype = wt.DWORD(0)
    needed = wt.DWORD(0)
    setupapi.SetupDiGetDevicePropertyW(hinfo, ctypes.byref(dev), ctypes.byref(key),
                                       ctypes.byref(proptype), None, 0, ctypes.byref(needed), 0)
    if needed.value == 0:
        return ""
    buf = (ctypes.c_byte * needed.value)()
    if not setupapi.SetupDiGetDevicePropertyW(hinfo, ctypes.byref(dev), ctypes.byref(key),
                                              ctypes.byref(proptype), buf, needed.value,
                                              None, 0):
        return ""
    return ctypes.wstring_at(buf, (needed.value // 2) - 1).rstrip("\x00") if needed.value else ""


if __name__ == "__main__":
    devs = enumerate_projection_devices()
    if devs:
        print(f"{len(devs)} projection device(s):")
        for d in devs:
            print(d)
    else:
        print("No WP8.1 projection device present "
              "(plug in Lumia with Settings > project my screen enabled over USB).")
