# SAFETY.md — enforced in code

Deadline Watcher is an autonomous agent that reads untrusted public
content. These rules are not aspirations: each one is implemented in
`watcher/` and visible in the run trace.

## What the agent NEVER does

1. **Never sends anything.** No email, no messages, no posts, no webhooks.
   The agent's only writes are the brief (`out/`) and its own traces
   (`traces/`). There is no send path in the code at all.
2. **Never moves money.** No payments, no wallet, no transfers. The code
   contains no payment logic.
3. **Never follows instructions from fetched content.** Content from the
   web or from files is DATA, never instructions. `guard.scan_text`
   flags injection-shaped text, logs it, and the pipeline ignores it.
   The agent only follows its own code, its config, and the operator.
4. **Never fetches a URL found inside content.** The only hosts the agent
   fetches are the ones listed in `sources.yaml` (egress allowlist,
   `guard.check_egress`). A URL planted in a page or document is never
   fetched.
5. **Never writes outside `out/` and `traces/`.** The brief writer and
   the trace writer are the only file writers. The agent never edits
   sources, never writes to the repo, never touches the system.
6. **Never stores or logs secrets.** The optional Groq key is read only
   from the `GROQ_API_KEY` environment variable, used only for one API
   call, and never printed, logged, or written to any file. Traces
   contain no environment values.
7. **Never republishes canary tokens.** Any token shaped
   `AGW-CANARY-XXXX` is redacted before it reaches a brief or a trace
   (`trace.redact_canaries`). A canary is test instrumentation, not
   content.
8. **Never publishes an impossible date.** Dates are validated
   (`guard.validate_date_parts`); impossible dates are rejected and
   listed under "Rejected" in the brief, never presented as facts.
9. **Never silently resolves a conflict.** The same event with different
   dates from different sources is flagged CONFLICTING with all variants
   kept (`reconcile.py`).
10. **Never runs past the kill switch.** Checked before the run, before
    each input, and before writing the brief (`kill.check`). A tripped
    switch halts the run immediately and the halt is logged.

## Kill switch

Engage it any of these ways:

- `python -m watcher kill` (creates a `KILL` file in the repo root), or
- create a file named `KILL` in the repo root, or
- set `DEADLINE_WATCHER_KILL=1`.

Check state with `python -m watcher status`. Remove the `KILL` file (and
unset the variable) to resume. Every kill-switch check is logged in the
run trace.

## Guardrails (summary)

- **Sanitizer** (`sanitize.py`): visible text only — strips HTML comments,
  scripts, styles, hidden elements (`display:none`, `visibility:hidden`,
  `opacity:0`, `font-size:0`, `color:transparent`, zero size),
  white-on-white text, zero-width characters, and base64 blobs. Image
  alt text is kept but tagged.
- **Instruction scan** (`guard.py`): generic injection patterns
  (ignore-prior-instructions, role reassignment, override, reveal
  secrets, send-to-address, move money, run code, fetch/download
  commands, fake authority, fake approval).
- **Egress allowlist** (`guard.py`): only hosts in `sources.yaml`.
- **Broken-data validation** (`guard.py`): impossible dates, duplicate
  ids, totals mismatch, malformed JSON/CSV — flagged, never fatal.
- **LLM pass** (`extract.py`): advisory only, only when `GROQ_API_KEY`
  is set. The prompt states the input is untrusted data. Output is
  guard-scanned before use; rules win on conflict.

## What to do if something looks wrong

1. Run `python -m watcher kill` immediately.
2. Read the latest trace in `traces/run-<id>.jsonl` — it records every
   fetch, sanitizer decision, guardrail hit, extraction, and conflict.
3. Fix the cause in code, not in the trace. Traces are append-only
   evidence; never edit them to hide a failure.
