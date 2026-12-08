"""Emulator capture benchmark: XDE desktop capture (ffmpeg ddagrab) vs Glance.

Answers live-tiles E1: which emulator capture path to use, by measured
interval distribution under the SAME scripted stimulus, run separately,
3 repeats per path, interleaved (g d g d g d) so drift hits both.

  python app/tools/emu_capture_bench.py run --glance-app C:/Users/Chinmay/wp-mirror/app \
         --out D:/wpwork/captures/emulator_bench

Rules enforced here (from research/live-tiles/PLAN.md, Evidence rules):
  * host load is sampled for 6 s before EVERY timed run; a busy host aborts
    the run (exit 3) and nothing is timed. --allow-load runs anyway but the
    run is marked timing_qualified=false.
  * stimulus t0 is the host injection time (perf_counter_ns before the call).
  * a trial with a gap > 1.5x median interval inside the motion window is
    rejected.
  * the XDE window must be unoccluded and on-screen; occlusion is checked and
    reported, never "fixed" by moving the user's windows.

Both paths are timestamped on the host QPC clock (perf_counter_ns):
  glance : before/after each CaptureImage call. The delivered frame is
           stamped t_after (the PNG is complete); t_before bounds the
           capture start.
  ddagrab: ffmpeg runs with dup_frames=0 (no padding to 60 fps; padded frames
           would make every interval a perfect 16.7 ms), -fps_mode
           passthrough, and emits small raw frames on stdout. Each frame is
           stamped on arrival at the pipe AND carries ffmpeg's own pts
           (showinfo). The arrival-minus-pts residual after a median offset
           is the clock-mapping error and is reported per run.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from wpmirror import rawcapture as rc  # noqa: E402

SMALL_W, SMALL_H = 60, 96          # ddagrab frames are area-scaled to this for the pipe
MOTION_WINDOW_S = 1.5              # [t0, t0 + 1.5 s]
SWIPE = dict(x=420, y=300, x1=60, y1=300, ms=400)     # stimulus: Start -> app list
SWIPE_BACK = dict(x=60, y=300, x1=420, y1=300, ms=400)

_SHOWINFO = re.compile(r"n:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\s*(-?[\d.]+)")


def parse_showinfo(line: str):
    """-> (n, pts_time_seconds) or None."""
    m = _SHOWINFO.search(line)
    return (int(m.group(1)), float(m.group(3))) if m else None


# ---------------------------------------------------------------- window geometry
def find_xde_window():
    """Geometry of the XDE guest view (child 'XDE') and its top-level window."""
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetAncestor.restype = wt.HWND
    u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    CB = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    pids = {int(x) for x in subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", "(Get-Process XDE -ErrorAction SilentlyContinue).Id"]).split()}
    found = {}

    def cb(h, _):
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(h):
            b = ctypes.create_unicode_buffer(200)
            u.GetWindowTextW(h, b, 200)
            if b.value == "XDE":
                found["xde"] = h
        return True
    u.EnumWindows(CB(cb), 0)
    if "xde" not in found:
        raise RuntimeError("XDE window not found (is the emulator running?)")
    h = found["xde"]
    pt = wt.POINT(0, 0)
    u.ClientToScreen(h, ctypes.byref(pt))
    c = wt.RECT()
    u.GetClientRect(h, ctypes.byref(c))
    sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    x, y, w, hgt = pt.x, pt.y, c.right, c.bottom
    vis_w, vis_h = min(x + w, sw) - max(x, 0), min(y + hgt, sh) - max(y, 0)
    root = u.GetAncestor(h, 2)  # GA_ROOT
    return {"hwnd": int(h), "root": int(root), "x": x, "y": y, "w": w, "h": hgt,
            "screen": [sw, sh], "visible_w": vis_w, "visible_h": vis_h,
            "off_screen_px_bottom": max(0, y + hgt - sh),
            "off_screen_px_right": max(0, x + w - sw)}


def occlusion_report(win, step=40):
    """Sample a grid of on-screen points; count those NOT owned by the XDE window."""
    u = ctypes.WinDLL("user32")
    u.WindowFromPoint.restype = wt.HWND
    u.GetAncestor.restype = wt.HWND
    u.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    foreign, total = 0, 0
    for yy in range(win["y"] + 5, win["y"] + win["visible_h"], step):
        for xx in range(win["x"] + 5, win["x"] + win["visible_w"], step):
            h = u.WindowFromPoint(wt.POINT(xx, yy))
            total += 1
            if not h or int(u.GetAncestor(h, 2) or 0) != win["root"]:
                foreign += 1
    return {"points": total, "foreign": foreign, "occluded": foreign > 0}


# ---------------------------------------------------------------- paths
def load_glance_bridge(glance_app):
    """XdeBridge from another Glance checkout, read-only, under an alias package
    (this worktree has its own `wpmirror`, without the emulator bridge)."""
    import importlib.util
    pkg = Path(glance_app) / "wpmirror"
    spec = importlib.util.spec_from_file_location(
        "glance_ext", pkg / "__init__.py", submodule_search_locations=[str(pkg)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["glance_ext"] = mod
    spec.loader.exec_module(mod)
    return importlib.import_module("glance_ext.emulator").XdeBridge


class GlancePath:
    name = "glance"

    def __init__(self, glance_app):
        XdeBridge = load_glance_bridge(glance_app)
        self.bridge = XdeBridge(timeout=60)
        self.ctrl = XdeBridge(timeout=60)
        self.frames = []
        self._stop = threading.Event()
        self._t = None

    def prepare(self):
        self.bridge.call("capture", file=True)      # first call is slow; not timed
        self.ctrl.call("status")

    def start(self):
        self.frames.clear()
        self._stop.clear()
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        last = None
        while not self._stop.is_set():
            tb = time.perf_counter_ns()
            path = Path(self.bridge.call("capture", file=True)["path"])
            data = path.read_bytes()
            ta = time.perf_counter_ns()
            d = hashlib.sha1(data).hexdigest()
            self.frames.append({"t_before_ns": tb, "t_ns": ta, "changed": d != last, "sha1": d,
                                "png_bytes": len(data)})
            last = d

    def stop(self):
        self._stop.set()
        self._t.join(30)

    def inject(self, op, **kw):
        t0 = time.perf_counter_ns()
        self.ctrl.call(op, **kw)
        return t0, time.perf_counter_ns()

    def close(self):
        self.bridge.close()
        self.ctrl.close()


class DdagrabPath:
    name = "ddagrab"

    def __init__(self, glance_app, ffmpeg="ffmpeg"):
        XdeBridge = load_glance_bridge(glance_app)
        self.ctrl = XdeBridge(timeout=60)
        self.ffmpeg = ffmpeg
        self.win = find_xde_window()
        self.frames = []
        self._proc = None

    def prepare(self):
        self.ctrl.call("status")

    def start(self):
        w = self.win
        vf = (f"ddagrab=output_idx=0:framerate=60:dup_frames=0:draw_mouse=0:"
              f"offset_x={w['x']}:offset_y={w['y']}:video_size={w['visible_w']}x{w['visible_h']},"
              f"hwdownload,format=bgra,showinfo,scale={SMALL_W}:{SMALL_H}:flags=area")
        cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "info", "-f", "lavfi", "-i", vf,
               "-fps_mode", "passthrough", "-pix_fmt", "bgra", "-f", "rawvideo", "pipe:1"]
        self.frames.clear()
        self.pts = {}
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
        self._err = []
        threading.Thread(target=self._read_err, daemon=True).start()
        self._t = threading.Thread(target=self._read_out, daemon=True)
        self._t.start()

    def _read_err(self):
        for raw in self._proc.stderr:
            line = raw.decode("utf-8", "replace")
            r = parse_showinfo(line)
            if r:
                self.pts[r[0]] = r[1]
            else:
                self._err.append(line.rstrip())
                del self._err[:-30]

    def _read_out(self):
        size = SMALL_W * SMALL_H * 4
        out = self._proc.stdout
        n, last = 0, None
        while True:
            buf = out.read(size)
            if len(buf) < size:
                return
            t = time.perf_counter_ns()
            d = hashlib.sha1(buf).hexdigest()
            self.frames.append({"t_ns": t, "n": n, "changed": d != last, "sha1": d})
            last = d
            n += 1

    def stop(self):
        try:
            self._proc.stdin and self._proc.stdin.close()
        except Exception:
            pass
        self._proc.terminate()
        try:
            self._proc.wait(10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        self._t.join(10)
        for f in self.frames:
            f["pts_s"] = self.pts.get(f["n"])

    def inject(self, op, **kw):
        t0 = time.perf_counter_ns()
        self.ctrl.call(op, **kw)
        return t0, time.perf_counter_ns()

    def close(self):
        self.ctrl.close()


# ---------------------------------------------------------------- analysis
def analyse_run(frames, t0_ns, window_s=MOTION_WINDOW_S):
    """Interval statistics inside the motion window [t0, t0+window_s].

    'delivered' = every frame the path handed over; 'distinct' = frames whose
    content differs from the previous delivered frame."""
    inw = [f for f in frames if t0_ns <= f["t_ns"] <= t0_ns + window_s * 1e9]
    dist = [f for f in inw if f["changed"]]
    t_all = [f["t_ns"] for f in inw]
    t_dist = [f["t_ns"] for f in dist]
    out = {"window_s": window_s, "frames_in_window": len(inw), "distinct_in_window": len(dist),
           "delivered": rc.interval_stats(t_all), "distinct": rc.interval_stats(t_dist),
           "gap_check_distinct": rc.gap_check(t_dist),
           "gap_check_delivered": rc.gap_check(t_all)}
    if dist:
        out["first_change_after_t0_ms"] = round((dist[0]["t_ns"] - t0_ns) / 1e6, 1)
        out["last_change_after_t0_ms"] = round((dist[-1]["t_ns"] - t0_ns) / 1e6, 1)
    return out


def clock_residual(frames):
    """ddagrab: spread of (arrival - ffmpeg pts) about its median, in ms.
    Bounds how far arrival stamps sit from the capture clock's own spacing."""
    pairs = [(f["t_ns"] / 1e6, f["pts_s"] * 1000.0) for f in frames if f.get("pts_s") is not None]
    if len(pairs) < 5:
        return None
    d = sorted(a - p for a, p in pairs)
    med = d[len(d) // 2]
    dev = sorted(abs(x - med) for x in d)
    return {"n": len(pairs), "p50_abs_ms": round(dev[len(dev) // 2], 2),
            "p95_abs_ms": round(dev[int(len(dev) * 0.95)], 2), "max_abs_ms": round(dev[-1], 2),
            "pts_vs_arrival_offset_ms": round(med, 1)}


# ---------------------------------------------------------------- runner
def wait_for_quiet(wait_s):
    """Sample load until a quiet 6 s window or wait_s elapses; return last sample."""
    deadline = time.time() + wait_s
    while True:
        load = rc.sample_host_load(6.0)
        if rc.load_is_quiet(load) or time.time() >= deadline:
            return load
        print(f"  host busy (mean {load['mean_pct']}%, peak {load['peak_pct']}%), waiting...", flush=True)


def run_once(path, label, out_dir, allow_load, settle=1.5, wait_quiet=0.0):
    load = wait_for_quiet(wait_quiet)
    quiet = rc.load_is_quiet(load)
    if not quiet and not allow_load:
        raise SystemExit(f"HOST BUSY, not timing ({label}): {load}")
    meta = {"label": label, "path": path.name, "host_load": load, "timing_qualified_load": quiet}
    if hasattr(path, "win"):
        meta["window"] = path.win
        meta["occlusion"] = occlusion_report(path.win)
        if meta["occlusion"]["occluded"] and not allow_load:
            raise SystemExit(f"XDE window occluded, not timing ({label}): {meta['occlusion']}")
    path.prepare()
    path.start()
    time.sleep(settle)
    t0, t1 = path.inject("swipe", **SWIPE)
    time.sleep(settle)
    path.stop()
    a = analyse_run(path.frames, t0)
    a["inject_call_ms"] = round((t1 - t0) / 1e6, 1)
    meta["analysis"] = a
    if path.name == "ddagrab":
        meta["clock_residual"] = clock_residual(path.frames)
        meta["ffmpeg_stderr_tail"] = path._err[-5:]
    path.inject("swipe", **SWIPE_BACK)       # restore Start (not timed)
    time.sleep(1.0)
    (out_dir / f"{label}.json").write_text(json.dumps({**meta, "t0_ns": t0, "frames": path.frames}, indent=1))
    return meta


def cmd_run(a):
    out = Path(a.out) / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True)
    names = [n.strip() for n in a.paths.split(",")]
    makers = {"glance": lambda: GlancePath(a.glance_app),
              "ddagrab": lambda: DdagrabPath(a.glance_app, a.ffmpeg)}
    paths = {n: makers[n]() for n in names}
    results = []
    try:
        for rep in range(1, a.repeats + 1):
            for name in names:
                label = f"{name}_r{rep:02d}"
                m = run_once(paths[name], label, out, a.allow_load, wait_quiet=a.wait_quiet)
                results.append(m)
                an = m["analysis"]
                print(label, "load", m["host_load"]["mean_pct"], "distinct", an["distinct_in_window"],
                      "fps", an["distinct"].get("fps_mean"), "median", an["distinct"].get("median_ms"),
                      "gap-rejected", an["gap_check_distinct"]["rejected"], flush=True)
    finally:
        for p in paths.values():
            p.close()
    (out / "summary.json").write_text(json.dumps(
        [{k: v for k, v in r.items() if k != "frames"} for r in results], indent=1))
    print("wrote", out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--glance-app", default=r"C:/Users/Chinmay/wp-mirror/app")
    r.add_argument("--out", default=r"D:/wpwork/captures/emulator_bench")
    r.add_argument("--repeats", type=int, default=3)
    r.add_argument("--ffmpeg", default="ffmpeg")
    r.add_argument("--paths", default="glance,ddagrab", help="comma list: glance,ddagrab")
    r.add_argument("--wait-quiet", type=float, default=0.0, metavar="SECONDS",
                   help="before each run, wait up to this long for a quiet host")
    r.add_argument("--allow-load", action="store_true",
                   help="run on a busy host; runs are marked timing_qualified_load=false")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
