"""Recorder defect regressions (docs/usb-bring-up.md M4):

1. muxed duration must equal wall-clock capture duration (was compressed:
   8 s -> 4.63 s because every frame got an equal 1/fps slice);
2. slow encoding must never block or back up the frame producer (was ~17 fps
   encoded vs ~47 fps arriving via a blocking pipe write).
"""
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wpmirror import recorder as rec_mod
from wpmirror.framesource.base import Frame
from wpmirror.recorder import FfmpegRecorder

W, H = 64, 48  # tiny AND even (yuv420p needs even dimensions)


def _frame(i: int) -> Frame:
    return Frame(width=W, height=H, rgb=bytes([i & 0xFF]) * (W * H * 3),
                 orientation=1, source="test")


def _decoded_frames(mp4: Path, w: int = W, h: int = H) -> int:
    """Count frames ffmpeg actually muxed (=> duration = count / fps)."""
    proc = subprocess.Popen(
        [FfmpegRecorder.ffmpeg_exe(), "-v", "error", "-i", str(mp4),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    data, _ = proc.communicate(timeout=60)
    size = w * h * 3
    assert len(data) % size == 0, f"truncated decode: {len(data)} bytes"
    return len(data) // size


# ---------------------------------------------------------------- defect #1

class _FakeClock:
    """Deterministic monotonic clock; recorder reads it via rec_mod._now."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_duration_equals_simulated_wall_clock(tmp_path, monkeypatch):
    """Frames arriving at 47 fps over 4 simulated seconds must mux to ~4 s,
    regardless of how fast we hand them over."""
    if not FfmpegRecorder.ffmpeg_available():
        pytest.skip("no ffmpeg")
    clock = _FakeClock()
    monkeypatch.setattr(rec_mod, "_now", clock)

    rec = FfmpegRecorder(tmp_path / "clip.mp4", fps=30.0)
    rec.open(_frame(0))
    n = int(4.0 * 47)                      # live-stream arrival rate
    for i in range(n):
        rec.write(_frame(i))
        clock.advance(1.0 / 47)
        time.sleep(0.001)                  # let the pacer drain between steps
    clock.advance(0.05)
    rec.close()

    dur = _decoded_frames(rec.out_path) / 30.0
    assert abs(dur - 4.0) < 0.25, \
        f"muxed {dur:.2f}s for a 4.0s capture ({n} frames arrived)"


def test_slow_source_stretches_to_real_time(tmp_path):
    """Real-clock variant: 20 fps arrivals for ~1.5 s at 30 fps output ->
    ~1.5 s of video (old code would have muxed ~1.0 s)."""
    if not FfmpegRecorder.ffmpeg_available():
        pytest.skip("no ffmpeg")
    rec = FfmpegRecorder(tmp_path / "clip.mp4", fps=30.0)
    rec.open(_frame(0))
    t0 = time.monotonic()
    i = 0
    while time.monotonic() - t0 < 1.5:
        rec.write(_frame(i))
        i += 1
        time.sleep(0.05)                   # ~20 fps arrival spacing
    rec.close()

    dur = _decoded_frames(rec.out_path) / 30.0
    assert abs(dur - 1.5) < 0.35, f"muxed {dur:.2f}s for a ~1.5s capture"


def test_fake_pipeline_end_to_end_duration(tmp_path):
    """Full pipeline: FakePhone @47 fps recorded for ~4 wall seconds through
    run_mirror -> mp4 duration ~= 4 s (the live-hardware failure mode)."""
    if not FfmpegRecorder.ffmpeg_available():
        pytest.skip("no ffmpeg")
    from wpmirror.framesource.fake import FakePhone
    from wpmirror.pipeline import run_mirror

    src = FakePhone(fps=47.0)
    out = tmp_path / "live.mp4"
    rec = FfmpegRecorder(out, fps=30.0)
    stats = run_mirror(src, viewer=None, recorder=rec, max_seconds=4.0,
                       quiet=True)
    dur = _decoded_frames(out, w=480, h=854) / 30.0
    assert abs(dur - 4.0) < 0.8, \
        f"muxed {dur:.2f}s for a ~4s pipeline capture (stats={stats})"
    assert rec.stats()["frames"] >= dur * 30 - 2


# ---------------------------------------------------------------- defect #2

class _SlowStdin:
    """Pipe stand-in whose 'encoder' accepts bytes at a fixed rate."""

    def __init__(self, delay_per_frame: float):
        self.delay = delay_per_frame
        self.frames_written = 0
        self.lock = threading.Lock()

    def write(self, b):
        assert len(b) == W * H * 3
        time.sleep(self.delay)
        with self.lock:
            self.frames_written += 1
        return len(b)

    def close(self):
        pass


class _FakeProc:
    def __init__(self, delay_per_frame: float):
        self.stdin = _SlowStdin(delay_per_frame)
        self.stderr = None
        self.killed = False

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


def test_write_never_blocks_on_slow_encoder(tmp_path, monkeypatch):
    """With an 'encoder' that needs 20 ms/frame, write() must return in
    microseconds (producer keeps its 47+ fps); close() drains the tail."""
    fake = _FakeProc(delay_per_frame=0.02)
    monkeypatch.setattr(FfmpegRecorder, "_spawn", lambda self, cmd: fake)

    rec = FfmpegRecorder(tmp_path / "clip.mp4", fps=30.0)
    rec.open(_frame(0))

    t0 = time.perf_counter()
    per_call = []
    for i in range(40):
        t = time.perf_counter()
        rec.write(_frame(i))
        per_call.append(time.perf_counter() - t)
    burst = time.perf_counter() - t0

    assert burst < 0.2, f"40 writes took {burst * 1000:.0f} ms (blocking!)"
    assert max(per_call) < 0.01, "a single write blocked on the encoder"
    rec.close()
    assert fake.stdin.frames_written > 0


def test_burst_is_sampled_not_queued(tmp_path, monkeypatch):
    """200 instant bursts span ~zero wall time -> almost everything must be
    sampled out (bounded memory, honest timeline), not queued for encode."""
    fake = _FakeProc(delay_per_frame=0.03)
    monkeypatch.setattr(FfmpegRecorder, "_spawn", lambda self, cmd: fake)

    rec = FfmpegRecorder(tmp_path / "clip.mp4", fps=30.0)
    rec.open(_frame(0))
    t0 = time.perf_counter()
    for i in range(200):
        rec.write(_frame(i))
    burst = time.perf_counter() - t0
    rec.close()

    st = rec.stats()
    assert burst < 1.0, "writes blocked"
    assert st["dropped"] > 150, f"expected sampling, got {st}"
    assert st["frames"] <= 15, f"burst should occupy ~1 slot, got {st}"


def test_error_and_lifecycle_contract(tmp_path, monkeypatch):
    fake = _FakeProc(delay_per_frame=0.0)
    monkeypatch.setattr(FfmpegRecorder, "_spawn", lambda self, cmd: fake)

    rec = FfmpegRecorder(tmp_path / "x.mp4")
    with pytest.raises(RuntimeError):
        rec.write(_frame(0))               # write before open

    rec.open(_frame(0))
    rec.write(_frame(1))
    rec.close()
    rec.close()                            # idempotent
    assert "frames" in rec.stats() and "seconds" in rec.stats()


def test_pacer_gap_fills_with_last_picture():
    """Pure-logic check, no threads: frames at t=0 then t=2 s @30fps must
    produce ~61 emitted slots (hold frame across the gap), not 2."""
    rec = FfmpegRecorder.__new__(FfmpegRecorder)   # bypass open()/threads
    rec.fps = 30.0
    rec._proc = None
    rec._written = 0
    rec._play_t0 = None
    rec._last_rgb = None
    rec._error = None
    emitted = []

    clock = _FakeClock()
    monkey_clock = clock
    orig_now = rec_mod._now
    rec_mod._now = monkey_clock
    try:
        rec._emit = lambda rgb: (emitted.append(rgb),
                                 setattr(rec, "_written", rec._written + 1))
        rec._absorb(_frame(1).rgb)         # t=0 -> slot 0
        clock.advance(2.0)
        rec._absorb(_frame(2).rgb)         # t=2 -> slot 60
    finally:
        rec_mod._now = orig_now

    assert len(emitted) == 61              # slots 0..60 (2s x 30fps + 1)
    assert emitted[0] == _frame(1).rgb
    assert emitted[1] == _frame(1).rgb     # gap holds previous picture...
    assert emitted[-1] == _frame(2).rgb    # ...new frame lands on its own slot
