"""Unit tests for streaming ISOBMFF box inspector."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from _tag_remover.ai_signatures import C2PA_UUID, XMP_UUID
from _tag_remover.backends.isobmff import inspect_isobmff


def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _large_box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4sQ", 1, btype, 16 + len(payload)) + payload


class IsobmffTest(unittest.TestCase):
    def test_detects_c2pa_xmp_uuid_jumb_meta_iinf_and_skips_mdat(self) -> None:
        ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
        c2pa_box = _box(b"uuid", C2PA_UUID + b"jumb-c2pa-claim")
        xmp_box = _box(b"uuid", XMP_UUID + b"<xmp>trainedAlgorithmicMedia</xmp>")
        jumb_box = _large_box(b"jumb", b"c2pa-large-manifest")
        # FullBox meta -> iinf with Exif + mime XMP items
        infe_exif = _box(b"infe", struct.pack(">BBBBB", 2, 0, 0, 0, 0) + b"\x01\x00\x00Exif\x00")
        infe_xmp = _box(b"infe", struct.pack(">BBBBB", 2, 0, 0, 0, 0) + b"\x02\x00\x00mime\x00application/rdf+xml\x00")
        iinf = _box(b"iinf", struct.pack(">BBBBH", 0, 0, 0, 0, 2) + infe_exif + infe_xmp)
        meta = _box(b"meta", b"\x00\x00\x00\x00" + iinf)
        moov = _box(b"moov", _box(b"udta", _box(b"XMP_", b"<xmp>hello</xmp>")) + meta)
        # mdat contains fake "uuid" bytes that must be skipped.
        mdat = _box(b"mdat", _box(b"uuid", C2PA_UUID + b"fake-inside-mdat"))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.mp4"
            p.write_bytes(ftyp + c2pa_box + xmp_box + jumb_box + moov + mdat)
            tags, _warnings = inspect_isobmff(p)

        keys = {(t.location, t.category) for t in tags}
        self.assertTrue(any(cat == "c2pa" and "uuid" in loc for loc, cat in keys))
        self.assertTrue(any(cat == "c2pa" and (loc == "ISOBMFF:jumb" or loc.endswith("/jumb")) for loc, cat in keys))
        self.assertTrue(any(cat == "ai" and "uuid" in loc for loc, cat in keys))
        self.assertTrue(any(cat == "xmp" and loc.endswith("/XMP_") for loc, cat in keys))
        self.assertTrue(any(t.key == "ExifItem" for t in tags))
        self.assertTrue(any(t.key == "XMPItem" for t in tags))
        # Ensure mdat fake payload was not reported.
        self.assertFalse(any("fake-inside-mdat" in t.value_preview for t in tags))


if __name__ == "__main__":
    unittest.main()
