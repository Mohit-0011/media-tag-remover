"""FFprobe/FFmpeg lossless video metadata inspector and stripper."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..ai_signatures import CONTAINER_KEYS, classify_tag, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview
from .isobmff import inspect_isobmff

ISOBMFF_VIDEO_FORMATS = frozenset({"mp4", "mov", "m4v", "3gp"})
HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
SEI_UNREG_RE = re.compile(r"user[_ ]data[_ ]unregistered", re.IGNORECASE)
TRACE_PAYLOAD_RE = re.compile(r"(?:user_data_)?payload_byte\[\d+\]\s+(?:[01]+\s+)?=\s*(\d+)")
TRACE_UUID_RE = re.compile(r"uuid_iso_iec_11578\[\d+\]\s+(?:[01]+\s+)?=\s*(\d+)")


def _require_tool(name: str) -> str:
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"Required tool '{name}' not found on PATH")
    return exe


def _run_cmd(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ffprobe_json(path: Path) -> dict[str, Any]:
    ffprobe = _require_tool("ffprobe")
    proc = _run_cmd(
        [
            ffprobe,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ],
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path.name}: {proc.stderr.strip()}")
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe returned invalid JSON for {path.name}: {exc}") from exc


def _has_display_matrix(stream: dict[str, Any]) -> bool:
    for sd in stream.get("side_data_list") or []:
        if "display matrix" in str(sd.get("side_data_type") or "").lower():
            return True
    return False


def _probe_sei(path: Path, video_codec: str) -> tuple[list[TagEntry], bool]:
    """Probe first 3 frames for H.264/HEVC SEI user_data_unregistered payloads."""
    if video_codec not in ("h264", "hevc"):
        return [], False
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return [], False
    proc = _run_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "info",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-bsf:v",
            "trace_headers",
            "-frames:v",
            "3",
            "-f",
            "null",
            "-",
        ],
        timeout=15,
    )
    output = proc.stderr or ""
    if not SEI_UNREG_RE.search(output):
        return [], False

    tags: list[TagEntry] = []
    seen: set[str] = set()
    # Extract printable bytes from each trace block containing user_data_unregistered.
    for block in re.split(r"(?=user[_ ]data[_ ]unregistered)", output, flags=re.IGNORECASE):
        if not SEI_UNREG_RE.match(block):
            continue
        snippet = block[:16000]
        raw_bytes = bytes(int(v) & 0xFF for v in TRACE_PAYLOAD_RE.findall(snippet))
        uuid_bytes = bytes(int(v) & 0xFF for v in TRACE_UUID_RE.findall(snippet)[:16])
        if raw_bytes:
            ascii_txt = "".join(chr(b) if 32 <= b < 127 else " " for b in raw_bytes)
            preview = truncate_preview(ascii_txt)
        else:
            preview = f"uuid={uuid_bytes.hex()}" if uuid_bytes else "present"
        if preview in seen:
            continue
        seen.add(preview)
        cat = classify_tag(f"SEI:{video_codec}", "user_data_unregistered", preview)
        tags.append(TagEntry(f"SEI:{video_codec}", "user_data_unregistered", preview, cat, removable=True))
    return tags, bool(tags)


def _extract_tags(
    probe: dict[str, Any],
    path: Path,
    fmt: str,
    *,
    check_sei: bool = True,
) -> tuple[list[TagEntry], list[str]]:
    tags: list[TagEntry] = []
    warnings: list[str] = []

    fmt_tags = (probe.get("format") or {}).get("tags") or {}
    for k, v in fmt_tags.items():
        val = str(v)
        # Under +bitexact, Matroska/WebM still writes generic "Lavf" (no version) as required EBML MuxingApp/WritingApp.
        if fmt in ("mkv", "webm") and k.lower() == "encoder" and val.strip() == "Lavf":
            tags.append(TagEntry(f"{fmt.upper()}:format", k, val, "container", removable=False))
            continue
        cat = classify_tag(f"{fmt.upper()}:format", k, val)
        removable = k.lower() not in CONTAINER_KEYS
        tags.append(TagEntry(f"{fmt.upper()}:format", k, truncate_preview(val), cat, removable=removable))

    first_video_codec = ""
    has_hdr = False
    for st in probe.get("streams") or []:
        idx = st.get("index", 0)
        ctype = st.get("codec_type", "unknown")
        cname = st.get("codec_name", "")
        disp = st.get("disposition") or {}
        if ctype == "video" and disp.get("attached_pic") == 1:
            tags.append(TagEntry(f"{fmt.upper()}:stream:{idx}", "attached_pic", cname or "cover image", "other", True))
            continue
        if ctype in ("data", "attachment"):
            tags.append(TagEntry(f"{fmt.upper()}:stream:{idx}", f"{ctype}_stream", cname or ctype, "other", True))
            continue
        if ctype == "video" and not first_video_codec:
            first_video_codec = cname
            if st.get("color_transfer") in HDR_TRANSFERS:
                has_hdr = True
        for k, v in (st.get("tags") or {}).items():
            val = str(v)
            loc = f"{fmt.upper()}:stream:{idx}:{ctype}"
            # Matroska/WebM writes structural per-stream DURATION tags automatically on remux.
            if fmt in ("mkv", "webm") and k.upper() == "DURATION":
                tags.append(TagEntry(loc, k, truncate_preview(val), "container", removable=False))
                continue
            cat = classify_tag(loc, k, val)
            removable = k.lower() not in CONTAINER_KEYS
            tags.append(TagEntry(loc, k, truncate_preview(val), cat, removable=removable))

    chapters = probe.get("chapters") or []
    if chapters:
        tags.append(
            TagEntry(
                f"{fmt.upper()}:chapters",
                "chapters",
                f"{len(chapters)} chapter(s)",
                classify_tag(f"{fmt.upper()}:chapters", "chapters", json.dumps(chapters)[:512]),
                removable=True,
            )
        )

    if fmt in ISOBMFF_VIDEO_FORMATS:
        iso_tags, iso_warns = inspect_isobmff(path)
        tags.extend(iso_tags)
        warnings.extend(iso_warns)

    if first_video_codec and check_sei:
        try:
            sei_tags, found_sei = _probe_sei(path, first_video_codec)
            tags.extend(sei_tags)
            if found_sei:
                msg = "Bitstream SEI user_data_unregistered detected (use --strip-sei to remove; check HDR/captions first)"
                if has_hdr:
                    msg += " [HDR video detected]"
                warnings.append(msg)
        except Exception:
            # SEI probe is best-effort; never fail inspection because of trace_headers.
            pass

    return tags, warnings


def inspect_video(
    path: Path,
    fmt: str,
    *,
    probe: dict[str, Any] | None = None,
    check_sei: bool = True,
) -> tuple[list[TagEntry], list[str]]:
    data = probe if probe is not None else _ffprobe_json(path)
    return _extract_tags(data, path, fmt, check_sei=check_sei)


def _should_keep_stream(stream: dict[str, Any], options: CleanOptions) -> bool:
    ctype = stream.get("codec_type")
    disp = stream.get("disposition") or {}
    if ctype == "video":
        return disp.get("attached_pic") != 1
    if ctype == "audio":
        return True
    if ctype == "subtitle":
        return not options.drop_subtitles
    return False


def _output_stream_type_indices(streams: list[dict[str, Any]]) -> list[tuple[int, str, dict[str, Any]]]:
    """Return list of (input_index, output_spec, stream_dict)."""
    counters: dict[str, int] = {}
    out: list[tuple[int, str, dict[str, Any]]] = []
    type_char = {"video": "v", "audio": "a", "subtitle": "s"}
    for st in streams:
        ct = st.get("codec_type", "")
        ch = type_char.get(ct)
        if not ch:
            continue
        pos = counters.get(ch, 0)
        counters[ch] = pos + 1
        out.append((int(st["index"]), f"{ch}:{pos}", st))
    return out


def clean_video(
    src: Path,
    dst: Path,
    fmt: str,
    options: CleanOptions,
    *,
    probe: dict[str, Any] | None = None,
) -> tuple[int, list[str], dict[str, Any]]:
    ffmpeg = _require_tool("ffmpeg")
    src_probe = probe if probe is not None else _ffprobe_json(src)
    streams = src_probe.get("streams") or []
    kept = [st for st in streams if _should_keep_stream(st, options)]
    if not kept:
        raise RuntimeError(f"No playable video/audio streams found in {src.name}")

    warnings: list[str] = []
    cmd: list[str] = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src)]

    for st in kept:
        cmd.extend(["-map", f"0:{st['index']}"])

    cmd.extend(["-c", "copy"])
    cmd.extend(["-map_metadata", "-1", "-map_metadata:s", "-1", "-map_metadata:c", "-1"])

    preserve_chapters = False
    if options.ai_only:
        chapters = src_probe.get("chapters") or []
        if chapters:
            chap_blob = json.dumps(chapters)
            chap_entry = TagEntry(f"{fmt.upper()}:chapters", "chapters", truncate_preview(chap_blob), classify_tag(f"{fmt.upper()}:chapters", "chapters", chap_blob), True)
            if not is_ai_tag(chap_entry):
                preserve_chapters = True
    if not preserve_chapters:
        cmd.extend(["-map_chapters", "-1"])

    cmd.extend(["-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"])
    cmd.extend(["-metadata:g", "encoder=", "-metadata:s", "encoder="])

    mapped = _output_stream_type_indices(kept)
    has_hdr = False
    has_subs = any(st.get("codec_type") == "subtitle" for st in kept)

    for _in_idx, out_spec, st in mapped:
        st_tags = st.get("tags") or {}
        if st.get("codec_type") == "video":
            if st.get("color_transfer") in HDR_TRANSFERS:
                has_hdr = True
            # Preserve legacy rotate tag when displaymatrix side data is absent so phone clips stay upright.
            if "rotate" in st_tags and not _has_display_matrix(st):
                cmd.extend([f"-metadata:s:{out_spec}", f"rotate={st_tags['rotate']}"])
                warnings.append("Preserved legacy stream rotate tag to prevent sideways playback")
            if "language" in st_tags and st_tags["language"] != "und":
                cmd.extend([f"-metadata:s:{out_spec}", f"language={st_tags['language']}"])
        elif st.get("codec_type") in ("audio", "subtitle"):
            if "language" in st_tags and st_tags["language"] != "und":
                cmd.extend([f"-metadata:s:{out_spec}", f"language={st_tags['language']}"])

        if options.ai_only:
            for k, v in st_tags.items():
                if k.lower() in CONTAINER_KEYS or k.lower() == "encoder":
                    continue
                val = str(v)
                entry = TagEntry(f"{fmt.upper()}:stream:{_in_idx}", k, truncate_preview(val), classify_tag(f"{fmt.upper()}:stream", k, val), True)
                if not is_ai_tag(entry):
                    cmd.extend([f"-metadata:s:{out_spec}", f"{k}={val}"])

    if options.ai_only:
        fmt_tags = (src_probe.get("format") or {}).get("tags") or {}
        for k, v in fmt_tags.items():
            if k.lower() in CONTAINER_KEYS or k.lower() == "encoder":
                continue
            val = str(v)
            entry = TagEntry(f"{fmt.upper()}:format", k, truncate_preview(val), classify_tag(f"{fmt.upper()}:format", k, val), True)
            if not is_ai_tag(entry):
                cmd.extend(["-metadata:g", f"{k}={val}"])

    if options.strip_sei:
        applied_sei = False
        for _in_idx, out_spec, st in mapped:
            if st.get("codec_type") != "video":
                continue
            cname = st.get("codec_name", "")
            if cname == "h264":
                cmd.extend([f"-bsf:{out_spec}", "filter_units=remove_types=6"])
                applied_sei = True
            elif cname == "hevc":
                cmd.extend([f"-bsf:{out_spec}", "filter_units=remove_types=39|40"])
                applied_sei = True
        if applied_sei and has_hdr:
            warnings.append("--strip-sei applied on HDR stream; verify HDR10/HLG metadata intact")
        if applied_sei and has_subs:
            warnings.append("--strip-sei applied with subtitle track present; verify closed captions")

    if options.faststart and fmt in ISOBMFF_VIDEO_FORMATS:
        cmd.extend(["-movflags", "+faststart"])

    cmd.append(str(dst))
    proc = _run_cmd(cmd, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed on {src.name}: {proc.stderr.strip()}")

    # Sanity verify output streams & duration; return out_probe so caller skips a second ffprobe.
    out_probe = _ffprobe_json(dst)
    out_streams = out_probe.get("streams") or []
    if not out_streams:
        raise RuntimeError(f"Cleaned output has zero streams: {dst.name}")

    in_dur = (src_probe.get("format") or {}).get("duration")
    out_dur = (out_probe.get("format") or {}).get("duration")
    if in_dur and out_dur:
        diff = abs(float(in_dur) - float(out_dur))
        if diff > 1.0:
            warnings.append(f"Duration changed by {diff:.2f}s ({in_dur}s -> {out_dur}s)")

    dropped_streams = len(streams) - len(kept)
    return dropped_streams, warnings, out_probe
