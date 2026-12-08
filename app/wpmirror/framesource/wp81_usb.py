"""Pure-Python WinUSB transport for the WP8.1 'project my screen' protocol.

Faithful port of reference WP81ProjectionClientImpl.cpp / FindUsbDev.cpp /
WP81ProjectionCommon.h (READ-ONLY copy under ../reference/). No driver install,
no compiler: talks to winusb.dll via ctypes.

Protocol recap (from the 2014 source):
  * device interface GUID {31648E59-6FCB-4D81-9C97-D00999B0459A}, two bulk pipes
  * Initialize: WinUsb_Initialize, SHORT_PACKET_TERMINATE policy on both pipes,
    control transfer RequestType=0x21 Request=NOTIFY(2) -> phone shows consent UI,
    pipe reset both ways
  * per frame: control transfer Request=READY(3), then bulk read up to 0xC8600
  * frame buffer: header struct WP_SCRREN_TO_PC_DATA at offset 0, pixel data at
    +0x200; fourcc 0x44555608, flags must be 2, RGB565 unless dwImageBits says else.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time

from ..device import enumerate_projection_devices
from .base import Frame, FrameSource, SourceInfo, SourceError

FOURCC = 0x44555608
HEADER_OFFSET = 0x200
MAX_BUFFER = 0xC8600          # 854*480*2 rounded to 512-align + header
CTL_NOTIFY, CTL_READY, CTL_FORCE = 2, 3, 4
_SHORT_PACKET_TERMINATE = 7   # WINUSB_PIPE_POLICY


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    p = s.strip("{}").split("-")
    g = _GUID()
    g.Data1, g.Data2, g.Data3 = int(p[0], 16), int(p[1], 16), int(p[2], 16)
    rest = p[3] + p[4]
    for i in range(8):
        g.Data4[i] = int(rest[i * 2:i * 2 + 2], 16)
    return g


class WINUSB_SETUP_PACKET(ctypes.Structure):
    _fields_ = [("RequestType", ctypes.c_ubyte), ("Request", ctypes.c_ubyte),
                ("Value", wt.USHORT), ("Index", wt.USHORT), ("Length", wt.USHORT)]


class WINUSB_PIPE_INFORMATION(ctypes.Structure):
    _fields_ = [("PipeType", ctypes.c_int), ("PipeId", ctypes.c_ubyte),
                ("MaximumPacketSize", wt.USHORT)]


class USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
    _fields_ = [("bLength", ctypes.c_ubyte), ("bDescriptorType", ctypes.c_ubyte),
                ("bInterfaceNumber", ctypes.c_ubyte), ("bAlternateSetting", ctypes.c_ubyte),
                ("bNumEndpoints", ctypes.c_ubyte), ("bInterfaceClass", ctypes.c_ubyte),
                ("bInterfaceSubClass", ctypes.c_ubyte), ("bInterfaceProtocol", ctypes.c_ubyte),
                ("iInterface", ctypes.c_ubyte)]


_GENERIC_READ_WRITE = 0x80000000 | 0x40000000
_FILE_SHARE_RW = 0x1 | 0x2
_OPEN_EXISTING = 3
_INVALID_HANDLE = wt.HANDLE(-1).value
# winusb.sys requires handles opened with FILE_FLAG_OVERLAPPED; without it
# WinUsb_Initialize fails with ERROR_INVALID_HANDLE (6) on Win10 x64.
_FILE_FLAG_OVERLAPPED = 0x40000000
_ERROR_IO_PENDING = 997
_ERROR_OPERATION_ABORTED = 995


class _OVERLAPPED(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("Pointer", ctypes.c_void_p), ("Offset", wt.DWORD),
                    ("OffsetHigh", wt.DWORD)]
    _anonymous_ = ("u",)
    _fields_ = [("Internal", ctypes.POINTER(wt.ULONG)),
                ("InternalHigh", ctypes.POINTER(wt.ULONG)), ("u", _U),
                ("hEvent", wt.HANDLE)]


def _winusb():
    k32 = ctypes.WinDLL("kernel32.dll")
    k32.CreateFileW.restype = wt.HANDLE
    k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                                wt.DWORD, wt.DWORD, wt.HANDLE]
    k32.CloseHandle.argtypes = [wt.HANDLE]
    wu = ctypes.WinDLL("winusb.dll")
    wu.WinUsb_Initialize.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    wu.WinUsb_Free.argtypes = [ctypes.c_void_p]
    wu.WinUsb_QueryInterfaceSettings.argtypes = [ctypes.c_void_p, ctypes.c_ubyte,
                                                 ctypes.POINTER(USB_INTERFACE_DESCRIPTOR)]
    wu.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte,
                                    ctypes.POINTER(WINUSB_PIPE_INFORMATION)]
    wu.WinUsb_SetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ulong,
                                        ctypes.c_ulong, ctypes.c_void_p]
    wu.WinUsb_ControlTransfer.argtypes = [ctypes.c_void_p, WINUSB_SETUP_PACKET,
                                          ctypes.c_void_p, ctypes.c_ulong,
                                          ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
    wu.WinUsb_ReadPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p,
                                   ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
    wu.WinUsb_ResetPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    wu.WinUsb_AbortPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                        ctypes.POINTER(ctypes.c_ulong), wt.BOOL]
    k32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]
    k32.CreateEventW.restype = wt.HANDLE
    k32.CreateEventW.argtypes = [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    k32.WaitForSingleObject.restype = wt.DWORD
    k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    return k32, wu


def parse_frame_header(buf: memoryview | bytes):
    """Parse WP_SCRREN_TO_PC_DATA. Returns dict or None if not a valid frame."""
    import struct
    if len(buf) < HEADER_OFFSET:
        return None
    fourcc, flags, length, unk0, unk1, unk2, bits, unk3 = struct.unpack_from("<8I", buf)
    raw_w, raw_h, disp_w, disp_h, ori = struct.unpack_from("<5H", buf, 32)
    if fourcc != FOURCC or flags != 2 or length == 0:
        return None
    return {
        "length": length, "bits": bits, "raw": (raw_w, raw_h),
        "display": (disp_w, disp_h), "orientation": ori,
    }


def rgb565_to_rgb888(data: bytes, width: int, height: int) -> bytes:
    """RGB565 little-endian rows -> RGB888. (If live colors look swapped,
    this is where a BGR flag goes.)"""
    import numpy as np
    rlut = np.array([(v * 255 + 15) // 31 for v in range(32)], dtype=np.uint8)
    glut = np.array([(v * 255 + 31) // 63 for v in range(64)], dtype=np.uint8)
    px = np.frombuffer(data, dtype="<u2", count=width * height).reshape(height, width)
    out = np.empty((height, width, 3), dtype=np.uint8)
    out[:, :, 0] = rlut[(px >> 11) & 0x1F]
    out[:, :, 1] = glut[(px >> 5) & 0x3F]
    out[:, :, 2] = rlut[px & 0x1F]
    return out.tobytes()


class UsbFrameSource(FrameSource):
    """Direct USB projection transport. open() raises SourceError when no phone
    is present / projection disabled — callers should degrade to another source."""

    def __init__(self, device_path: str | None = None):
        self.device_path = device_path
        self._hfile = None
        self._husb = None
        self._pipe_data = None      # PipeId
        self._pipe_ctl = None
        self._buf = ctypes.create_string_buffer(MAX_BUFFER)
        self._stop = threading.Event()
        self._read_lock = threading.Lock()
        self.info = SourceInfo(name="usb", detail=device_path or "(auto)")

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        k32, wu = _winusb()
        self._k32, self._wu = k32, wu

        path = self.device_path
        if not path:
            devs = enumerate_projection_devices()
            if not devs:
                raise SourceError(
                    "No WP8.1 projection device found over USB.\n"
                    "Plug the Lumia in with Settings > project my screen enabled.")
            path = devs[0].device_path
            self.info.detail = path

        h = k32.CreateFileW(path, _GENERIC_READ_WRITE, _FILE_SHARE_RW, None,
                            _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None)
        if h == _INVALID_HANDLE or h is None:
            raise SourceError(f"CreateFileW failed ({ctypes.GetLastError()}) for {path}")
        self._hfile = h

        husb = ctypes.c_void_p()
        if not wu.WinUsb_Initialize(h, ctypes.byref(husb)) or not husb.value:
            raise SourceError("WinUsb_Initialize failed — is winusb.sys bound to the phone?")
        self._husb = husb

        ifd = USB_INTERFACE_DESCRIPTOR()
        if not wu.WinUsb_QueryInterfaceSettings(husb, 0, ctypes.byref(ifd)):
            raise SourceError("WinUsb_QueryInterfaceSettings failed")
        if ifd.bNumEndpoints != 2:
            raise SourceError(f"Expected 2 endpoints (ctl+data), got {ifd.bNumEndpoints}")

        pd, pc = WINUSB_PIPE_INFORMATION(), WINUSB_PIPE_INFORMATION()
        wu.WinUsb_QueryPipe(husb, 0, 0, ctypes.byref(pd))
        wu.WinUsb_QueryPipe(husb, 0, 1, ctypes.byref(pc))
        USBD_PIPE_TYPE_BULK = 2  # UsbdPipeTypeControl=0, Isoch=1, Bulk=2, Interrupt=3
        if pd.PipeType != USBD_PIPE_TYPE_BULK or pc.PipeType != USBD_PIPE_TYPE_BULK:
            raise SourceError("Pipes are not bulk — not a projection interface")
        self._pipe_data, self._pipe_ctl = pd.PipeId, pc.PipeId

        one = ctypes.c_ubyte(1)
        for pid in (self._pipe_data, self._pipe_ctl):
            if not wu.WinUsb_SetPipePolicy(husb, pid, _SHORT_PACKET_TERMINATE, 1, ctypes.byref(one)):
                raise SourceError("WinUsb_SetPipePolicy(SHORT_PACKET_TERMINATE) failed")

        if not self._control(CTL_NOTIFY,
                             what="NOTIFY (projection consent)"):
            raise SourceError("NOTIFY control transfer failed")
        wu.WinUsb_ResetPipe(husb, self._pipe_ctl)
        wu.WinUsb_ResetPipe(husb, self._pipe_data)

    def close(self) -> None:
        self._stop.set()
        with self._read_lock:
            if self._husb:
                try:
                    self._wu.WinUsb_AbortPipe(self._husb, self._pipe_data)
                except Exception:
                    pass
                try:
                    self._wu.WinUsb_Free(self._husb)
                except Exception:
                    pass
                self._husb = None
            if self._hfile not in (None, _INVALID_HANDLE):
                self._k32.CloseHandle(self._hfile)
                self._hfile = None

    def force_orientation(self, value: int) -> bool:
        """FORCE control code (menu Display options in the old app)."""
        return self._control(CTL_FORCE, value=value)

    # -- low level ----------------------------------------------------------
    def _control(self, request: int, value: int = 0,
                 what: str = "control transfer") -> bool:
        # Faithful to the 2014 client: plain blocking call, real length
        # pointer, NO overlapped — even though the handle is overlapped-
        # flagged. The fully-overlapped variant (NULL length ptr) hangs
        # indefinitely against this winusb driver state; the original
        # convention completes in <5ms and has run on Win10 for a decade.
        pkt = WINUSB_SETUP_PACKET(RequestType=0x21, Request=request, Value=value)
        got = ctypes.c_ulong(0)
        t0 = time.perf_counter()
        if not self._wu.WinUsb_ControlTransfer(self._husb, pkt, None, 0,
                                               ctypes.byref(got), None):
            raise SourceError(f"{what} failed (gle={ctypes.GetLastError()})")
        dt = time.perf_counter() - t0
        if dt > 10.0:
            raise SourceError(f"{what} stalled {dt:.1f}s — replug the phone")
        return True

    def _read_pipe(self, timeout: float = 5.0) -> int | None:
        """Overlapped WinUsb_ReadPipe into self._buf. Returns bytes read or None."""
        ev = self._k32.CreateEventW(None, True, False, None)
        if not ev:
            raise SourceError("CreateEventW failed")
        try:
            ov = _OVERLAPPED(hEvent=ev)
            ok = self._wu.WinUsb_ReadPipe(self._husb, self._pipe_data, self._buf,
                                          MAX_BUFFER, None, ctypes.byref(ov))
            if not ok:
                gle = ctypes.GetLastError()
                if gle != _ERROR_IO_PENDING:
                    return None
            wr = self._k32.WaitForSingleObject(ev, int(timeout * 1000))
            if wr == 0x00000102:  # WAIT_TIMEOUT
                self._k32.CancelIoEx(self._hfile, None)
                self._k32.WaitForSingleObject(ev, 2000)
                return None
            got = ctypes.c_ulong(0)
            if not self._k32.GetOverlappedResult(self._hfile, ctypes.byref(ov),
                                                 ctypes.byref(got), False):
                return None
            return got.value
        finally:
            self._k32.CloseHandle(ev)

    def read_frame(self) -> Frame | None:
        if not self._husb:
            raise SourceError("UsbFrameSource not open")
        if self._stop.is_set():
            return None
        with self._read_lock:
            if not self._control(CTL_READY, what="READY"):
                raise SourceError("READY control transfer failed")
            t0 = time.perf_counter()
            got = self._read_pipe()
            dt = time.perf_counter() - t0
            self._last_dt = dt
            if not got or got < HEADER_OFFSET:
                return None
        hdr = parse_frame_header(memoryview(self._buf)[:got])
        if hdr is None:
            return None
        w, hh = hdr["display"]
        bits = hdr["bits"]
        nbytes = w * hh * (bits // 8)
        addr = ctypes.addressof(self._buf) + HEADER_OFFSET
        raw = ctypes.string_at(addr, min(nbytes, max(got - HEADER_OFFSET, 0)))
        if len(raw) < nbytes:
            return None
        if bits == 16:
            rgb = rgb565_to_rgb888(raw, w, hh)
        elif bits == 24:
            import numpy as np
            img = np.frombuffer(raw, dtype=np.uint8).reshape(hh, w, 3)[:, :, ::-1]
            rgb = np.ascontiguousarray(img).tobytes()
        elif bits == 32:
            import numpy as np
            img = np.frombuffer(raw, dtype=np.uint8).reshape(hh, w, 4)[:, :, :3]
            rgb = img.tobytes()
        else:
            return None
        return Frame(width=w, height=hh, rgb=rgb, orientation=hdr["orientation"],
                     bits=bits, timestamp=time.time(), source="usb")

    def read_raw(self):
        """One READY + bulk read, returned unconverted for lossless capture.

        Hot-path rules (see rawcapture.py): send READY, read, stamp, copy.
        No RGB conversion, no allocation beyond one bytes copy of the transfer.
        ``t_done_ns`` is taken the instant the read completes. Returns a
        RawPull with status 'ok' | 'empty' (nothing within the timeout) |
        'bad-header'.
        """
        from ..rawcapture import RawPull
        if not self._husb:
            raise SourceError("UsbFrameSource not open")
        if self._stop.is_set():
            return None
        with self._read_lock:
            t_ready = time.perf_counter_ns()
            if not self._control(CTL_READY, what="READY"):
                raise SourceError("READY control transfer failed")
            got = self._read_pipe()
            t_done = time.perf_counter_ns()
            self._last_dt = (t_done - t_ready) / 1e9
            if not got or got < HEADER_OFFSET:
                return RawPull(t_ready, t_done, "empty")
            payload = ctypes.string_at(ctypes.addressof(self._buf), got)
        hdr = parse_frame_header(memoryview(payload)[:HEADER_OFFSET])
        if hdr is None or hdr["bits"] not in (16, 24, 32):
            return RawPull(t_ready, t_done, "bad-header", payload)
        w, h = hdr["display"]
        if got - HEADER_OFFSET < w * h * (hdr["bits"] // 8):
            return RawPull(t_ready, t_done, "bad-header", payload)
        return RawPull(t_ready, t_done, "ok", payload, w, h, hdr["bits"],
                       hdr["orientation"])

    @property
    def last_read_seconds(self) -> float:
        return getattr(self, "_last_dt", 0.0)
