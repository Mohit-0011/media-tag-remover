"""Zero-dependency local HTTP server powering the _tag_remover webpage GUI."""

from __future__ import annotations

import atexit
import json
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import threading
import urllib.parse
import uuid
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .ai_signatures import is_ai_tag
from .models import CleanOptions, FileReport
from .pipeline import clean_file, cleaned_filename, inspect_file, resolve_output_path
from .scanner import VIDEO_FORMATS, discover_files

STATIC_DIR = Path(__file__).parent / "web_static"
CHUNK_SIZE = 1024 * 1024
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety cap per file
MAX_JSON_BYTES = 1024 * 1024  # 1 MiB JSON request body cap
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def _safe_filename(raw: str) -> str:
    name = Path(raw.replace("\\", "/")).name.strip()
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name)
    return name or "upload.bin"


def _media_kind(fmt: str) -> str:
    if fmt in VIDEO_FORMATS:
        return "video"
    if fmt in ("jpeg", "png", "webp", "gif", "tiff", "svg", "bmp", "heic", "heif", "avif", "jxl"):
        return "image"
    return "other"


def _serialize_report(item_id: str, name: str, rep: FileReport, *, source: str, has_output: bool = False, job_id: str | None = None) -> dict[str, Any]:
    data = rep.to_dict()
    data["id"] = item_id
    data["name"] = name
    data["source"] = source  # "upload" | "local"
    data["media_kind"] = _media_kind(rep.detected_format)
    data["ai_count"] = sum(1 for t in rep.before_tags if is_ai_tag(t))
    data["removable_count"] = sum(1 for t in rep.before_tags if t.removable)
    data["remaining_removable_count"] = sum(1 for t in rep.remaining_tags if t.removable)
    data["preview_url"] = f"/api/items/{item_id}/preview" if rep.detected_format not in ("unsupported", "missing") else None
    data["has_output"] = has_output
    if has_output and job_id:
        data["download_url"] = f"/api/jobs/{job_id}/download/{item_id}"
        data["cleaned_preview_url"] = f"/api/jobs/{job_id}/preview/{item_id}"
    else:
        data["download_url"] = None
        data["cleaned_preview_url"] = None
    return data


@dataclass
class ManagedItem:
    item_id: str
    name: str
    src_path: Path
    base_dir: Path
    source: str  # "upload" | "local"
    report: FileReport


@dataclass
class JobFileState:
    item_id: str
    name: str
    status: str = "queued"  # "queued" | "processing" | "cleaned" | "already_clean" | "needs_exiftool" | "unsupported" | "error" | "cancelled"
    output_path: Path | None = None
    report: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class CleanJob:
    job_id: str
    source_mode: str  # "upload" | "local"
    status: str = "queued"  # "queued" | "running" | "done" | "cancelled"
    total: int = 0
    completed: int = 0
    current_file: str = ""
    output_dir: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    files: dict[str, JobFileState] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    zip_lock: threading.Lock = field(default_factory=threading.Lock)
    zip_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for fid in self.order:
            st = self.files[fid].status
            counts[st] = counts.get(st, 0) + 1
        pct = round((self.completed / self.total) * 100) if self.total else 100
        return {
            "job_id": self.job_id,
            "source_mode": self.source_mode,
            "status": self.status,
            "total": self.total,
            "completed": self.completed,
            "percent": pct,
            "current_file": self.current_file,
            "output_dir": self.output_dir,
            "options": self.options,
            "counts": counts,
            "zip_url": f"/api/jobs/{self.job_id}/zip" if self.status in ("done", "cancelled") and self.source_mode == "upload" and any(
                f.output_path and f.output_path.exists() for f in self.files.values()
            ) else None,
            "report_url": f"/api/jobs/{self.job_id}/report",
            "files": [
                {
                    "id": fid,
                    "name": self.files[fid].name,
                    "status": self.files[fid].status,
                    "error": self.files[fid].error,
                    "report": self.files[fid].report,
                }
                for fid in self.order
            ],
        }


class AppState:
    """In-memory registry for staged uploads, inspected items, and background jobs."""

    def __init__(self, temp_root: Path | None = None) -> None:
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.owns_temp = temp_root is None
        self.temp_root = Path(temp_root) if temp_root else Path(tempfile.mkdtemp(prefix="tag_remover_gui_"))
        self.uploads_dir = self.temp_root / "uploads"
        self.outputs_dir = self.temp_root / "outputs"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.items: dict[str, ManagedItem] = {}
        self.jobs: dict[str, CleanJob] = {}
        if self.owns_temp:
            atexit.register(self.cleanup)

    def cleanup(self) -> None:
        if self.owns_temp and self.temp_root.exists():
            shutil.rmtree(self.temp_root, ignore_errors=True)

    def register_item(self, name: str, src_path: Path, base_dir: Path, source: str, report: FileReport) -> dict[str, Any]:
        item_id = uuid.uuid4().hex[:12]
        managed = ManagedItem(item_id=item_id, name=name, src_path=src_path, base_dir=base_dir, source=source, report=report)
        with self.lock:
            self.items[item_id] = managed
        return _serialize_report(item_id, name, report, source=source)

    def _is_in_active_job(self, item_id: str) -> bool:
        for job in self.jobs.values():
            if job.status in ("queued", "running") and item_id in job.files:
                return True
        return False

    def remove_item(self, item_id: str) -> bool:
        with self.lock:
            if self._is_in_active_job(item_id):
                return False
            item = self.items.pop(item_id, None)
            out_paths: list[Path] = []
            if item and item.source == "upload":
                for job in self.jobs.values():
                    st = job.files.get(item_id)
                    if st and st.output_path:
                        out_paths.append(st.output_path)
                        st.output_path = None
                        job.zip_path = None
        if not item:
            return False
        if item.source == "upload" and item.src_path.exists():
            try:
                item.src_path.unlink()
            except OSError:
                pass
        for p in out_paths:
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        return True

    def clear_items(self) -> int:
        with self.lock:
            if any(j.status in ("queued", "running") for j in self.jobs.values()):
                raise RuntimeError("Cancel running batch job before clearing list")
            uploads = [it.src_path for it in self.items.values() if it.source == "upload"]
            self.items.clear()
            self.jobs.clear()
        for p in uploads:
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        # Purge staged upload outputs so repeated sessions do not leak disk space.
        if self.outputs_dir.exists():
            shutil.rmtree(self.outputs_dir, ignore_errors=True)
            self.outputs_dir.mkdir(parents=True, exist_ok=True)
        return len(uploads)

    def start_clean_job(
        self,
        item_ids: list[str],
        options: CleanOptions,
        *,
        source_mode: str,
        local_output_dir: Path | None,
    ) -> CleanJob:
        with self.lock:
            selected = [self.items[iid] for iid in item_ids if iid in self.items]
        if not selected:
            raise ValueError("No valid files selected")

        job_id = uuid.uuid4().hex[:12]
        job_out_dir = self.outputs_dir / job_id if source_mode == "upload" else local_output_dir
        job = CleanJob(
            job_id=job_id,
            source_mode=source_mode,
            status="queued",
            total=len(selected),
            output_dir=str(job_out_dir) if job_out_dir else None,
            options={
                "ai_only": options.ai_only,
                "strip_color_profile": options.strip_color_profile,
                "strip_sei": options.strip_sei,
                "drop_subtitles": options.drop_subtitles,
                "faststart": options.faststart,
                "recursive": options.recursive,
                "jobs": options.jobs,
            },
        )
        for it in selected:
            job.order.append(it.item_id)
            job.files[it.item_id] = JobFileState(item_id=it.item_id, name=it.name)

        with self.lock:
            self.jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_job,
            args=(job, selected, options, job_out_dir),
            daemon=True,
        )
        thread.start()
        return job

    def _run_job(
        self,
        job: CleanJob,
        selected: list[ManagedItem],
        options: CleanOptions,
        job_out_dir: Path | None,
    ) -> None:
        with self.lock:
            job.status = "running"

        used_paths: set[Path] = set()
        targets: list[tuple[ManagedItem, Path]] = []
        for it in selected:
            if job.source_mode == "upload":
                assert job_out_dir is not None
                job_out_dir.mkdir(parents=True, exist_ok=True)
                base = job_out_dir / cleaned_filename(_safe_filename(it.name))
                dst = base
                counter = 1
                while dst.resolve() in used_paths:
                    dst = base.with_name(f"{base.stem}_{counter}{base.suffix}")
                    counter += 1
                used_paths.add(dst.resolve())
            else:
                dst = resolve_output_path(it.src_path, it.base_dir, job_out_dir, used_paths)
            targets.append((it, dst))

        if job.source_mode == "local" and job_out_dir is None and targets:
            with self.lock:
                job.output_dir = str(targets[0][1].parent)

        worker_count = max(1, min(4, options.jobs))
        lock = threading.Lock()
        idx_box = [0]

        def _worker() -> None:
            while True:
                if job.cancel_event.is_set():
                    return
                with lock:
                    if idx_box[0] >= len(targets):
                        return
                    it, dst = targets[idx_box[0]]
                    idx_box[0] += 1
                with self.lock:
                    st = job.files[it.item_id]
                    st.status = "processing"
                    job.current_file = it.name

                try:
                    pre = (it.report.before_tags, it.report.warnings) if it.source == "upload" else None
                    rep = clean_file(it.src_path, dst, options, pre_inspected=pre)
                    has_out = bool(rep.output_path and Path(rep.output_path).exists())
                    serialized = _serialize_report(
                        it.item_id,
                        it.name,
                        rep,
                        source=it.source,
                        has_output=has_out,
                        job_id=job.job_id,
                    )
                    with self.lock:
                        st.status = rep.status
                        st.output_path = Path(rep.output_path) if has_out and rep.output_path else None
                        st.report = serialized
                        st.error = rep.error
                        job.completed += 1
                except Exception as exc:
                    with self.lock:
                        st.status = "error"
                        st.error = str(exc)
                        job.completed += 1

        threads = [threading.Thread(target=_worker, daemon=True) for _ in range(min(worker_count, len(targets)))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        with self.lock:
            if job.cancel_event.is_set():
                for fid in job.order:
                    if job.files[fid].status == "queued":
                        job.files[fid].status = "cancelled"
                job.status = "cancelled"
            else:
                job.status = "done"
            job.current_file = ""


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.lower() in ("1", "true", "yes", "on")
    return default


def _build_handler(state: AppState):
    class TagRemoverHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep terminal quiet unless overridden.
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, message: str, status: int = 400) -> None:
            self._send_json({"error": message}, status=status)

        def _check_host(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if not host_hdr:
                return True
            if host_hdr.startswith("["):
                host_only = host_hdr.split("]", 1)[0].lstrip("[")
            else:
                host_only = host_hdr.split(":", 1)[0]
            return host_only in LOOPBACK_HOSTS

        def _check_csrf(self) -> bool:
            tok = self.headers.get("X-Tag-Remover-Token", "")
            return secrets.compare_digest(tok, state.token)

        def _parse_content_length(self) -> int:
            raw = (self.headers.get("Content-Length") or "0").strip()
            try:
                val = int(raw)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if val < 0:
                raise ValueError("Negative Content-Length header")
            return val

        def _read_json(self) -> dict[str, Any]:
            length = self._parse_content_length()
            if length > MAX_JSON_BYTES:
                raise ValueError("JSON body too large")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def _send_file_with_range(
            self,
            path: Path,
            *,
            download_name: str | None = None,
            sandbox_media: bool = False,
        ) -> None:
            if not path.exists() or not path.is_file():
                self._send_error_json("File not found", 404)
                return
            size = path.stat().st_size
            ctype = mimetypes.guess_type(download_name or path.name)[0] or "application/octet-stream"
            range_hdr = self.headers.get("Range")

            start, end = 0, size - 1
            status = HTTPStatus.OK
            if range_hdr and size > 0:
                m = RANGE_RE.match(range_hdr.strip())
                if m:
                    s_str, e_str = m.group(1), m.group(2)
                    if s_str:
                        start = int(s_str)
                        if start >= size:
                            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                    if e_str:
                        end = min(size - 1, int(e_str))
                    if not s_str and e_str:
                        suffix = int(e_str)
                        start = max(0, size - suffix)
                        end = size - 1
                    if start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    status = HTTPStatus.PARTIAL_CONTENT

            send_len = (end - start + 1) if size > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(send_len))
            self.send_header("X-Content-Type-Options", "nosniff")
            if sandbox_media:
                # Neutralize active content (e.g. malicious SVG scripts) if preview URL is opened directly.
                self.send_header("Content-Security-Policy", "sandbox")
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download_name:
                quoted = urllib.parse.quote(download_name)
                ascii_fallback = download_name.encode("ascii", errors="replace").decode("ascii").replace('"', "_")
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quoted}',
                )
            cache_hdr = "private, max-age=60" if (sandbox_media and not download_name) else "no-store"
            self.send_header("Cache-Control", cache_hdr)
            self.end_headers()

            if send_len == 0:
                return
            with path.open("rb") as fh:
                fh.seek(start)
                left = send_len
                while left > 0:
                    buf = fh.read(min(CHUNK_SIZE, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host():
                self._send_error_json("Forbidden host", 403)
                return
            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path

            if route == "/" or route == "/index.html":
                html_path = STATIC_DIR / "index.html"
                html = html_path.read_text(encoding="utf-8").replace("__API_TOKEN_VALUE__", state.token)
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if route.startswith("/static/"):
                rel = route[len("/static/") :]
                target = (STATIC_DIR / rel).resolve()
                if STATIC_DIR.resolve() not in target.parents or not target.is_file():
                    self._send_error_json("Asset not found", 404)
                    return
                self._send_file_with_range(target)
                return

            if route == "/api/items":
                with state.lock:
                    items = [
                        _serialize_report(it.item_id, it.name, it.report, source=it.source)
                        for it in state.items.values()
                    ]
                self._send_json({"items": items})
                return

            m_preview = re.fullmatch(r"/api/items/([a-f0-9]+)/preview", route)
            if m_preview:
                with state.lock:
                    it = state.items.get(m_preview.group(1))
                if not it:
                    self._send_error_json("Item not found", 404)
                    return
                self._send_file_with_range(it.src_path, sandbox_media=True)
                return

            m_job = re.fullmatch(r"/api/jobs/([a-f0-9]+)", route)
            if m_job:
                with state.lock:
                    job = state.jobs.get(m_job.group(1))
                    payload = job.to_dict() if job else None
                if not payload:
                    self._send_error_json("Job not found", 404)
                    return
                self._send_json(payload)
                return

            m_dl = re.fullmatch(r"/api/jobs/([a-f0-9]+)/(download|preview)/([a-f0-9]+)", route)
            if m_dl:
                job_id, kind, item_id = m_dl.groups()
                with state.lock:
                    job = state.jobs.get(job_id)
                    st = job.files.get(item_id) if job else None
                if not st or not st.output_path or not st.output_path.exists():
                    self._send_error_json("Cleaned output not found", 404)
                    return
                self._send_file_with_range(
                    st.output_path,
                    download_name=cleaned_filename(st.name) if kind == "download" else None,
                    sandbox_media=True,
                )
                return

            m_zip = re.fullmatch(r"/api/jobs/([a-f0-9]+)/zip", route)
            if m_zip:
                job_id = m_zip.group(1)
                with state.lock:
                    job = state.jobs.get(job_id)
                if not job:
                    self._send_error_json("Job not found", 404)
                    return
                with job.zip_lock:
                    zip_path = state.outputs_dir / f"{job_id}_cleaned.zip"
                    if not (job.zip_path and job.zip_path.exists()):
                        with state.lock:
                            outputs = [
                                (st.name, st.output_path)
                                for fid in job.order
                                for st in [job.files[fid]]
                                if st.output_path and st.output_path.exists()
                            ]
                        if not outputs:
                            self._send_error_json("No cleaned files available for ZIP", 404)
                            return
                        state.outputs_dir.mkdir(parents=True, exist_ok=True)
                        tmp_zip = state.outputs_dir / f".{job_id}.{uuid.uuid4().hex[:8]}.tmp.zip"
                        try:
                            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_STORED) as zf:
                                seen: set[str] = set()
                                for name, fpath in outputs:
                                    arc = cleaned_filename(_safe_filename(name))
                                    base_arc = arc
                                    idx = 1
                                    while arc in seen:
                                        p = Path(base_arc)
                                        arc = f"{p.stem}_{idx}{p.suffix}"
                                        idx += 1
                                    seen.add(arc)
                                    zf.write(fpath, arcname=arc)
                            os.replace(tmp_zip, zip_path)
                            job.zip_path = zip_path
                        except Exception as exc:
                            tmp_zip.unlink(missing_ok=True)
                            self._send_error_json(str(exc), 500)
                            return
                    self._send_file_with_range(zip_path, download_name="cleaned_media.zip", sandbox_media=True)
                return

            m_rep = re.fullmatch(r"/api/jobs/([a-f0-9]+)/report", route)
            if m_rep:
                job_id = m_rep.group(1)
                with state.lock:
                    job = state.jobs.get(job_id)
                    payload = job.to_dict() if job else None
                if not payload:
                    self._send_error_json("Job not found", 404)
                    return
                body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="tag_remover_report_{job_id}.json"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self._send_error_json("Not found", 404)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                self._send_error_json("Forbidden host", 403)
                return
            if not self._check_csrf():
                self._send_error_json("Invalid or missing session token", 403)
                return

            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path

            if route == "/api/upload":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_name = (qs.get("filename") or [self.headers.get("X-Filename", "upload.bin")])[0]
                clean_name = _safe_filename(urllib.parse.unquote(raw_name))
                try:
                    length = self._parse_content_length()
                except ValueError as exc:
                    self._send_error_json(str(exc), 400)
                    return
                if length == 0:
                    self._send_error_json("Empty upload body", 400)
                    return
                if length > MAX_UPLOAD_BYTES:
                    self._send_error_json("File exceeds 2 GiB upload limit", 413)
                    return

                suffix = Path(clean_name).suffix
                stored = state.uploads_dir / f"{uuid.uuid4().hex}{suffix}"
                remaining = length
                try:
                    with stored.open("wb") as fh:
                        while remaining > 0:
                            chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                            if not chunk:
                                break
                            fh.write(chunk)
                            remaining -= len(chunk)
                    if remaining > 0:
                        stored.unlink(missing_ok=True)
                        self._send_error_json("Incomplete upload stream", 400)
                        return
                    rep = inspect_file(stored)
                    payload = state.register_item(clean_name, stored, state.uploads_dir, "upload", rep)
                except Exception as exc:
                    stored.unlink(missing_ok=True)
                    self._send_error_json(str(exc), 500)
                    return
                self._send_json({"item": payload}, status=201)
                return

            if route == "/api/scan-local":
                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_error_json(f"Invalid JSON: {exc}", 400)
                    return
                raw_path = str(body.get("path") or "").strip().strip('"')
                if not raw_path:
                    self._send_error_json("Enter a local file or folder path", 400)
                    return
                target = Path(raw_path).expanduser()
                if not target.exists():
                    self._send_error_json(f"Path not found: {raw_path}", 404)
                    return
                recursive = _parse_bool(body.get("recursive"), False)
                out_raw = str(body.get("output_dir") or "").strip().strip('"')
                out_dir = Path(out_raw).expanduser() if out_raw else None

                discovered = discover_files([target], recursive=recursive, output_dir=out_dir)
                if len(discovered) > 1:
                    with ThreadPoolExecutor(max_workers=min(4, len(discovered))) as pool:
                        reports = list(pool.map(lambda pair: inspect_file(pair[0]), discovered))
                else:
                    reports = [inspect_file(src) for src, _base in discovered]
                items = [
                    state.register_item(src.name, src, base, "local", rep)
                    for (src, base), rep in zip(discovered, reports)
                ]
                self._send_json({"items": items, "count": len(items)})
                return

            if route == "/api/clean":
                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_error_json(f"Invalid JSON: {exc}", 400)
                    return
                raw_ids = body.get("item_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    self._send_error_json("item_ids must be a non-empty list", 400)
                    return
                item_ids = [str(x) for x in raw_ids]
                try:
                    jobs_val = int(body.get("jobs") or 1)
                except (TypeError, ValueError):
                    self._send_error_json("Invalid jobs count", 400)
                    return

                with state.lock:
                    modes = {state.items[i].source for i in item_ids if i in state.items}
                if not modes:
                    self._send_error_json("Selected files not found", 404)
                    return
                if len(modes) > 1:
                    self._send_error_json("Run uploaded files and local folder files as separate batches", 400)
                    return
                source_mode = next(iter(modes))
                out_raw = str(body.get("output_dir") or "").strip().strip('"')
                local_out = Path(out_raw).expanduser() if (source_mode == "local" and out_raw) else None

                opts = CleanOptions(
                    output_dir=local_out,
                    recursive=_parse_bool(body.get("recursive"), False),
                    ai_only=_parse_bool(body.get("ai_only"), False),
                    strip_color_profile=_parse_bool(body.get("strip_color_profile"), False),
                    strip_sei=_parse_bool(body.get("strip_sei"), False),
                    drop_subtitles=_parse_bool(body.get("drop_subtitles"), False),
                    faststart=_parse_bool(body.get("faststart"), False),
                    jobs=max(1, min(4, jobs_val)),
                )
                try:
                    job = state.start_clean_job(
                        item_ids,
                        opts,
                        source_mode=source_mode,
                        local_output_dir=local_out,
                    )
                except ValueError as exc:
                    self._send_error_json(str(exc), 400)
                    return
                self._send_json(job.to_dict(), status=202)
                return

            m_cancel = re.fullmatch(r"/api/jobs/([a-f0-9]+)/cancel", route)
            if m_cancel:
                with state.lock:
                    job = state.jobs.get(m_cancel.group(1))
                if not job:
                    self._send_error_json("Job not found", 404)
                    return
                job.cancel_event.set()
                self._send_json({"ok": True})
                return

            if route == "/api/items/clear":
                try:
                    state.clear_items()
                except RuntimeError as exc:
                    self._send_error_json(str(exc), 409)
                    return
                self._send_json({"ok": True})
                return

            self._send_error_json("Not found", 404)

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_host():
                self._send_error_json("Forbidden host", 403)
                return
            if not self._check_csrf():
                self._send_error_json("Invalid or missing session token", 403)
                return
            m = re.fullmatch(r"/api/items/([a-f0-9]+)", urllib.parse.urlparse(self.path).path)
            if not m:
                self._send_error_json("Not found", 404)
                return
            removed = state.remove_item(m.group(1))
            if not removed:
                self._send_error_json("Item not found or currently processing", 409)
                return
            self._send_json({"ok": True})

    return TagRemoverHandler


def create_server(host: str = "127.0.0.1", port: int = 8765, temp_root: Path | None = None) -> tuple[ThreadingHTTPServer, AppState]:
    state = AppState(temp_root=temp_root)
    server = ThreadingHTTPServer((host, port), _build_handler(state))
    return server, state


def serve_gui(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    server, state = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"_tag_remover GUI running at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping GUI server...")
    finally:
        server.server_close()
        state.cleanup()
    return 0
