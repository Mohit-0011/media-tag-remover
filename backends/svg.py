"""Pure-Python SVG XML metadata inspector and cleaner."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from ..ai_signatures import classify_tag, is_ai_payload, is_ai_tag
from ..models import CleanOptions, TagEntry, truncate_preview

EDITOR_NS_PREFIXES = (
    "http://www.inkscape.org/",
    "http://sodipodi.sourceforge.net/",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "http://creativecommons.org/ns#",
    "http://purl.org/dc/",
    "http://ns.adobe.com/",
    "http://www.adobe.com/",
)

METADATA_LOCAL_NAMES = frozenset({"metadata", "rdf"})
COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL)


def _split_qname(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _is_editor_ns(ns: str) -> bool:
    low = ns.lower()
    return any(low.startswith(p) for p in EDITOR_NS_PREFIXES)


def _register_namespaces(text: str) -> None:
    for m in re.finditer(r'xmlns(?::([A-Za-z0-9_.-]+))?\s*=\s*["\']([^"\']+)["\']', text):
        prefix = m.group(1) or ""
        uri = m.group(2)
        if not _is_editor_ns(uri):
            ET.register_namespace(prefix, uri)


def inspect_svg(path: Path) -> tuple[list[TagEntry], list[str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    tags: list[TagEntry] = []

    for m in COMMENT_RE.finditer(text):
        body = m.group(1).strip()
        tags.append(TagEntry("SVG:Comment", "comment", truncate_preview(body), classify_tag("SVG:Comment", "comment", body), True))

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid SVG XML: {exc}") from exc

    for elem in root.iter():
        ns, local = _split_qname(elem.tag)
        if local.lower() in METADATA_LOCAL_NAMES or _is_editor_ns(ns):
            blob = ET.tostring(elem, encoding="unicode")
            tags.append(TagEntry("SVG:Element", local, truncate_preview(blob), classify_tag("SVG:Element", local, blob), True))
            continue
        for attr, val in elem.attrib.items():
            ans, alocal = _split_qname(attr)
            if _is_editor_ns(ans):
                tags.append(
                    TagEntry("SVG:Attr", f"{local}@{alocal}", truncate_preview(val), classify_tag("SVG:Attr", alocal, val), True)
                )

    return tags, []


def _prune(elem: ET.Element, options: CleanOptions) -> int:
    removed = 0
    for attr in list(elem.attrib):
        ans, alocal = _split_qname(attr)
        if _is_editor_ns(ans):
            val = elem.attrib[attr]
            entry = TagEntry("SVG:Attr", alocal, truncate_preview(val), classify_tag("SVG:Attr", alocal, val), True)
            if not options.ai_only or is_ai_tag(entry) or is_ai_payload(alocal, val):
                del elem.attrib[attr]
                removed += 1

    for child in list(elem):
        if child.tag is ET.Comment:
            body = child.text or ""
            if not options.ai_only or is_ai_payload("comment", body):
                elem.remove(child)
                removed += 1
            continue
        if not isinstance(child.tag, str):
            continue
        ns, local = _split_qname(child.tag)
        if local.lower() in METADATA_LOCAL_NAMES or _is_editor_ns(ns):
            blob = ET.tostring(child, encoding="unicode")
            entry = TagEntry("SVG:Element", local, truncate_preview(blob), classify_tag("SVG:Element", local, blob), True)
            if not options.ai_only or is_ai_tag(entry) or is_ai_payload(local, blob):
                elem.remove(child)
                removed += 1
                continue
        removed += _prune(child, options)
    return removed


def clean_svg(src: Path, dst: Path, options: CleanOptions) -> tuple[int, list[str]]:
    text = src.read_text(encoding="utf-8", errors="replace")
    _register_namespaces(text)

    # Keep comments in tree during parse so --ai-only can selectively preserve non-AI comments.
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    try:
        root = ET.fromstring(text, parser=parser)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid SVG XML: {exc}") from exc

    removed = _prune(root, options)
    xml_out = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    dst.write_bytes(xml_out)
    return removed, []
