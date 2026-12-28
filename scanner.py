"""File discovery and magic-byte format detection."""

from __future__ import annotations

import os
import struct
from pathlib import Path

IMAGE_EXT_HINTS = {
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".jpe": "jpeg",
    ".jfif": "jpeg",
    ".png": "png",
    ".apng": "png",
    ".webp": "webp",
    ".gif": "gif",
    ".tif": "tiff",
    ".tiff": "tiff",
    ".bmp": "bmp",
    ".svg": "svg",
    ".heic": "heic",
    ".heif": "heif",
    ".avif": "avif",
    ".jxl": "jxl",
}

VIDEO_FORMATS = frozenset({
    "mp4",
    "mov",
    "m4v",
    "3gp",
    "mkv",
    "webm",
    "avi",
    "flv",
    "wmv",
    "ogv",
    "ts",
})

VIDEO_EXT_HINTS = {
    ".mp4": "mp4",
    ".m4v": "m4v",
    ".mov": "mov",
    ".qt": "mov",
    ".3gp": "3gp",
    ".3g2": "3gp",
    ".mkv": "mkv",
    ".webm": "webm",
    ".avi": "avi",
    ".flv": "flv",
    ".wmv": "wmv",
    ".asf": "wmv",
    ".ogv": "ogv",
    ".ts": "ts",
    ".mts": "ts",
    ".m2ts": "ts",
}

EXIFTOOL_ONLY_FORMATS = frozenset({
    "heic",
    "heif",
    "avif",
    "jxl",
    "bigtiff",
    "raw",
})

RAW_EXTS = frozenset({".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".psd", ".pdf"})

HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"})
HEIF_GENERIC = frozenset({b"mif1", b"msf1"})
AVIF_BRANDS = frozenset({b"avif", b"avis"})
MOV_BRANDS = frozenset({b"qt  "})
THREEGP_BRANDS = frozenset({b"3gp4", b"3gp5", b"3gp6", b"3g2a", b"3g2b", b"3g2c"})
M4V_BRANDS = frozenset({b"M4V ", b"M4VH", b"M4VP"})

ASF_GUID = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")


def detect_format(path: Path) -> str:
    """Detect media format using magic bytes, falling back to extension only for ambiguity."""
    try:
        with path.open("rb") as fh:
            head = fh.read(1024)
    except OSError:
        return "unsupported"

    if len(head) >= 3 and head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(head) >= 8 and head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if len(head) >= 6 and head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if len(head) >= 4 and head[:4] in (b"II\x2a\x00", b"MM\x00\x2a"):
        if path.suffix.lower() in RAW_EXTS:
            return "raw"
        return "tiff"
    if len(head) >= 4 and head[:4] in (b"II\x2b\x00", b"MM\x00\x2b"):
        return "bigtiff"
    if len(head) >= 2 and head[:2] == b"BM" and path.suffix.lower() == ".bmp":
        return "bmp"
    if len(head) >= 2 and head[:2] == b"\xff\x0a":
        return "jxl"
    if len(head) >= 12 and head[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n":
        return "jxl"
    if len(head) >= 4 and head[:4] == b"FLV\x01":
        return "flv"
    if len(head) >= 16 and head[:16] == ASF_GUID:
        return "wmv"
    if len(head) >= 4 and head[:4] == b"OggS":
        return "ogv"

    # ISOBMFF (ftyp box)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        box_size = struct.unpack(">I", head[:4])[0]
        major = head[8:12]
        compat_end = min(len(head), box_size if box_size >= 16 else 64)
        compat = {head[i : i + 4] for i in range(16, compat_end - 3, 4)}
        all_brands = compat | {major}
        if major in AVIF_BRANDS or (major in HEIF_GENERIC and all_brands & AVIF_BRANDS):
            return "avif"
        if major in HEIF_BRANDS or (major in HEIF_GENERIC and all_brands & HEIF_BRANDS):
            return "heic"
        if major == b"mif1" and not (all_brands & (AVIF_BRANDS | HEIF_BRANDS)):
            return "heif"
        if major == b"crx ":
            return "raw"
        if major in MOV_BRANDS:
            return "mov"
        if major in THREEGP_BRANDS:
            return "3gp"
        if major in M4V_BRANDS:
            return "m4v"
        return "mp4"

    # EBML (MKV / WebM)
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        low = head[:128].lower()
        if b"webm" in low:
            return "webm"
        return "mkv"

    # MPEG-TS sync byte cadence (188 or 192 byte packets)
    if len(head) >= 565 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return "ts"
    if len(head) >= 581 and head[4] == 0x47 and head[196] == 0x47 and head[388] == 0x47:
        return "ts"

    # SVG (text check)
    if b"<svg" in head.lower():
        return "svg"

    ext = path.suffix.lower()
    if ext in RAW_EXTS:
        return "raw"
    return IMAGE_EXT_HINTS.get(ext) or VIDEO_EXT_HINTS.get(ext) or "unsupported"


def _is_inside(child: Path, resolved_parent: Path) -> bool:
    try:
        child.relative_to(resolved_parent)
        return True
    except ValueError:
        return False


def discover_files(
    paths: list[Path],
    *,
    recursive: bool = False,
    output_dir: Path | None = None,
) -> list[tuple[Path, Path]]:
    """Return deduplicated list of (file_path, base_dir) pairs, skipping output dirs."""
    resolved_out = output_dir.resolve() if output_dir else None
    seen: set[Path] = set()
    results: list[tuple[Path, Path]] = []

    for raw in paths:
        target = raw.resolve()
        if not target.exists():
            results.append((target, target.parent))
            continue

        if target.is_file():
            if target not in seen:
                seen.add(target)
                results.append((target, target.parent))
            continue

        if recursive:
            for root, dirs, files in os.walk(target):
                root_path = Path(root).resolve()
                # Skip explicit output dir and default _cleaned dirs to avoid feedback loops.
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if d != "_cleaned"
                    and (resolved_out is None or (root_path / d).resolve() != resolved_out)
                )
                for fname in sorted(files):
                    fpath = (root_path / fname).resolve()
                    if resolved_out and _is_inside(fpath, resolved_out):
                        continue
                    if fpath not in seen:
                        seen.add(fpath)
                        results.append((fpath, target))
        else:
            for entry in sorted(target.iterdir()):
                if not entry.is_file():
                    continue
                fpath = entry.resolve()
                if resolved_out and _is_inside(fpath, resolved_out):
                    continue
                if fpath not in seen:
                    seen.add(fpath)
                    results.append((fpath, target))

    return results
