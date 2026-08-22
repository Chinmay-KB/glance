"""Frame sinks: recording (mp4 via ffmpeg pipe, PNG-sequence fallback).

The mp4 recorder fixes two defects found in the first live-hardware session
(docs/usb-bring-up.md, M4):

1. Timestamp compression — the old recorder let ffmpeg assign every piped
   raw frame an equal ``1/fps`` slice regardless of when it actually arrived,
   so an 8 s wall-clock capture muxed down to ~4.6 s of video. Now a pacer
   maps each frame's monotonic arrival time to output slot
   ``round(elapsed * fps)``: surplus arrivals are sampled out, idle gaps are
   filled with the last picture, and the muxed duration always equals the
   wall-clock duration of the capture.

2. Encode throughput — ``write()`` used to block on the ffmpeg pipe
   (~17 fps sustained vs ~47 fps arriving), stalling the whole frame pump.
   It is now non-blocking: the latest frame is coalesced into a single-slot
   handoff (bounded memory, superseded frames counted as ``dropped``) and a
   dedicated encoder thread owns the pipe, so a slow encoder backs up the
   pacer instead of the USB stream.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .framesource.base import Frame


def _now() -> float:
    """Capture clock (monotonic). Module-level patch point for tests."""
    return time.monotonic()


class FrameSink:
    def open(self, first: Frame) -> None: ...
    def write(self, frame: Frame) -> None: ...
    def close(self) -> None: ...
    def stats(self) -> dict: return {}


class FfmpegRecorder(FrameSink):
    """Pipe rawvideo RGB frames into ffmpeg -> wall-clock-accurate H.264 mp4.

    Locates ffmpeg via imageio-ffmpeg's bundled static binary or PATH.

    Timing model: the caller feeds frames at their natural arrival rate
    (any rate, bursts included — ``write()`` never blocks). The pacer thread
    emits exactly ``round((arrival - t0) * fps)`` output frames by the time
    that arrival is processed, holding the previous frame across gaps and
    dropping (sampling) arrivals faster than the output rate. Result:
    ``duration(mp4) == wall_clock(capture)`` independent of source fps or
    encode speed.
    """

    def __init__(self, out_path: str | Path, fps: float = 30.0, crf: int = 23,
                 preset: str = "superfast"):
        self.out_path = Path(out_path)
        self.fps = fps
        self.crf = crf
        self.preset = preset
        self._proc = None
        self._worker: threading.Thread | None = None
        self._cv = threading.Condition()
        self._pending: bytes | None = None   # latest frame awaiting its slot
        self._closing = False
        self._error: Exception | None = None
        self._written = 0                    # frames pushed to ffmpeg (= slots)
        self._dropped = 0                    # arrivals sampled out by the pacer
        self._play_t0: float | None = None   # arrival of first recorded frame
        self._last_rgb: bytes | None = None  # picture held on "screen"
        self._opened_at: float | None = None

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

    # -- lifecycle ---------------------------------------------------------

    def open(self, first: Frame) -> None:
        w, h, _ = first.rotated_rgb()
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg_exe(), "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{w}x{h}", "-r", f"{self.fps:g}", "-i", "-",
            "-c:v", "libx264", "-preset", self.preset, "-crf", str(self.crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.out_path),
        ]
        self._proc = self._spawn(cmd)
        with self._cv:
            self._pending = None
            self._closing = False
        self._error = None
        self._written = 0
        self._dropped = 0
        self._play_t0 = None
        self._last_rgb = None
        self._opened_at = _now()
        self._worker = threading.Thread(target=self._pacer,
                                        name="wpmirror-encode", daemon=True)
        self._worker.start()

    def _spawn(self, cmd: list[str]) -> subprocess.Popen:
        """Start the ffmpeg process (seam for tests to inject fakes)."""
        return subprocess.Popen(cmd, stdin=subprocess.PIPE)

    def close(self) -> None:
        proc, worker = self._proc, self._worker
        if proc is None:
            return
        with self._cv:
            self._closing = True
            self._cv.notify()
        if worker is not None:
            worker.join(timeout=10.0)
            if worker.is_alive():
                # encoder wedged inside a blocking pipe write: break the pipe
                try:
                    proc.kill()
                except Exception:
                    pass
                worker.join(timeout=5.0)
        try:
            proc.stdin.close()
            proc.wait(timeout=15)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None
        self._worker = None

    # -- producer side (never blocks on the encoder) ------------------------

    def write(self, frame: Frame) -> None:
        if self._proc is None:
            raise RuntimeError("ffmpeg recorder is not running")
        if self._error is not None:
            raise self._error
        _, _, rgb = frame.rotated_rgb()
        with self._cv:
            if self._pending is not None:
                # encoder hasn't taken the previous frame yet: this newer
                # arrival supersedes it (sampled out; timeline unaffected)
                self._dropped += 1
            self._pending = rgb
            self._cv.notify()

    # -- pacer thread (sole owner of the ffmpeg pipe) -----------------------

    def _pacer(self) -> None:
        try:
            while True:
                with self._cv:
                    while self._pending is None and not self._closing:
                        self._cv.wait(timeout=0.05)
                    rgb, closing = self._pending, self._closing
                    self._pending = None
                if rgb is not None:
                    self._absorb(rgb)
                if closing:
                    self._flush_tail()
                    return
        except Exception as e:
            self._error = e
            with self._cv:
                self._cv.notify_all()

    def _absorb(self, rgb: bytes) -> None:
        """Place an arrived frame on the wall-clock output timeline."""
        now = _now()
        if self._play_t0 is None:            # first recorded frame anchors t=0
            self._play_t0 = now
            self._last_rgb = rgb
        target = int((now - self._play_t0) * self.fps + 0.5)
        # Slots older than this arrival show the picture that was actually
        # on screen then (forward fill), then the new frame lands on its own
        # slot. If the encoder is momentarily ahead, the frame simply waits
        # for its next slot via _last_rgb.
        while self._written < target:
            self._emit(self._last_rgb)
        self._last_rgb = rgb
        if self._written <= target:
            self._emit(rgb)

    def _flush_tail(self) -> None:
        """Hold the last picture up to the moment recording stopped."""
        if self._last_rgb is None or self._play_t0 is None:
            return
        target = int((_now() - self._play_t0) * self.fps + 0.5)
        while self._written < target:
            self._emit(self._last_rgb)

    def _emit(self, rgb: bytes) -> None:
        try:
            self._proc.stdin.write(rgb)
        except (BrokenPipeError, OSError) as e:
            err = ""
            try:
                if self._proc.stderr:
                    err = self._proc.stderr.read().decode(errors="replace")
            except Exception:
                pass
            raise RuntimeError(
                f"ffmpeg died after {self._written} frames: {err}") from e
        self._written += 1

    def stats(self) -> dict:
        out = {"frames": self._written, "dropped": self._dropped,
               "file": str(self.out_path)}
        if self._opened_at is not None:
            out["seconds"] = round(_now() - self._opened_at, 2)
        else:
            out["seconds"] = 0.0
        if self._error is not None:
            out["error"] = str(self._error)
        return out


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
