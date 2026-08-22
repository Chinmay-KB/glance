"""Frame sinks: recording (mp4 via ffmpeg pipe, PNG-sequence fallback)."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from .framesource.base import Frame


class FrameSink:
    def open(self, first: Frame) -> None: ...
    def write(self, frame: Frame) -> None: ...
    def close(self) -> None: ...
    def stats(self) -> dict: return {}


class FfmpegRecorder(FrameSink):
    """Pipe rawvideo RGB frames into ffmpeg -> H.264 mp4.

    Locates ffmpeg via imageio-ffmpeg's bundled static binary or PATH.
    """

    def __init__(self, out_path: str | Path, fps: float = 30.0, crf: int = 23):
        self.out_path = Path(out_path)
        self.fps = fps
        self.crf = crf
        self._proc = None
        self._frames = 0
        self._t0 = 0.0

    @staticmethod
    def ffmpeg_available() -> bool:
        try:
            import imageio_ffmpeg
            return True
        except ImportError:
            return shutil.which("ffmpeg") is not None

    @staticmethod
    def ffmpeg_exe() -> str:
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except ImportError:
            found = shutil.which("ffmpeg")
            if not found:
                raise RuntimeError("no ffmpeg (install imageio-ffmpeg or put ffmpeg on PATH)")
            return found

    def open(self, first: Frame) -> None:
        w, h, _ = first.rotated_rgb()
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg_exe(), "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{w}x{h}", "-r", f"{self.fps:g}", "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(self.crf),
            "-pix_fmt", "yuv420p", str(self.out_path),
        ]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        self._frames = 0
        self._t0 = time.time()

    def write(self, frame: Frame) -> None:
        if self._proc is None or self._proc.poll() is not None:
            raise RuntimeError("ffmpeg recorder is not running")
        _, _, rgb = frame.rotated_rgb()
        try:
            self._proc.stdin.write(rgb)
            self._frames += 1
        except BrokenPipeError as e:
            err = self._proc.stderr.read().decode(errors="replace") if self._proc.stderr else ""
            raise RuntimeError(f"ffmpeg died: {err}") from e

    def close(self) -> None:
        if self._proc:
            try:
                self._proc.stdin.close()
                self._proc.wait(timeout=15)
            except Exception:
                self._proc.kill()
            self._proc = None

    def stats(self) -> dict:
        return {"frames": self._frames, "seconds": round(time.time() - self._t0, 2),
                "file": str(self.out_path)}


class PngSequenceRecorder(FrameSink):
    """No-ffmpeg fallback: numbered PNGs + manifest.json."""

    def __init__(self, out_dir: str | Path, fps: float = 30.0):
        self.out_dir = Path(out_dir)
        self.fps = fps
        self._frames = 0
        self._t0 = 0.0
        self._first = None

    def open(self, first: Frame) -> None:
        from .screenshot import save_screenshot
        self._save = save_screenshot
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._frames = 0
        self._t0 = time.time()
        self._first = first
        self._write(first)

    def _write(self, frame: Frame):
        self._save(frame, self.out_dir / f"frame_{self._frames:06d}.png")
        self._frames += 1

    def write(self, frame: Frame) -> None:
        self._write(frame)

    def close(self) -> None:
        (self.out_dir / "manifest.json").write_text(json.dumps({
            "frames": self._frames, "assumed_fps": self.fps,
            "seconds": round(time.time() - self._t0, 2),
            "note": "PNG-sequence fallback (ffmpeg unavailable); "
                    "encode with: ffmpeg -framerate 30 -i frame_%06d.png out.mp4",
        }, indent=2))

    def stats(self) -> dict:
        return {"frames": self._frames, "seconds": round(time.time() - self._t0, 2),
                "dir": str(self.out_dir)}


def make_recorder(out_path: str | Path, fps: float = 30.0) -> FrameSink:
    """mp4 if ffmpeg is available, else PNG sequence with a clear note."""
    p = Path(out_path)
    if p.suffix.lower() == ".png" or not FfmpegRecorder.ffmpeg_available():
        if p.suffix.lower() == ".mp4":
            rec = PngSequenceRecorder(p.with_suffix("") , fps=fps)
            rec.out_dir = p.with_suffix(".pngseq")
            return rec
        return PngSequenceRecorder(p, fps=fps)
    return FfmpegRecorder(p, fps=fps)
