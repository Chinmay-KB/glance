"""The FrameSource seam.

Every pixel that flows into viewer/screenshot/recorder comes from a
``FrameSource``, so all three backends (USB, legacy-exe window capture, fake)
are interchangeable and testable without hardware.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


# Orientation codes from the protocol (WP_SCR_ORI_* in WP81ProjectionCommon.h)
ORI_DEFAULT = 0
ORI_NORMAL = 1          # portrait
ORI_HORI_KEY_BACK = 2   # landscape, toward back key
ORI_HORI_KEY_SEARCH = 8 # landscape, toward search key

_LANDSCAPE = {ORI_HORI_KEY_BACK, ORI_HORI_KEY_SEARCH}


@dataclass
class Frame:
    """One phone-screen frame as RGB888 bytes (row-major, top-left origin)."""

    width: int
    height: int
    rgb: bytes            # width*height*3 bytes
    orientation: int = ORI_NORMAL
    bits: int = 32        # source color depth before conversion (16 on real USB path)
    timestamp: float = field(default_factory=time.time)
    source: str = "?"

    @property
    def is_landscape(self) -> bool:
        return self.orientation in _LANDSCAPE

    def rotated_rgb(self) -> tuple[int, int, bytes]:
        """Return (w, h, rgb) uprighted per orientation flag.

        Landscape frames come from the phone rotated 90°; which way depends on
        the key the rotation points at. If we guess wrong on live hardware it's
        a one-line flip.
        """
        if not self.is_landscape:
            return self.width, self.height, self.rgb
        import numpy as np
        img = np.frombuffer(self.rgb, dtype=np.uint8).reshape(self.height, self.width, 3)
        if self.orientation == ORI_HORI_KEY_BACK:
            img = np.rot90(img, k=-1)
        else:
            img = np.rot90(img, k=1)
        h, w = img.shape[:2]
        return w, h, img.tobytes()


@dataclass
class SourceInfo:
    name: str
    detail: str = ""


class FrameSource(ABC):
    """Context-managed frame producer. read_frame() returns None when no new
    frame is available yet; implementations should never raise for routine
    unavailability — raise SourceError for hard failures only."""

    info: SourceInfo

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def read_frame(self) -> Frame | None: ...

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class SourceError(RuntimeError):
    """Hard failure of a frame source (device gone, exe missing...)."""
