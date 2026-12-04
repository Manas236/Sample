"""
brandlogo.py — the CLIENT-BRANDING logo upload (4 December 2026) — a LEAF
=========================================================================
Validates and encodes the logo for /settings/branding (settings.py). Kept out
of `logo.py`, whose contract is the standard library and Pillow only: SVG
needs an XML parser, and the one this app trusts with an upload is
`defusedxml` (already pinned for workbooks).

Imports: `logo` (for its raster pipeline), the standard library, defusedxml
inside the functions. Nothing else from the app — tests/test_import_directions.py.
"""

import base64
import re

import logo as LG
# The "Use client branding" switch carries its own logo, separate from the
# company logo above, so turning it off leaves the configured one untouched.
#
# Rules, stricter than the company logo on purpose (it is uploaded in a hurry,
# before a demo):
#   * PNG, JPEG, WebP or SVG; at most 2 MB.
#   * The EXTENSION and the CONTENT must agree — a PNG renamed .svg, or a
#     script renamed .png, is refused. The content is what decides; the
#     extension only has to not contradict it.
#   * Rasters go through logo.encode(): decoded, re-encoded to PNG, metadata
#     stripped — exactly like the company logo.
#   * SVG cannot be re-rasterised here (no SVG renderer is a dependency), so it
#     is PARSED with defusedxml (no DTD, no entities) and REFUSED if it holds
#     anything that can run or fetch: <script>, <foreignObject>, event-handler
#     attributes (on*), animation elements, javascript: anywhere, or a link
#     (href / xlink:href / url()) to anything but a fragment in the same file
#     or an inline raster data URI. What passes is RE-SERIALISED from the
#     parse tree (comments, processing instructions and the DOCTYPE are gone)
#     and stored as a base64 data URI. It is only ever drawn through <img>,
#     where a browser runs no script anyway — the refusal is the second wall.

CLIENT_MAX_BYTES = 2 * 1024 * 1024
CLIENT_ALLOWED_LABEL = "PNG, JPEG, WebP or SVG"
SVG_PREFIX = "data:image/svg+xml;base64,"
_EXT_FAMILY = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP", "svg": "SVG"}

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_SVG_BANNED_TAGS = {"script", "foreignobject", "iframe", "embed", "object", "audio",
                    "video", "animate", "animatemotion", "animatetransform", "set",
                    "handler", "listener", "discard"}
_SAFE_DATA_HREF = ("data:image/png;base64,", "data:image/jpeg;base64,",
                   "data:image/jpg;base64,", "data:image/webp;base64,")


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def _url_refs(text: str) -> list:
    return re.findall(r"url\(\s*['\"]?\s*([^'\")\s]*)", text or "", flags=re.I)


def _unsafe_ref(value: str) -> bool:
    v = "".join((value or "").split()).lower()
    if not v or v.startswith("#"):
        return False
    return not v.startswith(_SAFE_DATA_HREF)


def svg_problem(raw: bytes) -> str:
    """'' when `raw` is an SVG this app will draw; otherwise why it is refused."""
    try:
        from defusedxml import ElementTree as DET
        from defusedxml import DefusedXmlException
    except ImportError:
        return "SVG upload is not available on this server (defusedxml is missing)."
    try:
        root = DET.fromstring(raw, forbid_dtd=True, forbid_entities=True,
                              forbid_external=True)
    except DefusedXmlException:
        return "That SVG declares a DTD or entities, which are not allowed."
    except Exception:
        return "That SVG could not be read as XML."
    if root.tag != f"{{{_SVG_NS}}}svg":
        return "That file is not an SVG image (its root element is not <svg>)."
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        tag = _local(el.tag)
        if tag in _SVG_BANNED_TAGS:
            shown = el.tag.rsplit("}", 1)[-1]
            return f"That SVG contains a <{shown}> element, which is not allowed in a logo."
        if tag == "style":
            css = (el.text or "").lower()
            if "@import" in css or "javascript:" in css or any(
                    _unsafe_ref(u) for u in _url_refs(css)):
                return "That SVG's <style> loads something from outside the file."
        for name, value in el.attrib.items():
            lname = _local(name)
            low = "".join((value or "").split()).lower()
            if lname.startswith("on"):
                return f"That SVG has an event handler ({lname}), which is not allowed."
            if "javascript:" in low or "vbscript:" in low:
                return "That SVG contains a script link, which is not allowed."
            if lname == "href" and _unsafe_ref(value):
                return "That SVG links to something outside the file, which is not allowed."
            if any(_unsafe_ref(u) for u in _url_refs(value)):
                return "That SVG loads something from outside the file, which is not allowed."
    return ""


def _clean_svg(raw: bytes) -> bytes:
    """The parse tree written back out: no comments, PIs or DOCTYPE."""
    import xml.etree.ElementTree as ET
    from defusedxml import ElementTree as DET
    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    root = DET.fromstring(raw, forbid_dtd=True, forbid_entities=True,
                          forbid_external=True)
    return ET.tostring(root, encoding="utf-8")


def encode_client(fs) -> tuple:
    """
    `(record, error)` for the client-branding logo upload; exactly one is empty.
    The record is {"doc", "nav", "favicon", "kind"}: three PNG data URIs for a
    raster ("kind": "png"), or the same cleaned SVG data URI three times
    ("kind": "svg"). Order: name, size, extension, content — cheap refusals first.
    """
    filename = (getattr(fs, "filename", "") or "").strip() if fs is not None else ""
    if not filename:
        return {}, "No logo file was chosen."
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    family = _EXT_FAMILY.get(ext)
    if not family:
        return {}, f"That file is not a {CLIENT_ALLOWED_LABEL} image."
    size = LG._size_of(fs)
    if size <= 0:
        return {}, "That file is empty."
    if size > CLIENT_MAX_BYTES:
        return {}, (f"That file is {size / 1048576:.1f} MB and the limit is "
                    f"{CLIENT_MAX_BYTES / 1048576:.0f} MB.")
    raw = fs.stream.read(CLIENT_MAX_BYTES + 1)
    fs.stream.seek(0)
    sniffed = LG._sniff(raw[:16])
    if family == "SVG":
        if sniffed:
            return {}, f"That file is named .{ext} but is really a {sniffed} image."
        problem = svg_problem(raw)
        if problem:
            return {}, problem
        uri = SVG_PREFIX + base64.b64encode(_clean_svg(raw)).decode("ascii")
        return {"doc": uri, "nav": uri, "favicon": uri, "kind": "svg"}, ""
    if sniffed != family:
        what = f"a {sniffed} image" if sniffed else "not an image"
        return {}, f"That file is named .{ext} but is really {what}."
    rec, err = LG.encode(fs)
    if err:
        return {}, err
    rec["kind"] = "png"
    return rec, ""
