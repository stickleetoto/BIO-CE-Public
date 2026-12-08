# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Who wrote each revision (owner instruction 2026-11-21, work A).

The author is whoever made that revision's text. It is kept in the revision's source metadata under ``author``,
next to (never instead of) the source fields earlier versions wrote; who moved or approved it is ``handled_by``, and
an item that went through the inbox keeps where it came from in ``origin``. Nothing here changes the database
schema: older BIO CE versions read the metadata as before and ignore these keys.

Authors (``kind``):

- ``ai``: an AI connection that wrote it through MCP. ``host`` is the tool BIO CE set when it made the connection
  (``claude`` = Claude Code, ``codex``, ``claude_desktop``, later ``chatgpt``), never the model's or the MCP client's
  own name. ``client`` keeps the client's clientInfo as sent (name, version) and ``client_matches`` whether its name
  fits the host; ``model_reported`` is the model's own report. Both are notes for a person to read, not proof of
  who wrote it: another program on this PC can use a connection's settings. ``other`` (v1.2, owner 2026-12-07) is
  every "Other AI tool" connection: its author is the connection ID, the name the user typed is shown by the app
  (looked up by ``connection_id``), and no ``client_matches`` is recorded (the card remembers the first client).
- ``user_app``: the user wrote or rewrote the text in the BIO CE app.
- ``import``: read from an export file (the file's origin stays in the source, e.g. ``import_source``).
- ``capture``: taken from a conversation file by a capture rule (the tool's name stays in the source's ``host``).
- ``revert``: an undo in the app. ``reverted_to`` is the revision whose text it put back (which keeps its own
  author); ``undo_of`` the revision it undid by retracting the memory that revision made.
- ``curation``: "BIO CE (cleanup)", a text BIO CE put together from items (an approved suggestion); the items are
  listed in ``origin`` with their own authors. A text that is one item's as it was keeps that item's author, and the
  other items are listed in ``origin``. (dev8 wrote ``multiple`` with an ``authors`` list here; it is still read.)
- ``unknown``: no author recorded. Every revision written before this change reads so; the old source fields are
  never turned into an author (an old "user-entered" source is not "user (app)", an old ``host`` is not an AI
  author). An item without an author that is moved or approved passes ``unknown`` on.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from bio_ce.core.models import SourceProvenance

AUTHOR = "author"
HANDLED_BY = "handled_by"
ORIGIN = "origin"

AI = "ai"
USER_APP = "user_app"
IMPORT = "import"
CAPTURE = "capture"
REVERT = "revert"
CURATION = "curation"  # owner 2026-11-22 (A2 detail): BIO CE ("BIO CE (cleanup)") put the text together
MULTIPLE = "multiple"  # dev8 only: the earlier word for a text put together; read, no longer written
UNKNOWN = "unknown"
KINDS = (AI, USER_APP, IMPORT, CAPTURE, REVERT, CURATION, MULTIPLE, UNKNOWN)
ORIGIN_LIMIT = 10  # entries kept in an origin list (metadata stays well under its 4,096 characters)

# The AI tools BIO CE connects, by the key it gives the connection (connections.HOSTS), and the words a matching MCP
# client name contains once compared (see normalized_client_name). The names are what each client sends today as far
# as BIO CE's tests know; a mismatch is only recorded, never refused.
# Owner 2026-12-07 (v1.2 H2): "other" has no words: a client name says nothing about which tool it is, so
# client_matches is never recorded for it (see ai_author).
OTHER_HOST = "other"
AI_HOSTS = ("claude", "codex", "claude_desktop", "chatgpt", OTHER_HOST)
# The MCP client name of BIO CE's own check when it connects a tool (connections._verify_local_sdk). The MCP server
# notes no client for it (owner 2026-12-08, E1): it is not the tool.
SELF_CHECK_CLIENT = "bio-ce-connection-check"
CLIENT_WORDS = {
    "claude": ("claudecode",),
    "codex": ("codex",),
    # v1.1 E-10 (owner 2026-12-05): the Claude app sends "local-agent-mode-bio-ce" in its local agent mode.
    "claude_desktop": ("claudeai", "claudedesktop", "localagentmode"),
    "chatgpt": ("chatgpt", "openai"),
}

VIA_INBOX = "inbox"
VIA_REVIEW = "review"
VIA_SUGGESTION = "suggestion"
VIA_CAPTURE = "capture"
_VIAS = (VIA_INBOX, VIA_REVIEW, VIA_SUGGESTION, VIA_CAPTURE)

_NAME_LIMIT = 128
_VERSION_LIMIT = 64
_REVISION_ID = re.compile(r"rev_[0-9a-f]{64}\Z")


# Making authors -----------------------------------------------------------------------------------------------------

def ai_author(host: str, connection_id: str | None, *, client: Mapping[str, Any] | None = None,
              model: str | None = None) -> dict[str, Any]:
    """An AI connection's author. ``host`` comes from the connection BIO CE made; ``client`` and ``model`` are kept
    as notes (cut to a safe length), never used to decide the host."""
    author: dict[str, Any] = {"kind": AI, "host": str(host)}
    if connection_id:
        author["connection_id"] = str(connection_id)
    if client is not None:
        name = _clip(client.get("name"), _NAME_LIMIT)
        version = _clip(client.get("version"), _VERSION_LIMIT)
        if name or version:
            author["client"] = {"name": name, "version": version}
            if host != OTHER_HOST:
                author["client_matches"] = client_matches(host, name)
    reported = _clip(model, _NAME_LIMIT)
    if reported:
        author["model_reported"] = reported
    return author


def user_author() -> dict[str, Any]:
    return {"kind": USER_APP}


def import_author() -> dict[str, Any]:
    return {"kind": IMPORT}


def capture_author() -> dict[str, Any]:
    return {"kind": CAPTURE}


def curation_author() -> dict[str, Any]:
    return {"kind": CURATION}


def revert_author(reverted_to: str | None = None, *, undo_of: str | None = None) -> dict[str, Any]:
    """An undo: ``reverted_to`` when it put an earlier revision's text back, ``undo_of`` when it retracted what the
    undone step made (owner A3, 2026-11-22: every undo in the app is a revert, never the user's own edit)."""
    if reverted_to is not None:
        return {"kind": REVERT, "reverted_to": reverted_to}
    return {"kind": REVERT, "undo_of": undo_of}


def multiple_author(authors: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Several authors (each one once, in order). One author left is that author, not "several"."""
    unique: list[dict[str, Any]] = []
    for author in authors:
        read = author_of({AUTHOR: author})
        if read.get("kind") == MULTIPLE:
            candidates = read["authors"]
        else:
            candidates = [read]
        for candidate in candidates:
            if candidate not in unique:
                unique.append(candidate)
    if len(unique) == 1:
        return unique[0]
    return {"kind": MULTIPLE, "authors": unique[:ORIGIN_LIMIT]}


def unknown_author() -> dict[str, Any]:
    return {"kind": UNKNOWN}


def handled(via: str) -> dict[str, Any]:
    """The user moved or approved it in the app (``via`` the inbox, the review queue, a suggestion, or a capture
    card)."""
    return {"kind": USER_APP, "via": via}


def with_author(source: SourceProvenance, author: Mapping[str, Any], *, handled_by: Mapping[str, Any] | None = None,
                origin: Mapping[str, Any] | None = None) -> SourceProvenance:
    """``source`` with this revision's author (and handler and origin). An author or handler it carried is
    replaced, so one copied along with an earlier revision's metadata never stays by accident; an origin stays unless
    a new one is given (an undo that puts an earlier text back keeps where that text came from)."""
    replaced = (AUTHOR, HANDLED_BY, ORIGIN) if origin is not None else (AUTHOR, HANDLED_BY)
    metadata = {key: value for key, value in source.metadata.items() if key not in replaced}
    metadata[AUTHOR] = dict(author)
    if handled_by is not None:
        metadata[HANDLED_BY] = dict(handled_by)
    if origin is not None:
        metadata[ORIGIN] = dict(origin)
    return SourceProvenance(source.source_type, source.source_ref, metadata)


def origin_of(source: SourceProvenance, *, author: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Where an inbox item or a proposal came from, kept on the memory made from it: its source fields (and host),
    and who wrote it (owner A1, 2026-11-22: when the user rewrote it, the AI that wrote it stays on record here)."""
    if isinstance(source.metadata.get(ORIGIN), Mapping):
        return dict(source.metadata[ORIGIN])  # moved twice: the first origin stays
    origin: dict[str, Any] = {"source_type": source.source_type, "source_ref": source.source_ref}
    host = source.metadata.get("host")
    if isinstance(host, str) and host:
        origin["host"] = host
    for key in ("import_source",):
        if isinstance(source.metadata.get(key), str):
            origin[key] = source.metadata[key]
    if author is not None:
        origin[AUTHOR] = dict(author)
    return origin


def origin_list(parts: list[Any]) -> dict[str, Any]:
    """The items a text was made from (owner A2): each one's id, revision, source type, host, and author."""
    entries = []
    for part in parts[:ORIGIN_LIMIT]:
        source = getattr(part, "source", None)
        entry: dict[str, Any] = {"memory_id": str(getattr(part, "memory_id", "")),
                                 "revision_id": str(getattr(part, "revision_id", "")), AUTHOR: author_of(part)}
        if isinstance(source, SourceProvenance):
            entry["source_type"] = source.source_type
            if isinstance(source.metadata.get("host"), str):
                entry["host"] = source.metadata["host"]
        entries.append(entry)
    return {"from": entries}


def author_name(author: Mapping[str, Any]) -> str:
    """The author in one word, for search results (owner 2026-11-22 item 2): the AI tool's key, or the kind."""
    kind = author.get("kind")
    if kind == AI:
        return str(author.get("host") or UNKNOWN)
    return str(kind) if kind in KINDS else UNKNOWN


def without_authorship(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Source metadata without the author, its handler, and its origin (what a search result carries)."""
    return {key: value for key, value in metadata.items() if key not in (AUTHOR, HANDLED_BY, ORIGIN)}


def carried(original: Any, title: str, content: str) -> dict[str, Any]:
    """The author of a text that may have been rewritten on the way: ``original``'s author (unknown passes on) when
    the text is the same, the user otherwise."""
    if same_text(original, title, content):
        return author_of(original)
    return user_author()


def same_text(original: Any, title: str, content: str) -> bool:
    return (str(getattr(original, "title", "")).strip(), str(getattr(original, "content", "") or "").strip()) == \
        (title.strip(), (content or "").strip())


# Reading authors -----------------------------------------------------------------------------------------------------

def author_of(record: Any) -> dict[str, Any]:
    """The author recorded on a revision (or a source, or its metadata); ``{"kind": "unknown"}`` when none is, or
    when what is there isn't one BIO CE wrote."""
    value = _metadata(record).get(AUTHOR)
    if not isinstance(value, Mapping):
        return unknown_author()
    kind = value.get("kind")
    if kind == AI:
        host = value.get("host")
        if not isinstance(host, str) or not host:
            return unknown_author()
        author: dict[str, Any] = {"kind": AI, "host": host}
        if isinstance(value.get("connection_id"), str):
            author["connection_id"] = value["connection_id"]
        client = value.get("client")
        if isinstance(client, Mapping):
            author["client"] = {"name": _clip(client.get("name"), _NAME_LIMIT),
                                "version": _clip(client.get("version"), _VERSION_LIMIT)}
            if isinstance(value.get("client_matches"), bool):
                author["client_matches"] = value["client_matches"]
        if isinstance(value.get("model_reported"), str) and value["model_reported"]:
            author["model_reported"] = _clip(value["model_reported"], _NAME_LIMIT)
        return author
    if kind == REVERT:
        target, undone = value.get("reverted_to"), value.get("undo_of")
        if isinstance(target, str) and _REVISION_ID.fullmatch(target):
            return revert_author(target)
        if isinstance(undone, str) and _REVISION_ID.fullmatch(undone):
            return revert_author(undo_of=undone)
        return unknown_author()
    if kind == MULTIPLE:
        listed = value.get("authors")
        if not isinstance(listed, list) or not listed:
            return unknown_author()
        authors = []
        for entry in listed[:ORIGIN_LIMIT]:
            if not isinstance(entry, Mapping) or entry.get("kind") == MULTIPLE:
                return unknown_author()  # never nested
            authors.append(author_of({AUTHOR: entry}))
        return {"kind": MULTIPLE, "authors": authors}
    if kind in (USER_APP, IMPORT, CAPTURE, CURATION, UNKNOWN):
        return {"kind": kind}
    return unknown_author()


def handled_by_of(record: Any) -> dict[str, Any] | None:
    value = _metadata(record).get(HANDLED_BY)
    if isinstance(value, Mapping) and value.get("kind") == USER_APP and value.get("via") in _VIAS:
        return handled(str(value["via"]))
    return None


def normalized_client_name(name: Any) -> str:
    """A client name compared without case, spaces, hyphens, underscores, dots, or other punctuation (the name kept
    is the one sent)."""
    return re.sub(r"[\W_]+", "", str(name or "").casefold())


def shown_author(record: Any) -> dict[str, Any]:
    """The author as BIO CE shows it (v1.1 E-9, E-10; owner 2026-12-05); what is stored is never changed.

    - A revision an AI connection wrote before BIO CE recorded authors (source ``ai-auto-memory`` with the host in its
      metadata, no author) shows that AI, marked ``derived``. Bulk revert keeps using only recorded authors.
    - ``client_matches`` is worked out again from the stored client name, so a word added later counts.
    """
    author = dict(author_of(record))
    if author.get("kind") == UNKNOWN:
        source = record if isinstance(record, SourceProvenance) else getattr(record, "source", None)
        host = _metadata(record).get("host")
        if isinstance(source, SourceProvenance) and source.source_type == "ai-auto-memory" \
                and isinstance(host, str) and host in AI_HOSTS:
            return {"kind": AI, "host": host, "derived": True}
        return author
    client = author.get("client")
    if author.get("kind") == AI and isinstance(client, Mapping) and "client_matches" in author:
        author["client_matches"] = client_matches(str(author.get("host") or ""), client.get("name"))
    return author


def client_matches(host: str, name: Any) -> bool:
    words = CLIENT_WORDS.get(host, (normalized_client_name(host),))
    normalized = normalized_client_name(name)
    return bool(normalized) and any(word and word in normalized for word in words)


def _metadata(record: Any) -> Mapping[str, Any]:
    if isinstance(record, SourceProvenance):
        return record.metadata
    source = getattr(record, "source", None)
    if isinstance(source, SourceProvenance):
        return source.metadata
    return record if isinstance(record, Mapping) else {}


def _clip(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(char for char in value if ord(char) >= 32).strip()
    return cleaned[:limit]


__all__ = [
    "AI", "AI_HOSTS", "AUTHOR", "CAPTURE", "CLIENT_WORDS", "CURATION", "HANDLED_BY", "IMPORT", "KINDS", "MULTIPLE",
    "ORIGIN", "ORIGIN_LIMIT", "OTHER_HOST", "REVERT", "SELF_CHECK_CLIENT", "UNKNOWN", "USER_APP", "VIA_CAPTURE", "VIA_INBOX", "VIA_REVIEW",
    "VIA_SUGGESTION", "ai_author", "author_name", "author_of", "capture_author", "carried", "client_matches",
    "curation_author", "handled",
    "handled_by_of", "import_author", "multiple_author", "normalized_client_name", "origin_list", "origin_of",
    "revert_author", "same_text", "shown_author", "unknown_author", "user_author", "with_author",
    "without_authorship",
]
