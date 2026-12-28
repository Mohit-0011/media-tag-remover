"""Pure-Python lossless GIF87a/89a block inspector and stripper."""

from __future__ import annotations

import struct
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

LOOP_APP_IDS = frozenset({b"NETSCAPE2.0", b"ANIMEXTS1.0"})


def _read_subblocks(data: bytes, pos: int) -> tuple[bytes, int]:
    """Consume GIF sub-blocks starting at pos; return (concatenated payload, new pos)."""
    payload = bytearray()
    n = len(data)
    while pos < n:
        size = data[pos]
        pos += 1
        if size == 0:
            break
        if pos + size > n:
            raise ValueError(f"Truncated GIF sub-block at offset {pos}")
        payload.extend(data[pos : pos + size])
        pos += size
    return bytes(payload), pos


def _parse_gif(data: bytes) -> tuple[bytes, list[tuple[str, int, bytes, bytes]], bytes]:
    if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("Not a valid GIF file")
    pos = 13
    packed = data[10]
    if packed & 0x80:
        gct_size = 3 * (2 ** ((packed & 0x07) + 1))
        pos += gct_size
    if pos > len(data):
        raise ValueError("Truncated GIF global color table")
    header = data[:pos]

    blocks: list[tuple[str, int, bytes, bytes]] = []
    n = len(data)
    trailing = b""

    while pos < n:
        intro = data[pos]
        start = pos
        if intro == 0x3B:  # Trailer
            blocks.append(("trailer", 0x3B, b"\x3b", b""))
            trailing = data[pos + 1 :]
            break
        if intro == 0x2C:  # Image descriptor
            if pos + 10 > n:
                raise ValueError("Truncated GIF image descriptor")
            l_packed = data[pos + 9]
            pos += 10
            if l_packed & 0x80:
                pos += 3 * (2 ** ((l_packed & 0x07) + 1))
            if pos >= n:
                raise ValueError("Truncated GIF LZW min code size")
            pos += 1  # LZW minimum code size
            _, pos = _read_subblocks(data, pos)
            blocks.append(("image", 0x2C, data[start:pos], b""))
            continue
        if intro == 0x21:  # Extension
            if pos + 2 > n:
                raise ValueError("Truncated GIF extension")
            label = data[pos + 1]
            pos += 2
            payload, pos = _read_subblocks(data, pos)
            blocks.append(("ext", label, data[start:pos], payload))
            continue
        raise ValueError(f"Unknown GIF block introducer 0x{intro:02x} at offset {pos}")

    return header, blocks, trailing


def _ext_info(label: int, payload: bytes) -> tuple[bool, TagEntry | None]:
    if label == 0xF9:  # Graphic Control Extension (timing / transparency)
        return False, None
    if label == 0xFE:  # Comment Extension
        txt = payload.decode("utf-8", errors="replace")
        return True, TagEntry("GIF:COM", "Comment", truncate_preview(txt), classify_tag("GIF:COM", "Comment", txt), True)
    if label == 0x01:  # Plain Text Extension
        txt = payload[12:].decode("utf-8", errors="replace") if len(payload) > 12 else ""
        return True, TagEntry("GIF:PlainText", "PlainText", truncate_preview(txt), classify_tag("GIF:PlainText", "PlainText", txt), True)
    if label == 0xFF:  # Application Extension
        app_id = payload[:11]
        if app_id in LOOP_APP_IDS:
            return False, None
        app_name = app_id.decode("latin-1", errors="replace").strip()
        body = payload[11:]
        cat = classify_tag(f"GIF:APP:{app_name}", app_name, body.decode("utf-8", errors="ignore"))
        return True, TagEntry("GIF:APP", app_name or "ApplicationExt", truncate_preview(body), cat, True)
    return True, TagEntry(f"GIF:0x{label:02X}", f"Ext0x{label:02X}", truncate_preview(payload), "other", True)


def inspect_gif(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    _header, blocks, trailing = _parse_gif(data)
    tags: list[TagEntry] = []
    warnings: list[str] = []

    for kind, label, _raw, payload in blocks:
        if kind != "ext":
            continue
        removable, entry = _ext_info(label, payload)
        if removable and entry:
            tags.append(entry)

    if trailing:
        tags.append(
            TagEntry(
                "TRAILER",
                "TrailingBytes",
                f"{len(trailing)} bytes after 0x3B",
                classify_tag("TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore")),
                True,
            )
        )
        warnings.append(f"Trailing {len(trailing)} bytes after GIF trailer")

    return tags, warnings


def clean_gif(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    header, blocks, trailing = _parse_gif(data)
    out = bytearray(header)
    removed = 0
    warnings: list[str] = []

    for kind, label, raw, payload in blocks:
        if kind == "ext":
            removable, entry = _ext_info(label, payload)
            if removable and entry:
                if options.ai_only and not (is_ai_tag(entry) or is_ai_payload(entry.key, payload)):
                    out.extend(raw)
                    continue
                removed += 1
                continue
        out.extend(raw)

    if not out.endswith(b"\x3b"):
        out.append(0x3B)

    if trailing:
        if options.ai_only and not is_ai_payload("trailer", trailing):
            out.extend(trailing)
        else:
            removed += 1
            warnings.append(f"Removed {len(trailing)} trailing bytes after GIF trailer")

    dst.write_bytes(bytes(out))
    return removed, warnings
