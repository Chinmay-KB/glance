"""One-session capture: wait for consent tap, then shot + MP4 record together."""
import json
import time
from wpmirror.device import enumerate_projection_devices
from wpmirror.framesource.wp81_usb import UsbFrameSource
from wpmirror.screenshot import save_screenshot
from wpmirror.recorder import make_recorder

devs = enumerate_projection_devices()
assert devs, "no projection device"
src = UsbFrameSource(device_path=devs[0].device_path)
src.open()
print("session open — TAP YES on the phone now (90s window)...", flush=True)

t0 = time.time()
f = None
while f is None and time.time() - t0 < 90:
    f = src.read_frame()
    time.sleep(0.05)
assert f is not None, "no consent/frame in 90s"
print(f">>> live: {f.width}x{f.height} ({src.last_read_seconds*1000:.0f}ms)", flush=True)

path = save_screenshot(f, f"shots/shot_{time.strftime('%H%M%S')}.png")
print("shot:", path, flush=True)

rec = make_recorder("out/live_test.mp4", fps=30)
rec.open(f)
t0 = time.time()
n = 0
while time.time() - t0 < 8:
    fr = src.read_frame()
    if fr is not None:
        rec.write(fr)
        n += 1
    time.sleep(0.02)
rec.close()
src.close()
print(f"recorded {n} frames -> out/live_test.mp4 ({8:.0f}s wall)", flush=True)
print(json.dumps({"frames": n, "avg_fps": round(n / 8.0, 1)}), flush=True)
