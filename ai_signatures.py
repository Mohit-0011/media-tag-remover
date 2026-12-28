"""AI provenance, C2PA/JUMBF, and metadata tag classification rules."""

from __future__ import annotations

import re

from .models import TagEntry

C2PA_UUID = bytes.fromhex("d8fec3d61b0e483c92975828877ec481")
XMP_UUID = bytes.fromhex("be7acfcb97a942e89c71999491e3afac")

C2PA_MARKERS = (
    "c2pa",
    "jumbf",
    "jumb",
    "cabx",
    "content credentials",
    "urn:c2pa",
    "claim_generator",
    "manifest.store",
)

AI_KEYS = frozenset({
    "parameters",
    "prompt",
    "workflow",
    "negative_prompt",
    "negative prompt",
    "dream",
    "sd-metadata",
    "sui_image_params",
    "invokeai_metadata",
    "novelai",
    "a1111",
    "comfyui",
    "generation_data",
    "ai_metadata",
})

AI_VALUE_RE = re.compile(
    r"\b("
    r"digitalsourcetype|"
    r"trainedalgorithmicmedia|"
    r"compositewithtrainedalgorithmicmedia|"
    r"algorithmicmedia|"
    r"openai|sora|dall[- ]?e|midjourney|stable\s*diffusion|comfyui|automatic1111|a1111|"
    r"flux\.?\d*|firefly|imagen|gemini|veo|synthid|kling|runway|pika|luma|hailuo|"
    r"wan\s*2|heygen|synthesia|ideogram|leonardo\.?ai|adobe\s+generative|"
    r"ai[- ]generated|generated\s+(?:with|by)\s+ai|ai\s+model|claim_generator|"
    r"steps:\s*\d+.*sampler:|cfg\s*scale:"
    r")\b",
    re.IGNORECASE,
)

# Extra loose substring markers that appear in XMP/JSON without clean word boundaries.
AI_SUBSTRINGS = (
    "trainedalgorithmicmedia",
    "compositewithtrainedalgorithmicmedia",
    "digitalsourcetype",
    "comfyui",
    "sd-metadata",
    "invokeai_metadata",
    "sui_image_params",
    "c2pa",
    "urn:c2pa",
    "contentcredentials",
)

ENCODER_KEYS = frozenset({
    "encoder",
    "encoded_by",
    "encoding_tool",
    "writing_library",
    "writing_application",
    "software",
    "tool",
    "lavf",
    "muxingapp",
    "writingapp",
    "compressorname",
})

GPS_RE = re.compile(r"gps|latitude|longitude|altitude|location|iso6709", re.IGNORECASE)
CONTAINER_KEYS = frozenset({
    "major_brand",
    "minor_version",
    "compatible_brands",
    "handler_name",
    "language",
    "vendor_id",
})


def classify_tag(location: str, key: str, value: str) -> str:
    """Classify a tag/chunk/box into a stable reporting category."""
    loc_l = location.lower()
    key_l = key.lower()
    val_l = value.lower()
    combined = f"{loc_l} {key_l} {val_l}"

    if any(m in loc_l or m in key_l for m in ("app11", "cabx", "jumb", "c2pa")):
        return "c2pa"
    if any(m in val_l for m in ("c2pa", "urn:c2pa", "claim_generator", "content credentials", "contentcredentials")):
        return "c2pa"

    if key_l in AI_KEYS or any(s in combined for s in AI_SUBSTRINGS):
        return "ai"
    if AI_VALUE_RE.search(value) or AI_VALUE_RE.search(key):
        return "ai"

    if key_l in ("icc_profile", "iccp", "srgb", "gama", "chrm", "cicp", "mdcv", "clli", "intercolorprofile"):
        return "color"
    if GPS_RE.search(key_l) or "gps" in loc_l:
        return "gps"
    if "xmp" in loc_l or "xmp" in key_l or "rdf" in key_l:
        return "xmp"
    if "iptc" in loc_l or "app13" in loc_l or "photoshop" in key_l:
        return "iptc"
    if "exif" in loc_l or "app1" in loc_l:
        return "exif"
    if key_l in ENCODER_KEYS or "sei" in loc_l:
        return "encoder"
    if key_l in CONTAINER_KEYS:
        return "container"
    return "other"


def is_ai_tag(entry: TagEntry) -> bool:
    """Return True when entry carries AI generation or C2PA provenance metadata."""
    return entry.category in ("ai", "c2pa")


def is_ai_payload(key: str, raw: bytes | str) -> bool:
    """Check raw chunk/segment payload (before truncation) for AI/C2PA signatures."""
    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else raw
    if key.lower() in AI_KEYS:
        return True
    low = f"{key}\n{text}".lower()
    if any(m in low for m in C2PA_MARKERS) or any(s in low for s in AI_SUBSTRINGS):
        return True
    return bool(AI_VALUE_RE.search(text))
