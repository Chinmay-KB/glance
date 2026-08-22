"""Standalone diagnostic for projection-interface enumeration. Run from app/ venv."""
import ctypes
import ctypes.wintypes as wt

GUID_STR = "{31648E59-6FCB-4D81-9C97-D00999B0459A}"
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def guid(s):
    p = s.strip("{}").split("-")
    g = GUID()
    g.Data1, g.Data2, g.Data3 = int(p[0], 16), int(p[1], 16), int(p[2], 16)
    rest = p[3] + p[4]
    for i in range(8):
        g.Data4[i] = int(rest[i * 2:i * 2 + 2], 16)
    return g


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", wt.DWORD), ("Reserved", ctypes.POINTER(wt.ULONG))]


print(f"sizeof(SP_DEVICE_INTERFACE_DATA) = {ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)} (expect 40 on x64)", flush=True)

s = ctypes.WinDLL("setupapi.dll")
s.SetupDiGetClassDevsW.restype = ctypes.c_void_p
s.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
s.SetupDiEnumDeviceInterfaces.restype = wt.BOOL
s.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.POINTER(GUID), wt.DWORD,
                                          ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
s.SetupDiDestroyDeviceInfoList.restype = wt.BOOL
s.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

g = guid(GUID_STR)
h = s.SetupDiGetClassDevsW(ctypes.byref(g), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
print("hinfo:", h, flush=True)
if not h:
    print("GetLastError:", ctypes.GetLastError(), flush=True)
    raise SystemExit(1)

for idx in range(8):
    di = SP_DEVICE_INTERFACE_DATA()
    di.cbSize = ctypes.sizeof(di)
    ok = s.SetupDiEnumDeviceInterfaces(h, None, ctypes.byref(g), idx, ctypes.byref(di))
    gle = ctypes.GetLastError()
    print(f"[{idx}] ok={ok} flags={di.Flags} gle={gle}", flush=True)
    if not ok:
        break

s.SetupDiDestroyDeviceInfoList(h)
print("done", flush=True)
