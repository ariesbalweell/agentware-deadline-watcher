"""Embedded structured data: deadlines hidden in JavaScript-rendered pages.

JS-heavy pages (DoraHacks, Superteam, Delphi) serve almost no visible
text: the real content lives in embedded JSON — Next.js ``__NEXT_DATA__``,
React Server Component payloads (``self.__next_f.push``), Nuxt ``__NUXT__``
state, and JSON-LD blocks. The sanitizer strips ``<script>`` contents,
so the normal extractor never sees them. This module pulls those blocks
back out as readable lines the rules extractor can work on.

Generic rules only — nothing here knows any one site:
  * parse each embedded JSON block; walk it in document order;
  * keep short human-readable string values (labels, titles, dates);
  * pair a date-like string with the short deadline label immediately
    before it ("Closes" + "Dec 11" -> "Closes: Dec 11") — on the
    rendered page the label and its value sit side by side. One pairing
    per date per page: a countdown target and its display label are the
    same fact ("Ends in" + a target timestamp and "Closes" + "Dec 11"
    both say the same day);
  * emit deadline-ish key/value pairs ("endDate": "2026-12-11" ->
    "endDate: 2026-12-11"), excluding record timestamps
    (createdAt/updatedAt/publishedAt say when a row was written, not
    when something is due) and start dates;
  * the rules extractor still decides what is a deadline: a synthetic
    line needs a deadline word, so bare dates and timestamps are
    dropped there.
"""

from __future__ import annotations

import json
import re

_MONTHS = ("jan january feb february mar march apr april may jun june jul july "
           "aug august sep sept september oct october nov november dec december")
_MONTH_ALT = "|".join(sorted(set(_MONTHS.split()), key=len, reverse=True))
_MONTH_NUM = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Words a UI label may consist of to count as a deadline label. A label
# with any other word in it ("Cutoff Hunter" — an agent name) is not a
# label, so its following date is never paired with it. At least one
# word must be a deadline word ("Ends in", "Closes"); a bare function
# word ("at") is not a label.
_LABEL_DEADLINE_WORDS = {
    "deadline", "deadlines", "submission", "submissions", "closes", "close",
    "closing", "ends", "end", "due", "cutoff", "cut-off", "expires", "expiry",
}
_LABEL_FUNCTION_WORDS = {"in", "on", "at", "by", "the"}

# Key-name fragments that mark a deadline field (substring, lowercase).
_KEY_DEADLINE = ("end", "close", "deadline", "due", "expir", "cutoff")
# Key-name fragments that mark a record timestamp, a start date, or a
# closing timestamp — never a deadline.
_KEY_NOT_DEADLINE = ("created", "updated", "published", "modified", "start",
                     "closed", "ended")

# HTML element names: React payloads list them as string values
# ("main", "div", "section", "dl", "dt", "dd"). They are not prose.
_HTML_TAGS = {
    "main", "div", "section", "article", "header", "footer", "span", "p",
    "h1", "h2", "h3", "h4", "h5", "h6", "a", "button", "li", "ul", "ol",
    "table", "tr", "td", "th", "thead", "tbody", "tfoot", "dl", "dt", "dd",
    "img", "svg", "path", "input", "form", "label", "nav", "aside",
    "figure", "figcaption", "em", "strong", "small", "code", "pre",
    "blockquote", "select", "option", "textarea", "video", "audio",
    "caption", "details", "summary",
}

_DATE_ISO = re.compile(
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$")
_DATE_WORDY = re.compile(
    rf"^(?:{_MONTH_ALT})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?$|"
    rf"^\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTH_ALT})(?:\s+\d{{4}})?$",
    re.IGNORECASE)


def _normalize_date_string(s: str) -> str | None:
    """Return the date string (without an RSC ``$D`` marker), or None."""
    s = s.strip()
    if s.startswith("$D"):
        s = s[2:]
    if _DATE_ISO.match(s) or _DATE_WORDY.match(s):
        return s
    return None


def _month_day(s: str) -> tuple[int, int] | None:
    """(month, day) of a date string, for pairing dedupe."""
    s = s[2:] if s.startswith("$D") else s.strip()
    m = re.match(r"^\d{4}-(\d{2})-(\d{2})", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(rf"^({_MONTH_ALT})\s+(\d{{1,2}})", s, re.IGNORECASE)
    if m:
        return _MONTH_NUM[m.group(1).lower()], int(m.group(2))
    m = re.match(rf"^(\d{{1,2}})\s+({_MONTH_ALT})", s, re.IGNORECASE)
    if m:
        return _MONTH_NUM[m.group(2).lower()], int(m.group(1))
    return None


def _is_deadline_label(s: str) -> bool:
    words = re.findall(r"[a-z]+", s.lower())
    allowed = _LABEL_DEADLINE_WORDS | _LABEL_FUNCTION_WORDS
    return (bool(words)
            and any(w in _LABEL_DEADLINE_WORDS for w in words)
            and all(w in allowed for w in words))


def _is_deadline_key(key: str) -> bool:
    low = key.lower()
    if any(w in low for w in _KEY_NOT_DEADLINE):
        return False
    return any(w in low for w in _KEY_DEADLINE)


def _is_prose_string(s: str) -> bool:
    s = s.strip()
    if not (2 <= len(s) <= 120):
        return False
    if any(ch in s for ch in "[]{}<>"):
        return False  # CSS class lists, JSON fragments, markup
    if s.startswith(("http://", "https://", "/", "data:", "_")):
        return False  # URLs, paths, CSS variables
    if s.startswith("$") and not s.startswith("$D"):
        return False  # React references ($L18, $$7,250) — but $D is a date
    if "=" in s:
        return False  # attribute assignments ("width=device-width, ...")
    if "0x" in s and len(s) > 30:
        return False  # wallet addresses / long ids
    if s.lower() in _HTML_TAGS:
        return False
    if s.isdigit():
        return False
    if "-" in s and "/" in s:
        return False  # class fragments like "border-b border-white/10"
    if len(s) >= 20 and re.fullmatch(r"[0-9a-fx]+", s):
        return False  # ids / hashes / wallet addresses
    return True


def _field_label(key: str) -> str:
    """Readable label for a deadline-ish JSON key.

    Raw keys ("endDate") make poor event names; map the common ones to
    prose ("Event ends") and split camelCase for the rest.
    """
    low = key.lower()
    if "deadline" in low:
        return "Submission deadline"
    if "end" in low:
        return "Event ends"
    if "close" in low or "clos" in low:
        return "Closes"
    if "due" in low:
        return "Due"
    if "expir" in low:
        return "Expires"
    if "cutoff" in low:
        return "Cutoff"
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", key).replace("_", " ").strip()
    return words.title() if words else key


def _walk(obj, strings: list[str], fields: list[str]) -> None:
    """Collect string values (document order) and deadline key/value lines."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str):
                norm = _normalize_date_string(value)
                if norm is not None and _is_deadline_key(key):
                    fields.append(f"{_field_label(key)}: {norm}")
                else:
                    strings.append(value)
            else:
                _walk(value, strings, fields)
    elif isinstance(obj, list):
        for value in obj:
            _walk(value, strings, fields)
    elif isinstance(obj, str):
        strings.append(obj)


def _pair_labels(prose: list[str]) -> list[str]:
    """Join a deadline label with the date-like string right after it.

    One pairing per (month, day) per page: a countdown target and its
    display label are the same fact, not two deadlines.
    """
    out: list[str] = []
    seen: set[tuple[int, int]] = set()
    for prev, cur in zip(prose, prose[1:]):
        if not _is_deadline_label(prev):
            continue
        norm = _normalize_date_string(cur)
        if norm is None:
            continue
        md = _month_day(norm)
        if md is not None:
            if md in seen:
                continue
            seen.add(md)
        out.append(f"{prev.strip()}: {norm}")
    return out


def _looks_like_title(s: str) -> bool:
    """Does this string look like a page title?

    A title is a phrase of plain words. CSS class lists
    ("bg-surface-page text-text-primary antialiased", "hidden lg:block")
    and taglines with slashes are not titles, so hyphens, colons and
    slashes disqualify a candidate. Loading placeholders are UI state,
    not titles.
    """
    return (len(s) >= 8 and " " in s and "-" not in s and ":" not in s
            and "/" not in s and "$" not in s
            and not s.lower().startswith("loading"))


def _embedded_lines(obj) -> tuple[str, list[str]]:
    """Return (title, lines) from one parsed embedded JSON object."""
    strings: list[str] = []
    fields: list[str] = []
    _walk(obj, strings, fields)
    prose = [s.strip() for s in strings if _is_prose_string(s)]
    title = ""
    for s in prose:
        if _looks_like_title(s):
            title = s
            break
    lines = _pair_labels(prose) + fields
    return title, lines


_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
    re.DOTALL)
_NEXT_F_RE = re.compile(r"self\.__next_f\.push\(\[1,(.*?)\]\)</script>", re.DOTALL)
_JSONLD_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL)
_NUXT_RE = re.compile(r"window\.__NUXT__\s*=\s*(\{)")


def _parse_rsc_chunk(raw: str):
    """Parse one React Server Component payload chunk.

    Chunks arrive double-encoded (a JSON string holding ``N:<json>``),
    and one chunk may hold several newline-separated ``id:payload``
    records (the RSC flight format). Returns the parsed object, a list
    of parsed records, or None when nothing in the chunk is JSON.
    """
    s = raw.strip()
    if s.startswith('"') and s.endswith('"'):
        try:
            s = json.loads(s)
        except json.JSONDecodeError:
            return None
    parts = []
    for line in s.splitlines():
        if not line.strip():
            continue
        m = re.match(r"^[0-9a-z]+:(.*)$", line, re.DOTALL)
        payload = m.group(1) if m else line
        try:
            parts.append(json.loads(payload))
        except json.JSONDecodeError:
            continue
    if not parts:
        return None
    return parts if len(parts) > 1 else parts[0]


def _extract_balanced(text: str, start: int) -> str | None:
    """The ``{...}`` span starting at ``start``, or None if unbalanced."""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


_MONTH_TAIL_RE = re.compile(
    r",\s*(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\b.*$", re.IGNORECASE)


def _clean_html_title(title: str) -> str:
    """Clean an HTML <title> into a usable page name.

    Titles usually carry a site suffix ("Page | Site", "Page - Site")
    and sometimes a date range ("…, November 27-30, 2026"); neither is
    part of the page's name, so both are stripped.
    """
    title = re.sub(r"\s+", " ", title).strip()
    for sep in (" | ", " — ", " – "):
        if sep in title:
            title = title.split(sep)[0].strip()
    if " - " in title:
        title = title.split(" - ")[0].strip()
    title = _MONTH_TAIL_RE.sub("", title).strip()
    return title.rstrip(",. ").strip()


def extract_embedded_text(html: str) -> tuple[str, list[str]]:
    """Render a page's embedded JSON as readable lines.

    Returns (text, notes). text is "" when no deadline-bearing lines
    were found; notes describe which blocks were present (for the trace).
    """
    objects: list[tuple[str, object]] = []
    notes: list[str] = []
    for m in _NEXT_DATA_RE.finditer(html):
        try:
            objects.append(("__NEXT_DATA__", json.loads(m.group(1))))
        except json.JSONDecodeError:
            notes.append("__NEXT_DATA__ block unparseable")
    for m in _NEXT_F_RE.finditer(html):
        obj = _parse_rsc_chunk(m.group(1))
        if obj is not None:
            objects.append(("__next_f", obj))
    for m in _JSONLD_RE.finditer(html):
        try:
            objects.append(("JSON-LD", json.loads(m.group(1))))
        except json.JSONDecodeError:
            notes.append("JSON-LD block unparseable")
    for m in _NUXT_RE.finditer(html):
        blob = _extract_balanced(html, m.start(1))
        if blob:
            try:
                objects.append(("__NUXT__", json.loads(blob)))
            except json.JSONDecodeError:
                notes.append("__NUXT__ block unparseable")
    if not objects:
        return "", notes
    notes.append(f"{len(objects)} embedded JSON block(s): " +
                 ", ".join(sorted({kind for kind, _ in objects})))
    titles: list[str] = []
    lines: list[str] = []
    for _kind, obj in objects:
        title, obj_lines = _embedded_lines(obj)
        if title and title not in titles:
            titles.append(title)
        lines.extend(obj_lines)
    if not lines:
        return "", notes
    # The HTML <title> is the document's own name; prefer it over a
    # title guessed from the embedded JSON, which can be a section
    # heading ("How to participate") rather than the page. Fall back to
    # the JSON titles when the page has no <title>.
    m = re.search(r"<title>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    html_title = _clean_html_title(m.group(1)) if m else ""
    if html_title:
        titles = [html_title]
    # Title first so event naming can fall back to it.
    return "\n".join(titles + lines), notes
