# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Which records of a conversation file hold text a person typed (design R2 §3.4) and the AI's text before a short
reply (§3.5). Pure functions over one parsed record; no file is read here (stage C1's ``sources.py`` reads files,
the format check counts with these). Neither host documents these formats (§2: internal formats), so anything
unknown is ignored, never an error.

**Claude Code** (one JSON object a line):

- a person's text: ``type == "user"``; not ``isSidechain``, ``isMeta`` or ``isCompactSummary``; no
  ``toolUseResult``; ``origin.kind`` is ``"human"`` or missing; ``message.content`` as a string, or its ``text``
  blocks. A text that starts with a tag (``<task-notification>``, ``<command-name>``, ``<system-reminder>`` …) is
  dropped whole; ``<system-reminder>…</system-reminder>`` and ``<pasted_content …>…</pasted_content>`` parts inside
  a text are cut out (D8) and the rest is kept.
- the AI's text: ``type == "assistant"``, not ``isSidechain``, its ``text`` blocks only (never ``thinking`` or
  ``tool_use``).

**Codex** (``{timestamp, type, ordinal, payload}`` a line): only a file whose ``session_meta`` has
``thread_source == "user"``; a person's text is a ``response_item`` ``message`` of ``role == "user"``, its
``input_text`` items that don't start with a tag; the AI's text is the ``output_text`` of ``role == "assistant"``.
``reasoning``, ``function_call``, ``custom_tool_call`` and ``compacted`` records are never read for text.

Lines are filtered by bytes before they are parsed (``worth_parsing``).
"""

from __future__ import annotations

import re
from typing import Any, Mapping

CLAUDE = "claude-code"
CODEX = "codex"
_TAG_START = re.compile(r"^\s*<[A-Za-z][\w:-]*[\s>/]")
_CUT = re.compile(r"<system-reminder>.*?</system-reminder>|<pasted_content\b[^>]*>.*?</pasted_content>", re.DOTALL)
_WORTH = {CLAUDE: (b'"type":"user"', b'"type": "user"', b'"type":"assistant"', b'"type": "assistant"'),
          CODEX: (b'"type":"message"', b'"type": "message"', b'"type":"session_meta"', b'"type": "session_meta"')}


def worth_parsing(host: str, line: bytes) -> bool:
    """Whether a raw line may hold conversation text at all (most lines are tool results and request copies)."""
    return any(marker in line for marker in _WORTH[host])


def _clean(text: str) -> str | None:
    """Pasted parts and reminders are cut out first (D8: a person's words around a paste are kept); what then
    starts with a tag is a notice, not a person's text."""
    # Line breaks stay (2026-11-21): the cleaning splits sentences and finds code blocks by lines, and a secret on
    # one line must not take the next line's sentence with it. Spaces inside a line are collapsed.
    lines = [" ".join(line.split()) for line in _CUT.sub(" ", text).splitlines()]
    kept = "\n".join(line for line in lines if line)
    if not kept or _TAG_START.match(kept):
        return None
    return kept


def _texts(content: Any, kind: str) -> list[str]:
    if isinstance(content, str):
        return [content] if kind == "text" else []
    if not isinstance(content, list):
        return []
    return [str(block.get("text") or "") for block in content
            if isinstance(block, Mapping) and block.get("type") == kind and isinstance(block.get("text"), str)]


def claude_person_text(record: Mapping[str, Any]) -> str | None:
    """The text a person typed in this Claude Code record, cleaned of tags and pasted parts, or None."""
    if record.get("type") != "user" or any(record.get(flag) is True
                                           for flag in ("isSidechain", "isMeta", "isCompactSummary")):
        return None
    if "toolUseResult" in record:
        return None
    origin = record.get("origin")
    if origin is not None and (not isinstance(origin, Mapping) or origin.get("kind") not in (None, "human")):
        return None
    message = record.get("message")
    if not isinstance(message, Mapping):
        return None
    parts = [cleaned for text in _texts(message.get("content"), "text") if (cleaned := _clean(text))]
    return " ".join(parts) or None


def claude_ai_text(record: Mapping[str, Any]) -> str | None:
    """The AI's text in this Claude Code record (its text blocks), or None."""
    if record.get("type") != "assistant" or record.get("isSidechain") is True:
        return None
    message = record.get("message")
    if not isinstance(message, Mapping):
        return None
    parts = [text.strip() for text in _texts(message.get("content"), "text") if text.strip()]
    return "\n".join(parts) or None


def codex_thread_source(record: Mapping[str, Any]) -> str | None:
    """``thread_source`` of a Codex ``session_meta`` record (the first line), or None for any other record."""
    if record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    return str(payload.get("thread_source") or "") if isinstance(payload, Mapping) else ""


def _codex_message(record: Mapping[str, Any], role: str) -> list[Any]:
    if record.get("type") != "response_item":
        return []
    payload = record.get("payload")
    if not isinstance(payload, Mapping) or payload.get("type") != "message" or payload.get("role") != role:
        return []
    content = payload.get("content")
    return content if isinstance(content, list) else []


def codex_person_text(record: Mapping[str, Any]) -> str | None:
    """The text a person typed in this Codex record (its untagged input_text items), or None. Only call it for a
    file whose thread_source is "user"."""
    parts = []
    for item in _codex_message(record, "user"):
        if isinstance(item, Mapping) and item.get("type") == "input_text" and isinstance(item.get("text"), str):
            cleaned = _clean(item["text"])
            if cleaned:
                parts.append(cleaned)
    return " ".join(parts) or None


def codex_ai_text(record: Mapping[str, Any]) -> str | None:
    parts = [str(item["text"]).strip() for item in _codex_message(record, "assistant")
             if isinstance(item, Mapping) and item.get("type") == "output_text" and isinstance(item.get("text"), str)
             and str(item["text"]).strip()]
    return "\n".join(parts) or None


__all__ = ["CLAUDE", "CODEX", "claude_ai_text", "claude_person_text", "codex_ai_text", "codex_person_text",
           "codex_thread_source", "worth_parsing"]
