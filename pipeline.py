"""Dispatch, atomic write, before/after verification, and batch runner."""

from __future__ import annotations

import os
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .ai_signatures import is_ai_tag
from .backends import bmp, exiftool, gif, isobmff, jpeg, png, svg, tiff, video_ffmpeg, webp
from .models import BatchSummary, CleanOptions, FileReport, TagEntry
from .scanner import EXIFTOOL_ONLY_FORMATS, VIDEO_FORMATS, detect_format, discover_files

InspectFn = Callable[[Path], tuple[list[TagEntry], list[str]]]
CleanFn = Callable[[Path, Path, CleanOptions], tuple[int, list[str]]]

IMAGE_INSPECTORS: dict[str, InspectFn] = {
    "jpeg": jpeg.inspect_jpeg,
    "png": png.inspect_png,
    "webp": webp.inspect_webp,
    "gif": gif.inspect_gif,
    "tiff": tiff.inspect_tiff,
    "svg": svg.inspect_svg,
    "bmp": bmp.inspect_bmp,
}

IMAGE_CLEANERS: dict[str, CleanFn] = {
    "jpeg": jpeg.clean_jpeg,
    "png": png.clean_png,
    "webp": webp.clean_webp,
    "gif": gif.clean_gif,
    "tiff": tiff.clean_tiff,
    "svg": svg.clean_svg,
    "bmp": bmp.clean_bmp,
}


def _tag_key(t: TagEntry) -> tuple[str, str, str, str]:
    return (t.location, t.key, t.category, t.value_preview)


def _diff_tags(before: list[TagEntry], after: list[TagEntry]) -> list[TagEntry]:
    after_counts = Counter(_tag_key(t) for t in after)
    removed: list[TagEntry] = []
    for t in before:
        k = _tag_key(t)
        if after_counts[k] > 0:
            after_counts[k] -= 1
        else:
            removed.append(t)
    return removed


def _inspect_with_format(path: Path, fmt: str) -> tuple[list[TagEntry], list[str]]:
    if fmt in IMAGE_INSPECTORS:
        try:
            return IMAGE_INSPECTORS[fmt](path)
        except tiff.UnsupportedTiffError:
            if exiftool.is_available():
                return exiftool.inspect_exiftool(path)
            raise
    if fmt in VIDEO_FORMATS:
        return video_ffmpeg.inspect_video(path, fmt)
    if fmt in EXIFTOOL_ONLY_FORMATS:
        if exiftool.is_available():
            return exiftool.inspect_exiftool(path)
        if fmt in ("heic", "heif", "avif"):
            return isobmff.inspect_isobmff(path)
        return [], [exiftool.INSTALL_HINT]
    raise ValueError(f"Unsupported format: {fmt}")


def inspect_file(path: Path) -> FileReport:
    """Inspect a single image or video without modifying it."""
    path = Path(path)
    if not path.exists():
        return FileReport(str(path), "missing", "error", error="File not found")

    fmt = detect_format(path)
    size = path.stat().st_size
    if fmt == "unsupported":
        return FileReport(
            str(path),
            fmt,
            "unsupported",
            bytes_before=size,
            error="Unsupported or unrecognized file format",
        )

    try:
        tags, warnings = _inspect_with_format(path, fmt)
        return FileReport(
            str(path),
            fmt,
            "inspected",
            before_tags=tags,
            remaining_tags=tags,
            warnings=warnings,
            bytes_before=size,
        )
    except Exception as exc:
        return FileReport(
            str(path),
            fmt,
            "error",
            bytes_before=size,
            error=str(exc),
        )


def _target_removable(tags: list[TagEntry], options: CleanOptions) -> list[TagEntry]:
    out: list[TagEntry] = []
    for t in tags:
        if not t.removable:
            continue
        if options.ai_only:
            if is_ai_tag(t):
                out.append(t)
            continue
        if t.category == "color" and not options.strip_color_profile:
            continue
        if t.location.startswith("SEI:") and not options.strip_sei:
            continue
        out.append(t)
    return out


def cleaned_filename(filename: str) -> str:
    """Append _cleaned suffix before extension unless already present."""
    p = Path(filename)
    stem = p.stem if p.stem.lower().endswith("_cleaned") else f"{p.stem}_cleaned"
    return f"{stem}{p.suffix}"


def resolve_output_path(src: Path, base_dir: Path, output_dir: Path | None, used: set[Path]) -> Path:
    """Compute non-colliding output path with _cleaned suffix while preserving relative structure."""
    if output_dir is None:
        out_root = src.parent / "_cleaned" if src.parent == base_dir else base_dir / "_cleaned"
    else:
        out_root = output_dir

    try:
        rel = src.relative_to(base_dir)
    except ValueError:
        rel = Path(src.name)

    candidate = (out_root / rel).with_name(cleaned_filename(rel.name)).resolve()
    if candidate == src.resolve():
        candidate = candidate.with_name(f"{candidate.stem}_1{candidate.suffix}")

    if candidate not in used:
        used.add(candidate)
        return candidate

    counter = 1
    while True:
        alt = candidate.with_name(f"{candidate.stem}_{counter}{candidate.suffix}")
        if alt not in used and alt != src.resolve():
            used.add(alt)
            return alt
        counter += 1


def clean_file(
    src: Path,
    dst: Path,
    options: CleanOptions,
    *,
    pre_inspected: tuple[list[TagEntry], list[str]] | None = None,
) -> FileReport:
    """Losslessly clean metadata tags from src and atomically write verified copy to dst."""
    src = Path(src)
    dst = Path(dst)
    if not src.exists():
        return FileReport(str(src), "missing", "error", error="File not found")

    fmt = detect_format(src)
    size_before = src.stat().st_size
    if fmt == "unsupported":
        return FileReport(str(src), fmt, "unsupported", bytes_before=size_before, error="Unsupported file format")

    if fmt in EXIFTOOL_ONLY_FORMATS and not exiftool.is_available():
        tags: list[TagEntry] = []
        warns = [exiftool.INSTALL_HINT]
        if fmt in ("heic", "heif", "avif"):
            try:
                tags, iso_w = isobmff.inspect_isobmff(src)
                warns = iso_w + warns
            except Exception:
                pass
        return FileReport(
            str(src),
            fmt,
            "needs_exiftool",
            before_tags=tags,
            remaining_tags=tags,
            warnings=warns,
            bytes_before=size_before,
            error=exiftool.INSTALL_HINT,
        )

    src_probe: dict[str, Any] | None = None
    try:
        if fmt in VIDEO_FORMATS:
            # Probe video once and reuse src_probe inside clean_video (avoids redundant ffprobe).
            src_probe = video_ffmpeg._ffprobe_json(src)
            if pre_inspected is not None:
                before_tags, before_warnings = pre_inspected
            else:
                before_tags, before_warnings = video_ffmpeg.inspect_video(src, fmt, probe=src_probe)
        elif pre_inspected is not None:
            before_tags, before_warnings = pre_inspected
        else:
            before_tags, before_warnings = _inspect_with_format(src, fmt)
    except tiff.UnsupportedTiffError as exc:
        return FileReport(
            str(src),
            fmt,
            "needs_exiftool",
            warnings=[exiftool.INSTALL_HINT],
            bytes_before=size_before,
            error=f"{exc}. {exiftool.INSTALL_HINT}",
        )
    except Exception as exc:
        return FileReport(str(src), fmt, "error", bytes_before=size_before, error=str(exc))

    if options.dry_run:
        planned = _target_removable(before_tags, options)
        return FileReport(
            str(src),
            fmt,
            "dry_run",
            output_path=str(dst),
            before_tags=before_tags,
            removed_tags=planned,
            remaining_tags=_diff_tags(before_tags, planned),
            warnings=before_warnings,
            bytes_before=size_before,
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    # Include random token so concurrent threads/jobs targeting same dir never clobber temp file.
    tmp = dst.with_name(f".{dst.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp{dst.suffix}")
    clean_warnings: list[str] = []

    try:
        out_probe: dict[str, Any] | None = None
        if fmt in IMAGE_CLEANERS:
            try:
                _removed_n, clean_warnings = IMAGE_CLEANERS[fmt](src, tmp, options)
            except tiff.UnsupportedTiffError as exc:
                if exiftool.is_available():
                    _removed_n, clean_warnings = exiftool.clean_exiftool(src, tmp, options, before_tags=before_tags)
                else:
                    return FileReport(
                        str(src),
                        fmt,
                        "needs_exiftool",
                        before_tags=before_tags,
                        warnings=before_warnings + [exiftool.INSTALL_HINT],
                        bytes_before=size_before,
                        error=f"{exc}. {exiftool.INSTALL_HINT}",
                    )
        elif fmt in VIDEO_FORMATS:
            _removed_n, clean_warnings, out_probe = video_ffmpeg.clean_video(src, tmp, fmt, options, probe=src_probe)
        elif fmt in EXIFTOOL_ONLY_FORMATS:
            _removed_n, clean_warnings = exiftool.clean_exiftool(src, tmp, options, before_tags=before_tags)
        else:
            raise ValueError(f"Unsupported format: {fmt}")

        if fmt in VIDEO_FORMATS and out_probe is not None:
            # Skip redundant trace_headers on output when source had no SEI and --strip-sei wasn't requested.
            had_sei = any(t.location.startswith("SEI:") for t in before_tags)
            after_tags, _after_warns = video_ffmpeg.inspect_video(
                tmp,
                fmt,
                probe=out_probe,
                check_sei=(options.strip_sei or had_sei),
            )
        else:
            after_fmt = detect_format(tmp)
            after_tags, _after_warns = _inspect_with_format(tmp, after_fmt if after_fmt != "unsupported" else fmt)
        size_after = tmp.stat().st_size
        os.replace(tmp, dst)
    except Exception as exc:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return FileReport(str(src), fmt, "error", bytes_before=size_before, error=str(exc))

    removed_tags = _diff_tags(before_tags, after_tags)
    all_warnings = list(dict.fromkeys(before_warnings + clean_warnings))
    status = "cleaned" if removed_tags or size_after != size_before else "already_clean"

    return FileReport(
        str(src),
        fmt,
        status,
        output_path=str(dst),
        before_tags=before_tags,
        removed_tags=removed_tags,
        remaining_tags=after_tags,
        warnings=all_warnings,
        bytes_before=size_before,
        bytes_after=size_after,
    )


def run_batch(
    command: str,
    paths: list[Path],
    options: CleanOptions,
) -> BatchSummary:
    """Discover files and execute inspect/check/clean across all inputs."""
    files = discover_files(paths, recursive=options.recursive, output_dir=options.output_dir)
    summary = BatchSummary(command=command)

    if command in ("inspect", "check"):
        if options.jobs > 1 and len(files) > 1:
            with ThreadPoolExecutor(max_workers=options.jobs) as pool:
                summary.files = list(pool.map(lambda item: inspect_file(item[0]), files))
        else:
            summary.files = [inspect_file(src) for src, _base in files]
        return summary

    used_outputs: set[Path] = set()
    jobs_list: list[tuple[Path, Path]] = []
    for src, base in files:
        dst = resolve_output_path(src, base, options.output_dir, used_outputs)
        jobs_list.append((src, dst))

    if options.jobs > 1 and len(jobs_list) > 1 and not options.dry_run:
        with ThreadPoolExecutor(max_workers=options.jobs) as pool:
            summary.files = list(pool.map(lambda item: clean_file(item[0], item[1], options), jobs_list))
    else:
        summary.files = [clean_file(src, dst, options) for src, dst in jobs_list]
    return summary
