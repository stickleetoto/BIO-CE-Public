# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Revision authors in the app's words (owner instruction 2026-11-21, work A-6).

The drawer's line "Codex가 저장 · 사용자가 앱에서 수정" (who wrote the first revision, who wrote the current one) and
the author on each History row. An AI author is named by the tool BIO CE made the connection for; the model's own
report is never shown as the author. Nothing here reads stored keys out loud: unknown values read as "unknown".
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from bio_ce.authorship import AI, AI_HOSTS, REVERT
from bio_ce.ui.i18n import t


def _key(author: Mapping[str, Any]) -> str:
    kind = author.get("kind")
    if kind == AI:
        host = author.get("host")
        return host if host in AI_HOSTS else "ai"
    return kind if kind in ("user_app", "import", "capture", "revert", "curation", "multiple") else "unknown"


def who(author: Mapping[str, Any]) -> str:
    """The author as the subject of "saved" / "changed" ("Codex가", "you in the app")."""
    return t(f"hub.author.by.{_key(author)}")


def name(author: Mapping[str, Any]) -> str:
    """The author's name on its own (a History row); several authors are named in brackets (owner A2)."""
    key = _key(author)
    if key == "multiple":
        listed = author.get("authors")
        names = ", ".join(name(entry) for entry in listed if isinstance(entry, Mapping)) \
            if isinstance(listed, list) else ""
        return t("hub.author.name.multiple", names=names)
    return t(f"hub.author.name.{key}")


def summary(authors: Sequence[Mapping[str, Any]]) -> str:
    """"Saved by Codex · changed by you in the app": the first revision's author, and the current one's when there
    is more than one revision."""
    if not authors:
        return ""
    line = t("hub.author.saved", who=who(authors[0]))
    if len(authors) > 1:
        line += " · " + t("hub.author.changed", who=who(authors[-1]))
    return line


def revision_text(author: Mapping[str, Any], numbers: Mapping[str, tuple[int, Mapping[str, Any]]]) -> str:
    """A History row's author; an undo also names the revision it put back and that revision's own author."""
    text = name(author)
    if author.get("kind") == REVERT and author.get("reverted_to") in numbers:
        number, target = numbers[author["reverted_to"]]
        text += " · " + t("hub.author.revert_of", number=number, who=name(target))
    return text


__all__ = ["name", "revision_text", "summary", "who"]
