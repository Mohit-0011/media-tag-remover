"""Shared dataclasses for inspection, cleaning, and reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TagEntry:
    location: str
    key: str
    value_preview: str
    category: str
    removable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "key": self.key,
            "value_preview": self.value_preview,
            "category": self.category,
            "removable": self.removable,
        }


@dataclass(frozen=True)
class CleanOptions:
    output_dir: Path | None = None
    recursive: bool = False
    ai_only: bool = False
    strip_color_profile: bool = False
    strip_sei: bool = False
    drop_subtitles: bool = False
    faststart: bool = False
    dry_run: bool = False
    jobs: int = 1


@dataclass
class FileReport:
    path: str
    detected_format: str
    status: str  # "inspected" | "cleaned" | "already_clean" | "dry_run" | "needs_exiftool" | "unsupported" | "error"
    output_path: str | None = None
    before_tags: list[TagEntry] = field(default_factory=list)
    removed_tags: list[TagEntry] = field(default_factory=list)
    remaining_tags: list[TagEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    bytes_before: int = 0
    bytes_after: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "output_path": self.output_path,
            "detected_format": self.detected_format,
            "status": self.status,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "before_count": len(self.before_tags),
            "removed_count": len(self.removed_tags),
            "remaining_count": len(self.remaining_tags),
            "before_tags": [t.to_dict() for t in self.before_tags],
            "removed_tags": [t.to_dict() for t in self.removed_tags],
            "remaining_tags": [t.to_dict() for t in self.remaining_tags],
            "warnings": self.warnings,
            "error": self.error,
        }


@dataclass
class BatchSummary:
    command: str
    files: list[FileReport] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.files:
            out[f.status] = out.get(f.status, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "total": len(self.files),
            "counts": self.counts(),
            "files": [f.to_dict() for f in self.files],
        }


def truncate_preview(value: Any, limit: int = 160) -> str:
    """Convert raw text/bytes to single-line printable preview."""
    if isinstance(value, (bytes, bytearray)):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    cleaned = "".join(ch if 32 <= ord(ch) < 127 or ord(ch) >= 160 else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned
