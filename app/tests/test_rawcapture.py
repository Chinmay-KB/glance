"""Lossless timestamped raw capture (live-tiles E1). No hardware needed."""
import csv
import json
import threading
import time

import numpy as np
import pytest

from wpmirror import rawcapture as rc
from wpmirror.framesource.wp81_usb import rgb565_to_rgb888


def _wait(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _session(tmp_path, fps=47.0, **kw):
    s = rc.RawCaptureSession(lambda: rc.FakeRawSource(fps=fps, **kw), tmp_path,
                             consent_timeout=5, log=lambda *_: None)
    s.run()
    assert _wait(lambda: s.state == "live"), s.state
    return s


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(rc, "sample_host_load", lambda w=6.0, **k: {
        "window_s": w, "slices_pct": [5.0], "mean_pct": 5.0, "peak_pct": 5.0})


def test_all_65536_rgb565_values_survive_png_roundtrip(tmp_path):
    px = np.arange(65536, dtype="<u2").reshape(256, 256).tobytes()
    p = tmp_path / "x.png"
    rc.rgb565_to_png(px, 256, 256, p)
    assert rc.png_to_rgb565(p) == px
    # and the expansion is the one the rest of Glance uses
    assert rgb565_to_rgb888(px, 256, 256) is not None


def test_record_is_lossless_and_timestamped(tmp_path, quiet):
    s = _session(tmp_path)
    try:
        s.start_recording("r01", meta_extra={"scenario": "unit"})
        s.mark("hello")
        time.sleep(3.0)
        meta = s.stop_recording()
    finally:
        s.stop()
    d = tmp_path / "r01"
    rows = rc.read_index(d)
    ok = [r for r in rows if r["status"] == "ok"]
    assert meta["counts"]["dropped"] == 0 and not meta["write_errors"]
    assert len(ok) >= 3.0 * 40                      # >= 40 fps sustained
    assert meta["interval_stats"]["fps_mean"] >= 40
    # monotonic, per-frame host timestamps in integer ns
    t = [r["t_done_ns"] for r in ok]
    assert t == sorted(t) and len(set(t)) == len(t)
    assert all(r["t_ready_ns"] <= r["t_done_ns"] for r in ok)
    # frames.bin is exactly the concatenation of what the index says
    assert (d / "frames.bin").stat().st_size == sum(r["nbytes"] for r in rows)
    assert meta["bytes"] == (d / "frames.bin").stat().st_size
    # every recorded frame is byte-identical to what the source rendered, and
    # consecutive rows map to consecutive source counters (nothing lost between
    # the USB pump and the file)
    src = rc.FakeRawSource()
    frames = list(rc.iter_frames(d))
    first = next(k for k in range(5000)
                 if rc.pixel_crc(src.render(k)) == frames[0][0]["pixel_crc32"])
    for i, (r, px) in enumerate(frames):
        want = src.render(first + i)
        assert px == want[rc.HEADER_OFFSET:], i
        assert r["pixel_crc32"] == rc.pixel_crc(want)
    # marker landed and meta carries clock anchor, load and scenario
    ev = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
    assert any(e["kind"] == "marker" and e["text"] == "hello" for e in ev)
    m = json.loads((d / "meta.json").read_text())
    assert m["anchor"]["wall_ns"] > 0 and m["host_load"]["mean_pct"] == 5.0
    assert m["scenario"] == "unit" and m["timing_qualified_load"] is True


def test_export_png_sequence_matches_raw(tmp_path, quiet):
    s = _session(tmp_path)
    try:
        s.start_recording("r01")
        time.sleep(0.6)
        s.stop_recording()
    finally:
        s.stop()
    out = tmp_path / "png"
    res = rc.export_png(tmp_path / "r01", out)
    assert res["frames"] >= 20
    rows = list(csv.DictReader(open(out / "timestamps.csv")))
    assert len(rows) == res["frames"]
    for (r, px), row in zip(rc.iter_frames(tmp_path / "r01"), rows):
        assert rc.png_to_rgb565(out / row["file"]) == px
        assert int(row["t_done_ns"]) == r["t_done_ns"]


def test_busy_host_refuses_timed_run(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "sample_host_load", lambda w=6.0, **k: {
        "window_s": w, "slices_pct": [100.0], "mean_pct": 100.0, "peak_pct": 100.0})
    s = _session(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="too busy"):
            s.start_recording("r01")
        info = s.start_recording("r01", require_quiet=False)   # allowed, but flagged
        assert info["quiet"] is False
        meta = s.stop_recording()
        assert meta["timing_qualified_load"] is False
    finally:
        s.stop()


def test_full_queue_is_counted_not_silent(tmp_path):
    rec = rc.Recording(tmp_path, "slow", queue_frames=2)
    gate = threading.Event()
    real = rec._bin.write
    rec._bin.write = lambda b: (gate.wait(5), real(b))[1]   # stall the writer
    src = rc.FakeRawSource(fps=1000)
    for _ in range(10):
        rec.offer(src.read_raw())
    gate.set()
    meta = rec.close()
    rows = rc.read_index(tmp_path / "slow")
    assert len(rows) == 10                                   # every pull has a row
    assert meta["counts"]["dropped"] >= 1
    assert sum(r["status"] == "dropped" for r in rows) == meta["counts"]["dropped"]
    assert any(json.loads(x)["kind"] == "queue-full-drop"
               for x in (tmp_path / "slow" / "events.jsonl").read_text().splitlines())


def test_gap_check_rejects_a_long_gap_inside_window():
    base = [i * 21_000_000 for i in range(100)]
    assert rc.gap_check(base)["rejected"] is False
    gapped = base[:50] + [t + 141_000_000 for t in base[50:]]   # the 141 ms precedent
    g = rc.gap_check(gapped)
    assert g["rejected"] and g["n_gaps"] == 1 and g["worst_gap_ms"] > 140
    # the same gap outside the motion window does not reject the trial
    assert rc.gap_check(gapped, window=(0.0, 0.9))["rejected"] is False
    assert rc.gap_check(gapped, window=(0.5, 3.0))["rejected"] is True


def test_interval_stats_values():
    t = [i * 20_000_000 for i in range(51)]
    st = rc.interval_stats(t)
    assert st["median_ms"] == 20.0 and st["fps_mean"] == 50.0 and st["max_ms"] == 20.0


def test_analyze_counts_distinct_content(tmp_path, quiet):
    s = _session(tmp_path, static=True)
    try:
        s.start_recording("static")
        time.sleep(0.5)
        s.stop_recording()
    finally:
        s.stop()
    a = rc.analyze(tmp_path / "static")
    assert a["status_counts"]["ok"] >= 15 and a["distinct_content_frames"] == 1


def test_reconnect_after_open_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(rc.time, "sleep", time.sleep)
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("no device yet")
        return rc.FakeRawSource(fps=100)

    s = rc.RawCaptureSession(factory, tmp_path, consent_timeout=5, log=lambda *_: None)
    s.run()
    try:
        assert _wait(lambda: s.state == "live", 10)
        assert s.sessions >= 1 and calls["n"] >= 2
    finally:
        s.stop()


def test_silent_stream_reopens_session(tmp_path):
    made = []

    def factory():
        # first session goes silent after 20 frames; later ones are healthy
        src = rc.FakeRawSource(fps=200, silent_after=20 if not made else None)
        made.append(src)
        return src

    s = rc.RawCaptureSession(factory, tmp_path, consent_timeout=5, log=lambda *_: None)
    s.SILENT_REOPEN_PULLS = 5
    s.run()
    try:
        assert _wait(lambda: len(made) >= 2 and s.state == "live", 15), (len(made), s.state)
        assert s.sessions >= 2
    finally:
        s.stop()
