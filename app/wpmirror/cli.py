"""Command line interface. All commands degrade gracefully without hardware."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def cmd_status(args) -> int:
    from .device import enumerate_projection_devices
    devs = enumerate_projection_devices()
    if not devs:
        print("no devices (plug in Lumia; Settings > project my screen must be enabled)")
        return 0
    print(f"{len(devs)} projection device(s):")
    for d in devs:
        print(f"  [{d.index}] {d.description or '<unnamed>'}")
        print(f"      {d.device_path}")
        print(json.dumps({"index": d.index, "description": d.description,
                          "path": d.device_path}))
    return 0


def _make_source(args, need_real: bool):
    from .framesource import make_source
    return make_source(args.source, exe_path=args.exe, fps=args.fps,
                       allow_fake_fallback=(args.allow_fake and not need_real))


def cmd_shot(args) -> int:
    from .screenshot import save_screenshot
    src = _make_source(args, need_real=True)
    try:
        src.open()
        f = None
        deadline = time.time() + 20.0
        while f is None and time.time() < deadline:
            f = src.read_frame()
            if f is None:
                time.sleep(0.01)
        if f is None:
            raise RuntimeError(f"no frame in 20s from source '{src.info.name}'")
        out = save_screenshot(f, args.output)
        w, h, _ = f.rotated_rgb()
        hdr = {"file": str(out), "width": w, "height": h, "source": f.source,
               "bits": f.bits, "orientation": f.orientation}
        print(json.dumps(hdr))
        return 0
    finally:
        try:
            src.close()
        except Exception:
            pass


def cmd_record(args) -> int:
    from .recorder import make_recorder
    from .pipeline import run_mirror
    src = _make_source(args, need_real=True)
    rec = make_recorder(args.output, fps=args.fps)
    with src:
        stats = run_mirror(src, viewer=None, recorder=rec, max_seconds=args.seconds)
    print(json.dumps({**stats, **rec.stats()}))
    return 0 if stats["frames"] > 0 else 1


def cmd_serve(args) -> int:
    from .webviewer import WebViewer
    src = _make_source(args, need_real=True)
    v = WebViewer(src, port=args.port, shots_dir="shots", max_seconds=args.seconds)
    v.run()
    return 0


def cmd_mirror(args) -> int:
    """Supervised live mirror (M3): auto-reconnect; optional recorder."""
    from .pipeline import run_supervised
    from .framesource.base import SourceError

    def factory():
        return _make_source(args, need_real=True)

    rec = None
    if args.record:
        from .recorder import make_recorder
        stamp = time.strftime("%Y%m%d_%H%M%S")
        rec = make_recorder(str(Path("clips") / f"mirror_{stamp}.mp4"), fps=args.fps)
    totals = run_supervised(factory, recorder=None, max_seconds=args.seconds,
                            quiet=False)
    # NOTE: recorder lifecycle per-session is M4 follow-up; today mirror proves
    # the reconnect loop + live stream (use `serve` or `record` for capture).
    print(json.dumps(totals))
    return 0


def cmd_fake(args) -> int:
    """Hardware-free smoke: fake source through the full pipeline."""
    from .framesource.fake import FakePhone
    from .pipeline import run_mirror
    from .recorder import make_recorder
    src = FakePhone(fps=args.fps)
    rec = make_recorder(args.output, fps=args.fps)
    stats = run_mirror(src, viewer=None, recorder=rec, max_seconds=args.seconds)
    print(json.dumps({**stats, **rec.stats()}))
    return 0


def cmd_selftest(args) -> int:
    """Offline checks: header parse, RGB565 conversion, orientation, detection."""
    from .framesource.wp81_usb import parse_frame_header, rgb565_to_rgb888
    from .framesource.base import Frame, ORI_HORI_KEY_BACK

    buf = bytearray(0x200 + 8)
    import struct
    struct.pack_into("<8I5H", buf, 0,
                     0x44555608, 2, 8, 0, 0, 0, 16, 0, 768, 1280, 480, 854, 1)
    hdr = parse_frame_header(bytes(buf))
    assert hdr and hdr["display"] == (480, 854), hdr

    px = struct.pack("<4H", 0xFFFF, 0x0000, 0xF800, 0x07E0)
    rgb = rgb565_to_rgb888(px, 2, 2)
    exp = bytes([255, 255, 255] + [0, 0, 0] + [255, 0, 0] + [0, 255, 0])
    assert rgb == exp, (rgb.hex(), exp.hex())

    f = Frame(width=2, height=1, rgb=bytes([255, 0, 0, 0, 255, 0]),
              orientation=ORI_HORI_KEY_BACK)
    w, h, r = f.rotated_rgb()
    assert (w, h) == (1, 2)

    from .device import enumerate_projection_devices
    devs = enumerate_projection_devices()

    ok = {"header": True, "rgb565": True, "rotate": True,
          "detect_ok": True, "devices_present": len(devs)}
    print(json.dumps(ok))
    return 0


def cmd_mcp(args) -> int:
    from .mcp_server import build_server
    build_server(source_kind=args.source, allow_fake=args.allow_fake).run()
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--source", default="auto",
                        help="auto|usb|exe|fake (default auto)")
    common.add_argument("--exe", default=None,
                        help="path to MyProjectionClient.exe for the exe wrapper")
    common.add_argument("--fps", type=float, default=30.0)
    common.add_argument("--allow-fake", action="store_true",
                        help="fall back to synthetic source when no hardware")

    p = argparse.ArgumentParser(prog="wp_mirror", parents=[common],
                                description="WP8.1 phone mirroring (modern shell)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def sp(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    sp("status").set_defaults(fn=cmd_status)

    s = sp("shot")
    s.add_argument("-o", "--output", default=None)
    s.set_defaults(fn=cmd_shot)

    r = sp("record")
    r.add_argument("seconds", type=float)
    r.add_argument("output")
    r.set_defaults(fn=cmd_record)

    v = sp("serve")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--seconds", type=float, default=None)
    v.set_defaults(fn=cmd_serve)

    m = sp("mirror")
    m.add_argument("--seconds", type=float, default=None)
    m.add_argument("--record", action="store_true")
    m.set_defaults(fn=cmd_mirror)

    f = sp("fake")
    f.add_argument("--seconds", type=float, default=3.0)
    f.add_argument("-o", "--output", default="out/fake_demo.mp4")
    f.set_defaults(fn=cmd_fake)

    sp("mcp").set_defaults(fn=cmd_mcp)
    sp("selftest").set_defaults(fn=cmd_selftest)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "source", None) == "auto":
        pass
    if args.cmd == "shot" and not args.output:
        args.output = Path("shots") / f"shot_{time.strftime('%Y%m%d_%H%M%S')}.png"
    try:
        return args.fn(args)
    except Exception as e:
        msg = str(e)
        print(f"error: {type(e).__name__}: {msg}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
