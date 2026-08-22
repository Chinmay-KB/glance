# WP8.1 USB Projection Protocol — Decoded from reference source

Source of truth: `reference/WinPhoneProjection/src/WP81ProjectionClient/` (read-only).
Copies of all read files live in `research/refcopy/` for grep-ability. Original author:
ShanYe [K.F Yang], 2014-04-24; reverse-engineered from Microsoft's Project My Screen App 8.10.12349.

## Transport
- Windows **WinUSB** (`winusb.sys`), no custom driver install needed on Win7+.
- Phone exposes the interface ONLY when *Settings → project my screen* is enabled (USB mode).
  Host app must be running/listening when the user enables it ("Searching…" handshake).

## Device detection
- Enumerate device interfaces of GUID `{31648E59-6FCB-4D81-9C97-D00999B0459A}`
  via SetupAPI: `SetupDiGetClassDevsW(DIGCF_PRESENT|DIGCF_DEVICEINTERFACE)` →
  `SetupDiEnumDeviceInterfaces` → `SetupDiGetDeviceInterfaceDetailW` → device path.
- Friendly name: `SetupDiGetDevicePropertyW`, DEVPKEY pid=14,
  fmtid `{A45C254E-DF1C-4EFD-8020-67D146A850E0}` (= BusReportedDeviceDesc), e.g. "Lumia 1020".
- Open: `CreateFileW(devPath, GENERIC_READ|GENERIC_WRITE, share RW, OPEN_EXISTING, FILE_FLAG_OVERLAPPED)`.
- `WinUsb_Initialize` → requires bNumEndpoints == 2, both **bulk**.
  - pipe index 0 = DATA (screen frames IN)
  - pipe index 1 = CONTROL (queried, never written by this client)
- Set pipe policy **SHORT_PACKET_TERMINATE (policy 7) = TRUE** on both pipes.
- Speed check optional: `WinUsb_QueryDeviceInformation(DEVICE_SPEED)`.

## Control transfers (EP0), WINUSB_SETUP_PACKET RequestType = **0x21** (class, iface recipient)
| Code | Name   | Meaning |
|------|--------|---------|
| 2    | NOTIFY | Initialize(): "start projecting" notification |
| 3    | READY  | sent before EVERY frame pull |
| 4    | FORCE  | defined, unused in this client |

Frame loop is **host-pulled**: READY ctl → async `WinUsb_ReadPipe(data pipe, ≤0xC8600 bytes)`.

## Frame format (buffer layout)
- Header struct `WP_SCRREN_TO_PC_DATA` at offset 0, pixels at offset **0x200**.
- Max buffer `0xC8600` (sized ~854×480 @16bpp) ⇒ phone scales projection down to fit;
  native res arrives separately in header (Lumia 1020 panel = 768×1280).

```
offset  size  field
0x00    4     dwFourcc        == 0x44555608  (magic, must match)
0x04    4     dwFlags         == 2           (also dwVersion union)
0x08    4     nImageDataLength (>0)
0x0C    4     dwUnk0
0x10    4     dwUnk1
0x14    4     dwUnk2
0x18    4     dwImageBits     16 (RGB565) / 24 / 32 possible
0x1C    4     dwUnk3
0x20    2     wRawWidth       phone-native width
0x22    2     wRawHeight      phone-native height
0x24    2     wDisplayWidth   projected width  (stride = w × bpp_bytes, no padding)
0x26    2     wDisplayHeight  projected height
0x28    2     wScrOrientation 0 default, 1 portrait, 2 landscape(back key), 8 landscape(search key)
0x200   n     raw RGB565 pixel data
```

## Hang-up detection
ReadPipe failure / timeout in reader thread ⇒ post WM_WP81_PC_HANGUP (unplug or projection disabled).

## What the old app did with frames (MyProjectionClient/)
- Reader thread → WIC bitmap (16bppBGR565) → Render thread converts to 32bppPBGRA →
  D2D1 HwndRenderTarget DrawBitmap; orientation = render-time rotation transform.
- Recording: taps rendered frames via shared queue throttled to 25 fps → IMFMediaBuffer →
  IMFSinkWriter H.264 MP4 (`Win_MPEG4_H264_FileContainer.cpp`); hardware MFT optional
  (QuickSync CLSID probe). WIC flip/rotator fixes orientation per-frame.
- Screenshot: GDI BitBlt of the render window + GDI+ JPEG save (window-level, not frame-level).
- Audio: `WasapiWaveRecorder::InitializeFromWinPhone()` ⇒ the phone surfaces as a **WASAPI
  audio endpoint over USB** while projecting; old app could mix that into MP3-in-MP4.
  (Not wired into main.cpp recording path by default.)

## Not present anywhere in protocol/app (confirmed by full source read)
- **No input/touch injection.** Protocol is one-way video (+ ctl codes). Control needs a
  separate phone-side route — see FINDINGS.md §control.
- No audio wiring by default; no WiFi transport (official MS app supported wireless too — unexplored here).
