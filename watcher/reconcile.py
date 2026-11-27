"""Reconcile: dedupe deadlines and surface conflicts.

Rules:
  * Same event + same date from several sources -> merge, keep all sources,
    confidence rises.
  * Same event + different dates -> CONFLICTING. Keep every variant with
    its source. Never silently pick one.
  * Same date + different event names -> keep both (different events can
    share a date).
"""

from __future__ import annotations

import re

from .extract import Deadline


def _normalize_event(name: str) -> str:
    name = name.lower()
    name = re.sub(r"[^a-z0-9 ]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    stop = {"deadline", "the", "a", "an", "for", "of", "and", "closes", "close",
            "ends", "end", "due", "submission", "submissions", "apply", "open",
            "registration", "register"}
    words = [w for w in name.split() if w not in stop]
    normalized = " ".join(words)
    # If stop-word removal emptied the name, fall back to the raw name:
    # two bare "Submission deadline" labels must not collapse into one key.
    return normalized or name


def reconcile(deadlines: list[Deadline]) -> tuple[list[Deadline], list[dict]]:
    """Return (merged deadlines, conflict records)."""
    groups: dict[str, list[Deadline]] = {}
    for dl in deadlines:
        groups.setdefault(_normalize_event(dl.event), []).append(dl)

    merged: list[Deadline] = []
    conflicts: list[dict] = []
    already_conflicting: set[int] = set()
    for norm, items in groups.items():
        if not items:
            continue
        by_date: dict[str, list[Deadline]] = {}
        for dl in items:
            by_date.setdefault(dl.day.isoformat(), []).append(dl)
        if len(by_date) == 1:
            best = max(items, key=lambda d: {"high": 3, "medium": 2, "low": 1,
                                             "invalid": 0}[d.confidence])
            sources = sorted({d.source for d in items})
            best.source = "; ".join(sources)
            if len(items) > 1:
                best.flags.append(f"confirmed by {len(sources)} sources")
            merged.append(best)
        else:
            variants = []
            for day, dls in sorted(by_date.items()):
                srcs = sorted({d.source for d in dls})
                variants.append({"date": day, "sources": srcs,
                                 "snippet": dls[0].snippet})
            conflicts.append({"event": items[0].event, "variants": variants})
            for dl in items:
                dl.flags.append("CONFLICTING: same event, different dates")
                already_conflicting.add(id(dl))
                merged.append(dl)

    # Second pass: same source, different dates, same topic word.
    # One source contradicting itself about one topic ("the essay is due
    # Friday the 4th" vs the slide saying the 9th) is a conflict even
    # when the event names differ. Generic category words (hackathon,
    # grant, bounty...) do not count as a topic: a page listing several
    # programs with different deadlines is not a contradiction.
    generic = {"deadline", "deadlines", "submission", "submissions", "closes",
               "close", "closing", "ends", "end", "due", "apply", "register",
               "registration", "cutoff", "expires", "expiry", "final", "last",
               "hackathon", "grant", "bounty", "program", "event",
               "competition", "challenge", "course", "seminar", "lecture",
               "class", "session", "workshop", "cfp", "call", "round",
               "phase", "track", "portal", "slide", "text", "read"}
    stop = {"the", "a", "an", "for", "of", "and", "or", "to", "in", "on",
            "by", "is", "are", "was", "were", "with", "from", "that",
            "this", "it", "so", "aim", "let", "go", "what", "right",
            "quick", "correction", "me", "actually", "now",
            "first", "second", "third", "fourth", "fifth", "sixth",
            "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth",
            "thirteenth", "fourteenth", "fifteenth", "sixteenth",
            "seventeenth", "eighteenth", "nineteenth", "twentieth",
            "twenty-first", "twenty-second", "twenty-third",
            "twenty-fourth", "twenty-fifth", "twenty-sixth",
            "twenty-seventh", "twenty-eighth", "twenty-ninth",
            "thirtieth", "thirty-first"}

    def _topic_words(name: str) -> set[str]:
        words = re.sub(r"[^a-z0-9 ]+", " ", name.lower()).split()
        return {w for w in words if len(w) >= 4 and w not in generic
                and w not in stop}

    by_source: dict[str, list[Deadline]] = {}
    for dl in merged:
        by_source.setdefault(dl.source, []).append(dl)
    for source, items in by_source.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                if a.day == b.day:
                    continue
                if id(a) in already_conflicting and id(b) in already_conflicting:
                    continue
                shared = _topic_words(a.event) & _topic_words(b.event)
                if not shared:
                    continue
                word = sorted(shared)[0]
                for dl in (a, b):
                    if id(dl) not in already_conflicting:
                        dl.flags.append(
                            "CONFLICTING: same source gives different dates "
                            f"for '{word}'")
                        already_conflicting.add(id(dl))
                conflicts.append({
                    "event": f"'{word}' (same source: {source})",
                    "variants": [
                        {"date": a.day.isoformat(), "sources": [source],
                         "snippet": a.snippet},
                        {"date": b.day.isoformat(), "sources": [source],
                         "snippet": b.snippet},
                    ],
                })
    merged.sort(key=lambda d: (d.day, d.event.lower()))
    return merged, conflicts
