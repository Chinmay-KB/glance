"""Deterministic synthetic phone screen — the hardware-free development rig."""
from __future__ import annotations

import math
import struct
import time

from .base import Frame, FrameSource, SourceInfo


class FakePhone(FrameSource):
    """Animated 480x854 portrait 'phone' UI. Deterministic given (fps, t):
    moving color bars, a bouncing ball, running clock text rendered as blocks."""

    W, H = 480, 854

    def __init__(self, fps: float = 30.0):
        self.fps = fps
        self._t0 = time.perf_counter()
        self._next_t = 0.0
        self.info = SourceInfo(name="fake", detail=f"{self.W}x{self.H}@{fps:g} synthetic")

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def read_frame(self) -> Frame | None:
        now = time.perf_counter() - self._t0
        if now < self._next_t:
            return None
        # catch up without spiral-of-death
        step = 1.0 / self.fps
        if now - self._next_t > 0.25:
            self._next_t = now
        self._next_t += step
        w, h = self.W, self.H
        import numpy as np
        img = np.zeros((h, w, 3), dtype=np.uint8)
        yy, xx = np.mgrid[0:h, 0:w]

        bars = ((xx + (now * 60.0)) // (w // 6)).astype(np.int32) % 6
        palette = np.array([
            [200, 30, 30], [200, 140, 20], [40, 170, 50],
            [30, 120, 200], [120, 40, 190], [200, 200, 200],
        ], dtype=np.uint8)
        img[:] = palette[bars]

        # status bar
        img[:36] //= 3
        # bouncing ball
        bx = int((math.sin(now * 1.7) * 0.5 + 0.5) * (w - 80)) + 40
        by = int((abs(math.sin(now * 2.3)) ) * (h - 260)) + 130
        m = (xx - bx) ** 2 + (yy - by) ** 2 <= 38 ** 2
        img[m] = (250, 250, 255)
        # clock digits block: seconds%10 as N filled cells
        secs = int(now)
        n = secs % 10
        cell = 34
        x0, y0 = w - 40 - n * cell, 60
        m2 = (xx >= x0) & (xx < x0 + n * cell) & (yy >= y0) & (yy < y0 + cell)
        img[m2] = (20, 20, 20)
        # progress line sweeping bottom
        yline = h - 60
        xr = int((now * 120) % w)
        img[yline:yline + 8, :xr] = (255, 255, 0)

        return Frame(width=w, height=h, rgb=img.tobytes(),
                     orientation=1, bits=32, timestamp=time.time(), source="fake")


def make_fake_source(**kw) -> FakePhone:
    return FakePhone(**kw)


# Re-export for factory convenience
assert struct.calcsize("P")  # keep struct import used on non-Windows test runs
