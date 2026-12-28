# Media Tag Remover

Inspect image and video metadata before sharing files. The local app writes cleaned copies to a separate folder so you can compare the results with the originals.

[Try the browser demo](https://mohit-0011.github.io/media-tag-remover/) · [Local setup](#local-setup) · [Usage](#usage)

![Browser demo showing four tags on the built-in sample PNG, including two AI tags](https://github.com/user-attachments/assets/b9b07f9e-7977-4353-84fe-b38954a23db7)

## Try it without installing anything

1. Choose **Try Sample AI Image** in the browser demo.
2. Expand **Full details**. The sample has four tags, including two AI-related entries.
3. Choose **Clean 1** and compare **Before**, **Removed** and **Remaining**. The browser demo inspects video containers. Use the local app to clean videos.

## Local setup

Use Python 3.10 or later. The Python package uses the standard library. Install FFmpeg and make `ffmpeg` and `ffprobe` available on your PATH for video. Some additional image formats require ExifTool.

```sh
git clone https://github.com/Mohit-0011/media-tag-remover.git _tag_remover
python -m _tag_remover gui
```

Run the commands from the **parent directory** of `_tag_remover`. The folder name matters because Python imports it as a package. Open [the local interface](http://127.0.0.1:8765/) or use `python -m _tag_remover gui --port 8766` if the default port is busy.

## Usage

Put a few test files in a folder called `media`. Inspect them, preview the changes and then write copies to `cleaned`.

```sh
python -m _tag_remover inspect media -r
python -m _tag_remover clean media -r --dry-run
python -m _tag_remover clean media -r -o cleaned --report report.json
python -m _tag_remover check cleaned -r
```

`check` returns `0` when no matching tags are found, `1` when removable tags remain and `2` on error. Review files before sharing. A clean report only covers metadata the selected checks recognize.

| Format or task | Support |
| --- | --- |
| JPEG, PNG, WebP, GIF, classic TIFF, SVG and BMP | Built-in image handling |
| HEIC, HEIF, AVIF, JXL, BigTIFF and RAW | Inspection with optional ExifTool cleaning |
| Video containers such as MP4, MOV, MKV and WebM | FFmpeg and ffprobe |
| Batch processing | `--jobs 3` for parallel workers and `--report` for JSON output |

The tool works on file metadata. Visible watermarks and information embedded in pixels or audio can remain. Removing color profiles or video SEI data can affect color, HDR or captions.

## Tests

```sh
python -m unittest discover -s _tag_remover/tests -v
```
