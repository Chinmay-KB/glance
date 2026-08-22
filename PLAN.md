# WP-MIRROR — Incremental Build Plan
*Written by the research agent 2026-08-22. Scaffolder: read-only for you.*
*Companion docs: `research/PROTOCOL.md` (decoded wire protocol), `research/FINDINGS.md` (architecture research + citations), `research/refcopy/` (grep-able copy of reference source).*

## 0. Decided stack (do not re-litigate)
**Python 3.11 + pure-ctypes WinUSB, Pillow, imageio-ffmpeg, mcp SDK — all verified working on THIS machine today** (see FINDINGS.md §1 for the passing smoke-test command and ffmpeg exe path).
Rationale: NO VS/dotnet/rustc/gcc exists here; every dependency is a prebuilt wheel; the whole wire protocol needs ~9 Win32 calls we already understand byte-for-byte.
⚠️ Do NOT plan to wrap `WP81ProjectionClient.dll` in-process: it is x86-only, host Python is x64. The old `MyProjectionClient.exe` remains usable only as a manual cross-check app.
Node/Electron UI: rejected — adds weight, browser viewer covers goal #1 UX.

## 1. Target architecture
```
phone (Lumia 1020, Settings→project my screen ON)
   └─ USB: WinUSB iface GUID {31648E59-6FCB-4D81-9C97-D00999B0459A}
        EP bulk IN (frames, pull-based via ctl READY) · EP bulk IN/OUT (control, unused)
wp_mirror/engine.py     WinUsbClient: detect/open/handshake/frame-pull (ctypes)
wp_mirror/frames.py     header parse (FOURCC 0x44555608 @0x00, pixels @0x200),
                        RGB565le → PIL Image, orientation rotate map {1:0°,2:-90°,8:+90°}
wp_mirror/recorder.py   frame→ffmpeg rawvideo pipe → mp4 (imageio-ffmpeg binary)
wp_mirror/viewer.py     localhost HTTP page: MJPEG stream + screenshot button (stdlib http.server)
wp_mirror/mcp_server.py MCP stdio server over the same engine (mcp SDK)
cli: wp_mirror.py  status|shot|record|serve|mcp
```
Engine is headless-first; viewer/MCP/CLI are thin consumers (scrcpy/mobile-mcp pattern).

## 2. Milestones — smallest working increment each, evidence required

### M1 — Detect (`status`)  [~1–2 h]
ctypes: SetupDiGetClassDevsW(PRESENT|DEVICEINTERFACE) on the GUID above →
EnumDeviceInterfaces → GetDeviceInterfaceDetailW → path; BusReportedDeviceDesc (pid=14,
fmtid A45C254E-…) → friendly name. Print all present phones.
**Done when:** phone plugged in + projection enabled ⇒ `python wp_mirror.py status` prints its path+name; unplugged ⇒ "no devices". Evidence: paste both outputs.
Gotchas: cbSize=6 trick on SP_DEVICE_INTERFACE_DETAIL_DATA_W (see refcopy FindUsbDev.cpp); W char buffers; DIGCF flags.

### M2 — Frame pull (`shot` single-frame)  [~3–4 h] ← riskiest step, do early
CreateFileW(OVERLAPPED) → WinUsb_Initialize → require 2 bulk EPs → SetPipePolicy(SHORT_PACKET_TERMINATE=TRUE, id 7, both) → **ctl NOTIFY(2)** once → loop {ctl READY(3) → async ReadPipe ≤0xC8600}. Parse header per PROTOCOL.md; reject unless fourcc==0x44555608 && flags==2. Convert RGB565le (stride=wDisplayWidth×2) → PNG.
**Done when:** `python wp_mirror.py shot out.png` writes a correct screenshot of the live phone (verify visually + `PIL.Image.open(...).size`). Evidence: PNG path + printed header fields (w/h/bits/orientation/fps-of-loop).
Gotchas: OVERLAPPED via ctypes (hEvent manual-reset; WaitForSingleObject then GetOverlappedResult); hang-up = read timeout → AbortPipe + reopen; phone must be in projection mode BEFORE first READY or stream stays silent (retry loop handles ordering); Lumia native 768×1280 but projected w×h are the display fields — trust them.
Fallback if async misbehaves: synchronous ReadPipe with timeout policy (ASAP vs SHORT_PACKET terms) — still no compiler needed.

### M3 — Live detection + auto-reconnect loop  [~1–2 h]
State machine NO_DEVICE→WAIT_PROJECTION→STREAMING→HANGUP→WAIT_PROJECTION; poll SetupDi @1 s inside one process (CM_Register_Notification optional later).
**Done when:** unplug+replug mid-run self-heals; log lines show transitions. Evidence: console transcript.

### M4 — Recording (`record N out.mp4`)  [~1–2 h]
Spawn ffmpeg (imageio_ffmpeg.get_ffmpeg_exe()): `-f rawvideo -pix_fmt rgb565le -s W×H -r <measured> -i - -c:v libx264 -pix_fmt yuv420p out.mp4`; write pixel payloads as they arrive; stop = close stdin.
**Done when:** 10 s recording plays back in a player, duration ≈10 s. Evidence: file path + ffprobe-style size/duration printout (ffmpeg -i).
Orientation: rotate in frames.py before piping (transpose filter alt).

### M5 — Browser viewer (`serve`)  [~2 h]
stdlib http.server: `/` = minimal HTML with <img src="/stream.mjpg">; `/stream.mjpg` = multipart JPEG at measured fps (Pillow JPEG encode); `/shot.png`.
**Done when:** opening http://127.0.0.1:8765 shows live phone; screenshot button saves file. Evidence: URL + saved shot path.

### M6 — MCP server (`mcp`)  [~2 h]
mcp SDK (stdio). Tools: `device_status()`, `screenshot(path?)` → returns PNG path (+dimensions), `record_start(path)/record_stop()` → mp4 path, `stream_url()`. Register in Hermes config afterwards (separate step, needs user consent flow).
**Done when:** `hermes mcp add`-style registration works OR `uv run --with mcp wp_mirror.py mcp` answers an MCP tools/list over stdio (testable with a tiny JSON-RPC script). Evidence: tools/list JSON output.

### M7 — STRETCH: control spike (only if M1–M6 land early)
C1 probe (hours): after READY, try WinUsb_WritePipe to control EP with speculative packets + try ctl codes beyond 2/3/4; watch phone for any reaction. Log everything. Expected odds low; treat as data collection for FINDINGS.md.
C2 (documented, not built today): interop-unlocked sideloaded native agent on phone; transport USB RNDIS; touch injection needs driver-level research (XDA/WPinternals territory). See FINDINGS.md §5.

## 3. Fallback ladder
1. Any WinUSB step fails → compare against refcopy line-by-line (it's proven against this exact phone).
2. Frame pipeline perf issues → numpy view for conversion (wheel-only).
3. Whole ctypes approach stalls >half day → run proven `MyProjectionClient.exe` for demo value while debugging continues (never fake success).
4. Compiler-dependent ideas (D2D viewer, MF sink writer) stay OUT unless user installs VS2015 ISO from Downloads/wp-dev-setup/.

## 4. Ground rules (from BRIEFING.md)
- Every milestone ends with real command output / file / screenshot path — no claimed success.
- Scaffold under `app/`, log decisions in `app/NOTES.md`. Never modify `reference/`. Root PLAN.md: researcher-owned.
- Phone prep before testing: dev-unlocked Lumia 1020, Settings → project my screen → enable USB projection; cable must be data-capable.
