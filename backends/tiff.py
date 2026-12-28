"""Pure-Python classic TIFF IFD inspector and compacted lossless stripper."""

from __future__ import annotations

import struct
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

TYPE_SIZES = {
    1: 1,   # BYTE
    2: 1,   # ASCII
    3: 2,   # SHORT
    4: 4,   # LONG
    5: 8,   # RATIONAL
    6: 1,   # SBYTE
    7: 1,   # UNDEFINED
    8: 2,   # SSHORT
    9: 4,   # SLONG
    10: 8,  # SRATIONAL
    11: 4,  # FLOAT
    12: 8,  # DOUBLE
}

STRUCTURAL_TAGS = frozenset({
    254,  # NewSubfileType
    255,  # SubfileType
    256,  # ImageWidth
    257,  # ImageLength
    258,  # BitsPerSample
    259,  # Compression
    262,  # PhotometricInterpretation
    266,  # FillOrder
    273,  # StripOffsets
    274,  # Orientation
    277,  # SamplesPerPixel
    278,  # RowsPerStrip
    279,  # StripByteCounts
    284,  # PlanarConfiguration
    292,  # T4Options
    293,  # T6Options
    317,  # Predictor
    320,  # ColorMap
    322,  # TileWidth
    323,  # TileLength
    324,  # TileOffsets
    325,  # TileByteCounts
    338,  # ExtraSamples
    339,  # SampleFormat
    340,  # SMinSampleValue
    341,  # SMaxSampleValue
    347,  # JPEGTables
    529,  # YCbCrCoefficients
    530,  # YCbCrSubSampling
    531,  # YCbCrPositioning
    532,  # ReferenceBlackWhite
})

ICC_TAG = 34675
SUBIFD_TAG = 330

TAG_NAMES = {
    270: "ImageDescription",
    271: "Make",
    272: "Model",
    305: "Software",
    306: "DateTime",
    315: "Artist",
    316: "HostComputer",
    700: "XMP",
    33432: "Copyright",
    33723: "IPTC",
    34377: "Photoshop",
    34665: "ExifIFD",
    34675: "ICC_PROFILE",
    34853: "GPSIFD",
    40965: "InteropIFD",
    50341: "PrintImageMatching",
}


class UnsupportedTiffError(ValueError):
    """Raised when TIFF uses structures better handled by ExifTool (e.g. SubIFDs)."""


def _read_ints(endian: str, ftype: int, count: int, raw: bytes) -> list[int]:
    if ftype == 3:  # SHORT
        return list(struct.unpack(f"{endian}{count}H", raw[: count * 2]))
    if ftype == 4:  # LONG
        return list(struct.unpack(f"{endian}{count}I", raw[: count * 4]))
    raise UnsupportedTiffError(f"Unsupported TIFF offset/count field type {ftype}")


def _parse_ifd(data: bytes, offset: int, endian: str) -> tuple[list[tuple[int, int, int, bytes]], int]:
    if offset == 0 or offset + 2 > len(data):
        return [], 0
    count = struct.unpack(f"{endian}H", data[offset : offset + 2])[0]
    entries: list[tuple[int, int, int, bytes]] = []
    pos = offset + 2
    for _ in range(count):
        if pos + 12 > len(data):
            raise ValueError("Truncated TIFF IFD entry")
        tag, ftype, cnt = struct.unpack(f"{endian}HHI", data[pos : pos + 8])
        val_field = data[pos + 8 : pos + 12]
        type_sz = TYPE_SIZES.get(ftype)
        if type_sz is None:
            raise UnsupportedTiffError(f"Unsupported TIFF field type {ftype} for tag {tag}")
        byte_len = cnt * type_sz
        if byte_len <= 4:
            payload = val_field[:byte_len]
        else:
            val_off = struct.unpack(f"{endian}I", val_field)[0]
            if val_off + byte_len > len(data):
                raise ValueError(f"Truncated TIFF value for tag {tag} at offset {val_off}")
            payload = data[val_off : val_off + byte_len]
        entries.append((tag, ftype, cnt, payload))
        pos += 12
    next_ifd = struct.unpack(f"{endian}I", data[pos : pos + 4])[0] if pos + 4 <= len(data) else 0
    return entries, next_ifd


def _parse_tiff(data: bytes) -> tuple[str, list[list[tuple[int, int, int, bytes]]]]:
    if len(data) < 8:
        raise ValueError("Not a valid TIFF file")
    if data[:4] == b"II\x2a\x00":
        endian = "<"
    elif data[:4] == b"MM\x00\x2a":
        endian = ">"
    else:
        raise UnsupportedTiffError("Only classic TIFF is supported natively (use ExifTool for BigTIFF)")

    first_ifd = struct.unpack(f"{endian}I", data[4:8])[0]
    ifds: list[list[tuple[int, int, int, bytes]]] = []
    seen: set[int] = set()
    cur = first_ifd
    while cur and cur not in seen:
        seen.add(cur)
        entries, nxt = _parse_ifd(data, cur, endian)
        if any(tag == SUBIFD_TAG for tag, _, _, _ in entries):
            raise UnsupportedTiffError("TIFF with SubIFDs requires ExifTool for lossless strip")
        ifds.append(entries)
        cur = nxt
    return endian, ifds


def _tag_entry(ifd_idx: int, tag: int, ftype: int, payload: bytes) -> TagEntry:
    name = TAG_NAMES.get(tag, f"Tag{tag}")
    if tag == ICC_TAG:
        return TagEntry(f"TIFF:IFD{ifd_idx}", name, f"{len(payload)} bytes", "color", True)
    if tag == 34665:
        return TagEntry(f"TIFF:IFD{ifd_idx}", name, "Exif Sub-IFD pointer", "exif", True)
    if tag == 34853:
        return TagEntry(f"TIFF:IFD{ifd_idx}", name, "GPS Sub-IFD pointer", "gps", True)
    if tag == 700:
        txt = payload.decode("utf-8", errors="ignore")
        cat = classify_tag(f"TIFF:IFD{ifd_idx}:XMP", name, txt)
        return TagEntry(f"TIFF:IFD{ifd_idx}", name, truncate_preview(txt), cat if cat in ("ai", "c2pa") else "xmp", True)
    if tag == 33723 or tag == 34377:
        txt = payload.decode("utf-8", errors="ignore")
        cat = classify_tag(f"TIFF:IFD{ifd_idx}:IPTC", name, txt)
        return TagEntry(f"TIFF:IFD{ifd_idx}", name, truncate_preview(payload), cat if cat in ("ai", "c2pa") else "iptc", True)
    if ftype == 2:
        txt = payload.rstrip(b"\x00").decode("utf-8", errors="replace")
    else:
        txt = truncate_preview(payload)
    cat = classify_tag(f"TIFF:IFD{ifd_idx}", name, txt)
    return TagEntry(f"TIFF:IFD{ifd_idx}", name, truncate_preview(txt), cat, True)


def inspect_tiff(path: Path) -> tuple[list[TagEntry], list[str]]:
    data = path.read_bytes()
    _endian, ifds = _parse_tiff(data)
    tags: list[TagEntry] = []
    for idx, entries in enumerate(ifds):
        for tag, ftype, _cnt, payload in entries:
            if tag in STRUCTURAL_TAGS:
                continue
            tags.append(_tag_entry(idx, tag, ftype, payload))
    return tags, []


def _pack_offset_array(endian: str, vals: list[int]) -> bytes:
    return struct.pack(f"{endian}{len(vals)}I", *vals)


def clean_tiff(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    data = src.read_bytes()
    endian, ifds = _parse_tiff(data)
    header_magic = b"II\x2a\x00" if endian == "<" else b"MM\x00\x2a"
    removed = 0

    kept_ifds: list[list[tuple[int, int, int, bytes]]] = []
    for idx, entries in enumerate(ifds):
        kept: list[tuple[int, int, int, bytes]] = []
        for tag, ftype, cnt, payload in entries:
            if tag in STRUCTURAL_TAGS:
                kept.append((tag, ftype, cnt, payload))
                continue
            if tag == ICC_TAG and (not options.strip_color_profile or options.ai_only):
                kept.append((tag, ftype, cnt, payload))
                continue
            if options.ai_only:
                entry = _tag_entry(idx, tag, ftype, payload)
                if not (is_ai_tag(entry) or is_ai_payload(entry.key, payload)):
                    # Pointer tags can hold hidden non-local offsets; in --ai-only skip relocating unknown IFDs.
                    if tag in (34665, 34853, 40965):
                        raise UnsupportedTiffError("Preserving non-AI Exif/GPS Sub-IFD in --ai-only requires ExifTool")
                    kept.append((tag, ftype, cnt, payload))
                    continue
            removed += 1
        kept.sort(key=lambda item: item[0])
        kept_ifds.append(kept)

    # Build compacted TIFF: header (8) + pixel strips/tiles + IFDs + overflow tag values.
    out = bytearray(header_magic + b"\x00\x00\x00\x00")
    rebuilt_ifds: list[list[tuple[int, int, int, bytes]]] = []

    for entries in kept_ifds:
        by_tag = {t: (ft, c, p) for t, ft, c, p in entries}
        updated: dict[int, tuple[int, int, bytes]] = dict(by_tag)

        for off_tag, cnt_tag in ((273, 279), (324, 325)):
            if off_tag in by_tag and cnt_tag in by_tag:
                o_ft, o_cnt, o_raw = by_tag[off_tag]
                c_ft, c_cnt, c_raw = by_tag[cnt_tag]
                old_offsets = _read_ints(endian, o_ft, o_cnt, o_raw)
                byte_counts = _read_ints(endian, c_ft, c_cnt, c_raw)
                if len(old_offsets) != len(byte_counts):
                    raise ValueError(f"Mismatched TIFF strip/tile offset & count arrays ({off_tag}/{cnt_tag})")
                new_offsets: list[int] = []
                for old_off, sz in zip(old_offsets, byte_counts):
                    if old_off + sz > len(data):
                        raise ValueError("Truncated TIFF strip/tile data")
                    if len(out) & 1:
                        out.append(0)
                    new_offsets.append(len(out))
                    out.extend(data[old_off : old_off + sz])
                updated[off_tag] = (4, len(new_offsets), _pack_offset_array(endian, new_offsets))
                updated[cnt_tag] = (4, len(byte_counts), _pack_offset_array(endian, byte_counts))

        rebuilt_ifds.append([(t, *updated[t]) for t in sorted(updated)])

    # Write IFDs sequentially and patch header + next_ifd pointers.
    if len(out) & 1:
        out.append(0)
    first_ifd_off = len(out) if rebuilt_ifds else 0
    out[4:8] = struct.pack(f"{endian}I", first_ifd_off)

    for idx, entries in enumerate(rebuilt_ifds):
        if len(out) & 1:
            out.append(0)
        ifd_start = len(out)
        if idx > 0:
            out[prev_next_pos : prev_next_pos + 4] = struct.pack(f"{endian}I", ifd_start)
        table_size = 2 + 12 * len(entries) + 4
        out.extend(b"\x00" * table_size)
        out[ifd_start : ifd_start + 2] = struct.pack(f"{endian}H", len(entries))
        entry_pos = ifd_start + 2
        for tag, ftype, cnt, payload in entries:
            if len(payload) <= 4:
                val_field = payload.ljust(4, b"\x00")
            else:
                if len(out) & 1:
                    out.append(0)
                val_off = len(out)
                out.extend(payload)
                val_field = struct.pack(f"{endian}I", val_off)
            out[entry_pos : entry_pos + 12] = struct.pack(f"{endian}HHI", tag, ftype, cnt) + val_field
            entry_pos += 12
        prev_next_pos = entry_pos
        out[prev_next_pos : prev_next_pos + 4] = b"\x00\x00\x00\x00"

    dst.write_bytes(bytes(out))
    return removed, []
