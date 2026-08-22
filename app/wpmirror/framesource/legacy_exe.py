"""Wrap the PROVEN 2014 binary: launch MyProjectionClient.exe and capture its
render window via GDI BitBlt. Frames flow into the modern pipeline (viewer,
screenshot, recorder) even though the pixel source is the old app."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import time

from .base import Frame, FrameSource, SourceInfo, SourceError

DEFAULT_EXE = r"C:\Users\Chinmay\Downloads\WinPhoneProjection\MyProjectionClient.exe"

_GW_HWNDFIRST = 0
_GW_HWNDLAST = 1


def _user32():
    u = ctypes.WinDLL("user32.dll")
    u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM), wt.LPARAM]
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [wt.HWND]
    return u


class LegacyExeWindowSource(FrameSource):
    """Attach to (or spawn) MyProjectionClient.exe and BitBlt its client area.

    fps is the *capture* rate; the exe itself renders at ~30fps internally.
    """

    def __init__(self, exe_path: str = DEFAULT_EXE, fps: float = 30.0,
                 launch: bool = True, attach_timeout: float = 15.0):
        self.exe_path = exe_path
        self.fps = max(1.0, min(fps, 60.0))
        self.launch = launch
        self.attach_timeout = attach_timeout
        self._proc = None
        self._hwnd = None
        self._t_next = 0.0
        self.info = SourceInfo(name="exe", detail=exe_path)
        self.window_title_hint = "MyProjectionClient"

    # -- process/window management -----------------------------------------
    def _find_window(self):
        u = _user32()
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(hwnd, lparam):
            pid = wt.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            match_pid = self._proc is None or pid.value == self._proc.pid
            if not match_pid or not u.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            if title and ("Projection" in title or "My" in title or self._proc is None):
                r = wt.RECT()
                if u.GetClientRect(hwnd, ctypes.byref(r)) and (r.right - r.left) > 50:
                    found.append((hwnd, title))
                    return False  # stop enumeration
            return True

        u.EnumWindows(cb, 0)
        return found[0] if found else None

    def open(self) -> None:
        import os
        if not os.path.isfile(self.exe_path):
            raise SourceError(
                f"Legacy exe not found: {self.exe_path}\n"
                "Point --exe at MyProjectionClient.exe from Downloads/WinPhoneProjection.")
        if self.launch:
            try:
                self._proc = subprocess.Popen([self.exe_path], cwd=os.path.dirname(self.exe_path))
                self.info.detail += f" (pid {self._proc.pid})"
            except OSError as e:
                raise SourceError(f"Failed to launch legacy exe: {e}")
        deadline = time.time() + self.attach_timeout
        while time.time() < deadline:
            hit = self._find_window()
            if hit:
                self._hwnd, title = hit
                self.info.detail += f' window "{title}"'
                break
            if self._proc and self._proc.poll() is not None:
                raise SourceError(
                    "Legacy exe exited immediately — phone likely not connected/"
                    "projection not enabled. Run it manually to see its dialog.")
            time.sleep(0.25)
        else:
            raise SourceError(
                "Could not find the legacy app's render window within "
                f"{self.attach_timeout:g}s. Launch it manually (phone plugged in) "
                "and retry with launch=False.")

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None
        self._hwnd = None

    def read_frame(self) -> Frame | None:
        if not self._hwnd:
            raise SourceError("LegacyExeWindowSource not open")
        now = time.perf_counter()
        if now < self._t_next:
            return None
        step = 1.0 / self.fps
        self._t_next = now + step

        frame = _bitblt_window(self._hwnd)
        if frame is None:
            raise SourceError("Lost the legacy render window (was it closed?)")
        frame.source = "exe"
        return frame


def _bitblt_window(hwnd) -> Frame | None:
    """GDI BitBlt of a window's client area -> RGB888 Frame."""
    gdi32 = ctypes.WinDLL("gdi32.dll")
    user32 = ctypes.WinDLL("user32.dll")
    r = wt.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None
    hdc_win = user32.GetDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)

    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    class BMI(ctypes.Structure):
        _fields_ = [("bmiHeader", BMIH), ("bmiColors", wt.DWORD * 3)]

    bmi = BMI()
    bmi.bmiHeader.biSize = ctypes.sizeof(BMIH)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h          # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0      # BI_RGB

    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if not hbmp or not bits.value:
        gdi32.DeleteDC(hdc_mem); user32.ReleaseDC(hwnd, hdc_win)
        return None
    old = gdi32.SelectObject(hdc_mem, hbmp)
    ok = gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_win, 0, 0, 0x00CC0020)  # SRCCOPY
    import numpy as np
    out = None
    if ok:
        img = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_ubyte)),
                                    shape=(h, w, 4))
        out = Frame(width=w, height=h, rgb=img[:, :, :3].copy().tobytes(),
                    orientation=1, bits=32, timestamp=time.time())
    gdi32.SelectObject(hdc_mem, old)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(hwnd, hdc_win)
    return out
