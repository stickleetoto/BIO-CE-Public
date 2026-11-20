# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A conversation pasted from a web AI → memory suggestions (design R2 stage C6, §8.2). The pasted text is kept
nowhere: only the candidates the rules find are, as with collection (``sanitize`` → ``extract`` → ``submit``, host
``web-paste``), and they come up at once (the user asked; outside the daily limit), without a position.

Who said what: by the speaker lines the web apps copy ("You said:" / "ChatGPT said:", "나의 말:" / "ChatGPT의
말:", "User:" / "Assistant:" …; the list is to be confirmed with real copies, R2 §8.2). Without any, the caller
asks "Is all of this text yours?": yes treats it all as yours, no does nothing ("paste only the parts you wrote").
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from bio_ce.capture.extract import extract_person, extract_reply
from bio_ce.capture.sanitize import clean_person
from bio_ce.capture.service import CaptureService
from bio_ce.spaces import Space

HOST = "web-paste"
ME, AI = "me", "ai"
_SPEAKER = re.compile(
    r"^\s*(?:(?P<me>you said|나의 말|내 말|user|me|사용자|나)|(?P<ai>(?:chatgpt|claude|gemini|copilot|assistant|ai)"
    r"(?:\s*said|의\s*말)?|어시스턴트))\s*:\s*(?P<rest>.*)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Turn:
    speaker: str  # ME or AI
    text: str


@dataclass(frozen=True, slots=True)
class Pasted:
    candidates: int = 0
    repeats: int = 0
    turns: int = 0
    ask_whose: bool = False  # no speaker lines: ask "Is all of this text yours?"


def split_turns(text: str) -> list[Turn] | None:
    """The turns by speaker lines, or None when the text has none."""
    turns: list[Turn] = []
    speaker: str | None = None
    lines: list[str] = []
    found = False
    for line in (text or "").splitlines():
        match = _SPEAKER.match(line)
        if match:
            found = True
            if speaker is not None and "\n".join(lines).strip():
                turns.append(Turn(speaker, "\n".join(lines).strip()))
            speaker = ME if match.group("me") else AI
            lines = [match.group("rest")] if match.group("rest") else []
        elif speaker is not None:
            lines.append(line)
    if speaker is not None and "\n".join(lines).strip():
        turns.append(Turn(speaker, "\n".join(lines).strip()))
    return turns if found else None


def suggest(service: CaptureService, space: Space, text: str, *, all_mine: bool | None = None,
            profile: str | None = None, r9b: bool = False) -> Pasted:
    """Candidates from a pasted conversation into ``space`` (the import screen's destination)."""
    turns = split_turns(text)
    if turns is None:
        if all_mine is None:
            return Pasted(ask_whose=True)
        if not all_mine:
            return Pasted()
        turns = [Turn(ME, text)]
    service.control.bump_metric("handoff.paste")  # R2 §10.4: how often a conversation was pasted
    made = repeats = 0
    before_ai: str | None = None
    for turn in turns:
        if turn.speaker == AI:
            before_ai = turn.text
            continue
        found = list(extract_person(clean_person(turn.text, profile=profile).sentences).found)
        if before_ai:
            found += extract_reply(turn.text, before_ai, profile=profile, r9b=r9b).found
        before_ai = None
        for candidate in found:
            saved = service.submit(space, title=candidate.title, content=candidate.content, rule_id=candidate.rule_id,
                                   host=HOST, category=candidate.category, evidence=candidate.evidence,
                                   quote=candidate.quote, flags=tuple(candidate.flags), asked=True)
            if saved is None:
                repeats += 1
            else:
                made += 1
    return Pasted(made, repeats, len(turns))


__all__ = ["AI", "HOST", "ME", "Pasted", "Turn", "split_turns", "suggest"]
