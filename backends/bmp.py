"""Pure-Python BMP trailing metadata inspector and trimmer."""

from __future__ import annotations

import struct
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload
from ..models import CleanOptions, TagEntry, truncate_preview


def _expected_end(data: bytes) -> int:
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("Not a valid BMP file")
    bf_off = struct.unpack("<I", data[10:14])[0]
    dib_size = struct.unpack("<I", data[14:18])[0]
    if dib_size >= 40 and len(data) >= 38:
        width = abs(struct.unpack("<i", data[18:22])[0])
        height = abs(struct.unpack("<i", data[22:26])[0])
        bpp = struct.unpack("<H", data[28:30])[0]
        compression = struct.unpack("<I", data[30:34])[0]
        img_size = struct.unpack("<I", data[34:38])[0]
        if img_size > 0:
            return min(len(data), bf_off + img_size)
        if compression == 0 and width > 0 and height > 0 and bpp > 0:
            row_bytes = ((width * bpp + 31) // 32) * 4
            return min(len(data), bf_off + row_bytes * height)
    bf_size = struct.unpack("<I", data[2:6])[0]
    return min(len(data), bf_size) if bf_size >= bf_off else len(data)


def inspect_bmp(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    end = _expected_end(data)
    if end >= len(data):
        return [], []
    trailing = data[end:]
    cat = classify_tag("BMP:TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore"))
    return [
        TagEntry("BMP:TRAILER", "TrailingBytes", f"{len(trailing)} bytes: {truncate_preview(trailing, 80)}", cat, True)
    ], [f"Trailing {len(trailing)} bytes past BMP pixel array"]


def clean_bmp(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    end = _expected_end(data)
    if end >= len(data):
        dst.write_bytes(data)
        return 0, []
    trailing = data[end:]
    if options.ai_only and not is_ai_payload("trailer", trailing):
        dst.write_bytes(data)
        return 0, []
    out = bytearray(data[:end])
    out[2:6] = struct.pack("<I", len(out))
    dst.write_bytes(bytes(out))
    return 1, [f"Removed {len(trailing)} trailing bytes past BMP pixel array"]
