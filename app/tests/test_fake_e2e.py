"""Hardware-free end-to-end: FakeSource -> screenshot + recording artifacts."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

from wpmirror.framesource.fake import FakePhone
from wpmirror.pipeline import run_mirror
from wpmirror.recorder import FfmpegRecorder, PngSequenceRecorder, make_recorder
from wpmirror.screenshot import save_screenshot


def test_fake_frames_arrive():
    src = FakePhone(fps=60.0)
    with src:
        got = []
        deadline = __import__("time").time() + 3.0
        while len(got) < 5 and __import__("time").time() < deadline:
            f = src.read_frame()
            if f:
                got.append(f)
    assert len(got) >= 5
    f = got[-1]
    assert (f.width, f.height) == (480, 854)
    assert len(f.rgb) == 480 * 854 * 3
    # animation actually animates (frames differ)
    assert got[0].rgb != got[-1].rgb


def test_screenshot_artifact(tmp_path):
    src = FakePhone(fps=60.0)
    with src:
        f = None
        while f is None:
            f = src.read_frame()
    p = save_screenshot(f, tmp_path / "shot.png")
    assert p.exists()
    img = Image.open(p)
    assert img.size == (480, 854)
    meta = json.loads(Path(str(p) + ".json").read_text())
    assert meta["width"] == 480 and meta["source"] == "fake"


def test_recorder_mp4_or_fallback(tmp_path):
    src = FakePhone(fps=30.0)
    out = tmp_path / "clip.mp4"
    rec = make_recorder(out, fps=30.0)
    stats = run_mirror(src, viewer=None, recorder=rec, max_seconds=2.0, quiet=True)
    assert stats["frames"] > 10
    if isinstance(rec, FfmpegRecorder):
        assert out.exists() and out.stat().st_size > 5000
    else:
        d = rec.out_dir
        pngs = list(Path(d).glob("frame_*.png"))
        assert len(pngs) > 5
        assert (Path(d) / "manifest.json").exists()


def test_png_sequence_recorder_direct(tmp_path):
    rec = PngSequenceRecorder(tmp_path / "seq", fps=10.0)
    src = FakePhone(fps=20.0)
    stats = run_mirror(src, recorder=rec, max_seconds=0.6, quiet=True)
    assert stats["frames"] > 2
    assert (tmp_path / "seq" / "manifest.json").exists()


def test_landscape_rotation():
    from wpmirror.framesource.base import Frame, ORI_HORI_KEY_BACK, ORI_NORMAL
    portrait = Frame(width=4, height=2, rgb=bytes(range(24)), orientation=ORI_NORMAL)
    w, h, r = portrait.rotated_rgb()
    assert (w, h) == (4, 2) and len(r) == 24
    land = Frame(width=4, height=2, rgb=bytes(24), orientation=ORI_HORI_KEY_BACK)
    w, h, r = land.rotated_rgb()
    assert (w, h) == (2, 4)
