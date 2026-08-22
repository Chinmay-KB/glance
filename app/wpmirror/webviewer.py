"""Browser live-viewer: localhost HTTP MJPEG stream + screenshot endpoint.

PLAN.md M5 shape — stdlib http.server only, Pillow JPEG encode.
Endpoints:
  /            minimal page with <img src="/stream.mjpg"> + shot button
  /stream.mjpg multipart JPEG at whatever fps the grabber achieves
  /shot.png    current frame as PNG (download)
  /save-shot   saves PNG under shots/ and answers with its path
"""
from __future__ import annotations

import io
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .screenshot import save_screenshot

_PAGE = """<!doctype html><title>wp-mirror</title>
<style>body{{background:#111;color:#ddd;font-family:sans-serif;text-align:center}}
img{{max-width:420px;border:1px solid #333}}</style>
<h3>wp-mirror — {src}</h3>
<img src="/stream.mjpg"><br>
<a href="/save-shot"><button>Save screenshot</button></a> <span id="msg"></span>
<script>fetch('/save-shot').then(r=>r.text()).then(t=>document.getElementById('msg').textContent=t)</script>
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
    latest: LatestFrame = None      # injected by WebViewer
    shots_dir: Path = None
    log = lambda self, *a, **k: None  # silence request logging

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        f = self.latest.get() if self.latest else None
        if self.path == "/":
            name = f.source if f else "no source yet"
            self._send(200, _PAGE.format(src=name).encode(), "text/html; charset=utf-8")
        elif self.path == "/stream.mjpg":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    f = self.latest.get()
                    if f is not None:
                        jpg = _jpeg(f)
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                         b"Content-Length: " + str(len(jpg)).encode()
                                         + b"\r\n\r\n" + jpg + b"\r\n")
                    time.sleep(1 / 30.0)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/shot.png" and f is not None:
            from PIL import Image
            w, h, rgb = f.rotated_rgb()
            buf = io.BytesIO()
            Image.frombytes("RGB", (w, h), rgb).save(buf, format="PNG")
            self._send(200, buf.getvalue(), "image/png")
        elif self.path == "/save-shot" and f is not None:
            self.shots_dir.mkdir(parents=True, exist_ok=True)
            p = self.shots_dir / f"shot_{time.strftime('%H%M%S')}_{int(time.time()*1000)%1000:03d}.png"
            save_screenshot(f, p)
            self._send(200, str(p).encode(), "text/plain")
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


class WebViewer:
    """Runs a grabber thread (source -> LatestFrame) + HTTP server. blocking run()."""

    def __init__(self, source, port: int = 8765, shots_dir="shots", max_seconds=None):
        self.source = source
        self.port = port
        self.shots_dir = Path(shots_dir)
        self.max_seconds = max_seconds
        self.latest = LatestFrame()

    def _grab_loop(self):
        stats = {"n": 0, "t0": time.perf_counter()}
        while not self._stop.is_set():
            try:
                f = self.source.read_frame()
            except Exception as e:
                print(f"[grabber] {type(e).__name__}: {e}", flush=True)
                break
            if f is None:
                time.sleep(0.003)
                continue
            self.latest.set(f)
            stats["n"] += 1
            dt = time.perf_counter() - stats["t0"]
            if dt >= 2.0:
                print(f"\r[serve/{self.source.info.name}] "
                      f"{stats['n'] / dt:.1f} fps ({stats['n']} frames)", end="", flush=True)
        print(flush=True)

    def run(self) -> dict:
        handler = type("H", (_Handler,), {"latest": self.latest,
                                          "shots_dir": self.shots_dir})
        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        url = f"http://127.0.0.1:{self.port}"
        self._stop = threading.Event()
        t = threading.Thread(target=self._grab_loop, daemon=True)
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
            self._stop.set()
            t.join(timeout=2)
            httpd.server_close()
            self.source.close()
        return {"url": url}
