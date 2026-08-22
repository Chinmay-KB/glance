"""Minimal repro: does WinUsb_Initialize segfault, and where? Run with -X faulthandler."""
import ctypes
import ctypes.wintypes as wt

from wpmirror.device import enumerate_projection_devices

devs = enumerate_projection_devices()
assert devs, "no device"
path = devs[0].device_path
print("path:", path, flush=True)

k32 = ctypes.WinDLL("kernel32.dll")
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
FILE_FLAG_OVERLAPPED = 0x40000000
h = k32.CreateFileW(path, 0x80000000 | 0x40000000, 0x3, None, 3, FILE_FLAG_OVERLAPPED, None)
assert h not in (None, wt.HANDLE(-1).value), f"CreateFileW failed {ctypes.GetLastError()}"
print("handle:", h, flush=True)

wu = ctypes.WinDLL("winusb.dll", mode=ctypes.RTLD_LOCAL if hasattr(ctypes, "RTLD_LOCAL") else 0)
wu.WinUsb_Initialize.restype = wt.BOOL
wu.WinUsb_Initialize.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
print("calling WinUsb_Initialize...", flush=True)
husb = ctypes.c_void_p()
ok = wu.WinUsb_Initialize(h, ctypes.byref(husb))
print("ok:", ok, "gle:", ctypes.GetLastError(), "iface:", husb.value, flush=True)
