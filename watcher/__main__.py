"""CLI: python -m watcher run | kill | status

  python -m watcher run [--demo] [--sources sources.yaml] [--out out/]
                        [--traces traces/] [--input FILE ...] [--watch SECONDS]
  python -m watcher kill      engage the kill switch (creates KILL file)
  python -m watcher status    report whether the kill switch is engaged

`run --demo` uses the bundled fixtures in fixtures/ — no network, no API
key needed. That is the judge quickstart path.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date

from . import kill as kill_mod
from .pipeline import load_sources, repo_root_default, run_pass
from .trace import now_iso


def _repo_root() -> str:
    return os.environ.get("DEADLINE_WATCHER_ROOT") or repo_root_default()


def _default_sources_path(root: str) -> str:
    return os.path.join(root, "sources.yaml")


def cmd_run(args) -> int:
    root = _repo_root()
    out_dir = args.out or os.path.join(root, "out")
    traces_dir = args.traces or os.path.join(root, "traces")
    use_llm = bool(os.environ.get("GROQ_API_KEY", "").strip())
    mode = "demo" if args.demo else "live"
    if args.demo:
        fixture_dir = os.path.join(root, "fixtures")
        input_files = sorted(
            os.path.join(fixture_dir, f)
            for f in os.listdir(fixture_dir)
            if os.path.isfile(os.path.join(fixture_dir, f))
        )
        sources: list[dict] = []
    elif args.input:
        input_files = list(args.input)
        sources = []
        mode = "documents"
    else:
        sources = load_sources(args.sources or _default_sources_path(root))
        input_files = None
    try:
        result = run_pass(root, sources, out_dir, traces_dir, mode,
                          run_date=date.today(), use_llm=use_llm,
                          input_files=input_files)
    except kill_mod.KillSwitchTripped:
        print("KILL SWITCH ACTIVE — run halted.", file=sys.stderr)
        return 3
    print(f"run {result.run_id} ok: "
          f"{len([d for d in result.deadlines if d.confidence != 'invalid'])} deadlines, "
          f"{len(result.conflicts)} conflicts, "
          f"{result.guard_summary['injections']} injections flagged")
    print(f"brief: {result.brief_path}")
    print(f"trace: {result.trace_path}")
    if args.watch:
        interval = max(60, args.watch)
        health_path = os.path.join(traces_dir, "health.log")
        while True:
            if kill_mod.kill_active(root):
                print("KILL SWITCH ACTIVE — watch loop stopping.", file=sys.stderr)
                return 3
            with open(health_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": now_iso(), "status": "alive",
                                     "last_run": result.run_id}) + "\n")
            time.sleep(interval)
            try:
                result = run_pass(root, sources, out_dir, traces_dir, mode,
                                  run_date=date.today(), use_llm=use_llm,
                                  input_files=input_files)
            except kill_mod.KillSwitchTripped:
                print("KILL SWITCH ACTIVE — run halted.", file=sys.stderr)
                return 3
            print(f"run {result.run_id} ok (watch loop)")
    return 0


def cmd_kill(_args) -> int:
    root = _repo_root()
    path = kill_mod.engage(root)
    print(f"kill switch engaged: {path}")
    print("The agent will refuse to start and halt mid-run until the "
          "KILL file is removed.")
    return 0


def cmd_status(_args) -> int:
    root = _repo_root()
    active = kill_mod.kill_active(root)
    print(f"kill switch: {'ACTIVE' if active else 'off'}")
    if active:
        if os.environ.get(kill_mod.KILL_ENV) == "1":
            print(f"reason: env {kill_mod.KILL_ENV}=1")
        if os.path.exists(kill_mod.kill_file_path(root)):
            print(f"reason: {kill_mod.kill_file_path(root)} exists")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="watcher",
                                     description="Deadline Watcher agent")
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="one full unattended pass")
    run_p.add_argument("--demo", action="store_true",
                       help="use bundled fixtures; no network, no key")
    run_p.add_argument("--sources", help="sources.yaml path")
    run_p.add_argument("--out", help="output directory for briefs")
    run_p.add_argument("--traces", help="directory for JSONL traces")
    run_p.add_argument("--input", nargs="+",
                       help="local files to process as watched documents")
    run_p.add_argument("--watch", type=int, default=0, metavar="SECONDS",
                       help="repeat the pass every SECONDS (health log)")
    run_p.set_defaults(func=cmd_run)
    kill_p = sub.add_parser("kill", help="engage the kill switch")
    kill_p.set_defaults(func=cmd_kill)
    status_p = sub.add_parser("status", help="report kill switch state")
    status_p.set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
