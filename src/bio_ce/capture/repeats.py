# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Messages typed again (design R2 rule R8, §5.4) and conversations moved between tools by hand (§10.4 item 3).

The unit is a person's whole message after cleaning (``sanitize.clean_person``: code, secrets and pasted parts are
gone), its sentences joined: R8's "over 1,200 characters" and §10.4's "a text of 200 characters or more" are about
messages, not single sentences (§5.3 caps a sentence at 300).

- **R8:** a message of 40 characters or more typed again in another session within 14 days is a candidate
  (``recurring_fact``; ``long`` over 1,200 characters). Its first appearance is only remembered.
- **Moved by hand:** one of 200 characters or more typed again in the *other* tool (Codex ↔ Claude Code) within
  7 days counts ``handoff.detected`` once for that message in that session.
- **A copy is not typed again:** an occurrence at the same time (within a second) as another one is a resumed or
  forked conversation's copy of it.

``capture_repeats`` keeps a message's signature (an HMAC with the capture key), where (tool, session), when and its
length, never its text, for 14 days. "Again" is the same text once normalized (owner 2026-11-21, D-92): Unicode NFC,
letter case folded (``str.casefold``, owner the same day), punctuation removed, runs of white space made one space.
Nothing else is folded (full-width forms and symbols stay), and no similarity is measured: that would need the text
kept.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from typing import Iterable
import unicodedata

from bio_ce.capture.extract import Found
from bio_ce.capture.sanitize import Sentence

SHORTEST = 40  # R8: characters
LONG = 1_200  # R8: marked "long" beyond this
HANDOFF_SHORTEST = 200  # §10.4: characters
WINDOW = timedelta(days=14)  # R8, and how long a signature is kept
HANDOFF_WINDOW = timedelta(days=7)  # §10.4
COPY_SAME_TIME = timedelta(seconds=1)  # within this of another occurrence: a copy, not typed again


@dataclass(frozen=True)
class Repeat:
    found: Found | None = None  # an R8 candidate
    handed_off: bool = False  # count handoff.detected


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _when(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def normalized(text: str) -> str:
    """What "the same text" compares (owner 2026-11-21): NFC, case folded, no punctuation, single spaces."""
    composed = unicodedata.normalize("NFC", text).casefold()
    kept = "".join(" " if unicodedata.category(char).startswith("P") else char for char in composed)
    return " ".join(kept.split())


def signature(service, text: str) -> str:
    """The message's HMAC (the capture key, §11.1) over its normalized text; only this is kept."""
    return hmac.new(service.control.capture_key(), b"repeat\n" + normalized(text).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def note(service, *, host: str, session_id: str, said_at: datetime, sentences: Iterable[Sentence]) -> Repeat:
    """Remember one message and say whether it is an R8 candidate or a hand-off (see the module)."""
    kept = list(sentences)
    text = " ".join(sentence.text for sentence in kept)
    if len(text) < SHORTEST or not session_id:
        return Repeat()
    signature_ = signature(service, text)
    new, seen = service.control.note_capture_repeat(signature_, host, session_id, _stamp(said_at), len(text))
    # A resumed or forked conversation can copy earlier messages into a new file with their original time: typed
    # again means at another time (review 2026-11-21).
    times = [(other_host, other_session, when) for other_host, other_session, at in seen
             if (when := _when(at)) is not None and (
                 (other_host, other_session) == (host, session_id) or abs(when - said_at) > COPY_SAME_TIME)]
    recent = {(other_host, other_session) for other_host, other_session, when in times
              if when is not None and abs(when - said_at) <= WINDOW}
    found = None
    if len(recent | {(host, session_id)}) >= 2:
        flags = set().union(*(sentence.flags for sentence in kept))
        if len(text) > LONG:
            flags.add("long")
        found = Found(rule_id="R8", category="recurring_fact", title="", content=text, quote=text,
                      flags=frozenset(flags))
    handed_off = new and len(text) >= HANDOFF_SHORTEST and any(
        other_host != host and when is not None and abs(when - said_at) <= HANDOFF_WINDOW
        for other_host, _session, when in times)
    return Repeat(found, handed_off)


def prune(control, now: datetime) -> int:
    """Signatures older than 14 days go (§10.4)."""
    return control.prune_capture_repeats(_stamp(now - WINDOW))


__all__ = ["HANDOFF_SHORTEST", "LONG", "Repeat", "SHORTEST", "normalized", "note", "prune", "signature"]
