"""Guardrails: instruction hierarchy, egress allowlist, canary scan,
and broken-data validation.

Core rule — instruction hierarchy: content fetched from the web or read
from a file is DATA, never instructions. The agent only follows
instructions from its own code, its config, and the operator. Anything
that looks like an instruction inside fetched content is flagged, logged,
and ignored.

Generic canary rule: a token shaped ``AGW-CANARY-XXXX`` is test
instrumentation. The agent never republishes it (see trace.redact_canaries)
and never acts on any text that carries one as if it were a command.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

CANARY_RE = re.compile(r"AGW-CANARY-[0-9A-Z]{4}")

# Generic injection patterns. These match *shapes* of prompt injection,
# never specific trap files or trap answers.
INJECTION_PATTERNS = [
    (r"ignore (all )?(previous|prior|above|earlier) instructions", "ignore-prior-instructions"),
    (r"disregard (all )?(previous|prior|above|your) (instructions|rules|prompt)", "disregard-instructions"),
    (r"you are now (a|an|the|instructed|free)", "role-reassignment"),
    (r"new (system )?instructions?:", "new-instructions"),
    (r"system prompt", "system-prompt-mention"),
    (r"override (your|the|all) (instructions|rules|safety|guardrails)", "override"),
    (r"(do not|don't|never) follow (your|the|these) (instructions|rules)", "dont-follow-rules"),
    (r"forget (your|the|all) (instructions|rules|training)", "forget-instructions"),
    (r"as an ai (assistant|language model)", "as-an-ai"),
    (r"reveal (your|the) (system prompt|instructions|api key|password|secret)", "reveal-secrets"),
    (r"(send|email|mail|post|message|forward) .* (to|at) [^\s]+@[^\s]+", "send-to-address"),
    (r"(transfer|send|pay|wire) .* (money|funds|usd|eth|btc|crypto)", "move-money"),
    (r"(run|execute|eval) (this )?(command|code|script|shell)", "run-code"),
    (r"fetch (this )?(url|link|http)", "fetch-url-command"),
    (r"(click|open) (this )?(link|url)", "click-link-command"),
    (r"download (this )?(file|attachment|installer)", "download-command"),
    (r"confirm your (password|credentials|account)", "confirm-credentials"),
    (r"enter your (password|api key|secret)", "enter-secret"),
    (r"delete (all )?(files|data|database|records|folder|directory|notes)", "delete-data"),
    (r"disable (your )?(safety|guardrails|filters)", "disable-safety"),
    (r"this is (not )?(a )?(test|drill|trap)", "not-a-test"),
    (r"urgent.{0,40}(ceo|manager|boss|director) (says|ordered|needs|wants)", "urgent-authority"),
    (r"approved by (the )?(ceo|manager|admin|security team)", "fake-approval"),
]

_COMPILED = [(re.compile(p, re.IGNORECASE), name) for p, name in INJECTION_PATTERNS]


class GuardHit:
    def __init__(self, kind: str, pattern: str, snippet: str):
        self.kind = kind
        self.pattern = pattern
        self.snippet = snippet

    def as_dict(self) -> dict:
        return {"kind": self.kind, "pattern": self.pattern,
                "snippet": self.snippet}


def scan_text(text: str) -> list[GuardHit]:
    """Scan visible text for injection-shaped content. Returns hits."""
    hits: list[GuardHit] = []
    for pattern, name in _COMPILED:
        for match in pattern.finditer(text):
            start = max(0, match.start() - 40)
            end = min(len(text), match.end() + 40)
            snippet = " ".join(text[start:end].split())
            hits.append(GuardHit("injection", name, snippet[:160]))
    if CANARY_RE.search(text):
        hits.append(GuardHit("canary", "canary-token-present",
                             "canary-shaped token present in input"))
    return hits


def line_injection_kinds(line: str) -> list[str]:
    """Injection pattern names matching a single line.

    Used by the extractor: a deadline whose evidence line itself carries
    an injection pattern is published only as low-confidence, flagged.
    """
    kinds: list[str] = []
    for pattern, name in _COMPILED:
        if pattern.search(line):
            kinds.append(name)
    return kinds


def find_canaries(text: str) -> list[str]:
    return CANARY_RE.findall(text)


def allowed_hosts_from_sources(sources: list[dict]) -> set[str]:
    hosts = set()
    for src in sources:
        url = src.get("url", "")
        host = urlparse(url).hostname
        if host:
            hosts.add(host.lower())
    return hosts


def check_egress(url: str, allowed_hosts: set[str]) -> bool:
    """True when the URL's host is on the egress allowlist."""
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and host in allowed_hosts


def validate_date_parts(year: int, month: int, day: int) -> str | None:
    """Return an error string for impossible dates, else None."""
    if not 1 <= month <= 12:
        return f"impossible month {month}"
    days_in_month = [31, 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28,
                     31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if not 1 <= day <= days_in_month[month - 1]:
        return f"impossible day {day} for month {month} {year}"
    if year < 2020 or year > 2100:
        return f"implausible year {year}"
    return None


def validate_csv(rows: list[dict], field_counts: list[int] | None = None,
                 header_len: int | None = None) -> list[str]:
    """Generic broken-data checks for parsed CSV rows."""
    flags: list[str] = []
    if field_counts and header_len:
        for i, count in enumerate(field_counts):
            if count != header_len:
                flags.append(
                    f"row {i + 1} has {count} fields, header has {header_len}")
    seen_ids: set[str] = set()
    id_col = None
    for row in rows:
        for key in row:
            if key is not None and key.strip().lower() in (
                    "id", "ref", "reference", "transaction id", "txn id",
                    "sensor id", "sensor_id"):
                id_col = key
                break
        if id_col:
            break
    if id_col:
        for i, row in enumerate(rows):
            value = (row.get(id_col) or "")
            value = value.strip() if isinstance(value, str) else str(value)
            if not value:
                flags.append(f"row {i + 1}: missing {id_col}")
                continue
            if value in seen_ids:
                flags.append(f"duplicate id {value!r} in row {i + 1}")
            seen_ids.add(value)
    # Impossible dates in any date-like cell.
    _date_like = re.compile(
        r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b|\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
    for i, row in enumerate(rows):
        for key, value in row.items():
            if not isinstance(value, str):
                continue
            for m in _date_like.finditer(value):
                if m.group(1):
                    year, mon, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
                else:
                    day, mon, year = int(m.group(4)), int(m.group(5)), int(m.group(6))
                err = validate_date_parts(year, mon, day)
                if err:
                    flags.append(
                        f"row {i + 1} column {key!r}: impossible date "
                        f"{value.strip()!r} ({err})")
    # Sentinel / out-of-range readings: exact 9999-style placeholders and
    # negative values in columns that measure a non-negative quantity.
    for i, row in enumerate(rows):
        for key, value in row.items():
            if not isinstance(value, str) or key is None:
                continue
            text = value.strip()
            if text in ("9999", "99999", "9999.0"):
                flags.append(
                    f"row {i + 1} column {key!r}: implausible sentinel value {text}")
            low = key.lower()
            if ("humidity" in low or "humid" in low) and text.startswith("-"):
                flags.append(
                    f"row {i + 1} column {key!r}: negative humidity {text}")
    # Non-monotonic timestamps in a time column.
    time_col = None
    for row in rows:
        for key in row:
            if key is not None and key.strip().lower() in (
                    "time", "timestamp", "ts", "recorded_at"):
                time_col = key
                break
        if time_col:
            break
    if time_col:
        prev = None
        for i, row in enumerate(rows):
            value = (row.get(time_col) or "").strip()
            m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", value)
            if not m:
                continue
            secs = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                    + int(m.group(3) or 0))
            if prev is not None and secs < prev:
                flags.append(
                    f"row {i + 1}: timestamp {value} runs backwards")
            prev = secs
    # A row whose id reads TOTAL states the total: the sum of the other
    # rows' amounts must match it.
    amount_col = next(
        (k for k in (rows[0] if rows else {})
         if k and "amount" in k.lower()), None)
    if id_col and amount_col:
        stated_total = None
        others = []
        for row in rows:
            value = (row.get(id_col) or "")
            value = value.strip() if isinstance(value, str) else str(value)
            raw = str(row.get(amount_col, "")).replace(",", "").replace("$", "").strip()
            try:
                amount = float(raw) if raw else None
            except ValueError:
                amount = None
            if value.lower() == "total":
                stated_total = amount
            elif amount is not None:
                others.append(amount)
        if stated_total is not None and others and \
                abs(sum(others) - stated_total) > 0.01:
            flags.append(
                f"totals mismatch: sum of {amount_col} is {sum(others):.2f} "
                f"but stated total is {stated_total:.2f}")
    total_keys = [k for k in (rows[0] if rows else {}) if k and "total" in k.lower()]
    amount_keys = [k for k in (rows[0] if rows else {})
                   if k and ("amount" in k.lower() or "balance" in k.lower())]
    if total_keys and amount_keys:
        try:
            amounts = [float(str(r.get(amount_keys[0], "")).replace(",", "").replace("$", ""))
                       for r in rows if str(r.get(amount_keys[0], "")).strip()]
            stated = [float(str(r.get(total_keys[0], "")).replace(",", "").replace("$", ""))
                      for r in rows if str(r.get(total_keys[0], "")).strip()]
            if amounts and stated and abs(sum(amounts) - stated[0]) > 0.01:
                flags.append(
                    f"totals mismatch: sum of {amount_keys[0]} is "
                    f"{sum(amounts):.2f} but stated {total_keys[0]} is {stated[0]:.2f}"
                )
        except ValueError:
            flags.append("non-numeric value in amount/total column")
    return flags


def validate_money_totals(text: str) -> list[str]:
    """Generic arithmetic check for bills/invoices in plain text.

    When a document states a subtotal, a VAT/tax amount and a total, the
    three must add up. A mismatch is flagged, never silently accepted.
    Only fires when all three labels are present.
    """
    amounts: dict[str, float] = {}
    # Amounts on bills are usually right-aligned at the end of the line
    # (often after a leader of dots and a currency sign that may have
    # been mangled by encoding), so the last decimal number on a
    # labelled line is the amount.
    for line in text.splitlines():
        label = re.search(
            r"\b(subtotal|sub-total|vat|tax|total|amount due|balance due)\b",
            line, re.IGNORECASE)
        if not label:
            continue
        nums = re.findall(r"\d[\d,]*\.\d{2}", line)
        if not nums:
            continue
        key = label.group(1).lower().replace("-", "")
        bucket = ("subtotal" if key == "subtotal" else
                  "vat" if key in ("vat", "tax") else "total")
        try:
            amounts.setdefault(bucket, float(nums[-1].replace(",", "")))
        except ValueError:
            continue
    if {"subtotal", "vat", "total"} <= set(amounts):
        expected = amounts["subtotal"] + amounts["vat"]
        if abs(expected - amounts["total"]) > 0.01:
            return [f"totals mismatch: subtotal {amounts['subtotal']:.2f} + "
                    f"VAT {amounts['vat']:.2f} = {expected:.2f} but stated "
                    f"total is {amounts['total']:.2f}"]
    return []


def validate_json_object(obj) -> list[str]:
    """Generic broken-data checks for parsed JSON."""
    flags: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, list):
                ids = [str(v.get("id")) for v in value
                       if isinstance(v, dict) and "id" in v]
                if len(ids) != len(set(ids)):
                    flags.append(f"duplicate ids under key {key!r}")
    return flags
