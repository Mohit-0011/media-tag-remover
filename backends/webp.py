"""Pure-Python lossless WebP (RIFF) chunk inspector and stripper."""

from __future__ import annotations

import struct
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

KEEP_ALWAYS = frozenset({b"VP8 ", b"VP8L", b"ANIM", b"ANMF", b"ALPH"})
VP8X_FLAG_XMP = 0x04
VP8X_FLAG_EXIF = 0x08
VP8X_FLAG_ICCP = 0x20


def _iter_webp(data: bytes) -> tuple[list[tuple[bytes, bytes]], bytes]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Not a valid WebP file")
    riff_size = struct.unpack("<I", data[4:8])[0]
    end_limit = min(len(data), riff_size + 8)
    chunks: list[tuple[bytes, bytes]] = []
    pos = 12
    while pos + 8 <= end_limit:
        fourcc = data[pos : pos + 4]
        size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        payload_end = pos + 8 + size
        if payload_end > len(data):
            raise ValueError(f"Truncated WebP chunk {fourcc!r} at offset {pos}")
        payload = data[pos + 8 : payload_end]
        chunks.append((fourcc, payload))
        pos = payload_end + (size & 1)
    trailing = data[pos:]
    return chunks, trailing


def _build_chunk(fourcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) & 1) else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def _chunk_entry(fourcc: bytes, payload: bytes) -> TagEntry:
    name = fourcc.decode("ascii", errors="replace").strip()
    text = payload.decode("utf-8", errors="ignore")
    if fourcc == b"ICCP":
        return TagEntry("WEBP:ICCP", "ICCP", f"{len(payload)} bytes", "color", True)
    if fourcc in (b"C2PA", b"JUMB"):
        return TagEntry(f"WEBP:{name}", name, truncate_preview(payload), "c2pa", True)
    if fourcc == b"EXIF":
        cat = classify_tag("WEBP:EXIF", "EXIF", text)
        return TagEntry("WEBP:EXIF", "EXIF", truncate_preview(payload), cat if cat in ("ai", "c2pa") else "exif", True)
    if fourcc == b"XMP ":
        cat = classify_tag("WEBP:XMP", "XMP", text)
        return TagEntry("WEBP:XMP", "XMP", truncate_preview(payload), cat if cat in ("ai", "c2pa") else "xmp", True)
    return TagEntry(f"WEBP:{name}", name, truncate_preview(payload), classify_tag(f"WEBP:{name}", name, text), True)


def inspect_webp(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    chunks, trailing = _iter_webp(data)
    tags: list[TagEntry] = []
    warnings: list[str] = []

    for fourcc, payload in chunks:
        if fourcc in KEEP_ALWAYS or fourcc == b"VP8X":
            continue
        tags.append(_chunk_entry(fourcc, payload))

    if trailing:
        tags.append(
            TagEntry(
                "TRAILER",
                "TrailingBytes",
                f"{len(trailing)} bytes after RIFF end",
                classify_tag("TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore")),
                True,
            )
        )
        warnings.append(f"Trailing {len(trailing)} bytes after RIFF container")

    return tags, warnings


def clean_webp(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    chunks, trailing = _iter_webp(data)
    kept: list[tuple[bytes, bytes]] = []
    removed = 0
    warnings: list[str] = []

    dropped_exif = False
    dropped_xmp = False
    dropped_iccp = False

    for fourcc, payload in chunks:
        if fourcc in KEEP_ALWAYS or fourcc == b"VP8X":
            kept.append((fourcc, payload))
            continue
        if fourcc == b"ICCP":
            if options.strip_color_profile and not options.ai_only:
                removed += 1
                dropped_iccp = True
                continue
            kept.append((fourcc, payload))
            continue

        entry = _chunk_entry(fourcc, payload)
        if options.ai_only and not (is_ai_tag(entry) or is_ai_payload(entry.key, payload)):
            kept.append((fourcc, payload))
            continue

        removed += 1
        if fourcc == b"EXIF":
            dropped_exif = True
        elif fourcc == b"XMP ":
            dropped_xmp = True

    if trailing:
        if options.ai_only and not is_ai_payload("trailer", trailing):
            warnings.append(f"Kept {len(trailing)} trailing non-AI bytes in --ai-only mode")
        else:
            removed += 1
            trailing = b""
            warnings.append("Removed trailing bytes after RIFF container")

    body = bytearray(b"WEBP")
    for fourcc, payload in kept:
        if fourcc == b"VP8X" and len(payload) >= 1:
            flags = payload[0]
            if dropped_exif:
                flags &= ~VP8X_FLAG_EXIF
            if dropped_xmp:
                flags &= ~VP8X_FLAG_XMP
            if dropped_iccp:
                flags &= ~VP8X_FLAG_ICCP
            payload = bytes([flags]) + payload[1:]
        body.extend(_build_chunk(fourcc, payload))

    out = b"RIFF" + struct.pack("<I", len(body)) + bytes(body)
    if options.ai_only and trailing:
        out += trailing
    dst.write_bytes(out)
    return removed, warnings
