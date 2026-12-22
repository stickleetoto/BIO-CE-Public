# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Decode an exact state snapshot. Transport data is never proof of user consent."""

import json

from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState, Task


def _item(fields: dict) -> Item:
    if type(fields) is not dict:
        raise InvalidState("item")
    fields = fields.copy()
    if fields.get("source") is not None:
        fields["source"] = Evidence(**fields["source"])
    return Item(**fields)


def decode_state(payload: bytes) -> ProjectState:
    """Only accept the bounded, canonical byte representation produced by ProjectState."""
    if type(payload) is not bytes or not 0 < len(payload) <= 32 * 1024:
        raise InvalidState("payload")
    try:
        value = json.loads(payload.decode("utf-8"))
        if (type(value) is dict and type(value.get("version")) is int and value["version"] == 1
                and type(value.get("tasks")) is list and type(value.get("items")) is list
                and len(value["tasks"]) <= 8 and len(value["items"]) <= 48):
            state = ProjectState(value["space"], tuple(Task(**t) for t in value["tasks"]),
                                 tuple(_item(x) for x in value["items"]))
            # Reject extra/missing fields, duplicate keys, alternate escapes and lossy conversions.
            if state.encode() == payload:
                return state
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        pass
    raise InvalidState("payload")
