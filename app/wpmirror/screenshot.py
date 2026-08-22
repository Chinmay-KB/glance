"""PNG screenshot capture with a JSON metadata sidecar."""
from __future__ import annotations

import json
from pathlib import Path

from .framesource.base import Frame


def save_screenshot(frame: Frame, path: str | Path, upright: bool = True) -> Path:
    """Write frame as PNG (+ '<path>.json' sidecar with protocol metadata)."""
    from PIL import Image

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h, rgb = frame.rotated_rgb() if upright else (frame.width, frame.height, frame.rgb)
    img = Image.frombytes("RGB", (w, h), rgb)
    img.save(path, format="PNG")

    meta = {
        "file": path.name, "width": w, "height": h,
        "raw_width": frame.width, "raw_height": frame.height,
        "orientation": frame.orientation, "source_bits": frame.bits,
        "source": frame.source, "timestamp": frame.timestamp,
    }
    Path(str(path) + ".json").write_text(json.dumps(meta, indent=2))
    return path
