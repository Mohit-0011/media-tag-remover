"""Integration tests for the local webpage GUI HTTP server."""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

from _tag_remover.pipeline import inspect_file
from _tag_remover.web import create_server


def _make_tagged_png() -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    return b"\x89PNG\r\n\x1a\n" + b"".join([
        chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)),
        chunk(b"tEXt", b"parameters\x00Steps: 20, Sampler: Euler, CFG scale: 7"),
        chunk(b"caBX", b"jumbc2pa-manifest"),
        chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")),
        chunk(b"IEND", b""),
    ])


def _make_tagged_jpeg() -> bytes:
    def seg(marker: int, payload: bytes) -> bytes:
        return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload

    return b"\xff\xd8" + b"".join([
        seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"),
        seg(0xE1, b"Exif\x00\x00II*\x00camera-gps"),
        seg(0xEB, b"JP\x00\x00jumbc2pa"),
        seg(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00"),
        seg(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34",
        b"\xff\xd9",
    ])


class WebGuiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server, self.state = create_server(host="127.0.0.1", port=0, temp_root=self.root / "srv")
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        html = self.opener.open(f"{self.base}/").read().decode("utf-8")
        m = re.search(r'window\.__API_TOKEN__ = "([^"]+)"', html)
        assert m is not None
        self.token = m.group(1)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.state.cleanup()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        hdrs = dict(headers or {})
        if "X-Tag-Remover-Token" not in hdrs:
            hdrs["X-Tag-Remover-Token"] = self.token
        req = urllib.request.Request(f"{self.base}{path}", data=body, headers=hdrs, method=method)
        return self.opener.open(req)

    def _wait_job(self, job_id: str) -> dict:
        deadline = time.time() + 10
        while time.time() < deadline:
            data = json.loads(self._req("GET", f"/api/jobs/{job_id}").read().decode("utf-8"))
            if data["status"] in ("done", "cancelled"):
                return data
            time.sleep(0.05)
        raise AssertionError("Job did not complete in time")

    def test_static_assets_and_csrf_protection(self) -> None:
        css = self.opener.open(f"{self.base}/static/style.css").read()
        js = self.opener.open(f"{self.base}/static/app.js").read()
        self.assertIn(b"--accent", css)
        self.assertIn(b"__API_TOKEN__", js)

        # Path traversal blocked
        with self.assertRaises(urllib.error.HTTPError) as ctx_trav:
            self.opener.open(f"{self.base}/static/../web.py")
        self.assertEqual(ctx_trav.exception.code, 404)

        # Missing token rejected on POST
        req = urllib.request.Request(f"{self.base}/api/items/clear", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx_csrf:
            self.opener.open(req)
        self.assertEqual(ctx_csrf.exception.code, 403)

    def test_upload_batch_inspect_range_preview_clean_and_zip(self) -> None:
        png_bytes = _make_tagged_png()
        jpg_bytes = _make_tagged_jpeg()

        u1 = json.loads(
            self._req(
                "POST",
                f"/api/upload?filename={urllib.parse.quote('ai art.png')}",
                body=png_bytes,
                headers={"Content-Type": "application/octet-stream"},
            ).read().decode("utf-8")
        )["item"]
        u2 = json.loads(
            self._req(
                "POST",
                f"/api/upload?filename={urllib.parse.quote('shot.jpg')}",
                body=jpg_bytes,
                headers={"Content-Type": "application/octet-stream"},
            ).read().decode("utf-8")
        )["item"]

        self.assertGreaterEqual(u1["ai_count"], 2)
        self.assertGreaterEqual(u2["ai_count"], 1)

        # Range request on preview returns 206 Partial Content with sandbox + nosniff headers
        req_range = urllib.request.Request(f"{self.base}{u1['preview_url']}", headers={"Range": "bytes=0-7"})
        with self.opener.open(req_range) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.headers.get("Content-Security-Policy"), "sandbox")
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.read(), b"\x89PNG\r\n\x1a\n")

        # Out-of-bounds Range returns 416 (no silent clamp to last byte)
        req_oob = urllib.request.Request(f"{self.base}{u1['preview_url']}", headers={"Range": "bytes=999999-"})
        with self.assertRaises(urllib.error.HTTPError) as ctx_oob:
            self.opener.open(req_oob)
        self.assertEqual(ctx_oob.exception.code, 416)
        ctx_oob.exception.close()

        # DNS-rebinding Host header blocked
        req_host = urllib.request.Request(f"{self.base}/", headers={"Host": "evil.example:8765"})
        with self.assertRaises(urllib.error.HTTPError) as ctx_host:
            self.opener.open(req_host)
        self.assertEqual(ctx_host.exception.code, 403)
        ctx_host.exception.close()

        # Malformed /api/clean payload returns 400 JSON instead of crashing handler
        with self.assertRaises(urllib.error.HTTPError) as ctx_bad_ids:
            self._req("POST", "/api/clean", body=json.dumps({"item_ids": "not-a-list"}).encode("utf-8"))
        self.assertEqual(ctx_bad_ids.exception.code, 400)
        ctx_bad_ids.exception.close()

        with self.assertRaises(urllib.error.HTTPError) as ctx_bad_jobs:
            self._req("POST", "/api/clean", body=json.dumps({"item_ids": [u1["id"]], "jobs": "abc"}).encode("utf-8"))
        self.assertEqual(ctx_bad_jobs.exception.code, 400)
        ctx_bad_jobs.exception.close()

        # Clean batch
        job = json.loads(
            self._req(
                "POST",
                "/api/clean",
                body=json.dumps({"item_ids": [u1["id"], u2["id"]], "jobs": 2}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ).read().decode("utf-8")
        )
        done = self._wait_job(job["job_id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["counts"].get("cleaned"), 2)
        self.assertIsNotNone(done["zip_url"])

        # Single cleaned download has _cleaned suffix and zero remaining tags
        dl_url = done["files"][0]["report"]["download_url"]
        with self._req("GET", dl_url) as dl_resp:
            self.assertIn("ai%20art_cleaned.png", dl_resp.headers.get("Content-Disposition", ""))
            cleaned_png = self.root / "dl.png"
            cleaned_png.write_bytes(dl_resp.read())
        self.assertEqual(inspect_file(cleaned_png).before_tags, [])

        # ZIP contains both cleaned files with _cleaned suffix (call twice to exercise cached zip reuse)
        zip_bytes = self._req("GET", done["zip_url"]).read()
        zip_bytes_2 = self._req("GET", done["zip_url"]).read()
        self.assertEqual(zip_bytes, zip_bytes_2)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["ai art_cleaned.png", "shot_cleaned.jpg"])
            self.assertNotIn(b"caBX", zf.read("ai art_cleaned.png"))
            self.assertNotIn(b"jumbc2pa", zf.read("shot_cleaned.jpg"))

        # Clear purges staged uploads and outputs
        self._req("POST", "/api/items/clear", body=b"{}")
        self.assertEqual(list(self.state.uploads_dir.iterdir()), [])
        self.assertEqual(list(self.state.outputs_dir.iterdir()), [])

    def test_local_folder_batch_leaves_originals_untouched(self) -> None:
        media_dir = self.root / "media"
        media_dir.mkdir()
        p1 = media_dir / "one.png"
        p1.write_bytes(_make_tagged_png())
        orig_sha = hashlib.sha256(p1.read_bytes()).hexdigest()

        scan = json.loads(
            self._req(
                "POST",
                "/api/scan-local",
                body=json.dumps({"path": str(media_dir), "recursive": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ).read().decode("utf-8")
        )
        self.assertEqual(scan["count"], 1)
        iid = scan["items"][0]["id"]

        job = json.loads(
            self._req(
                "POST",
                "/api/clean",
                body=json.dumps({"item_ids": [iid], "recursive": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ).read().decode("utf-8")
        )
        done = self._wait_job(job["job_id"])
        self.assertEqual(done["status"], "done")
        out_path = media_dir / "_cleaned" / "one_cleaned.png"
        self.assertTrue(out_path.exists())
        self.assertEqual(inspect_file(out_path).before_tags, [])
        self.assertEqual(hashlib.sha256(p1.read_bytes()).hexdigest(), orig_sha)

    def test_duplicate_upload_names_match_zip_without_chaining(self) -> None:
        ids = []
        for _ in range(3):
            item = json.loads(
                self._req(
                    "POST",
                    f"/api/upload?filename={urllib.parse.quote('img.png')}",
                    body=_make_tagged_png(),
                    headers={"Content-Type": "application/octet-stream"},
                ).read().decode("utf-8")
            )["item"]
            ids.append(item["id"])

        job = json.loads(
            self._req(
                "POST",
                "/api/clean",
                body=json.dumps({"item_ids": ids, "jobs": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ).read().decode("utf-8")
        )
        done = self._wait_job(job["job_id"])
        disk_names = sorted(Path(f["report"]["output_path"]).name for f in done["files"])
        self.assertEqual(disk_names, ["img_cleaned.png", "img_cleaned_1.png", "img_cleaned_2.png"])
        with zipfile.ZipFile(io.BytesIO(self._req("GET", done["zip_url"]).read())) as zf:
            self.assertEqual(sorted(zf.namelist()), disk_names)


if __name__ == "__main__":
    unittest.main()
