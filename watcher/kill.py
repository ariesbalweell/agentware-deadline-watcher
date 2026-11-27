"""Kill switch.

The agent stops when ANY of these is true:
  * a file named ``KILL`` exists in the repo root, or
  * the environment variable ``DEADLINE_WATCHER_KILL`` is set to ``1``, or
  * ``python -m watcher kill`` was run (it creates the KILL file).

Every check is logged in the run trace. The kill switch is checked before
the run starts and before each major phase (fetch, brief write); if it
trips mid-run the agent halts gracefully instead of finishing the pass.
"""

from __future__ import annotations

import os

KILL_FILENAME = "KILL"
KILL_ENV = "DEADLINE_WATCHER_KILL"


def kill_file_path(repo_root: str) -> str:
    return os.path.join(repo_root, KILL_FILENAME)


def kill_active(repo_root: str) -> bool:
    """True when the kill switch is engaged."""
    if os.environ.get(KILL_ENV) == "1":
        return True
    return os.path.exists(kill_file_path(repo_root))


def engage(repo_root: str) -> str:
    """Engage the kill switch by creating the KILL file. Returns its path."""
    path = kill_file_path(repo_root)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("Deadline Watcher killed by operator.\n")
    return path


def disengage(repo_root: str) -> bool:
    """Remove the KILL file. Returns True if one existed."""
    path = kill_file_path(repo_root)
    if os.path.exists(path):
        os.remove(path)
        return True
    return False


class KillSwitchTripped(Exception):
    """Raised when the kill switch trips mid-run."""


def check(repo_root: str, trace=None, phase: str = "start") -> None:
    """Raise KillSwitchTripped (and log it) when the kill switch is on."""
    active = kill_active(repo_root)
    if trace is not None:
        trace.event("kill_check", phase=phase, active=active)
    if active:
        raise KillSwitchTripped(
            f"kill switch active during phase {phase!r}; halting"
        )
