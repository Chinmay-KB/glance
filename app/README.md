# wp-mirror `app/` — modern shell around the 2014 projection rig

Python 3.11, pure-ctypes WinUSB (no compiler needed). Wraps the proven
WP8.1 "project my screen" protocol; every layer works hardware-free via a
fake frame source.

## Setup

```bash
cd app
uv venv .venv && uv pip install -p .venv numpy Pillow imageio-ffmpeg mcp pytest
# (a ready .venv is already in place)
```

## Commands (`python wp_mirror.py ...`)

| command | what it does | needs phone? |
|---|---|---|
| `status` | list WP8.1 USB projection devices | no (prints "no devices") |
| `selftest` | offline checks: header parse, RGB565→888, rotation, detection | no |
| `shot -o out.png` [--source usb\|exe\|fake] | one-frame PNG (+ .json metadata) | yes for real shot |
| `record SECONDS out.mp4` | H.264 recording of the live stream (PNG-seq fallback if no ffmpeg) | yes |
| `serve --port 8765` | browser viewer: MJPEG stream at http://127.0.0.1:8765, `/shot.png`, `/save-shot` | yes (try `--source fake`) |
| `mirror` | supervised live mirror with auto-reconnect (M3 state machine) | yes |
| `mcp` | MCP stdio server (tools: device_status/screenshot/record_start/record_stop/stream_url) | lazily on first tool call |
| `fake --seconds 3 -o demo.mp4` | full pipeline smoke test on synthetic frames | no |

Global flags: `--source auto|usb|exe|fake`, `--exe PATH`, `--fps N`,
`--allow-fake`. `auto` prefers USB when the phone is present, falls back to
the legacy exe wrapper, errors otherwise (or fakes with `--allow-fake`).

## Architecture

```
FrameSource seam (framesource/base.py)
├── wp81_usb.py    pure-Python WinUSB client — THE modern path
│                  GUID {31648E59-6FCB-4D81-9C97-D00999B0459A},
│                  ctl 0x21 NOTIFY(2)/READY(3)/FORCE(4), bulk pull ≤0xC8600,
│                  header @0 fourcc 0x44555608 flags==2, RGB565 pixels @0x200
├── legacy_exe.py  wraps PROVEN MyProjectionClient.exe: launches/attaches,
│                  BitBlt-captures its render window into frames
└── fake.py        deterministic synthetic phone screen (dev/tests)

consumers: pipeline.py (mirror loop + M3 reconnect supervisor),
webviewer.py (stdlib HTTP MJPEG), recorder.py (ffmpeg pipe → mp4),
screenshot.py (PNG+json), mcp_server.py (MCP stdio), inputctl.py (stub seam)
```

## Using the phone

1. Lumia 1020 dev-unlocked; Settings → project my screen → enable **USB**.
2. Plug in (data-capable cable), then:
   ```bash
   python wp_mirror.py status          # must print the RM-875 device path
   python wp_mirror.py shot            # shots/shot_*.png
   python wp_mirror.py serve           # open http://127.0.0.1:8765
   python wp_mirror.py record 10 clip.mp4
   ```
3. If USB transport misbehaves: `--source exe` mirrors through the proven 2014
   binary while we debug (fallback ladder item 3 in PLAN.md).

## Tests

```bash
.venv/Scripts/python.exe -m pytest tests/ -q      # 17 passed, no phone needed
.venv/Scripts/python.exe tests/mcp_stdio_probe.py # MCP tools/list evidence
```
