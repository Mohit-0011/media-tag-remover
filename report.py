"""Terminal and JSON reporting for _tag_remover."""

from __future__ import annotations

import json
from pathlib import Path

from .ai_signatures import is_ai_tag
from .models import BatchSummary, FileReport


def _fmt_bytes(num: int | None) -> str:
    if num is None:
        return "-"
    if num < 1024:
        return f"{num}B"
    if num < 1024 * 1024:
        return f"{num / 1024:.1f}KB"
    return f"{num / (1024 * 1024):.2f}MB"


def format_file_report(rep: FileReport, *, verbose: bool = False) -> str:
    name = Path(rep.path).name
    ai_before = sum(1 for t in rep.before_tags if is_ai_tag(t))
    rem_removable = sum(1 for t in rep.remaining_tags if t.removable)

    parts = [f"[{rep.status}] {name} ({rep.detected_format})"]
    if rep.status == "inspected":
        parts.append(f"tags={len(rep.before_tags)} (ai/c2pa={ai_before})")
    elif rep.status in ("cleaned", "already_clean", "dry_run"):
        parts.append(
            f"before={len(rep.before_tags)} removed={len(rep.removed_tags)} rem_removable={rem_removable}"
        )
        if rep.bytes_after is not None:
            parts.append(f"{_fmt_bytes(rep.bytes_before)}->{_fmt_bytes(rep.bytes_after)}")
        if rep.output_path:
            parts.append(f"-> {rep.output_path}")
    if rep.error:
        parts.append(f"ERR: {rep.error}")

    lines = [" | ".join(parts)]
    if verbose or rep.status == "inspected":
        for t in rep.before_tags:
            lines.append(f"    - [{t.category}] {t.location} {t.key}: {t.value_preview}")
    for w in rep.warnings:
        lines.append(f"    ! {w}")
    return "\n".join(lines)


def format_summary(summary: BatchSummary, *, verbose: bool = False) -> str:
    lines = [format_file_report(f, verbose=verbose) for f in summary.files]
    counts = ", ".join(f"{k}={v}" for k, v in sorted(summary.counts().items()))
    lines.append(f"Total: {len(summary.files)} file(s)" + (f" ({counts})" if counts else ""))
    return "\n".join(lines)


def write_json_report(summary: BatchSummary, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def summary_json(summary: BatchSummary) -> str:
    return json.dumps(summary.to_dict(), indent=2, ensure_ascii=False)
