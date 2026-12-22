# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Pure edits of an isolated project state. No review, persistence or authority here.

The caller supplies provenance from the authenticated connection and exact, confirmed
evidence. Existence, visibility and freshness must be rechecked for the whole revision.
"""

from dataclasses import replace

from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState


def _find(state: ProjectState | None, key: str) -> int | None:
    if type(key) is not str or not key:
        raise InvalidState("key")
    if state is not None:
        for index, item in enumerate(state.items):
            if item.key == key:
                return index
    return None


def _put(state: ProjectState, item: Item) -> ProjectState:
    index = _find(state, item.key)
    if index is None:
        return replace(state, items=state.items + (item,))
    if state.items[index].kind != item.kind:
        raise InvalidState("kind")
    result = list(state.items)
    result[index] = item
    return replace(state, items=tuple(result))


def record_decision(state: ProjectState, key: str, source: Evidence, *, author: str,
                    observed: str, task: str | None = None) -> ProjectState:
    """Link the confirmed decision and its reason without copying either into the state."""
    return _put(state, Item(key, "decision", "user_confirmed", author, observed, task=task, source=source))


def record_failure(state: ProjectState, key: str, body: str, *, author: str, observed: str,
                   task: str | None = None, source: Evidence | None = None) -> ProjectState:
    """Keep the failed approach and reason in this revision, optionally bound to evidence."""
    return _put(state, Item(key, "failed", "observation", author, observed, body, task, source))


def edit_failure(state: ProjectState, key: str, body: str) -> ProjectState:
    """The editor can change text only. Original author, observation date and source survive."""
    index = _find(state, key)
    if index is None or state.items[index].kind != "failed":
        raise InvalidState("item")
    return _put(state, replace(state.items[index], body=body))


def drop_item(state: ProjectState, key: str) -> ProjectState:
    """Propose an explicit deletion for review."""
    index = _find(state, key)
    if index is None:
        raise InvalidState("item")
    return replace(state, items=state.items[:index] + state.items[index + 1:])


def exclude_item(base: ProjectState | None, state: ProjectState, key: str) -> ProjectState:
    """Discard one proposed item change, restoring the old value and position when present.

    ProjectState revalidates task dependencies and limits for the resulting full revision.
    """
    if base is not None and base.space != state.space:
        raise InvalidState("space")
    prior = _find(base, key)
    if base is None or prior is None:
        return drop_item(state, key)
    items = [item for item in state.items if item.key != key]
    items.insert(prior, base.items[prior])
    return replace(state, items=tuple(items))
