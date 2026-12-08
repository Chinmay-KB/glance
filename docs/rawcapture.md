# Raw capture for live-tile evidence (E1)

Lossless, per-pull timestamped recording of the Lumia USB stream, in one
long-lived process. Code: `app/wpmirror/rawcapture.py`. Emulator benchmark:
`app/tools/emu_capture_bench.py`.

## Status of the claims (read this first)

| Claim | State |
|---|---|
| Recording is lossless: bytes on disk are the bytes the USB read returned | **Verified** on the synthetic source (byte-identical, consecutive counters, 0 drops at 47 fps x 768 KB, including under 100 % host CPU). Not yet on a phone. |
| Lumia stream >= 40 fps with timestamps | **Unknown.** Earlier sessions measured about 47 fps raw (`docs/usb-bring-up.md`); the new recorder has not been run against a Lumia. Needs a person to plug in, wake and unlock the phone, and tap consent. |
| Whether the phone sends repeated identical frames when the screen is static | **Unknown**, measured by the first hardware run (`analyze` reports distinct-content frames next to pulls). |
| Whether a timestamp is the phone's render time | **No.** The stream is pull-based; the stamp is when the host received the frame. |

## Run a session

```bash
export TMP=D:/wpwork/tmp TEMP=D:/wpwork/tmp          # C: is nearly full
cd app
python -m wpmirror.rawcapture serve --root D:/wpwork/captures --port 8780
```

The process opens the phone once and **keeps the session**. The phone shows
"Allow screen projection?" once; it must be awake and unlocked. If the stream
dies it reconnects (a new tap is then needed, and an event is logged). Close
the browser viewer first: only one process can hold the interface.

Control (all `GET`, bound to 127.0.0.1):

| Path | Effect |
|---|---|
| `/status` | state (`waiting-consent`, `live`, `reconnecting`), pulls, recording, ms since last frame |
| `/start?name=r01&scenario=press` | sample host load (6 s), refuse a busy host, start recording into `<root>/<name>/`. `&allow_load=1` records anyway, marked `timing_qualified_load=false` |
| `/mark?text=tapped+tile+3` | timestamped marker into `events.jsonl` (use for manual sessions) |
| `/stop` | finish, write `meta.json`, return it |
| `/shot.png` | latest frame as PNG, to see what the phone shows |
| `/quit` | stop the session |

Name repeats `r01`, `r02`, `r03` (r03 is the held-out confirmation, fit on r01
and r02).

## Recording layout

| File | Content |
|---|---|
| `frames.bin` | the USB transfers exactly as received (512-byte header + RGB565 pixels), concatenated; nothing converted |
| `index.csv` | one row per pull: `seq, t_ready_ns, t_done_ns, status, offset, nbytes, width, height, bits, orientation, pixel_crc32`. `status` is `ok`, `empty` (nothing within the read timeout), `bad-header`, or `dropped` (writer queue full: the pull is indexed but its pixels were not kept) |
| `events.jsonl` | session opened/live/lost/reopened, markers, drops |
| `meta.json` | clock anchor, host-load samples, counts, interval distribution, scenario |

Storage: 768 KB per frame, about 36 MB/s, about 130 GB per hour. Keep
recordings short; E4 (long passive) must use change-triggered or low-rate
capture instead.

## Clocks and what a timestamp means

* `t_done_ns` is `time.perf_counter_ns()` (QPC, monotonic) taken the instant
  the bulk read returns. It is the per-frame host timestamp. `t_ready_ns` is
  taken just before the READY control transfer.
* `time.time()` is not used per frame: its resolution here is 15.6 ms.
  `meta.json.anchor` holds one back-to-back `(wall_ns, perf_ns)` pair per
  recording to map to wall time.
* Frames are **pulled**. The interval distribution is the host pull cadence;
  it bounds, but is not, the phone's render timing. For passive or manual
  runs, t0 is the pixel onset and only durations and curve shape may be
  claimed (plan, *Evidence rules*).

## Analyse and export

```bash
python -m wpmirror.rawcapture analyze D:/wpwork/captures/r01 --window 3.0 6.0
python -m wpmirror.rawcapture export  D:/wpwork/captures/r01 D:/wpwork/captures/r01_png --window 3.0 6.0
```

`analyze` reports pull and distinct-content interval distributions and the
plan's gap rule: a trial is rejected if any gap inside the motion window
exceeds 1.5x the median interval. `export` writes a PNG sequence plus
`timestamps.csv`. PNG holds the RGB888 expansion; `png_to_rgb565` recovers the
original RGB565 bits exactly (tested over all 65 536 values).

## Host load

Every recording samples whole-machine CPU for 6 s first and stores it. The
gate (mean <= 35 %, peak <= 60 %) is **provisional**: it exists to refuse the
100 % host that disqualified the #126 spikes, and has not been validated
against measured rate-versus-load. Do not time a run the gate refused; ask for
a quiet window instead.

## First Lumia session checklist (batch it; one consent tap)

1. Plug in, phone awake and unlocked, Settings > project my screen on.
2. `serve`, tap YES once, confirm `/status` says `live`, check `/shot.png`.
3. **Rate/lossless acceptance:** `/start?name=rate_r01`, 10 s of motion on the
   phone, `/stop`, `analyze`: need >= 40 fps, `dropped = 0`, report the
   distribution. Repeat to r03.
4. **#126 S1 / S2 (Lumia part):** do them in this session, with `/mark` at each
   step.
5. **Motion-stop check:** on the emulator all tile motion stopped 34-40 s
   after the last input. Leave Start untouched for 90 s under `/start`,
   `/mark` the last touch, and read when changes stop (`analyze` distinct
   frames).
