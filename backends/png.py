"""Pure-Python lossless PNG/APNG chunk inspector and stripper."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

PNG_SIG = b"\x89PNG\r\n\x1a\n"
CRITICAL_AND_ANIM = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"acTL", b"fcTL", b"fdAT"})
COLOR_CHUNKS = frozenset({b"iCCP", b"sRGB", b"gAMA", b"cHRM", b"cICP", b"mDCV", b"cLLI"})
TEXT_CHUNKS = frozenset({b"tEXt", b"zTXt", b"iTXt"})
C2PA_CHUNKS = frozenset({b"caBX", b"jUMb", b"jUMB"})
MAX_INFLATE = 256 * 1024


def _safe_decompress(raw: bytes) -> bytes:
    try:
        dec = zlib.decompressobj()
        return dec.decompress(raw, MAX_INFLATE)
    except zlib.error:
        return b""


def _decode_text_chunk(ctype: bytes, data: bytes) -> tuple[str, str]:
    if ctype == b"tEXt":
        if b"\x00" in data:
            k, v = data.split(b"\x00", 1)
            return k.decode("latin-1", errors="replace"), v.decode("latin-1", errors="replace")
        return "tEXt", data.decode("latin-1", errors="replace")
    if ctype == b"zTXt":
        if b"\x00" in data:
            k, rest = data.split(b"\x00", 1)
            text = _safe_decompress(rest[1:]) if len(rest) >= 1 else b""
            return k.decode("latin-1", errors="replace"), text.decode("latin-1", errors="replace")
        return "zTXt", ""
    if ctype == b"iTXt":
        parts = data.split(b"\x00", 2)
        if len(parts) < 3:
            return "iTXt", data.decode("utf-8", errors="replace")
        key = parts[0].decode("latin-1", errors="replace")
        # Format: compression_flag(1), compression_method(1), lang\0, translated_key\0, text
        if len(data) >= len(parts[0]) + 3:
            idx = len(parts[0]) + 1
            comp_flag = data[idx]
            after = data[idx + 2 :]
            sub = after.split(b"\x00", 2)
            raw_text = sub[2] if len(sub) == 3 else after
            if comp_flag == 1:
                raw_text = _safe_decompress(raw_text)
            return key, raw_text.decode("utf-8", errors="replace")
        return key, (parts[1] + b"\x00" + parts[2]).decode("utf-8", errors="replace")
    return ctype.decode("ascii", errors="replace"), data.decode("utf-8", errors="replace")


def _iter_png(data: bytes) -> tuple[list[tuple[bytes, bytes, bytes]], bytes]:
    if len(data) < 8 or data[:8] != PNG_SIG:
        raise ValueError("Not a valid PNG file")
    chunks: list[tuple[bytes, bytes, bytes]] = []
    pos = 8
    total = len(data)
    trailing = b""
    while pos + 12 <= total:
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > total:
            raise ValueError(f"Truncated PNG chunk {ctype!r} at offset {pos}")
        payload = data[pos + 8 : pos + 8 + length]
        raw = data[pos:end]
        chunks.append((ctype, payload, raw))
        pos = end
        if ctype == b"IEND":
            trailing = data[pos:]
            break
    return chunks, trailing


def _chunk_entry(ctype: bytes, payload: bytes) -> tuple[TagEntry, str]:
    name = ctype.decode("ascii", errors="replace")
    if ctype in TEXT_CHUNKS:
        key, text = _decode_text_chunk(ctype, payload)
        cat = classify_tag(f"PNG:{name}:{key}", key, text)
        return TagEntry(f"PNG:{name}", key, truncate_preview(text), cat, removable=True), text
    if ctype in C2PA_CHUNKS:
        return TagEntry(f"PNG:{name}", name, truncate_preview(payload), "c2pa", removable=True), payload.decode(
            "utf-8", errors="ignore"
        )
    if ctype == b"eXIf":
        txt = payload.decode("utf-8", errors="ignore")
        cat = classify_tag("PNG:eXIf", "EXIF", txt)
        return TagEntry("PNG:eXIf", "EXIF", truncate_preview(payload), cat if cat in ("ai", "c2pa") else "exif", True), txt
    if ctype == b"tIME":
        if len(payload) == 7:
            yr, mo, dy, hr, mn, sc = struct.unpack(">HBBBBB", payload)
            val = f"{yr:04d}-{mo:02d}-{dy:02d} {hr:02d}:{mn:02d}:{sc:02d}"
        else:
            val = truncate_preview(payload)
        return TagEntry("PNG:tIME", "ModifyTime", val, "other", True), val
    if ctype in COLOR_CHUNKS:
        return TagEntry(f"PNG:{name}", name, f"{len(payload)} bytes", "color", True), ""
    txt = payload.decode("utf-8", errors="ignore")
    cat = classify_tag(f"PNG:{name}", name, txt)
    return TagEntry(f"PNG:{name}", name, truncate_preview(payload), cat, True), txt


def inspect_png(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    chunks, trailing = _iter_png(data)
    tags: list[TagEntry] = []
    warnings: list[str] = []

    for ctype, payload, _raw in chunks:
        if ctype in CRITICAL_AND_ANIM:
            continue
        # Only inspect ancillary chunks (lowercase first letter) or known metadata chunks like caBX/jUMb/eXIf.
        is_ancillary = ctype[:1].islower()
        if not is_ancillary and ctype not in C2PA_CHUNKS:
            continue
        entry, _text = _chunk_entry(ctype, payload)
        tags.append(entry)

    if trailing:
        tags.append(
            TagEntry(
                "TRAILER",
                "TrailingBytes",
                f"{len(trailing)} bytes after IEND",
                classify_tag("TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore")),
                removable=True,
            )
        )
        warnings.append(f"Trailing {len(trailing)} bytes after IEND")

    return tags, warnings


def clean_png(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    chunks, trailing = _iter_png(data)
    out = bytearray(PNG_SIG)
    removed = 0
    warnings: list[str] = []

    for ctype, payload, raw in chunks:
        if ctype in CRITICAL_AND_ANIM:
            out.extend(raw)
            continue
        if ctype in COLOR_CHUNKS:
            if options.strip_color_profile and not options.ai_only:
                removed += 1
                continue
            out.extend(raw)
            continue

        is_ancillary = ctype[:1].islower()
        if not is_ancillary and ctype not in C2PA_CHUNKS:
            out.extend(raw)
            continue

        entry, full_text = _chunk_entry(ctype, payload)
        if options.ai_only:
            if is_ai_tag(entry) or is_ai_payload(entry.key, full_text):
                removed += 1
                continue
            out.extend(raw)
            continue

        removed += 1

    if trailing:
        if options.ai_only and not is_ai_payload("trailer", trailing):
            out.extend(trailing)
        else:
            removed += 1
            warnings.append(f"Removed {len(trailing)} trailing bytes after IEND")

    dst.write_bytes(bytes(out))
    return removed, warnings
