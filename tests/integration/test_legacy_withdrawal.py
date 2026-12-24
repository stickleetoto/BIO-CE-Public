# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner withdrawal after a 1.2 client changed an enabled pair.

No 1.2 executable is needed. Each step in ``OLD`` repeats the SQL or the store call
that the 1.2.0 app or its AI tool issues, in the same order. That version knows no
project table, cutover boundary or archive generation. All data is synthetic.
"""

from dataclasses import replace

import pytest

from bio_ce import native_state, project_entry
from bio_ce.control_store import CURATION_CLEANUP_PENDING, CURATION_DISCARDED, ControlStoreError
from bio_ce.native_state import Selection
from bio_ce.project_state import Evidence, Item
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_native_state import Screen
from tests.integration.test_project_session import STAMP, project  # noqa: F401
from tests.integration.test_stored_policy_split import MARKER, USER, append, owner_review

# Without the feature the answer is just an unknown object, so these tests fail by behaviour.
ARCHIVED = getattr(native_state, "ARCHIVED", object())
CLOSED_AT = "2026-12-24T00:00:00.000000Z"
PRIVATE = (MARKER, "Cited basis", "Synthetic basis", "Changed basis", "Synthetic correction")


class Owner(Screen):
    """Open the archived list only when the app offers it."""

    offer_archived = False

    def select_space(self, spaces):
        super().select_space(spaces)
        return ARCHIVED if self.offer_archived else self.space


def sql(p, statement, *values):
    with p.control.held_write():
        assert p.control._connection.execute(statement, values).rowcount == 1


def mark(p, row):
    p.control.flag_wrong(row.memory_id, row.revision_id, project=p.space.project,
                         namespace=p.space.curated.namespace)


def erase(p, row, *, until=None):
    """1.2 drops the mark first, then records its intent, then erases the memory."""
    key = row.memory_id
    with p.control.held_write():
        p.control._connection.execute("DELETE FROM memory_flags WHERE memory_id=?", (key,))
    if until == "mark":
        return
    item = p.control.open_discard([key], status=CURATION_CLEANUP_PENDING)
    if until == "intent":
        return
    assert p.store.erase(p.space.curated, [key]).deleted == 1
    p.control.set_curation_status(item, CURATION_DISCARDED)


def bring_back(p, row):
    gone = p.store.retract(p.space.curated, row.memory_id, expected_revision_id=row.revision_id, source=USER)
    p.store.restore_retracted(p.space.curated, row.memory_id, expected_revision_id=gone.revision_id,
                              target_revision_id=row.revision_id, source=USER)


OLD = {
    "revise": lambda p, row: p.store.revise(
        p.space.curated, row.memory_id, expected_revision_id=row.revision_id, title="Changed basis",
        content="Synthetic correction", source=USER),
    "bring-back": bring_back,
    "mark": mark,
    # 1.2 lets the AI close a mark. The current version keeps it until the owner decides.
    "ai-close": lambda p, row: sql(
        p, "UPDATE memory_flags SET status='kept',closed_at=?,closed_by=?,closed_revision_id=NULL "
        "WHERE memory_id=? AND status='open'", CLOSED_AT, p.cid, row.memory_id),
    "erase": erase,
    # 1.2 changes the space row alone, without the archive generation in app_settings.
    "archive": lambda p, row: sql(
        p, "UPDATE spaces SET archived_at=? WHERE space_id=? AND archived_at IS NULL", CLOSED_AT, p.sid),
    "unarchive": lambda p, row: sql(
        p, "UPDATE spaces SET archived_at=NULL,display_name=? WHERE space_id=?", p.space.display_name, p.sid),
}


def approved(p):
    """The first approval cites ``old``, the current one cites ``row``."""
    rows = [p.store.add(p.space.curated, title="Cited basis", content=f"Synthetic basis {i}", source=USER)
            for i in range(2)]
    base = None
    for row in rows:
        ref = Evidence(p.sid, row.memory_id, row.revision_id)
        body = replace(p.state, items=(replace(p.note, body=MARKER), Item(
            "decision", "decision", "user_confirmed", "codex", STAMP, source=ref)))
        base, first = append(p, body, base), base
    assert MARKER in str(p.read())
    return *rows, first, base


def readable(p):
    """Every form of state an AI connection can ask for."""
    writer = ProjectReader(p.path, p.cid, p.token)
    return [value for value in (p.read(), writer.read(p.cid, p.sid), writer.filtered_revision(p.cid, p.sid)) if value]


def memories(p):
    return [[tuple(r) for r in p.store._connection.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in ("memories", "revisions")]


def check_private(ui, *rows):
    documents = [e.document or "" for e in ui.entries if e.current] + [text for _, text in ui.confirmations]
    for private in (*PRIVATE, *(value for row in rows for value in (row.memory_id, row.revision_id))):
        assert not any(private in text for text in documents)


@pytest.mark.parametrize("steps, action", [
    ("bring-back", "stale"),
    ("mark ai-close", "stale"),
    ("archive revise unarchive", "stale"),
    ("erase", "erased"),
    ("mark erase", "erased"),
    ("mark ai-close erase", "erased"),
    ("revise erase", "erased"),
    ("archive erase unarchive", "erased"),
    ("archive", "archived"),
    ("mark ai-close archive", "archived"),
    ("erase archive", "archived"),
    ("archive erase", "archived"),
])
def test_owner_withdraws_after_an_old_client_without_disclosure(project, steps, action):
    p = project
    old, row, first, head = approved(p)
    for step in steps.split():
        OLD[step](p, row)
    # The desktop reconciles an old erase of a marked memory only at its next start.
    assert project_entry.resume_moves(p.control, p.store) == 0
    space, before = p.control.space(p.sid), memories(p)
    assert readable(p) == []
    ui = Owner(p.sid, Selection("withdraw", head))
    assert owner_review(p, ui) == "WITHDRAWN"
    entry = ui.entries[0]
    assert entry.current and entry.revision == head and entry.action == action
    check_private(ui, old, row)
    assert readable(p) == [] and memories(p) == before and p.control.space(p.sid) == space
    assert StateLedger(p.store, p.sid)._chain()[1:] == [head, first]
    # A closure by the old AI never lifts the mark. Only erasing the memory removes it.
    marked = "ai-close" in steps and "erase" not in steps
    assert [flag["memory_id"] for flag in p.control.open_flags()] == ([row.memory_id] if marked else [])


def test_old_erase_of_history_only_evidence_leaves_the_current_state_in_force(project):
    p = project
    old, _, first, head = approved(p)
    erase(p, old)
    assert MARKER in str(p.read())
    ui = Owner(p.sid, Selection("withdraw", head))
    assert owner_review(p, ui) == "WITHDRAWN" and ui.entries[0].action == "approve"
    assert readable(p) == []
    again = Owner(p.sid, Selection("restore", first))
    assert owner_review(p, again) == "UNAVAILABLE" and not again.confirmations
    assert again.entries[-1].document is None or MARKER not in again.entries[-1].document


@pytest.mark.parametrize("until", ["mark", "intent"])
def test_interrupted_old_erase_of_a_marked_memory_never_opens_a_review(project, until):
    p = project
    _, row, first, head = approved(p)
    mark(p, row)
    erase(p, row, until=until)
    before = memories(p)
    with pytest.raises(ControlStoreError):
        project_entry.resume_moves(p.control, p.store)
    ui = Owner(p.sid, Selection("withdraw", head))
    assert owner_review(p, ui) == "UNAVAILABLE" and not ui.confirmations
    check_private(ui, row)
    assert readable(p) == [] and memories(p) == before
    assert StateLedger(p.store, p.sid)._chain() == [head, first]
