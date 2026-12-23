# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Immutable project state for isolated review. No storage, host or UI integration.

Only a trusted caller can supply provenance and resolve references. Validation of the
shape here never establishes access, approval or the truth of a proposed statement.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import re
import unicodedata

from bio_ce.core.models import ValidationError, validate_memory_id, validate_revision_id
from bio_ce.memory_policy import detect_injection, detect_secrets


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_REFERENCE = ("purpose", "decision", "constraint")
_SHORT = ("last", "failed", "open", "next")
_USER = ("user_stated", "user_confirmed")
_ORIGINS = (*_USER, "observation", "result", "assessment", "proposal", "correction", "refutation")


class InvalidState(ValueError):
    """Only the field and size excess may be reported. Never capture a rejected value."""

    def __init__(self, field: str, excess: int = 0) -> None:
        super().__init__(field)
        self.field = field
        self.excess = excess


def _bound(size: int, maximum: int, field: str) -> None:
    if size > maximum:
        raise InvalidState(field, size - maximum)


class _PolicyRejected(InvalidState):
    """Only after the complete structure has passed validation."""


def _key(value: str) -> None:
    if type(value) is not str or not _KEY.fullmatch(value):
        raise InvalidState("key")


def _key_policy(value: str) -> None:
    if detect_secrets(value):
        raise _PolicyRejected("key")


def _text(text: str, size: int, field: str) -> None:
    if type(text) is not str or not text.strip():
        raise InvalidState(field)
    _bound(len(text), size, field)
    # Pending an approved display, refuse invisible formatting and noncanonical line endings.
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") and c != "\n" for c in text):
        raise InvalidState(field)


def _text_policy(text: str, field: str) -> None:
    if detect_secrets(text) or detect_injection(text):
        raise _PolicyRejected(field)


@dataclass(frozen=True, slots=True, repr=False)
class Evidence:
    space: str
    memory_id: str
    revision_id: str


@dataclass(frozen=True, slots=True, repr=False)
class Task:
    key: str
    title: str
    status: str


@dataclass(frozen=True, slots=True, repr=False)
class Item:
    key: str
    kind: str
    origin: str
    author: str
    observed: str
    body: str = ""
    task: str | None = None
    source: Evidence | None = None

    def check(self, space: str, tasks: set[str]) -> None:
        self._shape(space, tasks)
        self._policy()

    def _policy(self) -> None:
        _key_policy(self.key)
        _key_policy(self.author)
        if self.kind in _SHORT:
            _text_policy(self.body, "body")

    def _shape(self, space: str, tasks: set[str]) -> None:
        _key(self.key)
        _key(self.author)
        if self.task is not None and (type(self.task) is not str or self.task not in tasks):
            raise InvalidState("task")
        if type(self.origin) is not str or self.origin not in _ORIGINS or type(self.kind) is not str:
            raise InvalidState("origin")
        if type(self.observed) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                                             self.observed):
            raise InvalidState("observed")
        try:
            datetime.fromisoformat(self.observed)
        except ValueError:
            raise InvalidState("observed") from None
        if self.source is not None:
            ref = self.source
            if (type(ref) is not Evidence or type(ref.space) is not str or ref.space != space
                    or type(ref.memory_id) is not str or type(ref.revision_id) is not str):
                raise InvalidState("source")
            try:
                validate_memory_id(ref.memory_id)
                validate_revision_id(ref.revision_id)
            except ValidationError:
                raise InvalidState("source") from None
        if self.kind in _REFERENCE:
            if self.origin not in _USER or self.source is None or type(self.body) is not str or self.body:
                raise InvalidState("source")
        elif self.kind in _SHORT:
            _text(self.body, 512, "body")
        else:
            raise InvalidState("kind")


def _encode_fields(space: str, tasks: tuple[Task, ...], items: tuple[Item, ...]) -> bytes:
    return json.dumps({"version": 1, "space": space, "tasks": [asdict(t) for t in tasks],
                       "items": [asdict(i) for i in items]}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True, slots=True, repr=False)
class _StoredFields:
    """Canonical local history. Not an admissible proposal or an AI response."""

    space: str
    tasks: tuple[Task, ...]
    items: tuple[Item, ...]

    def __post_init__(self) -> None:
        _key(self.space)
        if type(self.tasks) is not tuple or type(self.items) is not tuple:
            raise InvalidState("shape")
        _bound(len(self.tasks), 8, "tasks")
        _bound(len(self.items), 48, "items")
        task_keys: set[str] = set()
        for task in self.tasks:
            if type(task) is not Task:
                raise InvalidState("task")
            _key(task.key)
            _text(task.title, 64, "title")
            if (task.key in task_keys or type(task.status) is not str
                    or task.status not in ("active", "paused", "blocked", "done")):
                raise InvalidState("task")
            task_keys.add(task.key)
        item_keys: set[str] = set()
        for item in self.items:
            if type(item) is not Item:
                raise InvalidState("item")
            item._shape(self.space, task_keys)
            if item.key in item_keys:
                raise InvalidState("key")
            item_keys.add(item.key)
        _bound(len(self.encode()), 32 * 1024, "bytes")

    def encode(self) -> bytes:
        """All fields, list order and metadata included. No rewriting after review."""
        return _encode_fields(self.space, self.tasks, self.items)

    @property
    def sources(self) -> tuple[Evidence, ...]:
        return tuple(dict.fromkeys(item.source for item in self.items if item.source is not None))


@dataclass(frozen=True, slots=True, repr=False)
class ProjectState(_StoredFields):
    """A candidate for admission or disclosure must also pass the current content policy."""

    def __post_init__(self) -> None:
        _StoredFields.__post_init__(self)
        # A policy match must never mask damage in a later field.
        _key_policy(self.space)
        for task in self.tasks:
            _key_policy(task.key)
            _text_policy(task.title, "title")
        for item in self.items:
            item._policy()


@dataclass(frozen=True, slots=True, repr=False)
class Change:
    section: str
    key: str
    before_index: int | None
    after_index: int | None
    before: Item | Task | None
    after: Item | Task | None


def changes(before: ProjectState | None, after: ProjectState) -> tuple[Change, ...]:
    """Stable keys preserve moves, attribution changes and removals as well as new text."""
    if before is not None and before.space != after.space:
        raise InvalidState("space")
    result = []
    for section in ("tasks", "items"):
        old = {v.key: (i, v) for i, v in enumerate(getattr(before, section, ()))}
        new = {v.key: (i, v) for i, v in enumerate(getattr(after, section))}
        for key in dict.fromkeys((*old, *new)):
            a, previous = old.get(key, (None, None))
            b, current = new.get(key, (None, None))
            if a != b or previous != current:
                result.append(Change(section, key, a, b, previous, current))
    return tuple(result)
