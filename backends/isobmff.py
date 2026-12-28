"""Fast streaming ISOBMFF box inspector for MP4/MOV/M4V/3GP/HEIC/AVIF/JXL."""

from __future__ import annotations

import struct
import uuid
from pathlib import Path
from typing import BinaryIO

from ..ai_signatures import C2PA_UUID, XMP_UUID, classify_tag
from ..models import TagEntry, truncate_preview

CONTAINER_BOXES = frozenset({
    b"moov",
    b"trak",
    b"mdia",
    b"minf",
    b"stbl",
    b"udta",
    b"edts",
    b"dinf",
    b"iprp",
    b"ipco",
    b"ilst",
    b"mvex",
    b"moof",
    b"traf",
})
FULL_CONTAINERS = frozenset({b"meta"})
MAX_READ_PAYLOAD = 64 * 1024
MAX_DEPTH = 10


def _read_box_header(fh: BinaryIO, end: int) -> tuple[int, int, bytes, bytes | None] | None:
    """Return (header_start, box_end, box_type, uuid_bytes) or None at end."""
    start = fh.tell()
    if start + 8 > end:
        return None
    raw = fh.read(8)
    if len(raw) < 8:
        return None
    size, btype = struct.unpack(">I4s", raw)
    hdr_len = 8
    if size == 1:
        ext = fh.read(8)
        if len(ext) < 8:
            return None
        size = struct.unpack(">Q", ext)[0]
        hdr_len = 16
    elif size == 0:
        size = end - start

    if size < hdr_len or start + size > end:
        return None

    uid = None
    if btype == b"uuid":
        if size < hdr_len + 16:
            return None
        uid = fh.read(16)
        if len(uid) < 16:
            return None

    return start, start + size, btype, uid


def _parse_iinf_items(data: bytes, path_label: str) -> list[TagEntry]:
    """Detect Exif and XMP/C2PA mime items inside HEIC/AVIF meta->iinf box."""
    tags: list[TagEntry] = []
    if len(data) < 6:
        return tags
    version = data[0]
    pos = 4
    if version == 0:
        entry_count = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
    else:
        if len(data) < 8:
            return tags
        entry_count = struct.unpack(">I", data[pos : pos + 4])[0]
        pos += 4

    for _ in range(min(entry_count, 512)):
        if pos + 8 > len(data):
            break
        box_sz, box_type = struct.unpack(">I4s", data[pos : pos + 8])
        if box_sz < 8 or pos + box_sz > len(data):
            break
        if box_type == b"infe" and box_sz >= 12:
            infe_ver = data[pos + 8]
            if infe_ver >= 2:
                # version(1)+flags(3)+item_id(2 or 4)+protection_idx(2)+item_type(4)
                type_off = pos + 8 + 4 + (2 if infe_ver == 2 else 4) + 2
                if type_off + 4 <= pos + box_sz:
                    item_type = data[type_off : type_off + 4]
                    rest = data[type_off + 4 : pos + box_sz].decode("latin-1", errors="ignore")
                    if item_type == b"Exif":
                        tags.append(TagEntry(f"ISOBMFF:{path_label}/iinf", "ExifItem", "HEIF/AVIF Exif metadata item", "exif", True))
                    elif item_type == b"mime":
                        low = rest.lower()
                        if "rdf+xml" in low or "xmp" in low:
                            tags.append(TagEntry(f"ISOBMFF:{path_label}/iinf", "XMPItem", truncate_preview(rest), "xmp", True))
                        elif "c2pa" in low or "jumbf" in low:
                            tags.append(TagEntry(f"ISOBMFF:{path_label}/iinf", "C2PAItem", truncate_preview(rest), "c2pa", True))
        pos += box_sz
    return tags


def _walk(fh: BinaryIO, start: int, end: int, trail: str, depth: int, out: list[TagEntry]) -> None:
    if depth > MAX_DEPTH:
        return
    fh.seek(start)
    while fh.tell() < end:
        hdr = _read_box_header(fh, end)
        if hdr is None:
            break
        box_start, box_end, btype, uid = hdr
        payload_start = fh.tell()
        payload_len = box_end - payload_start
        bname = btype.decode("latin-1", errors="replace")
        loc = f"{trail}/{bname}" if trail else bname

        if btype == b"uuid" and uid is not None:
            uid_str = str(uuid.UUID(bytes=uid))
            sample = fh.read(min(payload_len, MAX_READ_PAYLOAD))
            if uid == C2PA_UUID:
                out.append(TagEntry(f"ISOBMFF:{loc}", f"uuid:{uid_str}", truncate_preview(sample) or "C2PA manifest", "c2pa", True))
            elif uid == XMP_UUID:
                cat = classify_tag(f"ISOBMFF:{loc}:XMP", "XMP", sample.decode("utf-8", errors="ignore"))
                out.append(TagEntry(f"ISOBMFF:{loc}", f"uuid:{uid_str}", truncate_preview(sample), cat if cat in ("ai", "c2pa") else "xmp", True))
            else:
                txt = sample.decode("utf-8", errors="ignore")
                cat = classify_tag(f"ISOBMFF:{loc}", f"uuid:{uid_str}", txt)
                out.append(TagEntry(f"ISOBMFF:{loc}", f"uuid:{uid_str}", truncate_preview(sample), cat, True))
        elif btype in (b"jumb", b"c2pa"):
            sample = fh.read(min(payload_len, MAX_READ_PAYLOAD))
            out.append(TagEntry(f"ISOBMFF:{loc}", bname, truncate_preview(sample) or "JUMBF/C2PA box", "c2pa", True))
        elif btype == b"XMP_":
            sample = fh.read(min(payload_len, MAX_READ_PAYLOAD))
            cat = classify_tag(f"ISOBMFF:{loc}", "XMP_", sample.decode("utf-8", errors="ignore"))
            out.append(TagEntry(f"ISOBMFF:{loc}", "XMP_", truncate_preview(sample), cat if cat in ("ai", "c2pa") else "xmp", True))
        elif btype == b"iinf":
            data = fh.read(min(payload_len, MAX_READ_PAYLOAD))
            out.extend(_parse_iinf_items(data, trail or "root"))
        elif btype in FULL_CONTAINERS:
            if payload_len >= 4:
                _walk(fh, payload_start + 4, box_end, loc, depth + 1, out)
        elif btype in CONTAINER_BOXES:
            _walk(fh, payload_start, box_end, loc, depth + 1, out)
        elif btype == b"mdat":
            # Never scan raw media payload.
            pass

        fh.seek(box_end)


def inspect_isobmff(path: Path) -> tuple[list[TagEntry], list[str]]:
    """Return metadata/provenance boxes found in an ISOBMFF file."""
    size = path.stat().st_size
    tags: list[TagEntry] = []
    with path.open("rb") as fh:
        _walk(fh, 0, size, "", 0, tags)
    return tags, []
