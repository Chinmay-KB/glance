"""Mirror pipeline: pump a FrameSource into sinks (viewer/recorder/screenshot)."""
from __future__ import annotations

import time


def run_mirror(source, viewer=None, recorder=None, screenshot_dir=None,
               max_seconds: float | None = None, quiet: bool = False):
    """Drive source -> viewer/recorder until user quits or max_seconds elapse.

    Returns dict of stats. Screenshot dir: writes periodic snapshots
    (shot_%06d.png every ~5s) when given.
    """
    stats = {"frames": 0, "dropped": 0, "started": time.time(), "fps_measured": 0.0}
    first = None
    t_last_frame = time.perf_counter()

    # first frame (blocking-ish with patience loop)
    deadline = time.time() + 20.0
    while first is None and time.time() < deadline:
        first = source.read_frame()
        if first is None:
            time.sleep(0.01)
    if first is None:
        raise RuntimeError(f"source '{source.info.name}' produced no first frame in 20s")

    if viewer:
        viewer.open(first)
    if recorder:
        recorder.open(first)

    shot_n = 0
    t_last_shot = 0.0
    t_fps = time.perf_counter()
    t_start = t_fps
    err = None

    try:
        while True:
            if max_seconds is not None and (time.perf_counter() - t_start) >= max_seconds:
                break
            if viewer and not viewer.pump():
                break
            f = source.read_frame()
            if f is None:
                time.sleep(0.002)
                continue
            stats["frames"] += 1
            if recorder:
                recorder.write(f)
            if viewer:
                viewer.blit(f)
            if screenshot_dir and (time.time() - t_last_shot) >= 5.0:
                from .screenshot import save_screenshot
                save_screenshot(f, f"{screenshot_dir}/shot_{shot_n:06d}.png")
                shot_n += 1
                t_last_shot = time.time()
            now = time.perf_counter()
            if now - t_fps >= 2.0:
                stats["fps_measured"] = stats["frames"] / (now - t_start)
                if not quiet:
                    print(f"\r[{source.info.name}] {stats['frames']} frames "
                          f"{stats['fps_measured']:.1f} fps", end="", flush=True)
                t_fps = now
            t_last_frame = now
    except KeyboardInterrupt:
        pass
    finally:
        if viewer:
            viewer.close()
        if recorder:
            recorder.close()
        source.close()
    stats["seconds"] = round(time.perf_counter() - t_start, 2)
    stats["fps_measured"] = round(stats["frames"] / max(stats["seconds"], 1e-6), 2)
    if not quiet:
        print()
    return stats


def run_supervised(factory, recorder=None, max_seconds=None, quiet=False, log=print):
    """M3: live-detection state machine with auto-reconnect.

    factory() -> fresh FrameSource (called on every connect attempt).
    Cycles NO_DEVICE -> STREAMING -> (HANGUP) -> NO_DEVICE ... until
    max_seconds elapse. Unplug/replug mid-run self-heals.
    """
    state = "NO_DEVICE"
    t_start = time.perf_counter()
    totals = {"frames": 0, "sessions": 0}
    while True:
        elapsed = time.perf_counter() - t_start
        if max_seconds is not None and elapsed >= max_seconds:
            break
        try:
            src = factory()
            src.open()
        except Exception as e:
            if not quiet and state != "NO_DEVICE":
                log(f"[state] {state} -> NO_DEVICE ({type(e).__name__})")
                state = "NO_DEVICE"
            elif not quiet and state != "NO_DEVICE":
                pass
            time.sleep(1.0)
            continue
        log(f"[state] {state} -> STREAMING ({src.info.name})")
        state = "STREAMING"
        totals["sessions"] += 1
        remaining = None if max_seconds is None else max_seconds - (time.perf_counter() - t_start)
        try:
            s = run_mirror(src, viewer=None, recorder=recorder,
                           max_seconds=remaining, quiet=True)
            totals["frames"] += s.get("frames", 0)
            log(f"[state] STREAMING -> HANGUP after {s.get('frames', 0)} frames "
                f"({s.get('fps_measured', 0)} fps)")
        except Exception as e:
            log(f"[state] stream error: {type(e).__name__}: {e}")
        finally:
            try:
                src.close()
            except Exception:
                pass
        state = "HANGUP"
    return totals
