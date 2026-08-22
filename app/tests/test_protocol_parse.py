"""Offline protocol checks against synthetic WP_SCRREN_TO_PC_DATA buffers."""
import struct

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wpmirror.framesource.wp81_usb import parse_frame_header, rgb565_to_rgb888


def _mkbuf(w=480, h=854, bits=16, length=None):
    buf = bytearray(0x200 + w * h * (bits // 8))
    struct.pack_into("<8I5H", buf, 0,
                     0x44555608,   # dwFourcc
                     2,            # dwFlags/dwVersion
                     length if length is not None else w * h * (bits // 8),
                     0, 0, 0,      # unk0..2
                     bits,         # dwImageBits
                     0,            # unk3
                     768, 1280,    # raw (Lumia panel)
                     w, h,         # display
                     1)            # orientation portrait
    return bytes(buf)


def test_header_valid():
    hdr = parse_frame_header(_mkbuf())
    assert hdr is not None
    assert hdr["display"] == (480, 854)
    assert hdr["raw"] == (768, 1280)
    assert hdr["bits"] == 16
    assert hdr["orientation"] == 1
    assert hdr["length"] == 480 * 854 * 2


def test_header_rejects_bad_fourcc():
    buf = bytearray(_mkbuf())
    struct.pack_into("<I", buf, 0, 0xDEADBEEF)
    assert parse_frame_header(bytes(buf)) is None


def test_header_rejects_bad_flags():
    buf = bytearray(_mkbuf())
    struct.pack_into("<I", buf, 4, 3)
    assert parse_frame_header(bytes(buf)) is None


def test_header_rejects_zero_length():
    buf = bytearray(_mkbuf(length=0))
    assert parse_frame_header(bytes(buf)) is None


def test_header_rejects_short():
    assert parse_frame_header(b"\x00" * 10) is None


def test_rgb565_known_colors():
    # white, black, max red (31<<11), max green (63<<5)
    px = struct.pack("<4H", 0xFFFF, 0x0000, 0xF800, 0x07E0)
    rgb = rgb565_to_rgb888(px, 2, 2)
    assert rgb == bytes([255, 255, 255] + [0, 0, 0] +
                        [255, 0, 0] + [0, 255, 0])


def test_rgb565_size():
    px = b"\x00\x00" * (100 * 50)
    out = rgb565_to_rgb888(px, 100, 50)
    assert len(out) == 100 * 50 * 3
