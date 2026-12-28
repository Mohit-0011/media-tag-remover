"""Optional ExifTool backend for HEIC/HEIF/AVIF/JXL/RAW/BigTIFF/fallback."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

INSTALL_HINT = "exiftool not found on PATH. Install via: winget install OliverBetz.ExifTool"
SKIP_KEYS = frozenset({
    "SourceFile",
    "ExifToolVersion",
    "FileName",
    "Directory",
    "FileSize",
    "FileModifyDate",
    "FileAccessDate",
    "FileCreateDate",
    "FilePermissions",
    "FileType",
    "FileTypeExtension",
    "MIMEType",
    "ImageWidth",
    "ImageHeight",
    "ImageSize",
    "Megapixels",
})


def is_available() -> bool:
    return shutil.which("exiftool") is not None


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def inspect_exiftool(path: Path) -> tuple[list[TagEntry], list[str]]:
    exe = shutil.which("exiftool")
    if not exe:
        raise RuntimeError(INSTALL_HINT)
    proc = _run([exe, "-j", "-G1", "-s", str(path)])
    if proc.returncode != 0:
        raise RuntimeError(f"exiftool inspect failed: {proc.stderr.strip()}")
    rows = json.loads(proc.stdout or "[]")
    if not rows:
        return [], []
    tags: list[TagEntry] = []
    for k, v in rows[0].items():
        if ":" in k:
            group, key = k.split(":", 1)
        else:
            group, key = "EXIFTOOL", k
        if key in SKIP_KEYS:
            continue
        val = str(v)
        cat = classify_tag(group, key, val)
        tags.append(TagEntry(group, key, truncate_preview(val), cat, removable=True))
    return tags, []


def clean_exiftool(
    src: Path,
    dst: Path,
    options: CleanOptions,
    *,
    before_tags: list[TagEntry] | None = None,
) -> tuple[int, list[str]]:
    exe = shutil.which("exiftool")
    if not exe:
        raise RuntimeError(INSTALL_HINT)
    cmd = [exe]
    removed_est = len(before_tags) if before_tags is not None else 0
    if options.ai_only:
        tags = before_tags if before_tags is not None else inspect_exiftool(src)[0]
        ai_keys = [f"-{t.location}:{t.key}=" for t in tags if is_ai_tag(t)]
        if not ai_keys:
            dst.write_bytes(src.read_bytes())
            return 0, []
        cmd.extend(ai_keys)
        removed_est = len(ai_keys)
    else:
        cmd.append("-all=")
        if not options.strip_color_profile:
            cmd.extend(["-tagsFromFile", "@", "-ICC_Profile:all"])
    cmd.extend(["-o", str(dst), str(src)])
    proc = _run(cmd)
    if proc.returncode != 0:
        raise RuntimeError(f"exiftool clean failed: {proc.stderr.strip()}")
    return removed_est, []
