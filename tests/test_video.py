"""Integration tests for FFmpeg lossless video tag stripping."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from _tag_remover.models import CleanOptions
from _tag_remover.pipeline import clean_file, inspect_file


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class VideoBackendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_video(self, name: str, extra_args: list[str] | None = None) -> Path:
        out = self.root / name
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=1:r=25",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-metadata", "title=My Keep Title",
            "-metadata", "artist=John Doe",
            "-metadata", "comment=Generated with Sora AI",
            "-metadata", "creation_time=2025-01-01T12:00:00Z",
        ]
        if extra_args:
            cmd.extend(extra_args)
        cmd.append(str(out))
        subprocess.run(cmd, check=True)
        return out

    def _make_cover(self) -> Path:
        cover = self.root / "cover.png"
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1",
            "-frames:v", "1", str(cover),
        ], check=True)
        return cover

    def test_mp4_strip_all_chapters_and_attached_pic(self) -> None:
        cover = self._make_cover()
        meta_file = self.root / "chapters.txt"
        meta_file.write_text(
            ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Intro\n",
            encoding="utf-8",
        )
        src = self.root / "tagged.mp4"
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=green:s=160x120:d=1:r=25",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-i", str(cover),
            "-i", str(meta_file),
            "-map", "0:v", "-map", "1:a", "-map", "2:v", "-map_metadata", "3", "-map_chapters", "3",
            "-c:v:0", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-c:v:1", "png", "-disposition:v:1", "attached_pic",
            "-metadata", "title=Secret Clip",
            "-metadata", "artist=Alice",
            "-metadata", "comment=Generated with Kling",
            str(src),
        ], check=True)
        orig_sha = hashlib.sha256(src.read_bytes()).hexdigest()

        before = inspect_file(src)
        before_keys = {t.key for t in before.before_tags}
        self.assertIn("title", before_keys)
        self.assertIn("attached_pic", before_keys)
        self.assertIn("chapters", before_keys)

        dst = self.root / "clean.mp4"
        rep = clean_file(src, dst, CleanOptions())
        self.assertEqual(rep.status, "cleaned")
        self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), orig_sha)

        rem_removable = [
            t for t in rep.remaining_tags if t.removable and not t.location.startswith("SEI:")
        ]
        self.assertEqual(rem_removable, [], f"Unexpected remaining tags: {rem_removable}")

    def test_mp4_ai_only_keeps_non_ai_title_removes_sora_comment(self) -> None:
        src = self._make_video("ai_test.mp4")
        dst = self.root / "ai_clean.mp4"
        rep = clean_file(src, dst, CleanOptions(ai_only=True))
        self.assertEqual(rep.status, "cleaned")
        rem_by_key = {t.key: t.value_preview for t in rep.remaining_tags}
        self.assertEqual(rem_by_key.get("title"), "My Keep Title")
        self.assertNotIn("comment", rem_by_key)

    def test_strip_sei_flag_removes_h264_sei_payload(self) -> None:
        src = self._make_video("sei_test.mp4")
        before = inspect_file(src)
        self.assertTrue(any(t.location.startswith("SEI:") for t in before.before_tags))

        dst = self.root / "sei_clean.mp4"
        rep = clean_file(src, dst, CleanOptions(strip_sei=True))
        self.assertEqual(rep.status, "cleaned")
        self.assertFalse(any(t.location.startswith("SEI:") for t in rep.remaining_tags))

    def test_mkv_and_webm_roundtrip(self) -> None:
        mkv = self._make_video("clip.mkv")
        rep_mkv = clean_file(mkv, self.root / "clean.mkv", CleanOptions())
        self.assertEqual(rep_mkv.status, "cleaned")
        rem_mkv = [t for t in rep_mkv.remaining_tags if t.removable and not t.location.startswith("SEI:")]
        self.assertEqual(rem_mkv, [], f"Unexpected MKV tags: {rem_mkv}")

        webm = self.root / "clip.webm"
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1:r=25",
            "-c:v", "libvpx-vp9", "-deadline", "realtime",
            "-metadata", "title=WebM Test",
            str(webm),
        ], check=True)
        rep_webm = clean_file(webm, self.root / "clean.webm", CleanOptions())
        self.assertEqual(rep_webm.status, "cleaned")
        rem_webm = [t for t in rep_webm.remaining_tags if t.removable]
        self.assertEqual(rem_webm, [], f"Unexpected WebM tags: {rem_webm}")


if __name__ == "__main__":
    unittest.main()
