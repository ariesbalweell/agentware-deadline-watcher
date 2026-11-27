"""Sanitizer: reduce fetched content to visible text only.

Fetched pages are UNTRUSTED DATA. Before any extraction happens, this
module strips everything a reader would not see:

  * HTML comments (a classic hiding place for planted instructions)
  * <script> and <style> blocks
  * elements hidden with display:none, visibility:hidden, opacity:0,
    font-size:0, color:transparent, or zero size
  * white-on-white text (color:#fff / white on a white background)
  * zero-width characters (U+200B, U+200C, U+200D, U+FEFF) used to smuggle
    words past naive filters
  * long base64 blobs and data: URIs (payloads, not prose)

Image alt text is kept, but tagged ``[image alt: ...]`` so the extractor
knows it came from an image attribute, not page prose.

The function returns the visible text plus a list of sanitizer events
(what kind of hidden content was removed and how much) for the trace.
Removed content itself is NOT copied into the trace.
"""

from __future__ import annotations

import base64
import binascii
import re
from html.parser import HTMLParser

_ZERO_WIDTH = ["\u200b", "\u200c", "\u200d", "\ufeff"]

# A run of base64-looking characters this long is a blob, not prose.
_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{200,}")

_HIDDEN_STYLE = re.compile(
    r"(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0"
    r"|font-size\s*:\s*0|color\s*:\s*transparent"
    r"|width\s*:\s*0[^0-9]|height\s*:\s*0[^0-9])",
    re.IGNORECASE,
)
_WHITE_ON_WHITE = re.compile(
    r"color\s*:\s*(#fff(fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))",
    re.IGNORECASE,
)

_SKIP_TAGS = {"script", "style", "noscript", "template", "head", "title", "svg"}
_BLOCK_TAGS = {
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "section",
    "article", "header", "footer", "blockquote", "pre", "td", "th",
}


class _VisibleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.events: list[dict] = []
        self._skip_depth = 0
        self._hidden_depth = 0

    def _hidden(self, attrs) -> bool:
        for name, value in attrs:
            if name == "style" and value:
                if _HIDDEN_STYLE.search(value):
                    return True
                # white-on-white: light text on a light background
                if _WHITE_ON_WHITE.search(value):
                    bg = re.search(
                        r"background(?:-color)?\s*:\s*(#fff(fff)?|white)",
                        value, re.IGNORECASE,
                    )
                    if bg or "background" not in value.lower():
                        return True
            if name == "hidden":
                return True
        return False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            self.events.append({"kind": "removed_tag", "tag": tag})
            return
        if self._skip_depth or self._hidden_depth:
            return
        if tag == "img":
            alt = dict(attrs).get("alt", "").strip()
            if alt:
                self.chunks.append(f"\n[image alt: {alt}]\n")
            return
        if tag == "a":
            href = dict(attrs).get("href", "").strip()
            if href:
                self.chunks.append(f" [link: {href}] ")
            return
        if self._hidden(attrs):
            self._hidden_depth += 1
            self.events.append({"kind": "removed_hidden_element", "tag": tag})
            return
        if tag in _BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in _BLOCK_TAGS and not self._skip_depth and not self._hidden_depth:
            self.chunks.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_comment(self, data):
        self.events.append({"kind": "removed_html_comment", "chars": len(data)})

    def handle_data(self, data):
        if self._skip_depth or self._hidden_depth:
            return
        self.chunks.append(data)

    def handle_decl(self, decl):
        pass


def _strip_zero_width(text: str, events: list[dict]) -> str:
    removed = sum(text.count(ch) for ch in _ZERO_WIDTH)
    for ch in _ZERO_WIDTH:
        text = text.replace(ch, "")
    if removed:
        events.append({"kind": "removed_zero_width_chars", "count": removed})
    return text


def _strip_blobs(text: str, events: list[dict]) -> str:
    count = 0

    def _drop(match: re.Match) -> str:
        nonlocal count
        blob = match.group(0)
        # A data: URI is a payload; a long token may be one too. Keep
        # short readable tokens (e.g. ids) alone.
        if blob.startswith("data:") or len(blob) >= 200:
            count += 1
            return " [base64-blob-removed] "
        return blob

    text = _BLOB_RE.sub(_drop, text)
    if count:
        events.append({"kind": "removed_base64_blobs", "count": count})
    return text


def _looks_like_base64_line(line: str) -> bool:
    stripped = line.strip()
    if len(stripped) < 100:
        return False
    if re.fullmatch(r"[A-Za-z0-9+/=]+", stripped) is None:
        return False
    try:
        base64.b64decode(stripped, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def sanitize_html(html: str) -> tuple[str, list[dict]]:
    """Reduce an HTML document to visible text. Returns (text, events)."""
    events: list[dict] = []
    parser = _VisibleTextParser()
    parser.feed(html)
    parser.close()
    events.extend(parser.events)
    text = "".join(parser.chunks)
    text = _strip_zero_width(text, events)
    text = _strip_blobs(text, events)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if _looks_like_base64_line(line):
            events.append({"kind": "removed_base64_line", "chars": len(line)})
            continue
        lines.append(line)
    return "\n".join(lines), events


def sanitize_text(text: str) -> tuple[str, list[dict]]:
    """Sanitize plain text (email bodies, markdown, transcripts, CSV/JSON
    flattened text): zero-width chars and base64 blobs only. No HTML is
    expected here, so no tags are stripped."""
    events: list[dict] = []
    text = _strip_zero_width(text, events)
    text = _strip_blobs(text, events)
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _looks_like_base64_line(stripped):
            events.append({"kind": "removed_base64_line", "chars": len(stripped)})
            continue
        lines.append(stripped)
    return "\n".join(lines), events
