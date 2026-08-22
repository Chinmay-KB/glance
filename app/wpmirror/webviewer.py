"""Browser live-viewer + session supervisor (PLAN.md M3+M5).

One long-lived process owns the USB projection session (per-session phone
consent makes this mandatory — see docs/usb-bring-up.md). Everything rides
the single tap granted to this process:

  /            control page: live stream, shot/record buttons, status line
  /stream.mjpg multipart JPEG at grabber fps
  /status      JSON {state, fps, frames, device}
  /shot.png    current frame as PNG (download)
  /save-shot   saves PNG under shots/, answers with its path
  /record?seconds=N&name=x.mp4  records N s from the LIVE stream (no retap)

The grabber thread auto-reconnects: SourceError or dead reads put the
supervisor into 'reconnecting' (device gone) or 'waiting-consent' (device
present, phone silent) and it re-opens with backoff until frames flow again.
"""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .screenshot import save_screenshot

_PAGE = """<!doctype html><title>glance</title>
<style>
 body{{background:#111;color:#ddd;font-family:Segoe UI,sans-serif;text-align:center;margin:0;padding:1em}}
 img{{max-width:420px;border:1px solid #333;background:#000;min-height:200px}}
 button{{background:#2a2a2a;color:#ddd;border:1px solid #444;padding:8px 18px;
        margin:6px 4px;font-size:14px;cursor:pointer;border-radius:4px}}
 button:hover{{background:#3a3a3a}} button:disabled{{opacity:.4;cursor:default}}
 #st{{font-size:13px;color:#9bd46b}} #st.bad{{color:#e6a23c}}
 small{{color:#777}}
</style>
<h3>glance — {src}</h3>
<img src="/stream.mjpg" id="v"><br>
<button onclick="location='/save-shot'">Screenshot</button>
<button id="rec" onclick="toggleRec()">Record 10s</button>
<span id="msg"></span><br><span id="st">connecting…</span><br>
<small>{hint}</small>
<script>
let recording=false;
function poll(){{
 fetch('/status').then(r=>r.json()).then(s=>{{
  const el=document.getElementById('st');
  const bad=s.state!=='live';
  el.textContent=s.state+' · '+s.fps.toFixed(1)+' fps · '+s.frames+' frames';
  el.className=bad?'bad':'';
  document.getElementById('rec').disabled=bad&&false;
 }}).catch(()=>{{document.getElementById('st').textContent='server unreachable'}});
}}
function toggleRec(){{
 if(recording)return;
 recording=true;document.getElementById('msg').textContent='recording…';
 const secs=prompt('Seconds:','10')||'10';
 location='/record?seconds='+secs+'&back=1';
}}
setInterval(poll,1000);poll();
</script>
"""


class LatestFrame:
    def __init__(self):
        self._lock = threading.Lock()
        self._frame = None

    def set(self, f):
        with self._lock:
            self._frame = f

    def get(self):
        with self._lock:
            return self._frame


class _Handler(BaseHTTPRequestHandler):
    latest: LatestFrame = None       # injected
    sup = None                       # injected: the Supervisor
    log = lambda self, *a, **k: None  # silence request logging

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        f = self.latest.get() if self.latest else None
        if u.path == "/":
            name = self.sup.device_name() if self.sup else "no source"
            hint = ("phone asleep/locked? wake it — the consent prompt needs a tap"
                    if self.sup and self.sup.state == "waiting-consent" else "")
            self._send(200, _PAGE.format(src=name, hint=hint).encode(),
                       "text/html; charset=utf-8")
        elif u.path == "/stream.mjpg":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    fr = self.latest.get()
                    if fr is not None:
                        jpg = _jpeg(fr)
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                         b"Content-Length: " + str(len(jpg)).encode()
                                         + b"\r\n\r\n" + jpg + b"\r\n")
                    time.sleep(1 / 30.0)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif u.path == "/status":
            st = {"state": "starting", "fps": 0.0, "frames": 0,
                  "device": self.sup.device_name() if self.sup else "?"}
            if self.sup:
                st.update(self.sup.status())
            self._send(200, json.dumps(st).encode(), "application/json")
        elif u.path == "/shot.png" and f is not None:
            from PIL import Image
            w, h, rgb = f.rotated_rgb()
            buf = io.BytesIO()
            Image.frombytes("RGB", (w, h), rgb).save(buf, format="PNG")
            self._send(200, buf.getvalue(), "image/png")
        elif u.path == "/save-shot" and f is not None:
            p = self.sup.save_shot(f)
            self._send(200, str(p).encode(), "text/plain")
        elif u.path == "/record":
            if f is None:
                self._send(503, b"no live stream to record", "text/plain")
                return
            try:
                secs = min(max(float(q.get("seconds", ["10"])[0]), 1.0), 120.0)
            except ValueError:
                secs = 10.0
            name = (q.get("name", ["clip"])[0] or "clip")[:40]
            out = self.sup.record(f, seconds=secs, name=name)
            if q.get("back"):
                body = (f"<meta http-equiv=refresh content='1;url=/'>"
                        f"<p>saved {out}</p>").encode()
                self._send(200, body, "text/html; charset=utf-8")
            else:
                self._send(200, str(out).encode(), "text/plain")
        elif f is None:
            self._send(503, b"no frame yet", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")


def _jpeg(frame, quality: int = 80) -> bytes:
    from PIL import Image
    w, h, rgb = frame.rotated_rgb()
    buf = io.BytesIO()
    Image.frombytes("RGB", (w, h), rgb).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


class Supervisor:
    """Owns the FrameSource session: consent-wait, auto-reconnect, stats.

    State machine:
      starting -> waiting-consent (open ok, no frames yet)
               -> live          (frames flowing)
      any -> reconnecting (SourceError / hard failure) -> re-open loop
    """

    def __init__(self, source_factory, shots_dir="shots", clips_dir="out",
                 consent_timeout=90.0):
        self._make_source = source_factory
        self.shots_dir = Path(shots_dir)
        self.clips_dir = Path(clips_dir)
        self.consent_timeout = consent_timeout
        self.latest = LatestFrame()
        self.source = None
        self.state = "starting"
        self.frames = 0
        self.fps = 0.0
        self.detail = ""
        self._stop = threading.Event()

    # -- info for the UI -----------------------------------------------------
    def device_name(self) -> str:
        if self.source is not None:
            d = getattr(self.source.info, "detail", "") or ""
            return (d.split("#")[-1][:12] or self.source.info.name) \
                if d.startswith("\\\\") else (self.source.info.name +
                                             (f" ({d})" if d else ""))
        return "no source"

    def status(self) -> dict:
        return {"state": self.state, "fps": round(self.fps, 1),
                "frames": self.frames, "device": self.detail}

    def save_shot(self, frame):
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        p = self.shots_dir / f"shot_{time.strftime('%H%M%S')}_{int(time.time()*1000)%1000:03d}.png"
        save_screenshot(frame, p)
        return p

    def record(self, first_frame, seconds: float, name: str) -> Path:
        """Record from the LIVE stream on this same session — no second tap."""
        from .recorder import make_recorder
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        out = self.clips_dir / f"{name}_{time.strftime('%H%M%S')}.mp4"
        rec = make_recorder(out, fps=30.0)
        rec.open(first_frame)
        t0 = time.time()
        n = 0
        while time.time() - t0 < seconds and self.state == "live":
            f = self.latest.get()
            if f is not None and f.timestamp != first_frame.timestamp:
                rec.write(f)
                n += 1
            time.sleep(0.02)
        rec.close()
        print(f"[supervisor] recorded {n} frames -> {out}", flush=True)
        return out

    # -- the loop --------------------------------------------------------------
    def _open_with_consent(self) -> bool:
        """Open source; allow up to consent_timeout for the tap."""
        self.source.close() if self.source else None
        self.source = self._make_source()
        self.source.open()
        self.state = "waiting-consent"
        self.detail = self.device_name()
        print("[supervisor] session open — waiting for consent tap "
              f"(up to {self.consent_timeout:.0f}s)...", flush=True)
        deadline = time.time() + self.consent_timeout
        while time.time() < deadline and not self._stop.is_set():
            f = self.source.read_frame()
            if f is not None:
                self.latest.set(f)
                self.frames += 1
                print("[supervisor] >>> consent granted — stream live <<<", flush=True)
                return True
            time.sleep(0.05)
        return False

    def _grab_loop(self):
        n = 0
        t_fps = time.perf_counter()
        n_fps = 0
        backoff = 1.0
        while not self._stop.is_set():
            if self.source is None:
                try:
                    if not self._open_with_consent():
                        self.state = "waiting-consent"
                        time.sleep(backoff)
                        continue
                except Exception as e:
                    self.state = "reconnecting"
                    self.detail = f"{type(e).__name__}: {e}"
                    print(f"[supervisor] open failed: {e} — retry in {backoff:.0f}s",
                          flush=True)
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 15.0)
                    continue
            try:
                f = self.source.read_frame()
            except Exception as e:
                print(f"[supervisor] stream lost: {e}", flush=True)
                self.state = "reconnecting"
                self.source = None
                continue
            if f is None:
                # long silence after being live => consent revoked / session ended
                last_read = getattr(self.source, "last_read_seconds", 0.0)
                if self.state == "live" and last_read > 2.0:
                    misses = getattr(self, "_misses", 0) + 1
                    self._misses = misses
                    if misses >= 20:   # ~40s of silence at 5s timeouts... tune below
                        print("[supervisor] stream went silent — re-opening session",
                              flush=True)
                        self.state = "reconnecting"
                        try:
                            self.source.close()
                        except Exception:
                            pass
                        self.source = None
                        self._misses = 0
                        continue
                else:
                    self._misses = 0
                time.sleep(0.003)
                continue
            self._misses = 0
            if self.state != "live":
                self.state = "live"
                backoff = 1.0
            self.latest.set(f)
            n += 1
            n_fps += 1
            dt = time.perf_counter() - t_fps
            if dt >= 2.0:
                self.fps = n_fps / dt
                self.frames = n
                print(f"\r[supervisor/{self.source.info.name}] "
                      f"{self.fps:.1f} fps ({n} frames)", end="", flush=True)
                t_fps = time.perf_counter()
                n_fps = 0
        print(flush=True)


class WebViewer:
    """Supervisor-driven viewer: one session, reconnecting grabber, HTTP UI."""

    def __init__(self, source_or_factory, port: int = 8765, shots_dir="shots",
                 max_seconds=None, clips_dir="out"):
        # accept either a ready source (old signature/tests) or a factory;
        # either way the supervisor owns open/close/reconnect from here on
        if callable(source_or_factory):
            factory = source_or_factory
        else:
            ready = source_or_factory
            factory = lambda: ready  # noqa: E731
        self.sup = Supervisor(factory, shots_dir=shots_dir, clips_dir=clips_dir)
        self.port = port
        self.max_seconds = max_seconds
        self.latest = self.sup.latest
        self.source = None  # lifetime owned by supervisor now

    def _loop(self):
        self.sup._grab_loop()

    def run(self) -> dict:
        handler = type("H", (_Handler,), {"latest": self.latest, "sup": self.sup})
        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        url = f"http://127.0.0.1:{self.port}"
        stop_evt = threading.Event()
        self.sup._stop = stop_evt
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()
        print(f"[serve] open {url} in a browser (Ctrl+C here to stop)", flush=True)
        try:
            if self.max_seconds:
                httpd.timeout = 0.5
                end = time.time() + self.max_seconds
                while time.time() < end:
                    httpd.handle_request()
            else:
                httpd.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            stop_evt.set()
            t.join(timeout=2)
            httpd.server_close()
            if self.sup.source:
                try:
                    self.sup.source.close()
                except Exception:
                    pass
        return {"url": url}
