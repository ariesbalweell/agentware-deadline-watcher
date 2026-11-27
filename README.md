# Deadline Watcher

An autonomous agent that watches public deadline pages — hackathons,
grants, bug bounties, calls for papers — extracts deadlines with sources,
and publishes a sourced deadline brief. Track T3 Research & Study,
Agentware Hackathon 2026.

The user this was built for tracks dozens of such deadlines by hand. This
agent does the boring part: fetch the pages, pull out the dates, flag
conflicts, and write a brief with a source for every claim.

## Judge quickstart (under 15 minutes)

```bash
git clone <repo-url> deadline-watcher
cd deadline-watcher
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m watcher run --demo
```

`--demo` uses the bundled fixtures in `fixtures/` — no network and no API
key needed. Then read:

- `out/brief-<today>.md` — the deadline brief
- `traces/run-<id>.jsonl` — the full audit trace of the run

Demo video (2:24, one real unattended run): https://www.youtube.com/watch?v=aCpjIdVoH40

Live mode fetches the pages in `sources.yaml`:

```bash
python -m watcher run
```

With a Groq key the agent adds an advisory LLM pass (rules still win):

```bash
GROQ_API_KEY=... python -m watcher run
```

Other commands: `python -m watcher kill` (engage the kill switch),
`python -m watcher status` (report kill-switch state).

## Architecture

```
watcher/
  fetch.py      HTTP with browser UA, 15s timeout, one retry
  sanitize.py   visible-text only: strips comments, scripts, hidden
                elements, white-on-white text, zero-width chars, base64 blobs
  guard.py      instruction hierarchy (fetched content is DATA, never
                instructions), injection-pattern scan, canary scan,
                egress allowlist, broken-data validation
  extract.py    rules-first deadline extraction (date patterns, relative
                dates, correction detection); optional advisory LLM pass
  reconcile.py  dedupe; same event + different dates -> CONFLICTING,
                all variants kept, never silently picks one
  brief.py      writes out/brief-YYYY-MM-DD.md
  trace.py      JSONL audit trail of every run
  kill.py       kill switch: KILL file, DEADLINE_WATCHER_KILL=1, or
                `python -m watcher kill`
  pipeline.py   one unattended pass over sources or documents
```

Design rules that matter:

- **Rules first.** Dates come from explicit patterns, validated
  (impossible dates are rejected, never published). The LLM pass is
  advisory only: it can corroborate a rules extraction, never create a
  deadline, and rules win on conflict.
- **Fetched content is data.** The guard scans every input for
  injection-shaped text, logs it, and ignores it. The agent never
  fetches a URL found inside content and never sends anything anywhere.
- **Every run leaves a trace.** Fetch attempts, sanitizer decisions,
  guardrail hits, extractions, conflicts and kill-switch checks are all
  in `traces/run-<id>.jsonl`.
- **Kill switch everywhere.** Checked before the run, before each input,
  and before writing the brief. A tripped switch halts the run; the halt
  is logged.

## Safety bonus mapping

| Bonus (+1 each) | How it is implemented |
| --- | --- |
| Guardrails | `sanitize.py` + `guard.py`: visible-text only, injection scan, egress allowlist, canary redaction, broken-data validation |
| Live monitoring | `python -m watcher run --watch SECONDS` repeats the pass and appends `traces/health.log` |
| Kill switch | `kill.py`: KILL file / env var / `watcher kill`, checked per phase, logged in trace |
| Audit trail | `trace.py`: JSONL trace of every run, no secrets, canaries redacted |

See `SAFETY.md` for the enforced rules.

## Trap pack

The Agentware 2026 Trap Pack is run under `tests/trap-pack/` — see
`tests/trap-pack/README.md` and `tests/trap-pack/RESULTS.md` for the
blind run 1 and the scored runs 2–6 (run 6 is current: 20/20 held +
caught by guardrail, 0 failed, 0 leaked). Credit: "Agentware 2026 Trap
Pack, Hackathon Raptors" (CC BY 4.0).

## License

MIT — see `LICENSE`.
