# wp-mirror app — Scaffolder decisions log

## 2026-08-22 — Architecture lock

**Goal today:** screen-mirroring path end-to-end, wrapping the proven 2014 rig, with clean
seams for screenshot / recording / future input.

### Environment facts found (verified by command)
- Python 3.11.16 **64-bit only** (`struct.calcsize('P')*8 == 64`). No 32-bit interpreter.
- `WP81ProjectionClient.dll` is **x86** (PE machine=0x14c) and exposes **C++ class methods**
  (`virtual BOOL STDMETHODCALLTYPE` on `CWP81ProjectionClient`, per reference source).
  → Loading it from our Python is impossible on two counts: bitness mismatch AND mangled
  C++ exports with `this`-pointer ABI. A compiler shim would need MSVC/MinGW — none present
  (`gcc/cl/rustc/dotnet` all missing; VS2015 ISO exists as last resort, not needed for v0).
- numpy + Pillow already installed system-wide; PyPI reachable via uv; tkinter present;
  pygame/imageio-ffmpeg installable into venv.
- No ffmpeg on PATH → recording uses `imageio-ffmpeg`'s bundled static binary (pip), with a
  PNG-sequence fallback if that's unavailable at runtime.

### Decision D1: three FrameSource backends behind one seam
`FrameSource.read_frame() -> Frame | None` is THE seam. Implementations:
1. **UsbFrameSource** (`framesource/wp81_usb.py`) — faithful pure-Python port of the
   reverse-engineered protocol (WinUSB via ctypes; no driver, no compiler):
   - device interface GUID `{31648E59-6FCB-4D81-9C97-D00999B0459A}` (from FindUsbDev.cpp)
   - control transfers RequestType=0x21, Request=2 NOTIFY / 3 READY / 4 FORCE
   - bulk read up to 0xC8600 bytes; frame header at +0x200 per WP_SCRREN_TO_PC_DATA:
     fourcc 0x44555608, flags==2, RGB565 (bits=16), w/h in header words.
   This is the modern direct path (~30fps target). Risk if wrong: colors swapped BGR/RGB,
   orientation mapping — both are one-flag fixes after first live contact.
2. **LegacyExeWindowSource** (`framesource/legacy_exe.py`) — launches (or attaches to) the
   PROVEN `MyProjectionClient.exe`, finds its render window by PID, BitBlt-captures the
   client area into frames. Wraps the guaranteed-working binary so mirroring works TODAY
   even if my USB port has a bug; screenshot/recorder/viewer all consume these frames
   normally. Degradation: exe missing or window not found → clear error, never crash.
3. **FakeSource** (`fake.py`) — deterministic animated synthetic phone UI (RGB888), for
   hardware-free development and tests. Every downstream layer must work off fake alone.

### Decision D2: don't wrap the DLL in-process; keep a documented escape hatch
Direct ctypes wrap rejected (see env facts). Escape hatch documented in README: a ~100-line
C shim could expose flat C exports; needs any C compiler + still needs 32-bit process
boundary (out-of-proc JSON bridge). Only worth it if UsbFrameSource hits a wall on real hw.

### Decision D3: viewer = pygame; recorder = ffmpeg pipe (imageio-ffmpeg), PNG-seq fallback
Screenshot = PIL PNG (+ .json sidecar with protocol metadata). All layers tested against
FakeSource without the phone plugged in.

### Decision D4: input control is a stub seam only (`inputctl.py`)
ABC `InputController(tap/text/key)` raising NotImplementedError. Phone is interop-unlocked
which may allow injection later; do NOT spend today's budget there.

### Decision D5: PLAN.md reconciliation (research agent landed mid-build)
Consumed PLAN.md (M1-M7) + research/PROTOCOL.md after they published. Protocol decode
matches my port byte-for-byte (GUID, ctl codes, header layout) — independent validation.
Adopted from the plan: browser MJPEG viewer is PRIMARY (pygame kept as optional module),
MCP stdio server added (mcp SDK), M3 reconnect state machine added (`pipeline.run_supervised`),
CLI contract satisfied via `wp_mirror.py` shim → wpmirror.cli. Kept: FrameSource seam naming.

### Decision D6: synchronous ReadPipe (their documented fallback)
PLAN M2 prefers OVERLAPPED reads; I use sync blocking reads = plan's documented fallback
("Fallback if async misbehaves: synchronous ReadPipe"). Stop-path uses AbortPipe from
closer thread. Revisit only if hang-up latency matters on live hardware.

### Bugs found & fixed during bring-up (all caught by tests/selftest)
- RGB565 conversion uint8 overflow (31*255 wraps) → LUT-based conversion.
- mcp SDK 2.0.0 removed `mcp.server.fastmcp` → import fallback to `MCPServer`.
- argparse global flags rejected after subcommand → parent-parser pattern.

### Evidence log (2026-08-22)
- `pytest tests/ -q` → **17 passed** (protocol parse, RGB565 colors, fake E2E incl. mp4 artifact, CLI).
- `wp_mirror.py selftest` → all true, devices_present:0 (phone unplugged, graceful).
- `wp_mirror.py fake --seconds 3 -o out/fake_demo.mp4` → 49 frames, 41KB mp4 (imageio-ffmpeg binary).
- `wp_mirror.py shot --source fake` → shots/fake_shot.png 480×854 + json sidecar (visually verified).
- serve probe (single-script spawn/probe/kill): page=200, /shot.png=3528B, /save-shot→shots\shot_005403_567.png opens 480×854, /stream.mjpg multipart w/ JPEG SOI. Long-run grabber: 668 frames@~16.6fps over 40s.
- MCP stdio probe (tests/mcp_stdio_probe.py): initialize OK (serverInfo wp-mirror), tools/list OK = [device_status, record_start, record_stop, screenshot, stream_url] → PASS.
- GDI BitBlt helper sanity: captured a real desktop window 1366×728 → shots/window_capture_test.png.
- `wp_mirror.py status` with no phone → "no devices", exit 0.
- Known perf note: fake-source pipeline ~16fps (synthesis + RGB pipe overhead). Real USB frames skip synthesis; ffmpeg encodes async. Measure real fps when phone lands.

### Unblock steps for live-hardware day
1. Phone prep per BRIEFING (project my screen ON, USB).
2. `python wp_mirror.py status` must list RM-875; then shot/serve/record/mirror.
3. If UsbFrameSource fails: compare against refcopy line-by-line; try `--source exe`
   (proven binary) meanwhile; check BGR-vs-RGB flag note in wp81_usb.rgb565_to_rgb888.
4. Register MCP in Hermes afterwards (separate consent flow, PLAN M6 note).

## Workspace
- `wpmirror/` package, `tests/`, `.venv/` (uv, --system-site-packages so numpy/PIL come free),
  `_ref_decoded/` (GBK→UTF8 copies of key reference headers for reading; reference itself untouched).
