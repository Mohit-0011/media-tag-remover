"""Command-line interface for _tag_remover."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ai_signatures import is_ai_tag
from .models import CleanOptions
from .pipeline import run_batch
from .report import format_summary, summary_json, write_json_report


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("paths", nargs="+", type=Path, help="File(s) or directory(ies) to process")
    p.add_argument("-r", "--recursive", action="store_true", help="Scan subdirectories recursively")
    p.add_argument("--jobs", type=int, default=1, help="Parallel worker threads (default: 1)")
    p.add_argument("--report", type=Path, default=None, help="Write JSON report to file")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="_tag_remover",
        description="Losslessly inspect and strip hidden metadata and AI provenance tags from images and videos.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="List detected metadata and AI/C2PA tags")
    _add_common_flags(p_inspect)
    p_inspect.add_argument("--json", action="store_true", help="Print JSON output to stdout")

    p_clean = sub.add_parser("clean", help="Write cleaned copy without modifying originals")
    _add_common_flags(p_clean)
    p_clean.add_argument("-o", "--output", type=Path, default=None, help="Output directory (default: <input>/_cleaned)")
    p_clean.add_argument("--ai-only", action="store_true", help="Remove only AI/C2PA provenance tags")
    p_clean.add_argument("--strip-color-profile", action="store_true", help="Also strip ICC/color profile chunks")
    p_clean.add_argument("--strip-sei", action="store_true", help="Also strip H.264/HEVC SEI NALUs (check HDR/captions)")
    p_clean.add_argument("--drop-subtitles", action="store_true", help="Drop subtitle streams when remuxing video")
    p_clean.add_argument("--faststart", action="store_true", help="Move MP4/MOV moov atom to front for streaming")
    p_clean.add_argument("--dry-run", action="store_true", help="Show planned removals without writing output")
    p_clean.add_argument("--json", action="store_true", help="Print JSON output to stdout")
    p_clean.add_argument("-v", "--verbose", action="store_true", help="Show per-tag breakdown")

    p_check = sub.add_parser("check", help="Exit 0 if clean, 1 if removable/AI tags found, 2 on error")
    _add_common_flags(p_check)
    p_check.add_argument("--ai-only", action="store_true", help="Fail only when AI/C2PA tags are found")
    p_check.add_argument("--include-color", action="store_true", help="Count color profile tags as removable")
    p_check.add_argument("--include-sei", action="store_true", help="Count video SEI payloads as removable")
    p_check.add_argument("--json", action="store_true", help="Print JSON output to stdout")

    p_gui = sub.add_parser("gui", help="Launch local webpage GUI in your browser")
    p_gui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_gui.add_argument("--port", type=int, default=8765, help="Port number (default: 8765, 0 for auto)")
    p_gui.add_argument("--no-open", action="store_true", help="Do not auto-open browser tab")

    return parser


def _check_exit_code(summary, args: argparse.Namespace) -> int:
    has_error = False
    has_tags = False
    for f in summary.files:
        if f.status in ("error", "unsupported", "needs_exiftool"):
            has_error = True
            continue
        for t in f.remaining_tags:
            if not t.removable:
                continue
            if args.ai_only:
                if is_ai_tag(t):
                    has_tags = True
                continue
            if t.category == "color" and not args.include_color:
                continue
            if t.location.startswith("SEI:") and not args.include_sei:
                continue
            has_tags = True
    if has_error:
        return 2
    return 1 if has_tags else 0


def main(argv: list[str] | None = None) -> int:
    # Ensure Unicode filenames (e.g. emoji folders) print cleanly on Windows consoles.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "gui":
        from .web import serve_gui

        return serve_gui(host=args.host, port=args.port, open_browser=not args.no_open)

    options = CleanOptions(
        output_dir=getattr(args, "output", None),
        recursive=args.recursive,
        ai_only=getattr(args, "ai_only", False),
        strip_color_profile=getattr(args, "strip_color_profile", False),
        strip_sei=getattr(args, "strip_sei", False),
        drop_subtitles=getattr(args, "drop_subtitles", False),
        faststart=getattr(args, "faststart", False),
        dry_run=getattr(args, "dry_run", False),
        jobs=max(1, args.jobs),
    )

    summary = run_batch(args.command, args.paths, options)

    if args.report:
        write_json_report(summary, args.report)

    if getattr(args, "json", False):
        print(summary_json(summary))
    else:
        print(format_summary(summary, verbose=getattr(args, "verbose", False)))

    if args.command == "check":
        return _check_exit_code(summary, args)

    if any(f.status == "error" for f in summary.files):
        return 2
    return 0
