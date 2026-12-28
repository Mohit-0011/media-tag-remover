# media-tag-remover

Zero-dependency Python 3.15 CLI and local webpage GUI to inspect, losslessly strip, and verify removal of hidden metadata and AI provenance tags (EXIF, XMP, IPTC, C2PA/JUMBF, AI prompt chunks, GPS, timestamps, encoder strings, and optional H.264/HEVC SEI) from images and videos.

Originals are never overwritten — cleaned copies are always written to a separate output folder (default `_cleaned/`).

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

## Usage

### Local Webpage GUI

```powershell
python -m _tag_remover gui
# Or double-click _tag_remover\start_gui.bat
```

Opens `http://127.0.0.1:8765/` with:
- Drag-and-drop batch upload (files or folders) + fast local folder path mode
- Live processing progress bar, cancel button, and parallel workers (`1`–`4`)
- Original vs. Cleaned preview toggle (with HTTP `Range` streaming for video seeking)
- Before / Removed / Remaining tag inspector with category badges and search/filters
- Single-file download, ZIP download (upload mode), and JSON report export

### CLI

```powershell
# Inspect single file or recursive directory
python -m _tag_remover inspect "path\to\media" -r

# Clean copy to default _cleaned\ subfolder (originals untouched)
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
