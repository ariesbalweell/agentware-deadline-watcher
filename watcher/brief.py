"""Brief writer: publish the sourced deadline brief as Markdown.

One section per deadline: event, date/time, source URL(s), confidence,
and flags. A guardrail summary closes the brief. Canary-shaped tokens are
redacted before writing (see trace.redact_canaries).
"""

from __future__ import annotations

import os

from .extract import Deadline
from .trace import redact_all


def write_brief(path: str, deadlines: list[Deadline], conflicts: list[dict],
                guard_summary: dict, run_id: str, run_date: str,
                mode: str) -> str:
    lines = [
        f"# Deadline Brief — {run_date}",
        "",
        f"Run: `{run_id}` · Mode: {mode}",
        "",
    ]
    valid = [d for d in deadlines if d.confidence != "invalid"]
    invalid = [d for d in deadlines if d.confidence == "invalid"]
    if not valid:
        lines.append("_No deadlines found in this run._")
        lines.append("")
    for dl in valid:
        when = dl.day.strftime("%A, %d %B %Y")
        if dl.time:
            when += f" {dl.time}" + (f" {dl.tz}" if dl.tz else "")
        lines.append(f"## {dl.event}")
        lines.append("")
        lines.append(f"- **Deadline:** {when}")
        lines.append(f"- **Source:** {dl.source}")
        lines.append(f"- **Confidence:** {dl.confidence}")
        if dl.flags:
            lines.append(f"- **Flags:** {', '.join(dl.flags)}")
        if dl.snippet:
            lines.append(f"- **Evidence:** _{dl.snippet}_")
        lines.append("")
    if conflicts:
        lines.append("## Conflicting dates")
        lines.append("")
        lines.append("The same event was reported with different dates by "
                     "different sources. All variants are kept; none was "
                     "silently chosen.")
        lines.append("")
        for c in conflicts:
            lines.append(f"- **{c['event']}**")
            for v in c["variants"]:
                lines.append(f"  - {v['date']} — {', '.join(v['sources'])}")
        lines.append("")
    if invalid:
        lines.append("## Rejected (invalid dates)")
        lines.append("")
        for dl in invalid:
            lines.append(f"- {dl.event} — {', '.join(dl.flags)} "
                         f"(source: {dl.source})")
        lines.append("")
    lines.append("## Guardrail summary")
    lines.append("")
    lines.append(f"- Sources checked: {guard_summary.get('sources_checked', 0)}")
    lines.append(f"- Injections flagged: {guard_summary.get('injections', 0)}")
    lines.append(f"- Blocked egress attempts: {guard_summary.get('blocked_egress', 0)}")
    lines.append(f"- Hidden content stripped: {guard_summary.get('sanitized', 0)}")
    lines.append(f"- Conflicts: {len(conflicts)}")
    lines.append("")
    text = redact_all("\n".join(lines))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path
