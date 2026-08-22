"""FrameSource registry/factory."""
from __future__ import annotations

from .base import Frame, FrameSource, SourceError, SourceInfo
from .fake import FakePhone


def make_source(kind: str, *, exe_path: str | None = None, fps: float = 30.0,
                allow_fake_fallback: bool = False):
    """kind: 'usb' | 'exe' | 'fake' | 'auto'.

    'auto': USB projection device present -> usb; legacy exe exists -> exe;
    else raise unless allow_fake_fallback (then FakePhone with a warning).
    """
    kind = kind.lower()
    if kind == "fake":
        return FakePhone(fps=fps)

    if kind in ("auto", "usb"):
        from ..device import enumerate_projection_devices
        devs = enumerate_projection_devices()
        if kind == "usb":
            from .wp81_usb import UsbFrameSource
            return UsbFrameSource(devs[0].device_path if devs else None)
        if devs:
            from .wp81_usb import UsbFrameSource
            src = UsbFrameSource(devs[0].device_path)
            return src

    if kind in ("auto", "exe"):
        from .legacy_exe import DEFAULT_EXE, LegacyExeWindowSource
        import os
        p = exe_path or DEFAULT_EXE
        if os.path.isfile(p):
            return LegacyExeWindowSource(exe_path=p, fps=fps)
        if kind == "exe":
            raise SourceError(f"legacy exe not found: {p}")

    if kind == "auto" and allow_fake_fallback:
        print("[auto] no USB projection device and no legacy exe -> FAKE source "
              "(synthetic screen)", flush=True)
        return FakePhone(fps=fps)

    raise SourceError(
        f"No usable frame source for kind={kind!r}. "
        "Plug in the Lumia with Settings > project my screen enabled "
        "(usb), point at the legacy exe (exe), or pass --allow-fake.")


__all__ = ["Frame", "FrameSource", "SourceError", "SourceInfo",
           "FakePhone", "make_source"]
