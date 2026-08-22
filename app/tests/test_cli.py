"""CLI-level smoke tests. No hardware required (--source fake / status)."""
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
PY = sys.executable


def _run(*args):
    r = subprocess.run([PY, str(APP / "wp_mirror.py"), *args],
                       capture_output=True, text=True, timeout=120,
                       cwd=str(APP))
    return r


def test_selftest():
    r = _run("selftest")
    assert r.returncode == 0, r.stderr
    assert '"devices_present"' in r.stdout


def test_status_no_crash_without_phone():
    r = _run("status")
    assert r.returncode == 0, r.stderr
    assert ("no devices" in r.stdout) or ("projection device(s)" in r.stdout)


def test_shot_with_fake_source(tmp_path):
    out = tmp_path / "cli_shot.png"
    r = _run("shot", "--source", "fake", "-o", str(out))
    assert r.returncode == 0, r.stderr
    data = r.stdout.strip().splitlines()[-1]
    j = __import__("json").loads(data)
    assert j["width"] == 480 and j["height"] == 854
    assert out.exists() and out.stat().st_size > 0


def test_record_with_fake_source(tmp_path):
    out = tmp_path / "cli_clip.mp4"
    r = _run("record", "--source", "fake", "1.2", str(out))
    assert r.returncode == 0, r.stderr
    tail = r.stdout.strip().splitlines()[-1]
    j = __import__("json").loads(tail)
    assert j["frames"] > 5
    # artifact exists either as mp4 or png-seq dir manifest
    assert out.exists() or (out.with_suffix(".pngseq") / "manifest.json").exists()


def test_missing_exe_degrades_cleanly():
    r = _run("shot", "--source", "exe", "--exe", "Z:/does/not/exist.exe")
    assert r.returncode == 2
    assert "not found" in (r.stderr + r.stdout).lower()
