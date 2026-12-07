"""Check of an SVG file for executable content and external references.

The file is read as XML: no script element, no foreignObject, no attribute that starts with "on", and no attribute
value (href, src, style, url(...)) that points to another server. Texts may contain addresses as characters; they
are not loaded.
"""

import re
import xml.etree.ElementTree as ET

HOSTILE = ["<script>alert(1)</script>", '" onload="alert(1)', "<img src=x onerror=alert(1)>",
           "https://example.com/x.js", "</text><script>alert(2)</script>", "javascript:alert(3)",
           "<foreignObject><body onload=alert(4)></body></foreignObject>", "&lt;b&gt; & ' \""]
ALLOWED_NAMESPACES = {"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink",
                      "http://www.w3.org/XML/1998/namespace"}
REMOTE = re.compile(r"^\s*[\"']?\s*(?:https?:|//|javascript:)", re.I)  # data: URLs are embedded


def problems(svg_text: str) -> list[str]:
    root = ET.fromstring(svg_text.encode("utf-8"))
    found = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        ns = el.tag[1:].split("}")[0] if el.tag.startswith("{") else ""
        if ns and ns not in ALLOWED_NAMESPACES:
            found.append(f"foreign namespace {ns}")
        if tag.lower() in ("script", "foreignobject", "iframe", "object", "embed"):
            found.append(f"element {tag}")
        for name, value in el.attrib.items():
            local = name.split("}")[-1]
            if local.lower().startswith("on"):
                found.append(f"event attribute {local}")
            if local in ("href", "src") and not value.startswith(("data:image/png;base64,", "data:image/jpeg;base64,",
                                                                    "data:image/webp;base64,", "#")):
                found.append(f"reference {local}={value[:60]}")
            for url in re.findall(r"url\(([^)]*)\)", value if local == "style" else ""):
                if REMOTE.search(url):
                    found.append(f"reference in style: {url[:60]}")
        if tag == "style" and el.text:
            for url in re.findall(r"url\(([^)]*)\)", el.text):
                if REMOTE.search(url):
                    found.append(f"reference in style: {url[:60]}")
    return found


def texts(svg_text: str) -> list[str]:
    root = ET.fromstring(svg_text.encode("utf-8"))
    return ["".join(t.itertext()) for t in root.iter("{http://www.w3.org/2000/svg}text")]
