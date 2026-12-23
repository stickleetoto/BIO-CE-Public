# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Decode an exact state snapshot. Transport data is never proof of user consent."""

import json

from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState, Task, _PolicyRejected, _StoredFields


def _item(fields: dict) -> Item:
    if type(fields) is not dict:
        raise InvalidState("item")
    fields = fields.copy()
    if fields.get("source") is not None:
        fields["source"] = Evidence(**fields["source"])
    return Item(**fields)


def decode_state(payload: bytes) -> ProjectState:
    """Proposals and writes must satisfy the current policy, including on replay."""
    state = _screen_state(_parse_stored_state(payload))
    if state is None:
        raise InvalidState("payload")
    return state


def _screen_state(value: _StoredFields) -> ProjectState | None:
    try:
        return ProjectState(value.space, value.tasks, value.items)
    except _PolicyRejected:
        return None


def _parse_stored_state(payload: bytes) -> _StoredFields:
    """For local management only. Reject malformed, hidden and non-canonical fields."""
    if type(payload) is not bytes or not 0 < len(payload) <= 32 * 1024:
        raise InvalidState("payload")
    try:
        value = json.loads(payload.decode("utf-8"))
        if (type(value) is dict and type(value.get("version")) is int and value["version"] == 1
                and type(value.get("tasks")) is list and type(value.get("items")) is list
                and len(value["tasks"]) <= 8 and len(value["items"]) <= 48):
            tasks = tuple(Task(**t) for t in value["tasks"])
            items = tuple(_item(x) for x in value["items"])
            state = _StoredFields(value["space"], tasks, items)
            # Missing fields, duplicate keys and alternate encodings remain
            # invalid even when policy also rejects the represented content.
            if state.encode() == payload:
                return state
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        pass
    raise InvalidState("payload")
