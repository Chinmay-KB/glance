# glance

Modern screen mirroring, recording, and (planned) remote control for Windows Phone 8.1 devices — over plain USB, no compiler required on the host.

> Not affiliated with [glanceapp/glance](https://github.com/glanceapp/glance) (self-hosted dashboards) or [glances](https://github.com/nicolargo/glances) (system monitors). This `glance` looks at your *phone*.

## Why

The only way to mirror a Windows Phone in 2026 is a 2014 binary (`MyProjectionClient.exe`) reverse-engineered from Microsoft's "Project My Screen App". It works — but it's x86-only, undocumented, and frozen in time. **glance** rebuilds that stack as clean, modern Python:

- pure-ctypes WinUSB client (the whole wire protocol fits in ~9 calls)
- seamless device detection — plug in, mirror appears
- screenshot capture & MP4 screen recording
- long-term: device control + an MCP server so AI agents can see and drive the phone

Target hardware: any Windows Phone 8.1 device (developed against a Lumia 1020, RM-875).

## Status

Day-one build — and the USB path is already **live**: plain Python detects the phone and
pulls real frames over ctypes WinUSB on Windows 10 x64. No driver install, no compiler.

| # | Milestone | Status |
|---|---|---|
| M1 | USB device detection | ✅ live (Lumia 909, RM-875) |
| M2 | Single-frame pull over WinUSB | ✅ live (RGB565 480×800 decoded) |
| M3 | Auto-reconnect ("seamless") loop | 🚧 built, plug/unplug unverified |
| M4 | MP4 screen recording | 🚧 pipeline proven on synthetic source |
| M5 | Browser viewer | 🚧 MJPEG server built, hardware test pending |
| M6 | MCP server for agent control | scaffolded (5 tools) |
| M7 | Input injection spike | |

## Docs

- [`research/PROTOCOL.md`](research/PROTOCOL.md) — full decode of the WP8.1 projection wire protocol (device GUID, bulk pipes, control transfers, frame header layout)
- [`docs/usb-bring-up.md`](docs/usb-bring-up.md) — every bug between "interface exists" and "frame on screen": x64 ctypes pitfalls, the overlapped-handle requirement, the consent flow
- [`PLAN.md`](PLAN.md) — build plan with acceptance criteria per milestone
- [`BRIEFING.md`](BRIEFING.md) — machine ground truth and constraints

## Credits

Standing on the shoulders of [evolution124/WinPhoneProjection](https://github.com/evolution124/WinPhoneProjection) (ShanYe / K.F Yang), whose 2014 reverse-engineering of the projection protocol made every line of this possible.

## License

MIT
