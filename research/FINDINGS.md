# FINDINGS — Modern architecture research for the WP-Mirror successor
(Research agent, 2026-08-22. All claims below verified against this machine or cited.)

## 1. Host constraint drives the stack
Verified on this machine (2026-08-22):
- NO Visual Studio / vswhere, NO dotnet, NO rustc, NO gcc, NO ffmpeg on PATH.
- Present: Node v22.23.2 + npm 12, Python 3.11.16, uv 0.12.5, git 2.54.
- ⇒ **Today's build must be compile-free.** VS2015 ISO exists as last resort; do not need it for v0–v2.

Dependency smoke test PASSED on this machine:
`uv run --with mcp --with pillow --with imageio-ffmpeg python -c ...` →
mcp SDK OK, Pillow 12.3.0 OK, ffmpeg binary OK at
`%LOCALAPPDATA%\uv\cache\archive-v0\_9yubDLixlFzMuki\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v7.1.exe`.

## 2. Why pure-Python ctypes WinUSB (not pywinusb / node-usb / libusb)
- pywinusb (PyPI): "Initially targeting simple HID devices management" — HID-oriented, wrong
  abstraction for a custom 2-bulk-endpoint WinUSB device.
- node-usb / pyusb ride libusb's WinUSB backend — extra moving parts + driver/GUID matching
  risk for a custom-class interface GUID.
- The entire protocol needs only 9 Win32/WinUSB calls (see PROTOCOL.md): SetupDiGetClassDevsW,
  SetupDiEnumDeviceInterfaces, SetupDiGetDeviceInterfaceDetailW, CreateFileW, WinUsb_Initialize,
  WinUsb_QueryPipe/SetPipePolicy, WinUsb_ControlTransfer, WinUsb_ReadPipe (overlapped).
  ~250 lines of ctypes, zero third-party deps, exact 1:1 mirror of the proven reference code.
- Throughput: worst case ~0.8 MB/frame @ ~30 fps ≈ 25 MB/s over USB2 bulk — ctypes memcpy +
  Pillow conversion handles this; if not, numpy view on the buffer (still wheel-only).

## 3. Modern architecture pattern (scrcpy / mobile-mcp as models)
- scrcpy (rom1v, Genymobile): device-side server + host client, **separate channels for video /
  audio / control**, host renders + injects. We inherit the shape (host-pulled video channel)
  but our "server" is the phone's built-in projection service — no device-side deploy needed
  for mirroring. Control would need the device-side agent (§5).
- mobile-mcp (mobile-next, 6k★): MCP server exposing **screenshot → coordinate-based taps**
  plus structured snapshots. On WP8.1 there is no accessibility tree; screenshot+coordinates
  is the only surface — matches our stretch goal exactly.
- Consequence: build the core as a **headless frame engine + small CLI/HTTP/MCP surfaces**,
  not a monolithic GUI app. GUI becomes one consumer of the engine.

## 4. Detection UX (goal #1: plug in → mirror appears)
Old app: manual Device menu click. Modern approach, all Win10-native, no compiler:
- Poll-free: `CM_Register_Notification` (CfgMgr32) for device-interface arrival/removal of
  GUID {31648E59-…} — ctypes-doable; simpler fallback = 1 s polling of SetupDi (still fine).
- Auto-connect single device; multi-device → pick first + log. Retry loop handles
  "projection enabled on phone after plug-in" ordering (phone shows "Searching…" until host listens).
- State machine: NO_DEVICE → WAIT_PROJECTION → STREAMING → HANGUP → back to WAIT_PROJECTION.
  (Old code's WM_WP81_PC_HANGUP maps to HANGUP.)

## 5. Device control (goal #4) — route analysis (the hard part)
Protocol has NO input channel (verified: control bulk pipe never written in reference client).
Candidate routes, ordered by realism for interop-unlocked Lumia 1020:

- **C1. Reverse the unused CONTROL bulk pipe.** The official MS app may accept host→phone
  commands there (or a 5th ctl code). Cheap to probe: write crafted packets, watch for
  reaction. Unknown odds, zero setup cost. *First spike.*
- **C2. Sideloaded phone-side agent (interop-unlocked native XAP).** Interop unlock grants
  ID_CAP_INTEROPSERVICES; XDA-era WP8.1 native execution exists (VCIFix-style, WPinternals
  root). Agent = tiny native server exposing tap/swipe/key; transport = USB RNDIS NCM NIC
  (WP8.1 "Internet sharing over USB") or the projection USB interface if C1 yields a channel.
  Touch injection on-phone is the unknown: WP8/8.1 has no public SendInput; needs driver-level
  IOCTL research (XDA: touch-injection was never publicly cracked on WP8.1; WPinternals-level
  root makes kernel research possible). *Days-weeks, not hours.*
- **C3. WPinternals full unlock → kernel route.** Bootloader/root unlock (ReneLergner/
  WPinternals) enables custom native services + driver research. Highest power, highest risk
  (brick risk, hours of setup). Out of scope for today; document only.
- Honest expectation: **v0–v2 + MCP screenshot tools ship today; control is a research spike
  with C1 probe as the only same-day experiment.**

## 6. Audio (bonus)
Phone surfaces as WASAPI endpoint while projecting (reference WasapiWaveRecorder::
InitializeFromWinPhone). Recording with phone audio = capture that endpoint (WASAPI loopback
via ctypes is possible but fiddly); defer unless cheap. Old app's MP3-in-MP4 path shows MF
sink writer accepts it — our ffmpeg pipe accepts any PCM too.

## 7. Recording without Media Foundation
imageio-ffmpeg wheel ships ffmpeg v7.1 exe (verified path above). Pipe raw RGB565→ffmpeg:
`ffmpeg -f rawvideo -pix_fmt rgb565le -s WxH -r 30 -i - -c:v libx264 -pix_fmt yuv420p out.mp4`
— zero MF code, orientation handled by pre-rotating or a transpose filter. Fallback if pipe
is finicky: MJPEG AVI writer in pure Python, or PNG-sequence → ffmpeg at stop.
