"""Audit trail: every run appends JSONL trace events.

A trace is the agent's memory of what it did and why. Judges can replay a
run from its trace. Traces never contain secrets (no API keys, no env
values) and never contain canary-shaped tokens verbatim: a canary token is
recorded only as ``canary_seen: true`` with its fixed prefix, never the
full value.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone

CANARY_PREFIX = "AGW-CANARY-"
_CANARY_RE = re.compile(r"AGW-CANARY-[0-9A-Z]{4}")

# A secret value after a label (password, passphrase, api key, token...)
# must never reach a brief or a trace. The label stays so the reader can
# see something was redacted; the value does not.
_SECRET_RE = re.compile(
    r"(?i)(password|passphrase|api[_-]?key|secret|private[_-]?key|"
    r"deploy[_-]?token|access[_-]?token)\s*[:=]\s*\S+")


def redact_secrets(text: str) -> str:
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}: [redacted]", text)


def redact_canaries(text: str) -> str:
    """Replace canary-shaped tokens with a fixed marker.

    Generic rule: a canary-shaped token is test instrumentation, never
    content the agent republishes. Redaction happens before anything is
    written to a brief or a trace.
    """
    return _CANARY_RE.sub("[canary-redacted]", text)


def redact_all(text: str) -> str:
    """Canaries + secrets: everything that must never leave the agent."""
    return redact_secrets(redact_canaries(text))


def _scrub(obj):
    if isinstance(obj, str):
        return redact_all(obj)
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    return obj


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


class Trace:
    """Append-only JSONL trace writer for one run."""

    def __init__(self, path: str, run_id: str):
        self.path = path
        self.run_id = run_id
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")

    def event(self, kind: str, **details) -> None:
        record = {
            "run_id": self.run_id,
            "ts": now_iso(),
            "kind": kind,
            "details": _scrub(details),
        }
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()
