"""End-to-end CLI tests covering batch, recursive, dry-run, check codes, magic bytes, and ExifTool fallback."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from _tag_remover import cli


def _minimal_png_with_ai() -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    return b"\x89PNG\r\n\x1a\n" + b"".join([
        chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)),
        chunk(b"tEXt", b"parameters\x00Steps: 10, Sampler: Euler, CFG scale: 7"),
        chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")),
        chunk(b"IEND", b""),
    ])


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_magic_byte_mismatch_detected_as_png(self) -> None:
        sneaky = self.root / "renamed.jpg"
        sneaky.write_bytes(_minimal_png_with_ai())
        report_path = self.root / "inspect.json"
        rc = cli.main(["inspect", str(sneaky), "--report", str(report_path)])
        self.assertEqual(rc, 0)
        data = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(data["files"][0]["detected_format"], "png")

    def test_recursive_clean_dry_run_and_skip_cleaned_dir(self) -> None:
        sub = self.root / "sub"
        sub.mkdir()
        (sub / "img.png").write_bytes(_minimal_png_with_ai())

        rc_dry = cli.main(["clean", str(self.root), "-r", "--dry-run"])
        self.assertEqual(rc_dry, 0)
        self.assertFalse((self.root / "_cleaned").exists())

        rc_check_dirty = cli.main(["check", str(self.root), "-r"])
        self.assertEqual(rc_check_dirty, 1)

        out_reports = tempfile.TemporaryDirectory()
        self.addCleanup(out_reports.cleanup)
        report_path = Path(out_reports.name) / "rep.json"
        rc_clean = cli.main(["clean", str(self.root), "-r", "--report", str(report_path)])
        self.assertEqual(rc_clean, 0)
        cleaned_file = self.root / "_cleaned" / "sub" / "img_cleaned.png"
        self.assertTrue(cleaned_file.exists())

        rc_check_clean = cli.main(["check", str(cleaned_file)])
        self.assertEqual(rc_check_clean, 0)

        # Running recursive clean again must ignore _cleaned/ so no nested _cleaned/_cleaned appears.
        rep2 = Path(out_reports.name) / "rep2.json"
        cli.main(["clean", str(self.root), "-r", "--report", str(rep2)])
        data2 = json.loads(rep2.read_text(encoding="utf-8"))
        self.assertEqual(data2["total"], 1)
        self.assertFalse((self.root / "_cleaned" / "_cleaned").exists())

    def test_cleaned_filename_skips_double_suffix_and_avoids_collision(self) -> None:
        from _tag_remover.pipeline import cleaned_filename, resolve_output_path

        self.assertEqual(cleaned_filename("photo.png"), "photo_cleaned.png")
        self.assertEqual(cleaned_filename("photo_cleaned.png"), "photo_cleaned.png")
        self.assertEqual(cleaned_filename("PHOTO_CLEANED.JPG"), "PHOTO_CLEANED.JPG")

        out_dir = self.root / "out"
        used: set[Path] = set()
        d1 = resolve_output_path(self.root / "photo.png", self.root, out_dir, used)
        d2 = resolve_output_path(self.root / "photo_cleaned.png", self.root, out_dir, used)
        self.assertEqual(d1.name, "photo_cleaned.png")
        self.assertEqual(d2.name, "photo_cleaned_1.png")

    def test_heic_without_exiftool_reports_needs_exiftool(self) -> None:
        fake_heic = self.root / "photo.heic"
        ftyp = struct.pack(">I4s", 20, b"ftyp") + b"heic\x00\x00\x00\x00heic"
        fake_heic.write_bytes(ftyp)
        report_path = self.root / "heic.json"
        with mock.patch("_tag_remover.backends.exiftool.shutil.which", return_value=None):
            rc = cli.main(["clean", str(fake_heic), "--report", str(report_path)])
        self.assertEqual(rc, 0)
        data = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(data["files"][0]["status"], "needs_exiftool")
        self.assertIn("winget install OliverBetz.ExifTool", data["files"][0]["error"])


if __name__ == "__main__":
    unittest.main()
