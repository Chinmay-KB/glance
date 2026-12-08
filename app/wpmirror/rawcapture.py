"""Lossless, timestamped raw capture of the Lumia USB stream (live-tiles E1).

Why this exists
---------------
The browser viewer keeps only the *latest* frame and the recorder encodes to
H.264, so neither can answer "when did each frame arrive, and did we lose any".
This module records every pull, byte for byte, with a host timestamp per pull,
inside ONE long-lived process (phone consent is per client session, so a
batched manual session needs exactly one tap).

What is stored (one directory per recording)
--------------------------------------------
``frames.bin``   concatenated USB transfers, exactly as received (512-byte
                 protocol header + RGB565 pixels). Nothing is converted.
``index.csv``    one row per *pull* (READY + read), including empty/bad pulls:
                 seq, t_ready_ns, t_done_ns, status, offset, nbytes, width,
                 height, bits, orientation, pixel_crc32
                 (status 'dropped' = writer queue was full; payload not kept)
``events.jsonl`` session events: open, consent, reopen, user markers, drops
``meta.json``    clock anchors, host load, stats, software version

Clocks
------
``t_ready_ns`` / ``t_done_ns`` are ``time.perf_counter_ns()`` (QPC, 100 ns
resolution, monotonic). ``t_done_ns`` is taken the instant the bulk read
returns and is THE per-frame host timestamp. ``time.time()`` is NOT used per
frame: its resolution on this host is 15.6 ms. ``meta.json`` carries one
back-to-back (wall_ns, perf_ns) anchor per recording for mapping to wall time.

What a timestamp means: the stream is pull-based (the host sends READY, the
phone answers with a frame). ``t_done_ns`` is when the host *received* a frame,
not when the phone rendered it; the phone's own render time is unknown.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import queue
import statistics
import subprocess
import struct
import sys
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

HEADER_OFFSET = 0x200
INDEX_COLUMNS = ["seq", "t_ready_ns", "t_done_ns", "status", "offset", "nbytes",
                 "width", "height", "bits", "orientation", "pixel_crc32"]

# Provisional host-quiet gate for timed runs. NOT validated against measured
# rate-vs-load; it exists so that a 100%-CPU host (the #126 disqualifier) is
# refused, and so every recording carries the load it was taken under.
LOAD_MEAN_MAX = 35.0
LOAD_PEAK_MAX = 60.0


# --------------------------------------------------------------------------
# data model
# --------------------------------------------------------------------------
@dataclass
class RawPull:
    """One READY+read round trip. ``payload`` is b'' unless status == 'ok'."""
    t_ready_ns: int
    t_done_ns: int
    status: str            # ok | empty | bad-header
    payload: bytes = b""   # header + pixels exactly as received
    width: int = 0
    height: int = 0
    bits: int = 0
    orientation: int = 0


def pixel_crc(payload: bytes) -> int:
    return zlib.crc32(memoryview(payload)[HEADER_OFFSET:]) & 0xFFFFFFFF


# --------------------------------------------------------------------------
# host load
# --------------------------------------------------------------------------
def _system_times():
    class FT(ctypes.Structure):
        _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]
    idle, kern, user = FT(), FT(), FT()
    if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
        raise OSError("GetSystemTimes failed")
    v = lambda f: (f.hi << 32) | f.lo
    return v(idle), v(kern), v(user)


def sample_host_load(window_s: float = 6.0, slice_s: float = 1.0) -> dict:
    """Whole-machine CPU % over a window, as 1 s slices (kernel time includes idle)."""
    slices = []
    prev = _system_times()
    t_end = time.perf_counter() + window_s
    while time.perf_counter() < t_end:
        time.sleep(slice_s)
        cur = _system_times()
        d_idle, d_kern, d_user = (c - p for c, p in zip(cur, prev))
        total = d_kern + d_user
        slices.append(100.0 * (total - d_idle) / total if total else 0.0)
        prev = cur
    return {"window_s": window_s, "slices_pct": [round(s, 1) for s in slices],
            "mean_pct": round(statistics.fmean(slices), 1),
            "peak_pct": round(max(slices), 1)}


def load_is_quiet(load: dict) -> bool:
    return load["mean_pct"] <= LOAD_MEAN_MAX and load["peak_pct"] <= LOAD_PEAK_MAX


# --------------------------------------------------------------------------
# interval statistics + the plan's gap-rejection rule
# --------------------------------------------------------------------------
def interval_stats(t_ns: list[int]) -> dict:
    """Distribution of successive differences, in ms."""
    if len(t_ns) < 3:
        return {"n_frames": len(t_ns), "n_intervals": 0}
    dt = sorted((b - a) / 1e6 for a, b in zip(t_ns, t_ns[1:]))
    n = len(dt)
    q = lambda p: dt[min(n - 1, int(p * n))]
    span = (t_ns[-1] - t_ns[0]) / 1e9
    return {"n_frames": len(t_ns), "n_intervals": n,
            "fps_mean": round((len(t_ns) - 1) / span, 2) if span > 0 else 0.0,
            "median_ms": round(statistics.median(dt), 3),
            "p05_ms": round(q(0.05), 3), "p95_ms": round(q(0.95), 3),
            "p99_ms": round(q(0.99), 3), "max_ms": round(dt[-1], 3),
            "min_ms": round(dt[0], 3), "stdev_ms": round(statistics.pstdev(dt), 3)}


def gap_check(t_ns: list[int], window: tuple[float, float] | None = None,
              factor: float = 1.5) -> dict:
    """Plan rule: reject a trial with a host capture gap > factor x median
    interval inside the motion window. ``window`` is seconds from the first
    timestamp; the median is taken over the same window."""
    if len(t_ns) < 3:
        return {"rejected": True, "reason": "fewer than 3 frames"}
    t0 = t_ns[0]
    sel = [t for t in t_ns if window is None or
           (window[0] <= (t - t0) / 1e9 <= window[1])]
    if len(sel) < 3:
        return {"rejected": True, "reason": "fewer than 3 frames in window"}
    dt = [(b - a) / 1e6 for a, b in zip(sel, sel[1:])]
    med = statistics.median(dt)
    limit = factor * med
    gaps = [(round((a - t0) / 1e9, 4), round(d, 3))
            for a, d in zip(sel, dt) if d > limit]
    return {"rejected": bool(gaps), "median_ms": round(med, 3),
            "limit_ms": round(limit, 3), "n_gaps": len(gaps),
            "worst_gap_ms": round(max(dt), 3), "gaps_at_s_ms": gaps[:50],
            "window_s": list(window) if window else None}


# --------------------------------------------------------------------------
# recording sink
# --------------------------------------------------------------------------
class Recording:
    """One recording directory, written by a dedicated thread.

    The pump only calls ``offer()`` and it never blocks. A full queue is never
    silent: the pull keeps its index row with status ``dropped`` and no
    payload, and the drop is counted and logged as an event.
    """

    def __init__(self, root: Path, name: str, queue_frames: int = 128,
                 meta_extra: dict | None = None):
        self.dir = Path(root) / name
        if self.dir.exists():
            raise FileExistsError(f"recording exists: {self.dir}")
        self.dir.mkdir(parents=True)
        self.name = name
        self._bin = open(self.dir / "frames.bin", "wb", buffering=1 << 20)
        self._idx_f = open(self.dir / "index.csv", "w", newline="", buffering=1 << 16)
        self._idx = csv.writer(self._idx_f)
        self._idx.writerow(INDEX_COLUMNS)
        self._events = open(self.dir / "events.jsonl", "w", buffering=1 << 12)
        self._q: queue.Queue = queue.Queue(maxsize=queue_frames)
        self._drop_rows: list = []   # index-only rows for pulls the queue refused
        self._offset = 0
        self.seq = 0
        self.counts = {"ok": 0, "empty": 0, "bad-header": 0, "dropped": 0}
        self.write_errors: list[str] = []
        # one back-to-back anchor pair for mapping perf-ns to wall time
        self.anchor = {"wall_ns": time.time_ns(), "perf_ns": time.perf_counter_ns()}
        self.started_perf_ns = self.anchor["perf_ns"]
        self.meta_extra = meta_extra or {}
        self._t = threading.Thread(target=self._writer, daemon=True, name="rawcap-writer")
        self._t.start()
        self.event("recording-start", name=name)

    # -- pump side -----------------------------------------------------------
    def offer(self, pull: RawPull) -> None:
        seq = self.seq
        self.seq += 1
        try:
            self._q.put_nowait((seq, pull))
        except queue.Full:
            self.counts["dropped"] += 1
            self._drop_rows.append(
                [seq, pull.t_ready_ns, pull.t_done_ns, "dropped", 0, 0, 0, 0, 0, 0, 0])
            self.event("queue-full-drop", seq=seq)

    def event(self, kind: str, **kw) -> None:
        rec = {"t_ns": time.perf_counter_ns(), "kind": kind, **kw}
        self._events.write(json.dumps(rec) + "\n")
        self._events.flush()

    # -- writer side ---------------------------------------------------------
    def _writer(self):
        try:
            while True:
                item = self._q.get()
                while self._drop_rows:
                    self._idx.writerow(self._drop_rows.pop(0))
                if item is None:
                    return
                seq, p = item
                off = self._offset
                n = len(p.payload)
                crc = pixel_crc(p.payload) if p.status == "ok" else 0
                if n:
                    self._bin.write(p.payload)
                    self._offset += n
                self._idx.writerow([seq, p.t_ready_ns, p.t_done_ns, p.status,
                                    off, n, p.width, p.height, p.bits,
                                    p.orientation, crc])
        except Exception as e:  # never die silently: surfaced in meta + stop()
            self.write_errors.append(f"{type(e).__name__}: {e}")

    def close(self, host_load: dict | None = None, extra: dict | None = None) -> dict:
        self._q.put(None)
        self._t.join(timeout=120)
        self.event("recording-stop")
        for f in (self._bin, self._idx_f, self._events):
            f.close()
        # counts of ok/empty/bad come from the index (written by the writer)
        counts = {"ok": 0, "empty": 0, "bad-header": 0, "dropped": 0}
        t_ok = []
        with open(self.dir / "index.csv", newline="") as f:
            for row in csv.DictReader(f):
                counts[row["status"]] = counts.get(row["status"], 0) + 1
                if row["status"] == "ok":
                    t_ok.append(int(row["t_done_ns"]))
        meta = {"name": self.name, "anchor": self.anchor,
                "wall_clock_resolution_s": time.get_clock_info("time").resolution,
                "host_load": host_load, "pulls": self.seq, "counts": counts,
                "write_errors": self.write_errors,
                "bytes": self._offset, "interval_stats": interval_stats(t_ok),
                "python": sys.version.split()[0], **self.meta_extra, **(extra or {})}
        (self.dir / "meta.json").write_text(json.dumps(meta, indent=1))
        return meta


# --------------------------------------------------------------------------
# long-lived session
# --------------------------------------------------------------------------
class RawCaptureSession:
    """Owns one source session for hours; recordings come and go inside it.

    ``source_factory()`` returns an object with open(), close() and
    read_raw() -> RawPull. Consent wait, reconnect with backoff and a
    silence watchdog follow the Supervisor in webviewer.py.
    """

    SILENT_REOPEN_PULLS = 12  # consecutive 'empty' pulls (~5 s each on USB)

    def __init__(self, source_factory, root, consent_timeout: float = 90.0,
                 log=print):
        self._factory = source_factory
        self.root = Path(root)
        self.consent_timeout = consent_timeout
        self.log = log
        self.state = "starting"
        self.detail = ""
        self.sessions = 0
        self.pulls = 0
        self.last_ok_ns = 0
        self.latest: RawPull | None = None
        self._rec: Recording | None = None
        self._rec_lock = threading.Lock()
        self._stop = threading.Event()
        self._source = None
        self._thread = threading.Thread(target=self._pump, daemon=True,
                                        name="rawcap-pump")

    # -- control -------------------------------------------------------------
    def run(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.stop_recording()
        src = self._source
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
        self._thread.join(timeout=15)

    def start_recording(self, name: str, require_quiet: bool = True,
                        load_window_s: float = 6.0,
                        meta_extra: dict | None = None) -> dict:
        """Start a recording. Samples host load first; refuses a timed run on
        a busy host unless require_quiet=False (then marked unqualified)."""
        if self.state != "live":
            raise RuntimeError(f"session is {self.state!r}, not live")
        with self._rec_lock:
            if self._rec is not None:
                raise RuntimeError(f"already recording {self._rec.name!r}")
        load = sample_host_load(load_window_s)
        quiet = load_is_quiet(load)
        if require_quiet and not quiet:
            raise RuntimeError(f"host too busy for a timed run: {load}")
        extra = {"timing_qualified_load": quiet, "load_gate":
                 {"mean_max": LOAD_MEAN_MAX, "peak_max": LOAD_PEAK_MAX},
                 "sessions_so_far": self.sessions, **(meta_extra or {})}
        rec = Recording(self.root, name, meta_extra=extra)
        rec.host_load_before = load
        with self._rec_lock:
            self._rec = rec
        self.log(f"[rawcap] recording {name!r} (load mean {load['mean_pct']}%, "
                 f"peak {load['peak_pct']}%)")
        return {"name": name, "dir": str(rec.dir), "host_load": load, "quiet": quiet}

    def stop_recording(self) -> dict | None:
        with self._rec_lock:
            rec, self._rec = self._rec, None
        if rec is None:
            return None
        meta = rec.close(host_load=getattr(rec, "host_load_before", None),
                         extra={"session_reopens_during": self.sessions - rec.meta_extra.get("sessions_so_far", 0)})
        self.log(f"[rawcap] stopped {rec.name!r}: {meta['counts']} "
                 f"{meta['interval_stats'].get('fps_mean')} fps")
        return meta

    def mark(self, text: str) -> None:
        """Timestamped user/operator marker (e.g. 'tapped tile 3')."""
        with self._rec_lock:
            rec = self._rec
        if rec is not None:
            rec.event("marker", text=text)

    def status(self) -> dict:
        with self._rec_lock:
            rec = self._rec
        return {"state": self.state, "detail": self.detail, "sessions": self.sessions,
                "pulls": self.pulls,
                "recording": rec.name if rec else None,
                "rec_counts": dict(rec.counts) if rec else None,
                "ms_since_last_frame": (round((time.perf_counter_ns() - self.last_ok_ns) / 1e6)
                                        if self.last_ok_ns else None)}

    # -- pump ----------------------------------------------------------------
    def _open_with_consent(self) -> bool:
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
        self._source = self._factory()
        self._source.open()
        self.state = "waiting-consent"
        self.sessions += 1
        self.log(f"[rawcap] session {self.sessions} open: tap YES on the phone "
                 f"(up to {self.consent_timeout:.0f}s); the phone must be awake and unlocked")
        deadline = time.perf_counter() + self.consent_timeout
        while time.perf_counter() < deadline and not self._stop.is_set():
            p = self._source.read_raw()
            if p is not None and p.status == "ok":
                self._note(p)
                self.log("[rawcap] consent granted, stream live")
                return True
        return False

    def _note(self, p: RawPull):
        self.latest = p
        self.last_ok_ns = p.t_done_ns

    def _pump(self):
        backoff, empties = 1.0, 0
        while not self._stop.is_set():
            if self._source is None or self.state != "live":
                try:
                    if not self._open_with_consent():
                        self.state = "waiting-consent"
                        time.sleep(backoff)
                        continue
                    self.state = "live"
                    empties, backoff = 0, 1.0
                    self._event_all("session-live", session=self.sessions)
                except Exception as e:
                    self.state = "reconnecting"
                    self.detail = f"{type(e).__name__}: {e}"
                    self.log(f"[rawcap] open failed: {e}; retry in {backoff:.0f}s")
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 15.0)
                    continue
            try:
                p = self._source.read_raw()
            except Exception as e:
                self.log(f"[rawcap] stream lost: {e}")
                self._event_all("stream-lost", error=str(e))
                self.state = "reconnecting"
                continue
            if p is None:
                continue
            self.pulls += 1
            if p.status == "ok":
                empties = 0
                self._note(p)
            else:
                empties += 1
                if empties >= self.SILENT_REOPEN_PULLS:
                    self.log("[rawcap] stream silent; re-opening session (new tap needed)")
                    self._event_all("silent-reopen")
                    self.state = "reconnecting"
                    continue
            rec = self._rec
            if rec is not None:
                rec.offer(p)

    def _event_all(self, kind, **kw):
        rec = self._rec
        if rec is not None:
            rec.event(kind, **kw)


# --------------------------------------------------------------------------
# reading recordings back
# --------------------------------------------------------------------------
def read_index(rec_dir) -> list[dict]:
    rows = []
    with open(Path(rec_dir) / "index.csv", newline="") as f:
        for r in csv.DictReader(f):
            for k in ("seq", "t_ready_ns", "t_done_ns", "offset", "nbytes",
                      "width", "height", "bits", "orientation", "pixel_crc32"):
                r[k] = int(r[k])
            rows.append(r)
    return rows


def iter_frames(rec_dir, start_s: float | None = None, end_s: float | None = None):
    """Yield (row, pixel_bytes) for ok pulls, optionally within a window
    (seconds from the first ok frame)."""
    rows = [r for r in read_index(rec_dir) if r["status"] == "ok"]
    if not rows:
        return
    t0 = rows[0]["t_done_ns"]
    with open(Path(rec_dir) / "frames.bin", "rb") as f:
        for r in rows:
            t = (r["t_done_ns"] - t0) / 1e9
            if (start_s is not None and t < start_s) or (end_s is not None and t > end_s):
                continue
            f.seek(r["offset"])
            blob = f.read(r["nbytes"])
            nbytes = r["width"] * r["height"] * (r["bits"] // 8)
            yield r, blob[HEADER_OFFSET:HEADER_OFFSET + nbytes]


def rgb565_to_png(pixels: bytes, width: int, height: int, path) -> None:
    from PIL import Image
    from .framesource.wp81_usb import rgb565_to_rgb888
    Image.frombytes("RGB", (width, height),
                    rgb565_to_rgb888(pixels, width, height)).save(path, format="PNG")


def png_to_rgb565(path) -> bytes:
    """Exact inverse of rgb565_to_rgb888 (used to prove the export is lossless)."""
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.uint16)
    r = (a[:, :, 0] * 31 + 127) // 255
    g = (a[:, :, 1] * 63 + 127) // 255
    b = (a[:, :, 2] * 31 + 127) // 255
    return ((r << 11) | (g << 5) | b).astype("<u2").tobytes()


def export_png(rec_dir, out_dir, start_s=None, end_s=None) -> dict:
    """PNG sequence + timestamps.csv. PNG holds the RGB888 expansion of the
    RGB565 pixels; png_to_rgb565 recovers the original bits exactly."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(out / "timestamps.csv", "w", newline="") as tf:
        w = csv.writer(tf)
        w.writerow(["file", "seq", "t_done_ns", "t_ready_ns", "pixel_crc32"])
        for r, px in iter_frames(rec_dir, start_s, end_s):
            name = f"f{r['seq']:06d}.png"
            rgb565_to_png(px, r["width"], r["height"], out / name)
            w.writerow([name, r["seq"], r["t_done_ns"], r["t_ready_ns"], r["pixel_crc32"]])
            n += 1
    return {"frames": n, "dir": str(out)}


def analyze(rec_dir, window: tuple[float, float] | None = None) -> dict:
    rows = read_index(rec_dir)
    ok = [r for r in rows if r["status"] == "ok"]
    t_ok = [r["t_done_ns"] for r in ok]
    # distinct-content frames: first frame of each run of identical pixel CRCs
    distinct = [r["t_done_ns"] for i, r in enumerate(ok)
                if i == 0 or r["pixel_crc32"] != ok[i - 1]["pixel_crc32"]]
    return {"pulls": len(rows),
            "status_counts": {s: sum(1 for r in rows if r["status"] == s)
                              for s in sorted({r["status"] for r in rows})},
            "pull_intervals": interval_stats(t_ok),
            "gap_check_pulls": gap_check(t_ok, window),
            "distinct_content_frames": len(distinct),
            "distinct_intervals": interval_stats(distinct)}


# --------------------------------------------------------------------------
# synthetic source (tests, and a dry run of the whole pipeline without a phone)
# --------------------------------------------------------------------------
class FakeRawSource:
    """Paced synthetic RGB565 480x800 frames in the real wire layout."""

    def __init__(self, fps: float = 47.0, width: int = 480, height: int = 800,
                 static: bool = False, silent_after: int | None = None):
        self.period_ns = int(1e9 / fps)
        self.w, self.h, self.static = width, height, static
        self.silent_after = silent_after
        self.n = 0
        self._next = None
        self.opened = False

    def open(self):
        self.opened = True

    def close(self):
        self.opened = False

    def render(self, k: int) -> bytes:
        """Wire-format transfer (512 B header + RGB565) for frame counter k."""
        import numpy as np
        px = np.zeros((self.h, self.w), dtype="<u2")
        px[:, :] = 0x1234
        x = (k * 7) % self.w
        px[:, x:x + 8] = 0xF800
        px[(k * 5) % self.h, :] = 0x07E0
        hdr = bytearray(HEADER_OFFSET)
        struct.pack_into("<8I5H", hdr, 0, 0x44555608, 2, self.w * self.h * 2, 0, 0, 0,
                         16, 0, self.w, self.h, self.w, self.h, 1)
        return bytes(hdr) + px.tobytes()

    def read_raw(self) -> RawPull:
        t_ready = time.perf_counter_ns()
        if self._next is None:
            self._next = t_ready
        self._next += self.period_ns
        while True:  # sleep then spin: Windows sleep granularity is ~15 ms
            rem = self._next - time.perf_counter_ns()
            if rem <= 0:
                break
            if rem > 2_000_000:
                time.sleep((rem - 1_500_000) / 1e9)
        if self.silent_after is not None and self.n >= self.silent_after:
            time.sleep(0.01)
            return RawPull(t_ready, time.perf_counter_ns(), "empty")
        payload = self.render(0 if self.static else self.n)
        self.n += 1
        return RawPull(t_ready, time.perf_counter_ns(), "ok", payload,
                       self.w, self.h, 16, 1)


# --------------------------------------------------------------------------
# control server + CLI
# --------------------------------------------------------------------------
def _serve(session: RawCaptureSession, port: int):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/status":
                    return self._json(session.status())
                if u.path == "/start":
                    return self._json(session.start_recording(
                        q["name"], require_quiet=q.get("allow_load") != "1",
                        meta_extra={"scenario": q.get("scenario", "")}))
                if u.path == "/stop":
                    return self._json(session.stop_recording() or {"recording": None})
                if u.path == "/mark":
                    session.mark(q.get("text", ""))
                    return self._json({"ok": True})
                if u.path == "/shot.png":
                    p = session.latest
                    if p is None:
                        return self._json({"error": "no frame yet"}, 503)
                    import io
                    from PIL import Image
                    from .framesource.wp81_usb import rgb565_to_rgb888
                    buf = io.BytesIO()
                    Image.frombytes("RGB", (p.width, p.height), rgb565_to_rgb888(
                        p.payload[HEADER_OFFSET:HEADER_OFFSET + p.width * p.height * 2],
                        p.width, p.height)).save(buf, format="PNG")
                    body = buf.getvalue()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if u.path == "/quit":
                    self._json({"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                self._json({"error": "unknown path"}, 404)
            except Exception as e:
                self._json({"error": f"{type(e).__name__}: {e}"}, 409)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.serve_forever()


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m wpmirror.rawcapture")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="long-lived session; control over 127.0.0.1")
    s.add_argument("--root", default=r"D:\wpwork\captures")
    s.add_argument("--port", type=int, default=8780)
    s.add_argument("--source", default="usb", choices=["usb", "fake"])
    s.add_argument("--fps", type=float, default=47.0, help="fake source only")
    s.add_argument("--consent-timeout", type=float, default=90.0)
    a = sub.add_parser("analyze", help="interval distribution + gap check")
    a.add_argument("dir")
    a.add_argument("--window", nargs=2, type=float, metavar=("START_S", "END_S"))
    e = sub.add_parser("export", help="PNG sequence + timestamps.csv")
    e.add_argument("dir")
    e.add_argument("out")
    e.add_argument("--window", nargs=2, type=float, metavar=("START_S", "END_S"))
    sub.add_parser("load", help="print host CPU load and whether it is quiet")
    args = ap.parse_args(argv)

    if args.cmd == "analyze":
        print(json.dumps(analyze(args.dir, tuple(args.window) if args.window else None), indent=1))
        return 0
    if args.cmd == "export":
        w = args.window or (None, None)
        print(json.dumps(export_png(args.dir, args.out, w[0], w[1])))
        return 0
    if args.cmd == "load":
        ld = sample_host_load()
        print(json.dumps({**ld, "quiet": load_is_quiet(ld)}))
        return 0

    if args.source == "fake":
        factory = lambda: FakeRawSource(fps=args.fps)
    else:
        from .framesource.wp81_usb import UsbFrameSource
        from .device import enumerate_projection_devices

        def factory():
            devs = enumerate_projection_devices()
            if not devs:
                raise RuntimeError("no projection device (plug in, enable project my screen)")
            return UsbFrameSource(devs[0].device_path)
    sess = RawCaptureSession(factory, args.root, consent_timeout=args.consent_timeout)
    sess.run()
    print(f"[rawcap] control: http://127.0.0.1:{args.port}/status|start?name=..|stop|mark?text=..|shot.png|quit",
          flush=True)
    try:
        _serve(sess, args.port)
    except KeyboardInterrupt:
        pass
    finally:
        sess.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
