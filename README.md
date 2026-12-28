# media-tag-remover

Zero-dependency Python 3.15 CLI and local webpage GUI to inspect, losslessly strip, and verify removal of hidden metadata and AI provenance tags (EXIF, XMP, IPTC, C2PA/JUMBF, AI prompt chunks, GPS, timestamps, encoder strings, and optional H.264/HEVC SEI) from images and videos.

Originals are never overwritten — cleaned copies are always written to a separate output folder (default `_cleaned/`) with a `_cleaned` filename suffix (e.g. `photo.png` → `photo_cleaned.png`, `clip.mp4` → `clip_cleaned.mp4`).

## Requirements

- Python 3.10+ (tested on Python 3.15.3) — no third-party pip packages required
- `ffmpeg` and `ffprobe` on `PATH` for video containers
- Optional: `exiftool` (`winget install OliverBetz.ExifTool`) for HEIC, HEIF, AVIF, JXL, BigTIFF, and RAW cleaning

## Supported Formats

- **Built-in lossless (no extra install):** JPEG, PNG/APNG, WebP (static & animated), GIF, classic TIFF, SVG, BMP, plus FFmpeg video containers (MP4, M4V, MOV, MKV, WebM, AVI, FLV, TS/MTS/M2TS, WMV, OGV, 3GP/3G2)
- **Native inspect + optional ExifTool clean:** HEIC, HEIF, AVIF, JXL, BigTIFF, RAW/DNG/PSD

> Note: This tool removes hidden file/container metadata only. It does not remove visible watermarks/logos or invisible pixel/audio forensic watermarks (such as SynthID).

## Setup

Clone into a folder named `_tag_remover` so `python -m _tag_remover` resolves directly from its parent directory:

```powershell
git clone https://github.com/Mohit-0011/media-tag-remover.git _tag_remover
```

## Features

### Local Webpage GUI (`http://127.0.0.1:8765/`)

- **Minimal calm default view:** clean drag-and-drop canvas, slim batch queue, and one floating bottom action dock (`Clean N` → live progress bar, `Cancel`, `Download ZIP`, `Report`)
- **Fluid draggable `Settings` drawer:** frosted translucent right-side sheet (`backdrop-filter`) with Pointer Events 1:1 drag-to-dismiss, rubber-banding, momentum projection, interruptible JS spring solver, and `prefers-reduced-motion` support
- **Separate inline file details:** clicking any file expands a minimal summary directly beneath it (thumbnail for images, status, size before→after, tag/AI/removed counts, warnings, `Download`) with a **`Full details ▼`** dropdown for Original/Cleaned preview and the Before/Removed/Remaining tag table
- **Individual & batch downloads:** one-click `Download` button on every cleaned row (both upload and local-folder modes), plus `Download ZIP` for upload batches — all files carry the `_cleaned` suffix
- **Batch upload & local folder mode:** drag/drop files or folders (chunked binary upload up to 2 GiB), or scan any local directory directly without uploading (parallelized inspection + 1–4 cleaning workers)
- **Security & speed:** loopback-only `Host` check, per-session CSRF token, `Content-Security-Policy: sandbox` + `nosniff` on previews, atomic temp-file writes, cached locked ZIPs, and single-pass video probing (`ffprobe`/`trace_headers` reuse)

### CLI

- **Zero-reencode lossless stripping** for images and videos (`-c copy -fflags +bitexact`)
- **AI-only mode (`--ai-only`)** removing C2PA/JUMBF, prompt chunks, and AI provenance markers while keeping non-AI tags
- **Color profile & orientation preserved by default** (`--strip-color-profile` to strip ICC/HDR chunks too)
- **SEI bitstream detection & opt-in removal** (`--strip-sei` for H.264/HEVC `user_data_unregistered` payloads)
- **Clean verification** via `check` subcommand (exit `0` clean, `1` removable tags remain, `2` error)
- **`_cleaned` output suffix** on all cleaned filenames (skips double-suffixing when input already ends in `_cleaned`)

## Usage

### Launch GUI

```powershell
python -m _tag_remover gui
# Or double-click _tag_remover\start_gui.bat
```

### CLI Commands

```powershell
# Inspect single file or recursive directory
python -m _tag_remover inspect "path\to\media" -r

# Clean copies to default _cleaned\ subfolder (originals untouched, *_cleaned.* names)
python -m _tag_remover clean "path\to\media" -r --jobs 3

# Remove only AI/C2PA provenance tags and save JSON report outside scanned dir
python -m _tag_remover clean "path\to\media" -o "path\to\clean_out" --ai-only --report "path\to\report.json"

# Strip ICC color profiles and H.264/HEVC SEI payloads too (check HDR/captions first)
python -m _tag_remover clean "video.mp4" --strip-color-profile --strip-sei

# Check cleanliness (exit 0 = clean, 1 = removable tags found, 2 = error)
python -m _tag_remover check "path\to\clean_out" -r
```

## Tests

From the parent folder containing `_tag_remover/`:

```powershell
python -m unittest discover -s _tag_remover/tests -v
```
