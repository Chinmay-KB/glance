"""Diagnose WinUsb_Initialize against the live Lumia. Run from app/ venv."""
import ctypes
import ctypes.wintypes as wt

from wpmirror.device import enumerate_projection_devices

GENERIC_READ_WRITE = 0x80000000 | 0x40000000
FILE_SHARE_RW = 0x3
OPEN_EXISTING = 3


def gle_meaning(gle):
    k32 = ctypes.WinDLL("kernel32.dll")
    k32.FormatMessageW.restype = wt.LPWSTR
    k32.FormatMessageW.argtypes = [wt.DWORD, wt.LPCVOID, wt.DWORD, wt.DWORD,
                                   wt.LPWSTR, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    buf = ctypes.create_unicode_buffer(512)
    n = k32.FormatMessageW(0x1000, None, gle, 0, buf, 512, None)
    return buf.value.strip() if n else f"(no message for {gle})"


devs = enumerate_projection_devices()
print(f"devices found: {len(devs)}", flush=True)
if not devs:
    raise SystemExit("no device")
path = devs[0].device_path
print("path:", path, flush=True)

k32 = ctypes.WinDLL("kernel32.dll")
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CloseHandle.argtypes = [wt.HANDLE]

h = k32.CreateFileW(path, GENERIC_READ_WRITE, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
if h in (None, wt.HANDLE(-1).value):
    gle = ctypes.GetLastError()
    print(f"CreateFileW FAILED gle={gle}: {gle_meaning(gle)}", flush=True)
    raise SystemExit(1)
print("CreateFileW OK, handle:", h, flush=True)

wu = ctypes.WinDLL("winusb.dll")
wu.WinUsb_Initialize.restype = wt.BOOL
wu.WinUsb_Initialize.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]

husb = ctypes.c_void_p()
ok = wu.WinUsb_Initialize(h, ctypes.byref(husb))
gle = ctypes.GetLastError()
print(f"WinUsb_Initialize ok={ok} husb={husb.value} gle={gle}: {gle_meaning(gle)}", flush=True)

if ok:
    # bonus: dump pipe info
    class PIPE_INFO(ctypes.Structure):
        _fields_ = [("PipeType", ctypes.c_int), ("PipeId", ctypes.c_ubyte),
                    ("MaximumPacketSize", wt.USHORT)]
    wu.WinUsb_QueryInterfaceSettings.restype = wt.BOOL
    wu.WinUsb_QueryInterfaceSettings.argtypes = [ctypes.c_void_p, ctypes.c_ubyte,
                                                 ctypes.c_void_p]
    wu.WinUsb_QueryPipe.restype = wt.BOOL
    wu.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte,
                                    ctypes.POINTER(PIPE_INFO)]
    class IFD(ctypes.Structure):
        _fields_ = [(f"f{i}", ctypes.c_ubyte) for i in range(9)]
    ifd = IFD()
    r = wu.WinUsb_QueryInterfaceSettings(husb, 0, ctypes.byref(ifd))
    print(f"QueryInterfaceSettings ok={r} bNumEndpoints={ifd.f4}", flush=True)
    for i in range(ifd.f4):
        pi = PIPE_INFO()
        q = wu.WinUsb_QueryPipe(husb, 0, i, ctypes.byref(pi))
        print(f"  pipe[{i}] ok={q} type={pi.PipeType} id=0x{pi.PipeId:02x} maxpkt={pi.MaximumPacketSize}", flush=True)
    wu.WinUsb_Free.argtypes = [ctypes.c_void_p]
    wu.WinUsb_Free(husb)

k32.CloseHandle(h)
print("done", flush=True)
