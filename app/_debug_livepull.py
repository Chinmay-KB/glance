"""60s consent-wait poller: prints the moment frames start flowing."""
import time
from wpmirror.device import enumerate_projection_devices
from wpmirror.framesource.wp81_usb import UsbFrameSource

devs = enumerate_projection_devices()
assert devs, "no projection device"
src = UsbFrameSource(device_path=devs[0].device_path)
src.open()
print("open ok — waiting up to 60s for you to tap YES on the phone...", flush=True)

t0 = time.time()
ok_frames = 0
while time.time() - t0 < 90:
    f = src.read_frame()
    if f is not None:
        ok_frames += 1
        if ok_frames <= 3 or ok_frames % 25 == 0:
            print(f"frame {ok_frames}: {f.width}x{f.height} ({src.last_read_seconds*1000:.0f}ms)",
                  flush=True)
        if ok_frames == 1:
            print(">>> CONSENT GRANTED — stream is live <<<", flush=True)
    time.sleep(0.05)

print(f"total frames in 60s: {ok_frames}", flush=True)
src.close()
