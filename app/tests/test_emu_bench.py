"""Pure-function checks for the emulator capture benchmark (no emulator needed)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "emu_capture_bench", Path(__file__).resolve().parents[1] / "tools" / "emu_capture_bench.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_parse_showinfo_line():
    line = ("[Parsed_showinfo_3 @ 000002bda1768180] n:  12 pts: 4081 pts_time:4.081   "
            "duration:  1 fmt:bgra")
    assert bench.parse_showinfo(line) == (12, 4.081)
    assert bench.parse_showinfo("[x] color_range:pc") is None


def _frames(times_ms, changed=True):
    return [{"t_ns": int(t * 1e6), "changed": changed} for t in times_ms]


def test_analyse_run_counts_only_the_motion_window():
    # one frame before t0, a steady 20 ms animation inside, one after the window
    t0 = 1000
    inside = [t0 + 30 + 20 * i for i in range(60)]
    fr = _frames([t0 - 500] + inside + [t0 + 2500])
    a = bench.analyse_run(fr, int(t0 * 1e6))
    assert a["distinct_in_window"] == 60
    assert a["distinct"]["median_ms"] == 20.0
    assert a["gap_check_distinct"]["rejected"] is False
    assert a["first_change_after_t0_ms"] == 30.0


def test_analyse_run_rejects_a_141ms_gap():
    t0 = 0
    ts = [30 + 20 * i for i in range(20)] + [30 + 20 * 19 + 141 + 20 * i for i in range(20)]
    a = bench.analyse_run(_frames(ts), 0, window_s=2.0)
    assert a["gap_check_distinct"]["rejected"] is True


def test_unchanged_frames_are_delivered_but_not_distinct():
    fr = _frames([10, 20, 30, 40, 50], changed=False)
    fr[0]["changed"] = True
    a = bench.analyse_run(fr, 0)
    assert a["frames_in_window"] == 5 and a["distinct_in_window"] == 1


def test_clock_residual_is_zero_for_perfect_pts():
    fr = [{"t_ns": int((5000 + 16.6667 * i) * 1e6), "pts_s": 0.0166667 * i} for i in range(30)]
    r = bench.clock_residual(fr)
    assert r["max_abs_ms"] < 0.01 and r["n"] == 30
    fr[10]["t_ns"] += int(40e6)               # one late pipe read
    assert bench.clock_residual(fr)["max_abs_ms"] > 39
