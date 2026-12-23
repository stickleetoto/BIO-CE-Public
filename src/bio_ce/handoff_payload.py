# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Decode an exact state snapshot. Transport data is never proof of user consent."""

import json

from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState, Task, _encode_fields, _PolicyRejected


def _item(fields: dict) -> Item:
    if type(fields) is not dict:
        raise InvalidState("item")
    fields = fields.copy()
    if fields.get("source") is not None:
        fields["source"] = Evidence(**fields["source"])
    return Item(**fields)


def decode_state(payload: bytes) -> ProjectState:
    """Proposals and writes must satisfy the current policy, including on replay."""
    state = _decode_stored_state(payload)
    if state is None:
        raise InvalidState("payload")
    return state


def _decode_stored_state(payload: bytes) -> ProjectState | None:
    """None means canonical but withheld. Never return an unfiltered state object."""
    if type(payload) is not bytes or not 0 < len(payload) <= 32 * 1024:
        raise InvalidState("payload")
    try:
        value = json.loads(payload.decode("utf-8"))
        if (type(value) is dict and type(value.get("version")) is int and value["version"] == 1
                and type(value.get("tasks")) is list and type(value.get("items")) is list
                and len(value["tasks"]) <= 8 and len(value["items"]) <= 48):
            tasks = tuple(Task(**t) for t in value["tasks"])
            items = tuple(_item(x) for x in value["items"])
            try:
                state = ProjectState(value["space"], tasks, items)
            except _PolicyRejected:
                state = None
            # Missing fields, duplicate keys and alternate encodings remain
            # invalid even when policy also rejects the represented content.
            if _encode_fields(value["space"], tasks, items) == payload:
                return state
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        pass
    raise InvalidState("payload")
