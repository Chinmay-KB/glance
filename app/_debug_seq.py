"""Faithful replica of CWP81ProjectionClient::Initialize + ReadImageAsync sequence."""
import ctypes
import ctypes.wintypes as wt
import time

from wpmirror.device import enumerate_projection_devices
from wpmirror.framesource.wp81_usb import (_OVERLAPPED, MAX_BUFFER, CTL_NOTIFY,
                                           CTL_READY, WINUSB_SETUP_PACKET)

devs = enumerate_projection_devices()
assert devs, "no projection device"
print("device:", devs[0].description, flush=True)

k32 = ctypes.WinDLL("kernel32.dll")
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CreateEventW.restype = wt.HANDLE
k32.CreateEventW.argtypes = [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]
k32.WaitForSingleObject.restype = wt.DWORD
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]

h = k32.CreateFileW(devs[0].device_path, 0x80000000 | 0x40000000, 0x3, None, 3,
                    0x40000000, None)  # FILE_FLAG_OVERLAPPED
assert h not in (None, wt.HANDLE(-1).value), "CreateFileW failed"
print("handle ok", flush=True)

wu = ctypes.WinDLL("winusb.dll")
wu.WinUsb_Initialize.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
husb = ctypes.c_void_p()
assert wu.WinUsb_Initialize(h, ctypes.byref(husb)), f"init gle={ctypes.GetLastError()}"
wu.WinUsb_ResetPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
wu.WinUsb_AbortPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]

# pipes: index 0 = data, index 1 = control (original mapping)
class PIPE_INFO(ctypes.Structure):
    _fields_ = [("PipeType", ctypes.c_int), ("PipeId", ctypes.c_ubyte),
                ("MaximumPacketSize", wt.USHORT)]
wu.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte,
                                ctypes.POINTER(PIPE_INFO)]
pdata, pctl = PIPE_INFO(), PIPE_INFO()
wu.WinUsb_QueryPipe(husb, 0, 0, ctypes.byref(pdata))
wu.WinUsb_QueryPipe(husb, 0, 1, ctypes.byref(pctl))
pipe_data, pipe_ctl = pdata.PipeId, pctl.PipeId
print(f"pipes: data=0x{pipe_data:02x} ctl=0x{pctl.PipeId:02x}", flush=True)

one = ctypes.c_ubyte(1)
wu.WinUsb_SetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ulong,
                                    ctypes.c_ulong, ctypes.c_void_p]
wu.WinUsb_SetPipePolicy(husb, pipe_ctl, 7, 1, ctypes.byref(one))
wu.WinUsb_SetPipePolicy(husb, pipe_data, 7, 1, ctypes.byref(one))

# original convention: NULL overlapped, real bytes-ptr (works on Win10 per the live exe)
wu.WinUsb_ControlTransfer.restype = wt.BOOL
wu.WinUsb_ControlTransfer.argtypes = [ctypes.c_void_p, WINUSB_SETUP_PACKET,
                                      ctypes.c_void_p, ctypes.c_ulong,
                                      ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]


def ctl(code, label):
    pkt = WINUSB_SETUP_PACKET(RequestType=0x21, Request=code)
    got = ctypes.c_ulong(0)
    t0 = time.perf_counter()
    ok = bool(wu.WinUsb_ControlTransfer(husb, pkt, None, 0, ctypes.byref(got), None))
    print(f"{label}: ok={ok} got={got.value} ({(time.perf_counter()-t0)*1000:.1f}ms)", flush=True)
    return ok


def ctl_overlapped(code, label, timeout_ms=5000):
    pkt = WINUSB_SETUP_PACKET(RequestType=0x21, Request=code)
    ev = k32.CreateEventW(None, True, False, None)
    ov = _OVERLAPPED(hEvent=ev)
    t0 = time.perf_counter()
    ok = bool(wu.WinUsb_ControlTransfer(husb, pkt, None, 0, None, ctypes.byref(ov)))
    gle = ctypes.GetLastError()
    if not ok and gle == 997:  # IO_PENDING
        wr = k32.WaitForSingleObject(ev, timeout_ms)
        if wr == 0x102:
            print(f"{label}: TIMEOUT {timeout_ms}ms", flush=True)
            k32.CancelIoEx(h, None)
            k32.CloseHandle(ev)
            return False
        got = ctypes.c_ulong(0)
        k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                            ctypes.POINTER(ctypes.c_ulong), wt.BOOL]
        ok = bool(k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(got), False))
    elif not ok:
        print(f"{label}: immediate fail gle={gle}", flush=True)
        k32.CloseHandle(ev)
        return False
    print(f"{label}: ok=True ({(time.perf_counter()-t0)*1000:.1f}ms)", flush=True)
    k32.CloseHandle(ev)
    return True


print("--- NOTIFY (orig convention) ---", flush=True)
if not ctl(CTL_NOTIFY, "NOTIFY"):
    raise SystemExit("NOTIFY failed")
wu.WinUsb_ResetPipe(husb, pipe_ctl)
wu.WinUsb_ResetPipe(husb, pipe_data)

buf = ctypes.create_string_buffer(MAX_BUFFER)
ev_read = k32.CreateEventW(None, True, False, None)
wu.WinUsb_ReadPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p,
                               ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                               ctypes.POINTER(_OVERLAPPED)]

for i in range(3):
    print(f"--- cycle {i} ---", flush=True)
    # READY with the ORIGINAL convention first; fall back to overlapped
    if not ctl(CTL_READY, "READY(orig)"):
        print("falling back to overlapped READY", flush=True)
        if not ctl_overlapped(CTL_READY, "READY(ovl)"):
            continue
    # immediately queue the bulk read (original behavior)
    ov = _OVERLAPPED(hEvent=ev_read)
    t0 = time.perf_counter()
    ok = bool(wu.WinUsb_ReadPipe(husb, pipe_data, buf, MAX_BUFFER, None, ctypes.byref(ov)))
    gle = ctypes.GetLastError()
    if not ok and gle != 997:
        print(f"ReadPipe immediate fail gle={gle}", flush=True)
        continue
    wr = k32.WaitForSingleObject(ev_read, 5000)
    dt = time.perf_counter() - t0
    if wr == 0x102:
        print(f"read: TIMEOUT 5s", flush=True)
        wu.WinUsb_AbortPipe(husb, pipe_data)
        k32.WaitForSingleObject(ev_read, 2000)
        continue
    got = ctypes.c_ulong(0)
    k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                        ctypes.POINTER(ctypes.c_ulong), wt.BOOL]
    k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(got), False)
    fourcc = int.from_bytes(buf.raw[:4], "little")
    print(f"read: {got.value} bytes in {dt:.3f}s, fourcc=0x{fourcc:08x}", flush=True)

k32.CloseHandle(ev_read)
print("done", flush=True)
