"""Pure-Python lossless JPEG segment inspector and stripper."""

from __future__ import annotations

import struct
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

SOI = 0xD8
EOI = 0xD9
SOS = 0xDA
TEM = 0x01
COM = 0xFE

COLOR_ICC_PREFIX = b"ICC_PROFILE\x00"


def _is_standalone(marker: int) -> bool:
    return marker in (SOI, EOI, TEM) or (0xD0 <= marker <= 0xD7)


def _segment_info(marker: int, payload: bytes) -> tuple[str, str, str, bool]:
    """Return (location, key, category, removable)."""
    if marker == 0xE0:  # APP0
        if payload.startswith(b"JFIF\x00"):
            return ("APP0:JFIF", "JFIF", "container", False)
        if payload.startswith(b"JFXX\x00"):
            return ("APP0:JFXX", "JFXX", "other", True)
        return ("APP0", "APP0", "other", True)
    if marker == 0xE1:  # APP1
        if payload.startswith(b"Exif\x00\x00"):
            cat = "ai" if is_ai_payload("exif", payload) else "exif"
            return ("APP1:EXIF", "EXIF", cat, True)
        if payload.startswith(b"http://ns.adobe.com/xap/1.0/\x00") or payload.startswith(
            b"http://ns.adobe.com/xmp/extension/\x00"
        ):
            cat = classify_tag("APP1:XMP", "XMP", payload.decode("utf-8", errors="ignore"))
            return ("APP1:XMP", "XMP", cat if cat in ("ai", "c2pa") else "xmp", True)
        cat = classify_tag("APP1", "APP1", payload.decode("utf-8", errors="ignore"))
        return ("APP1", "APP1", cat, True)
    if marker == 0xE2:  # APP2
        if payload.startswith(COLOR_ICC_PREFIX):
            return ("APP2:ICC", "ICC_PROFILE", "color", True)
        if payload.startswith(b"MPF\x00"):
            return ("APP2:MPF", "MPF", "other", True)
        if payload.startswith(b"FPXR\x00"):
            return ("APP2:FPXR", "FPXR", "other", True)
        return ("APP2", "APP2", classify_tag("APP2", "APP2", payload[:256].decode("utf-8", errors="ignore")), True)
    if marker == 0xEB:  # APP11 (JUMBF / C2PA)
        return ("APP11:JUMBF", "JUMBF/C2PA", "c2pa", True)
    if marker == 0xED:  # APP13 (IPTC / Photoshop)
        cat = classify_tag("APP13:IPTC", "IPTC", payload.decode("utf-8", errors="ignore"))
        return ("APP13:IPTC", "IPTC", cat if cat in ("ai", "c2pa") else "iptc", True)
    if marker == 0xEE:  # APP14 (Adobe color transform — required for CMYK/YCCK accuracy)
        if payload.startswith(b"Adobe"):
            return ("APP14:Adobe", "AdobeColorTransform", "container", False)
        return ("APP14", "APP14", "other", True)
    if 0xE3 <= marker <= 0xEF:
        app_num = marker - 0xE0
        cat = classify_tag(f"APP{app_num}", f"APP{app_num}", payload.decode("utf-8", errors="ignore"))
        return (f"APP{app_num}", f"APP{app_num}", cat, True)
    if marker == COM:
        text = payload.decode("utf-8", errors="replace")
        cat = classify_tag("COM", "Comment", text)
        return ("COM", "Comment", cat, True)
    return ("UNKNOWN", f"0x{marker:02X}", "other", False)


def _iter_jpeg(data: bytes) -> tuple[list[tuple[str, int | None, bytes, bytes]], bytes]:
    """Parse JPEG into ordered tokens: ('seg', marker, raw_bytes, payload) or ('scan', None, raw_bytes, b'')."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("Not a valid JPEG stream")

    tokens: list[tuple[str, int | None, bytes, bytes]] = []
    pos = 2
    length = len(data)
    trailing = b""

    while pos < length:
        if data[pos] != 0xFF:
            raise ValueError(f"Expected JPEG marker at offset {pos}, got 0x{data[pos]:02x}")
        start = pos
        while pos < length and data[pos] == 0xFF:
            pos += 1
        if pos >= length:
            break
        marker = data[pos]
        pos += 1

        if marker == EOI:
            tokens.append(("eoi", EOI, data[start:pos], b""))
            trailing = data[pos:]
            break

        if _is_standalone(marker):
            tokens.append(("raw", marker, data[start:pos], b""))
            continue

        if pos + 2 > length:
            raise ValueError(f"Truncated JPEG segment length at offset {pos}")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > length:
            raise ValueError(f"Invalid JPEG segment length {seg_len} at offset {pos}")
        payload = data[pos + 2 : pos + seg_len]
        raw_seg = data[start : pos + seg_len]
        pos += seg_len

        if marker == SOS:
            # Entropy-coded scan follows until next non-stuffed, non-RST marker.
            scan_start = pos
            while pos < length:
                ff = data.find(b"\xff", pos)
                if ff == -1:
                    pos = length
                    break
                cur = ff + 1
                while cur < length and data[cur] == 0xFF:
                    cur += 1
                if cur >= length:
                    pos = length
                    break
                nxt = data[cur]
                if nxt == 0x00 or (0xD0 <= nxt <= 0xD7):
                    pos = cur + 1
                    continue
                pos = ff
                break
            tokens.append(("scan", SOS, raw_seg + data[scan_start:pos], b""))
        else:
            tokens.append(("seg", marker, raw_seg, payload))

    return tokens, trailing


def _should_drop(marker: int, payload: bytes, entry: TagEntry, options: CleanOptions) -> bool:
    if not entry.removable:
        return False
    if marker == 0xE2 and payload.startswith(COLOR_ICC_PREFIX):
        return options.strip_color_profile and not options.ai_only
    if options.ai_only:
        return is_ai_tag(entry) or is_ai_payload(entry.key, payload)
    return True


def inspect_jpeg(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    tokens, trailing = _iter_jpeg(data)
    tags: list[TagEntry] = []
    warnings: list[str] = []

    for kind, marker, _raw, payload in tokens:
        if kind != "seg" or marker is None:
            continue
        if not (0xE0 <= marker <= 0xEF or marker == COM):
            continue
        loc, key, cat, removable = _segment_info(marker, payload)
        if not removable:
            continue
        tags.append(TagEntry(loc, key, truncate_preview(payload), cat, removable=True))

    if trailing:
        cat = classify_tag("TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore"))
        tags.append(
            TagEntry(
                "TRAILER",
                "TrailingBytes",
                f"{len(trailing)} bytes after EOI: {truncate_preview(trailing, 80)}",
                cat,
                removable=True,
            )
        )
        if len(trailing) > 1024:
            warnings.append(
                f"Trailing {len(trailing)} bytes after EOI (may contain embedded preview, XMP, or UltraHDR gain map)"
            )

    return tags, warnings


def clean_jpeg(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    tokens, trailing = _iter_jpeg(data)
    out = bytearray(b"\xff\xd8")
    removed_count = 0
    warnings: list[str] = []

    for kind, marker, raw, payload in tokens:
        if kind == "seg" and marker is not None and (0xE0 <= marker <= 0xEF or marker == COM):
            loc, key, cat, removable = _segment_info(marker, payload)
            entry = TagEntry(loc, key, truncate_preview(payload), cat, removable=removable)
            if _should_drop(marker, payload, entry, options):
                removed_count += 1
                continue
        out.extend(raw)

    if trailing:
        trailer_entry = TagEntry(
            "TRAILER",
            "TrailingBytes",
            truncate_preview(trailing, 160),
            classify_tag("TRAILER", "TrailingBytes", trailing[:512].decode("utf-8", errors="ignore")),
            removable=True,
        )
        if options.ai_only and not (is_ai_tag(trailer_entry) or is_ai_payload("trailer", trailing)):
            out.extend(trailing)
        else:
            removed_count += 1
            if len(trailing) > 1024:
                warnings.append(f"Removed {len(trailing)} trailing bytes after EOI")

    dst.write_bytes(bytes(out))
    return removed_count, warnings
