# USB bring-up notes — getting raw frames from a Lumia 1020 on Windows 10 x64

Chronicle of the first live-hardware session (2026-08-22). Every bug below cost real
debugging time; none is documented anywhere else as a set. If you're porting the WP8.1
projection protocol to modern Python/ctypes, read this before you start.

## Setup that worked

- Phone: Nokia Lumia 909 (RM-875), WP8.1, USB VID_0421 PID_0661, projection interface on `MI_02`
- Host: Windows 10 x64. No driver install needed — the phone exposes the WinUSB-compatible
  interface GUID `{31648E59-6FCB-4D81-9C97-D00999B0459A}` via Microsoft OS descriptors, and
  Windows binds `winusb.sys` automatically (verify: `DEVPKEY_Device_Service == WINUSB`)
- Useful ground-truth commands while debugging:
  - `pnputil /enum-interfaces` — shows whether the projection interface node exists and is enabled
  - `Get-PnpDevice -PresentOnly | ? InstanceId -match 'VID_0421'` — phone presence independent of projection state

## The four bugs between "interface exists" and "frame on screen"

### 1. Missing `argtypes` truncates 64-bit handles
**Symptom:** `ctypes.ArgumentError: argument 1: OverflowError: int too long to convert`
the moment any setupapi call ran against a found device.
**Cause:** `SetupDiGetDevicePropertyW` was called without an `argtypes` declaration. ctypes
then treats the 64-bit device-information handle (a value like `2583563591040`) as a 32-bit
`int` parameter and overflows.
**Fix:** declare `restype`/`argtypes` for **every** foreign function, no exceptions. The
handle parameters must be typed `c_void_p`, not left default.

### 2. Interface-detail struct `cbSize` differs on x64
**Symptom:** interface enumerates fine, but every device silently vanished — empty result
list with zero errors.
**Cause:** `SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize` must be exactly
`sizeof(DWORD) + alignment`: **6 on x86, 8 on x64**. Hardcoding 6 makes
`SetupDiGetDeviceInterfaceDetailW` fail, and our loop treated failure as "skip device".
(Several old blog posts assert "6 always" — they're 32-bit-era wrong.)
**Fix:** pick `8 if sizeof(c_void_p)==8 else 6`, and read the path string from
`buf + 4` (right after the DWORD), not from `buf + 0`.

### 3. winusb.sys refuses non-overlapped handles
**Symptom:** `CreateFileW` succeeds on the interface path, then `WinUsb_Initialize` fails
with `ERROR_INVALID_HANDLE (6)` — on a perfectly valid handle. Worse: calling it through a
partially-declared ctypes prototype segfaulted the interpreter instead of failing cleanly.
**Cause:** the 2014 client opened the device with `FILE_FLAG_OVERLAPPED`; we omitted the
flag. On Win10 x64, winusb.sys rejects synchronous handles outright.
**Fix:** open with `FILE_FLAG_OVERLAPPED` — and accept the consequences: every
`WinUsb_ControlTransfer` / `WinUsb_ReadPipe` must pass a proper `OVERLAPPED` with a real
event, pass **NULL** for the bytes-transferred out-pointer (that parameter must be NULL for
overlapped calls), then `WaitForSingleObject` + `GetOverlappedResult` for the count. Timeouts
are ours to implement: `WaitForSingleObject(..., ms)` then `CancelIoEx` on timeout.

### 4. Wrong pipe-type constant rejected good pipes
**Symptom:** `WinUsb_QueryPipe` returns two pipes; code aborted with "Pipes are not bulk".
**Cause:** `USBD_PIPE_TYPE_BULK` hardcoded as 3. Actual SDK enum:
`UsbdPipeTypeControl=0, Isochronous=1, Bulk=2, Interrupt=3`. We demanded Interrupt pipes.
**Fix:** compare against 2.

## Consent flow (behavioral, not a bug)

The first control transfer (`NOTIFY`, RequestType 0x21, Request 2) makes the **phone**
show *"Allow screen projection?"* with yes/no buttons. Nothing flows until that's tapped.
Poetic detail: our very first captured frame — pulled over the same wire that triggered it —
was the consent prompt itself asking to be accepted (`shots/shot_20260822_013520.png`,
480×800 RGB565). Grant once per session; subsequent READY/frame cycles then run without
re-prompting until disconnect.

## Debugging technique that cracked it

- Minimal standalone repros, one API call per script, `print(..., flush=True)` everywhere —
  buffered output dies with the process on native crashes
- `-X faulthandler` to separate "ctypes raised" from "native code took the process down"
- Cross-check every assumption against OS ground truth (`pnputil`, `Get-PnpDevice`) rather
  than trusting either our code or the 2014 source alone
- When ctypes misbehaves weirdly, suspect undeclared prototypes first — silent int truncation
  corrupts calls in ways that surface far from the cause

## Status after this session

| Milestone | State |
|---|---|
| M1 detection | working live (device name resolved from bus-reported descriptor) |
| M2 single frame | working live (RGB565 480×800 decoded correctly) |
| M3 auto-reconnect | code present, unverified against plug/unplug |
| M4 recording | pipeline proven on fake source; live capture pending |
