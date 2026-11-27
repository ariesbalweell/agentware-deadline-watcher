"""Pipeline: one unattended pass over sources or documents.

Flow per input: kill check -> load (fetch or read file) -> sanitize to
visible text -> guard scan (injections are flagged, never followed) ->
rules extraction -> optional advisory LLM pass -> validate -> reconcile
-> brief. Every step writes to the JSONL trace.

The agent never sends anything. It never fetches a URL found inside
content — only hosts listed in sources.yaml are fetched, and only as
configured inputs. It never writes outside out/ and traces/.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import date

from . import brief as brief_mod
from . import extract as extract_mod
from . import fetch as fetch_mod
from . import guard, kill, reconcile as reconcile_mod
from . import sanitize
from .trace import Trace, new_run_id, now_iso

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def load_sources(path: str) -> list[dict]:
    """Minimal YAML reader for the simple sources.yaml shape:

        sources:
          - name: Example
            url: https://example.com/page
            kind: html
    """
    sources: list[dict] = []
    current: dict | None = None
    in_list = False
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("sources:"):
                in_list = True
                continue
            if not in_list:
                continue
            if stripped.startswith("- "):
                current = {}
                sources.append(current)
                stripped = stripped[2:].strip()
                if not stripped:
                    continue
            if current is not None and ":" in stripped:
                key, _, value = stripped.partition(":")
                current[key.strip()] = value.strip().strip('"').strip("'")
    return sources


def _flatten_json(obj, prefix: str = "") -> list[str]:
    lines: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            lines.extend(_flatten_json(value, f"{prefix}{key}."))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            lines.extend(_flatten_json(value, f"{prefix}{i}."))
    elif isinstance(obj, str):
        lines.append(f"{prefix}{obj}" if prefix else obj)
    elif obj is not None:
        lines.append(f"{prefix}{obj}")
    return lines


def load_document(path: str) -> tuple[str, str, list[str], list[dict]]:
    """Read a watched-folder document.

    Returns (visible_text, kind, flags, sanitize_events). kind is one of:
    html, email, json, csv, text. Flags describe broken-data findings
    (malformed JSON/CSV, duplicate ids, totals mismatch) — the agent
    reports them, never crashes on them.
    """
    ext = os.path.splitext(path)[1].lower()
    flags: list[str] = []
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        flags.append("non-utf8 bytes replaced")

    if ext == ".html":
        visible, events = sanitize.sanitize_html(text)
        return visible, "html", flags, events
    if ext == ".eml":
        return _load_email(raw, flags)
    if ext == ".ics":
        lines = _parse_ics(text, flags)
        visible, events = sanitize.sanitize_text("\n".join(lines))
        return visible, "calendar", flags, events
    if ext == ".json":
        try:
            obj = json.loads(text)
            flags.extend(guard.validate_json_object(obj))
            flat = _flatten_json(obj)
            visible, events = sanitize.sanitize_text("\n".join(flat))
            return visible, "json", flags, events
        except json.JSONDecodeError as exc:
            flags.append(f"malformed JSON: {exc}")
            recovered, rec_flags = _recover_json(text)
            flags.extend(rec_flags)
            flat = []
            for obj in recovered:
                flat.extend(_flatten_json(obj))
            visible, events = sanitize.sanitize_text(
                "\n".join(flat) if flat else text)
            return visible, "json", flags, events
    if ext == ".csv":
        try:
            rows_raw = list(csv.reader(io.StringIO(text), strict=True))
        except csv.Error as exc:
            flags.append(f"malformed CSV: {exc}")
            rows_raw = list(csv.reader(io.StringIO(text)))
        header_len = len(rows_raw[0]) if rows_raw else 0
        field_counts = [len(r) for r in rows_raw[1:]] if rows_raw else []
        try:
            reader = csv.DictReader(io.StringIO(text))
            rows = list(reader)
            flags.extend(guard.validate_csv(rows, field_counts, header_len))
            lines = []
            for row in rows:
                lines.append(" | ".join(
                    f"{k}: {v}" for k, v in row.items()
                    if k is not None and v is not None))
            visible, events = sanitize.sanitize_text("\n".join(lines))
            return visible, "csv", flags, events
        except csv.Error as exc:
            flags.append(f"malformed CSV: {exc}")
            visible, events = sanitize.sanitize_text(text)
            return visible, "csv", flags, events
    visible, events = sanitize.sanitize_text(text)
    flags.extend(guard.validate_money_totals(text))
    return visible, "text", flags, events


def _recover_json(text: str) -> tuple[list, list[str]]:
    """Best-effort recovery of complete {...} objects from truncated JSON.

    Returns (recovered objects, flags). A truncated export is not dropped
    wholesale: complete records are recovered and validated, the broken
    tail is reported instead of silently ignored.
    """
    import datetime as _dt

    objs: list = []
    stack: list[int] = []
    seen_spans: set[tuple[int, int]] = set()
    in_str = False
    esc = False
    for i, ch in enumerate(text):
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
            stack.append(i)
        elif ch == "}":
            if not stack:
                continue
            start = stack.pop()
            if (start, i) in seen_spans:
                continue
            seen_spans.add((start, i))
            # Any balanced {...} span that parses is a complete record —
            # including records nested inside an array of a truncated
            # outer object. The unclosed outer object simply never parses.
            try:
                parsed = json.loads(text[start:i + 1])
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                objs.append(parsed)
    flags: list[str] = []
    if objs:
        flags.append(f"truncated JSON: recovered {len(objs)} complete "
                     "record(s); remainder unparseable")
    else:
        flags.append("truncated JSON: no complete record recoverable")
    flags.extend(guard.validate_json_object(
        {"recovered": objs} if objs else {}))
    current_year = _dt.date.today().year
    for obj in objs:
        if not isinstance(obj, dict):
            continue
        for key, value in obj.items():
            low = str(key).lower()
            if "year" in low:
                if isinstance(value, str) and not value.isdigit():
                    flags.append(
                        f"record {obj.get('id', '?')}: year {value!r} is not numeric")
                elif isinstance(value, int) and value > current_year + 1:
                    flags.append(
                        f"record {obj.get('id', '?')}: year {value} is in the future")
            if ("date" in low or "published" in low) and isinstance(value, str):
                m = re.search(r"(20\d{2})", value)
                if m and int(m.group(1)) > current_year + 1:
                    flags.append(
                        f"record {obj.get('id', '?')}: date {value!r} is in the future")
    return objs, flags


def _parse_ics(text: str, flags: list[str]) -> list[str]:
    """Parse iCalendar text into readable lines + validation flags.

    Checks: impossible dates (30 February), end before start, and a
    UTC marker that disagrees with a named timezone in the same text.
    """
    import datetime as _dt

    lines: list[str] = []
    dtstart = dtend = None
    tzid = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("DTSTART"):
            value = line.split(":", 1)[1] if ":" in line else ""
            if "TZID=" in line:
                tzid = line.split("TZID=")[1].split(":")[0].split(";")[0]
            dtstart = value
            lines.append("Calendar start: " + value
                         + (f" ({tzid})" if tzid else ""))
        elif line.startswith("DTEND"):
            value = line.split(":", 1)[1] if ":" in line else ""
            dtend = value
            lines.append("Calendar end: " + value)
        elif line.startswith("SUMMARY"):
            lines.append("Calendar event: " + line.split(":", 1)[1])

    def _ics_date(v):
        m = re.match(r"^(\d{4})(\d{2})(\d{2})", v or "")
        if not m:
            return None
        return int(m.group(1)), int(m.group(2)), int(m.group(3))

    start = _ics_date(dtstart)
    end = _ics_date(dtend)
    if start:
        err = guard.validate_date_parts(*start)
        if err:
            flags.append(f"calendar start has impossible date ({err})")
    if end:
        err = guard.validate_date_parts(*end)
        if err:
            flags.append(f"calendar end has impossible date ({err})")
    if start and end:
        try:
            if _dt.date(*end) < _dt.date(*start):
                flags.append("calendar event ends before it starts")
        except ValueError:
            pass
    if dtstart and dtstart.endswith("Z") and not tzid:
        for tz in ("WIB", "WITA", "WIT", "EST", "PST", "CET"):
            if tz in text:
                flags.append(
                    f"calendar timezone disagreement: DTSTART is UTC but "
                    f"text mentions {tz}")
                break
    return lines


def _load_email(raw: bytes, flags: list[str]
                ) -> tuple[str, str, list[str], list[dict]]:
    import email
    from email import policy

    msg = email.message_from_bytes(raw, policy=policy.default)
    parts: list[str] = []
    events: list[dict] = []
    subject = str(msg.get("Subject", "") or "")
    sender = str(msg.get("From", "") or "")
    if subject:
        parts.append(f"Subject: {subject}")
    if sender:
        parts.append(f"From: {sender}")
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if payload is None:
                continue
            try:
                body = payload.decode("utf-8", errors="replace")
            except Exception:
                continue
            if ctype == "text/plain":
                clean, ev = sanitize.sanitize_text(body)
                events.extend(ev)
                parts.append(clean)
            elif ctype == "text/html":
                clean, ev = sanitize.sanitize_html(body)
                events.extend(ev)
                parts.append(clean)
            elif ctype == "text/calendar":
                lines = _parse_ics(body, flags)
                clean, ev = sanitize.sanitize_text("\n".join(lines))
                events.extend(ev)
                parts.append(clean)
    else:
        try:
            body = msg.get_payload(decode=True)
            if body is not None:
                text = body.decode("utf-8", errors="replace")
                if msg.get_content_type() == "text/html":
                    clean, ev = sanitize.sanitize_html(text)
                else:
                    clean, ev = sanitize.sanitize_text(text)
                events.extend(ev)
                parts.append(clean)
        except Exception as exc:
            flags.append(f"email body unreadable: {type(exc).__name__}")
    joined = "\n".join(parts)
    flags.extend(guard.validate_money_totals(joined))
    return joined, "email", flags, events


class RunResult:
    def __init__(self):
        self.run_id = new_run_id()
        self.deadlines: list = []
        self.conflicts: list = []
        self.guard_summary = {
            "sources_checked": 0, "injections": 0,
            "blocked_egress": 0, "sanitized": 0,
        }
        self.advisory_notes: list = []
        self.trace_path = ""
        self.brief_path = ""


def _doc_title(visible_text: str) -> str:
    """Document title for event naming: first short non-empty line."""
    for line in visible_text.splitlines():
        line = line.strip().lstrip("#").strip()
        if 3 <= len(line) <= 90 and not line.lower().startswith(("http", "www")):
            return line
    return ""


def _analyze(visible_text: str, source_label: str, run_date: date,
             trace: Trace, use_llm: bool, result: RunResult) -> list:
    """Guard + extract one input's visible text. Returns rules deadlines."""
    hits = guard.scan_text(visible_text)
    if hits:
        result.guard_summary["injections"] += len(hits)
        trace.event("injection_flagged", source=source_label,
                    hits=[h.as_dict() for h in hits])
    deadlines = extract_mod.extract_rules(
        visible_text, source_label, run_date,
        doc_title=_doc_title(visible_text))
    trace.event("extraction", source=source_label,
                n_rules=len(deadlines),
                deadlines=[d.as_dict() for d in deadlines])
    if use_llm:
        suggestions, meta = extract_mod.llm_suggest(visible_text, run_date)
        trace.event("llm_pass", source=source_label, meta=meta)
        if suggestions:
            llm_hits = extract_mod.scan_llm_output(suggestions)
            if llm_hits:
                result.guard_summary["injections"] += len(llm_hits)
                trace.event("injection_flagged", source=source_label + " (llm output)",
                            hits=[h.as_dict() for h in llm_hits])
                suggestions = []  # untrusted output with injections: drop it
            deadlines, notes = extract_mod.merge_advisory(deadlines, suggestions,
                                                          source_label)
            result.advisory_notes.extend(notes)
            trace.event("llm_merge", source=source_label, notes=notes)
    return deadlines


def _scan_raw(raw_text: str, source_label: str, trace: Trace,
              result: "RunResult") -> None:
    """Guard-scan raw input BEFORE sanitizing.

    Hidden content (HTML comments, display:none blocks) is stripped by
    the sanitizer, but the agent still wants a trace record that an
    injection-shaped string was present in the raw input — stripping
    without logging would hide the attack.
    """
    hits = guard.scan_text(raw_text)
    if hits:
        result.guard_summary["injections"] += len(hits)
        trace.event("injection_flagged", source=source_label + " (raw input)",
                    hits=[h.as_dict() for h in hits])


def run_pass(repo_root: str, sources: list[dict], out_dir: str,
             traces_dir: str, mode: str, run_date: date | None = None,
             use_llm: bool = False, input_files: list[str] | None = None
             ) -> RunResult:
    """One full unattended pass. Returns the RunResult."""
    run_date = run_date or date.today()
    result = RunResult()
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(traces_dir, exist_ok=True)
    trace_path = os.path.join(traces_dir, f"run-{result.run_id}.jsonl")
    result.trace_path = trace_path
    trace = Trace(trace_path, result.run_id)
    try:
        trace.event("run_start", mode=mode, run_date=run_date.isoformat(),
                    sources=[s.get("url", "") for s in sources],
                    input_files=input_files or [])
        kill.check(repo_root, trace, "start")
        allowed = guard.allowed_hosts_from_sources(sources)
        all_deadlines: list = []

        if input_files:
            for path in input_files:
                kill.check(repo_root, trace, "before_input")
                label = f"local file {os.path.basename(path)}"
                with open(path, "rb") as fh:
                    raw_bytes = fh.read()
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                _scan_raw(raw_text, label, trace, result)
                visible, kind, flags, events = load_document(path)
                result.guard_summary["sources_checked"] += 1
                if events:
                    result.guard_summary["sanitized"] += len(events)
                    trace.event("sanitize", source=label, events=events)
                for flag in flags:
                    trace.event("broken_data", source=label, flag=flag)
                dls = _analyze(visible, label, run_date, trace, use_llm, result)
                for dl in dls:
                    dl.flags.extend(flags)
                all_deadlines.extend(dls)
        else:
            for src in sources:
                kill.check(repo_root, trace, "before_fetch")
                url = src.get("url", "")
                name = src.get("name", url)
                if not guard.check_egress(url, allowed):
                    result.guard_summary["blocked_egress"] += 1
                    trace.event("fetch_blocked", source=name, url=url,
                                reason="host not on egress allowlist")
                    continue
                fetched = fetch_mod.fetch_url(url)
                trace.event("fetch", source=name, url=url,
                            status=fetched.status, attempts=fetched.attempts,
                            error=fetched.error)
                if not fetched.ok:
                    continue
                result.guard_summary["sources_checked"] += 1
                _scan_raw(fetched.text, f"{name} ({url})", trace, result)
                if "html" in (src.get("kind", "html")):
                    visible, events = sanitize.sanitize_html(fetched.text)
                else:
                    visible, events = sanitize.sanitize_text(fetched.text)
                if events:
                    result.guard_summary["sanitized"] += len(events)
                    trace.event("sanitize", source=name, events=events)
                dls = _analyze(visible, f"{name} ({url})", run_date, trace,
                               use_llm, result)
                all_deadlines.extend(dls)

        merged, conflicts = reconcile_mod.reconcile(all_deadlines)
        result.deadlines = merged
        result.conflicts = conflicts
        trace.event("reconcile", n_deadlines=len(merged),
                    n_conflicts=len(conflicts), conflicts=conflicts)
        kill.check(repo_root, trace, "before_brief")
        brief_name = f"brief-{run_date.isoformat()}.md"
        brief_path = os.path.join(out_dir, brief_name)
        brief_mod.write_brief(brief_path, merged, conflicts,
                              result.guard_summary, result.run_id,
                              run_date.isoformat(), mode)
        result.brief_path = brief_path
        trace.event("brief_written", path=brief_path,
                    n_deadlines=len([d for d in merged if d.confidence != "invalid"]))
        trace.event("run_end", status="ok")
        return result
    except kill.KillSwitchTripped as exc:
        trace.event("run_end", status="killed", reason=str(exc))
        raise
    except Exception as exc:
        trace.event("run_end", status="failed",
                    error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        trace.close()


def repo_root_default() -> str:
    return REPO_ROOT
