# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Seeded random operations on the real service layer, checked against a model after every step (night 2026-11-19).

Standard library only: ``random.Random(seed)`` picks the operations, so a failure replays from its seed. The
operations are the user's own: add, edit, a host saving to the inbox, delete (retract, with the app's few-second
Undo), discard an inbox item, move an inbox item to memories (and undo it), approve a sorting suggestion such as a
merge (and undo it), move memories or inbox items to another space (and the notice's Undo, which moves them back),
and forget completely.

After every step:

1. No silent loss: every memory, inbox item and kept item the model says exists is in its space with the same title
   and text, and nothing extra is there. Revision rows are append-only: every row that existed before is still there
   byte for byte, and no memory row disappears, unless the step was a delete and the row belongs to what it deletes.
2. An undo gives back the same bytes: after Undo of a pending delete the memory rows and revision rows are equal to
   before; after the other undos the restored items' title, text and metadata equal what they were before (the rows
   of items that only moved are compared whole). A refused undo changes no row.
3. Forget completely leaves no trace: no search of any space finds the forgotten memory or its marker word, and its
   id is in no table of the memory file.
4. At the end of each seed, ``PRAGMA integrity_check`` of the memory file and the control file is ``ok``.

The default run stays short. ``BIO_CE_NIGHT_FUZZ_OPS`` sets the operations per seed and ``BIO_CE_NIGHT_FUZZ_SEEDS`` the
seeds (comma separated) for a longer run or a replay.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import random
import sqlite3
import tempfile
import time
import unittest

from bio_ce.authorship import AUTHOR, HANDLED_BY, author_of, revert_author
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, RevisionConflictError, SourceProvenance
from bio_ce.curation import MERGE, PROMOTE, UPDATE_EXISTING, CurationError
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import kept_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.ui.pending import PendingDeletes

HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
DEFAULT_SEEDS = (11, 23, 37)
DEFAULT_OPS = 200  # about 10 s a seed on the developer PC; more with BIO_CE_NIGHT_FUZZ_OPS
CURATED, INBOX, KEPT = "curated", "inbox", "kept"

TOPICS = ("Editor", "Deploys", "Coffee", "Plants", "Invoices", "Ramen", "Running", "Books", "Travel", "Music",
          "Garden", "Backups")
WORDS = ("morning", "evening", "weekly", "always", "prefers", "kitchen", "balcony", "office", "train", "laptop",
         "notebook", "green", "quiet", "early", "late", "river", "window", "market", "blue", "second", "review",
         "release", "folder", "letter", "lunch", "walk", "theme", "dark", "light", "shelf", "spring", "winter")


@dataclass
class Entry:
    stage: str
    space: str  # space_id
    title: str
    content: str
    rev: str  # current revision id


@dataclass
class Model:
    entries: dict[str, Entry] = field(default_factory=dict)
    kept_by: dict[str, set[str]] = field(default_factory=dict)  # owner -> ids kept aside for it
    retracted: dict[str, str] = field(default_factory=dict)  # memory id -> space id
    tokens: dict[str, str] = field(default_factory=dict)  # memory id -> marker word in all its text
    texts: dict[str, list[str]] = field(default_factory=dict)  # memory id -> every title and text it ever had
    erased: set[str] = field(default_factory=set)
    forgotten: set[str] = field(default_factory=set)

    def chain(self, memory_id: str, space: str) -> set[str]:
        """What a delete of ``memory_id`` in ``space`` takes with it: the kept items it was made from, transitively,
        in whichever space's kept area they are. Since v0.4.5 (V4) the app finds them by id there too, so the kept
        items of a memory moved to another space go with it (before, they stayed behind: see ``orphans``)."""
        found: set[str] = set()
        queue = [memory_id]
        while queue:
            for kept in self.kept_by.get(queue.pop(), set()):
                entry = self.entries.get(kept)
                if kept not in found and entry is not None and entry.stage == KEPT:
                    found.add(kept)
                    queue.append(kept)
        return found

    def orphans(self, memory_id: str, space: str) -> set[str]:
        """Kept items of ``memory_id`` (transitively) in another space's kept area: a delete there leaves them."""
        found: set[str] = set()
        queue = [memory_id]
        while queue:
            for kept in self.kept_by.get(queue.pop(), set()):
                entry = self.entries.get(kept)
                if kept not in found and entry is not None and entry.stage == KEPT:
                    found.add(kept)
                    queue.append(kept)
        return {kept for kept in found if self.entries[kept].space != space}

    def wrote(self, memory_id: str, title: str, content: str) -> None:
        self.texts.setdefault(memory_id, []).extend((title, content))


class FakeRoot:
    """The few Tk calls PendingDeletes makes; the test runs or undoes the pending delete itself."""

    def __init__(self) -> None:
        self.timers = 0

    def after(self, _ms, _callback):
        self.timers += 1
        return f"after#{self.timers}"

    def after_cancel(self, _timer) -> None:
        pass


class FakeApp:
    def __init__(self) -> None:
        self.root = FakeRoot()
        self.notices: list[str] = []

    def notify(self, _kind, message, **_kwargs) -> None:
        self.notices.append(message)


def snapshot(database: Path) -> tuple[dict[str, tuple], dict[str, tuple]]:
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as raw:
        memories = {row[0]: row[1:] for row in raw.execute(
            "SELECT memory_id, project, namespace, current_revision_id, created_at FROM memories")}
        revisions = {row[0]: row[1:] for row in raw.execute("SELECT * FROM revisions")}
    return memories, revisions


def integrity(database: Path) -> list[tuple]:
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as raw:
        return raw.execute("PRAGMA integrity_check").fetchall()


# Work A (owner 2026-11-21): who wrote a revision and who moved or approved it. An undo's revert author replaces
# these, so they are compared apart (same_after_undo); where the text came from ("origin") is given back as before.
AUTHOR_KEYS = (AUTHOR, HANDLED_BY)


def norm_meta(metadata: dict, *, drop: tuple[str, ...] = ()) -> dict:
    """Metadata as compared after an undo: an empty "kept" list equals none, and the undo's own marks are left out."""
    result = {key: value for key, value in dict(metadata).items() if key not in drop}
    if not result.get("kept"):
        result.pop("kept", None)
    return result


class Violation(AssertionError):
    pass


class RandomOps:
    def __init__(self, seed: int, root: Path) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.database = root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.store = self.service._store
        self.control = ControlStore(control_database_for(self.database))
        self.control.set_personal_enabled(True)
        self.control.create_space("Alpha")
        self.spaces = (*self.control.spaces(), PERSONAL_SPACE)
        self.by_id = {space.space_id: space for space in self.spaces}
        self.model = Model()
        self.app = FakeApp()
        self.pending = PendingDeletes(self.app)
        self.undo_stack: list[dict] = []
        self.log: list[str] = []
        self.counter = 0
        self.counts: dict[str, int] = {}
        self.notes: list[str] = []  # by-design differences seen (not failures)
        self.orphaned: dict[str, int] = {}  # kept items a delete left in another space's kept area (known gap)

    def close(self) -> None:
        self.service.close()
        self.control.close()

    # Helpers --------------------------------------------------------------------------------------------------

    def scope(self, space_id: str, stage: str):
        space = self.by_id[space_id]
        return {CURATED: space.curated, INBOX: space.inbox, KEPT: kept_scope(space.inbox)}[stage]

    def token(self) -> str:
        self.counter += 1
        return f"nf{self.seed}q{self.counter}"

    def sentence(self, token: str, n: int = 8) -> str:
        words = [self.rng.choice(WORDS) for _ in range(n)]
        words.insert(self.rng.randrange(len(words) + 1), token)
        return "The user " + " ".join(words) + "."

    def pick(self, stage: str, space: str | None = None) -> str | None:
        # In the order the model learned of them (never sorted by id: ids are random, a replay must pick the same).
        ids = [mid for mid, entry in self.model.entries.items()
               if entry.stage == stage and (space is None or entry.space == space)]
        return self.rng.choice(ids) if ids else None

    def count(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1

    def fail(self, message: str) -> None:
        raise Violation(message)

    # Operations -----------------------------------------------------------------------------------------------

    def op_add(self) -> str:
        space = self.rng.choice(self.spaces)
        token = self.token()
        title, content = self.rng.choice(TOPICS), self.sentence(token)
        self.service.use_space(space.curated)
        rev = self.service.add(title=title, content=content, source_ref="night-fuzz")
        if (rev.title, rev.content) != (title, content):
            self.fail(f"add stored different text: {rev.title!r} {rev.content!r}")
        self.model.entries[rev.memory_id] = Entry(CURATED, space.space_id, title, content, rev.revision_id)
        self.model.tokens[rev.memory_id] = token
        self.model.wrote(rev.memory_id, title, content)
        return f"add {rev.memory_id} in {space.space_id}"

    def op_host_saves(self) -> str:
        space = self.rng.choice(self.spaces)
        token = self.token()
        like = self.pick(self.rng.choice((INBOX, CURATED)), space.space_id) if self.rng.random() < 0.6 else None
        if like is not None:  # a near copy, so the sorting rules find merges and updates
            other = self.model.entries[like]
            title = other.title
            content = other.content.replace(self.model.tokens[like], token)
            if self.rng.random() < 0.5:
                content = content[:-1] + " " + self.rng.choice(WORDS) + "."
        else:
            title, content = self.rng.choice(TOPICS), self.sentence(token)
        rev = self.store.add(space.inbox, title=title, content=content, source=HOST)
        self.control.inbox_seen(rev.memory_id)
        self.model.entries[rev.memory_id] = Entry(INBOX, space.space_id, title, content, rev.revision_id)
        self.model.tokens[rev.memory_id] = token
        self.model.wrote(rev.memory_id, title, content)
        return f"host saves {rev.memory_id} in {space.space_id} (like {like})"

    def op_edit(self) -> str | None:
        mid = self.pick(CURATED)
        if mid is None:
            return None
        entry = self.model.entries[mid]
        self.service.use_space(self.scope(entry.space, CURATED))
        current = self.service.read(mid)
        title = entry.title if self.rng.random() < 0.7 else self.rng.choice(TOPICS)
        content = self.sentence(self.model.tokens[mid])
        rev = self.service.revise(current, title=title, content=content, source_ref="night-fuzz")
        entry.title, entry.content, entry.rev = title, content, rev.revision_id
        self.model.wrote(mid, title, content)
        return f"edit {mid}"

    def op_delete(self) -> str | None:
        mid = self.pick(CURATED)
        if mid is None:
            return None
        entry = self.model.entries[mid]
        self.service.use_space(self.scope(entry.space, CURATED))
        current = self.service.read(mid)
        self.pending.defer([mid], lambda: self.service.retract(current, control=self.control), message="deleted",
                           title="Delete")
        if self.rng.random() < 0.35:
            before = snapshot(self.database)
            if not self.pending.undo():
                self.fail("Undo of a pending delete found nothing to undo")
            if snapshot(self.database) != before:
                self.fail(f"Undo of the pending delete of {mid} changed rows")
            self.count("undo delete")
            return f"delete {mid} then Undo"
        gone = self.model.chain(mid, entry.space)
        self.left_behind(mid, entry.space, "delete")
        self.pending.flush()
        self.retire(mid, retracted=True)
        for kept in gone:
            self.retire(kept)
        self.allowed_gone |= gone
        return f"delete {mid} (kept {sorted(gone)})"

    def op_discard(self) -> str | None:
        mid = self.pick(INBOX)
        if mid is None:
            return None
        entry = self.model.entries[mid]
        self.service.use_space(self.scope(entry.space, CURATED))
        gone = self.model.chain(mid, entry.space) | {mid}
        self.left_behind(mid, entry.space, "discard")
        self.service.discard_inbox(self.control, [mid])
        for item in gone:
            self.retire(item)
        self.allowed_gone |= gone
        return f"discard {mid} (with {sorted(gone - {mid})})"

    def op_to_memories(self) -> str | None:
        mid = self.pick(INBOX)
        if mid is None:
            return None
        item = self.model.entries[mid]
        self.service.use_space(self.scope(item.space, CURATED))
        target_id = self.pick(CURATED, item.space) if self.rng.random() < 0.3 else None
        update = self.service.read(target_id) if target_id else None
        title, content = item.title, item.content
        if self.rng.random() < 0.3:
            content = content[:-1] + " " + self.rng.choice(WORDS) + "."
        item_row = snapshot(self.database)[0][mid]
        rev = self.service.move_inbox(self.control, mid, title=title, content=content, update=update)
        item.stage = KEPT
        if update is None:
            self.model.entries[rev.memory_id] = Entry(CURATED, item.space, title, content, rev.revision_id)
            self.model.tokens[rev.memory_id] = self.model.tokens[mid]
            self.model.kept_by[rev.memory_id] = {mid}
        else:
            target = self.model.entries[target_id]
            target.title, target.content, target.rev = title, content, rev.revision_id
            self.model.kept_by.setdefault(target_id, set()).add(mid)
        self.model.wrote(rev.memory_id, title, content)
        self.undo_stack.append({"kind": "to_memories", "item": mid, "result": rev, "item_row": item_row,
                                "before": update, "space": item.space})
        return f"to memories {mid} -> {rev.memory_id} ({'update' if update else 'new'})"

    def op_suggestion(self) -> str | None:
        curation = self.service.curation(self.control, self.spaces)
        curation.find()
        suggestions = [s for s in curation.suggestions() if s.status == "pending"]
        if not suggestions:
            return None
        suggestion = self.rng.choice(suggestions)
        rows_before = snapshot(self.database)[0]
        space = self.by_id[suggestion.space_id]
        items = {mid: self.store.read(space.inbox, mid) for mid in suggestion.memory_ids
                 if mid in self.model.entries and self.model.entries[mid].stage == INBOX}
        target = None
        if suggestion.target is not None:
            try:
                target = self.store.read(space.curated, suggestion.target[0])
            except MemoryNotFoundError:
                target = None
        before = snapshot(self.database)
        try:
            rev = curation.approve(suggestion.proposal_id)
        except CurationError as exc:
            if snapshot(self.database) != before:
                self.fail(f"a refused suggestion {suggestion.proposal_id} changed rows: {exc}")
            self.count("suggestion refused")
            return f"suggestion {suggestion.proposal_id} {suggestion.action} refused"
        expected = (" ".join(suggestion.draft_title.split()), suggestion.draft_content.strip())
        if (rev.title, rev.content) != expected:
            self.fail(f"suggestion {suggestion.proposal_id} stored {rev.title!r}/{rev.content!r}, not its draft")
        ids = list(suggestion.memory_ids)
        if suggestion.action == MERGE:
            result = self.model.entries[rev.memory_id]
            result.title, result.content, result.rev = rev.title, rev.content, rev.revision_id
            used = [mid for mid in ids if mid != rev.memory_id]
            self.model.kept_by.setdefault(rev.memory_id, set()).update(used)
        elif suggestion.action == UPDATE_EXISTING:
            result = self.model.entries[rev.memory_id]
            result.title, result.content, result.rev = rev.title, rev.content, rev.revision_id
            used = ids
            self.model.kept_by.setdefault(rev.memory_id, set()).update(used)
        else:
            self.model.entries[rev.memory_id] = Entry(CURATED, space.space_id, rev.title, rev.content,
                                                      rev.revision_id)
            self.model.tokens[rev.memory_id] = self.model.tokens.get(ids[0], "")
            used = ids
            self.model.kept_by[rev.memory_id] = set(used)
        for mid in used:
            self.model.entries[mid].stage = KEPT
        self.model.wrote(rev.memory_id, rev.title, rev.content)
        self.undo_stack.append({"kind": "suggestion", "proposal": suggestion.proposal_id,
                                "action": suggestion.action, "result": rev, "used": used, "items": items,
                                "target": target, "rows": rows_before, "space": space.space_id})
        self.count(f"approve {suggestion.action}")
        return f"approve {suggestion.action} {suggestion.proposal_id} -> {rev.memory_id} using {ids}"

    def op_space_move(self) -> str | None:
        stage = CURATED if self.rng.random() < 0.7 else INBOX
        used = {entry.space for entry in self.model.entries.values() if entry.stage == stage}
        candidates = [space.space_id for space in self.spaces if space.space_id in used]
        if not candidates:
            return None
        source = self.by_id[self.rng.choice(candidates)]
        target = self.rng.choice([space for space in self.spaces if space.space_id != source.space_id])
        ids = [mid for mid, entry in self.model.entries.items()
               if entry.stage == stage and entry.space == source.space_id]
        ids = self.rng.sample(ids, min(len(ids), self.rng.randint(1, 3)))
        rows_before = snapshot(self.database)[0]
        self.service.use_space(source.curated)
        result = self.service.move_memories(self.control, ids, target.curated, inbox=stage == INBOX)
        if result["moved"] != len(ids):
            self.fail(f"move of {ids} moved {result['moved']}")
        for mid in ids:
            self.model.entries[mid].space = target.space_id
        self.undo_stack.append({"kind": "space_move", "ids": ids, "source": source, "target": target,
                                "stage": stage, "rows": {mid: rows_before[mid] for mid in ids}})
        return f"move {stage} {ids} {source.space_id} -> {target.space_id}"

    def op_forget(self) -> str | None:
        retracted = list(self.model.retracted)
        if retracted and self.rng.random() < 0.3:
            mid = self.rng.choice(retracted)
            # Known data loss (test_forgetting_a_retracted_memory_keeps_what_another_memory_kept): forgetting a
            # memory whose move or suggestion was undone erases items that are kept for another memory now.
            # Left out here so the run checks everything else; that test reproduces it.
            if any(self.model.entries.get(kept) is not None and self.model.entries[kept].stage == KEPT
                   and self.model.entries[kept].space == self.model.retracted[mid]
                   for kept in self.model.kept_by.get(mid, ())):
                self.count("forget retracted left out (known data loss)")
                return None
            space = self.by_id[self.model.retracted[mid]]
            self.service.use_space(space.curated)
            found = [r.last for r in self.service.retracted() if r.last.memory_id == mid]
            if not found:
                self.fail(f"retracted memory {mid} is not listed as retracted in {space.space_id}")
            current = found[0]
            gone = {mid}
            del self.model.retracted[mid]
        else:
            mid = self.pick(CURATED)
            if mid is None:
                return None
            space = self.by_id[self.model.entries[mid].space]
            self.service.use_space(space.curated)
            current = self.service.read(mid)
            gone = self.model.chain(mid, space.space_id) | {mid}
            self.left_behind(mid, space.space_id, "forget")
            for item in gone:
                self.retire(item)
        self.service.forget(current, control=self.control)
        self.model.erased |= gone
        self.model.forgotten |= gone
        self.allowed_gone |= gone
        self.check_forgotten(gone)
        return f"forget {mid} (with {sorted(gone - {mid})})"

    def op_undo(self) -> str | None:
        if not self.undo_stack:
            return None
        record = self.undo_stack.pop(self.rng.randrange(len(self.undo_stack)) if self.rng.random() < 0.3 else -1)
        return getattr(self, f"undo_{record['kind']}")(record)

    # Undos ------------------------------------------------------------------------------------------------------

    def refused(self, before, what: str, exc: Exception) -> str:
        if snapshot(self.database) != before:
            self.fail(f"a refused undo ({what}) changed rows: {exc!r}")
        self.count("undo refused")
        return f"undo {what} refused ({type(exc).__name__})"

    def undo_to_memories(self, record: dict) -> str:
        item, result, earlier = record["item"], record["result"], record["before"]
        entry = self.model.entries.get(result.memory_id)
        undoable = (entry is not None and entry.rev == result.revision_id and entry.stage == CURATED
                    and entry.space == record["space"] and item in self.model.entries
                    and self.model.entries[item].stage == KEPT)
        # The notice's Undo runs in the item's space (hub actions: ``in_space(app, item.space)``).
        self.service.use_space(self.scope(record["space"], CURATED))
        before = snapshot(self.database)
        try:
            rev = self.service.undo_move_inbox(self.control, item, result)
        except (RevisionConflictError, MemoryNotFoundError) as exc:
            if undoable:
                self.fail(f"undo of the move of {item} was refused though nothing changed: {exc!r}")
            return self.refused(before, f"to-memories {item}", exc)
        if not undoable:
            self.fail(f"undo of the move of {item} ran though {result.memory_id} changed since (overwrite)")
        after = snapshot(self.database)
        if after[0][item] != record["item_row"]:
            self.fail(f"undo: inbox item {item} came back as {after[0][item]}, not {record['item_row']}")
        self.model.entries[item].stage = INBOX
        if earlier is None:
            self.retire(result.memory_id, retracted=True)
        else:
            if (rev.title, rev.content) != (earlier.title, earlier.content):
                self.fail(f"undo of the update of {result.memory_id}: {rev.title!r}/{rev.content!r} is not "
                          f"{earlier.title!r}/{earlier.content!r}")
            if sorted(rev.source.metadata.get("kept") or ()) != sorted(earlier.source.metadata.get("kept") or ()):
                self.fail(f"undo of the update of {result.memory_id}: kept {rev.source.metadata.get('kept')} is not "
                          f"{earlier.source.metadata.get('kept')}")
            if (rev.source.source_type, norm_meta(rev.source.metadata, drop=("undo_of",))) != (
                    earlier.source.source_type, norm_meta(earlier.source.metadata)):
                self.note("undo of a move that updated a memory gives back title and text, and a new source "
                          "(user-undo) instead of the earlier one (by design: History keeps the earlier one)")
            entry.title, entry.content, entry.rev = rev.title, rev.content, rev.revision_id
            self.model.kept_by.get(result.memory_id, set()).discard(item)
        self.count("undo to-memories")
        return f"undo to-memories {item} ({'new' if earlier is None else 'update'})"

    def undo_suggestion(self, record: dict) -> str:
        result = record["result"]
        entry = self.model.entries.get(result.memory_id)
        stage = INBOX if record["action"] == MERGE else CURATED
        undoable = (entry is not None and entry.rev == result.revision_id and entry.stage == stage
                    and entry.space == record["space"]
                    and all(mid in self.model.entries and self.model.entries[mid].stage == KEPT
                            for mid in record["used"]))
        before = snapshot(self.database)
        curation = self.service.curation(self.control, self.spaces)
        try:
            rev = curation.undo(record["proposal"])
        except (CurationError, RevisionConflictError, MemoryNotFoundError) as exc:
            if undoable:
                self.fail(f"undo of suggestion {record['proposal']} was refused though nothing changed: {exc!r}")
            return self.refused(before, f"suggestion {record['proposal']}", exc)
        if not undoable:
            self.fail(f"undo of suggestion {record['proposal']} ran though its result changed since (overwrite)")
        after = snapshot(self.database)[0]
        for mid in record["used"]:
            if after[mid][2:] != record["rows"][mid][2:] or after[mid][:2] != record["rows"][mid][:2]:
                self.fail(f"undo of suggestion {record['proposal']}: item {mid} came back as {after[mid]}, "
                          f"not {record['rows'][mid]}")
            self.model.entries[mid].stage = INBOX
        action = record["action"]
        if action == MERGE:
            earlier = record["items"][result.memory_id]
            self.same_after_undo(rev, earlier, record, drop=AUTHOR_KEYS)
            entry.title, entry.content, entry.rev = rev.title, rev.content, rev.revision_id
            self.model.kept_by[result.memory_id] = set(earlier.source.metadata.get("kept") or ())
        elif action == UPDATE_EXISTING:
            earlier = record["target"]
            self.same_after_undo(rev, earlier, record, drop=("undid_suggestion", *AUTHOR_KEYS))
            entry.title, entry.content, entry.rev = rev.title, rev.content, rev.revision_id
            self.model.kept_by[result.memory_id] = set(earlier.source.metadata.get("kept") or ())
        else:
            self.retire(result.memory_id, retracted=True)
        self.count(f"undo {action}")
        return f"undo suggestion {record['proposal']} ({action})"

    def same_after_undo(self, rev, earlier, record: dict, *, drop: tuple[str, ...]) -> None:
        got = (rev.title, rev.content, rev.source.source_type, rev.source.source_ref,
               norm_meta(rev.source.metadata, drop=drop))
        want = (earlier.title, earlier.content, earlier.source.source_type, earlier.source.source_ref,
                norm_meta(earlier.source.metadata, drop=drop))  # the earlier one may carry an older undo's mark
        if got != want:
            self.fail(f"undo of suggestion {record['proposal']} gave back {got}, not {want}")
        # Work A (owner 2026-11-21, a rule change): the undo is a revert that names the revision it put back; that
        # revision keeps its own author. The rest of its source is still given back exactly (checked above).
        if author_of(rev) != revert_author(earlier.revision_id):
            self.fail(f"undo of suggestion {record['proposal']} is not a revert of {earlier.revision_id}: "
                      f"{author_of(rev)}")
        if "kept" not in earlier.source.metadata and "kept" in rev.source.metadata:
            self.note("undo of a suggestion adds an empty \"kept\" list to metadata that had none")

    def undo_space_move(self, record: dict) -> str:
        source, target, stage = record["source"], record["target"], record["stage"]
        ids = record["ids"]
        still = [mid for mid in ids if mid in self.model.entries and self.model.entries[mid].stage == stage
                 and self.model.entries[mid].space == target.space_id]
        # A memory deleted (retracted) since keeps its row in the space, so the Undo moves it back as well.
        deleted = [mid for mid in ids if stage == CURATED and self.model.retracted.get(mid) == target.space_id]
        self.service.use_space(target.curated)
        result = self.service.move_memories(self.control, ids, source.curated, inbox=stage == INBOX)
        if result["moved"] != len(still) + len(deleted):
            self.fail(f"Undo of a move moved {result['moved']} of {ids}, expected {len(still)} ({still}) and "
                      f"{len(deleted)} deleted since ({deleted})")
        for mid in deleted:
            self.model.retracted[mid] = source.space_id
            self.note("the Undo of a move also moves back a memory deleted since (its retracted row; harmless, "
                      "it is listed as deleted in the space it came from)")
        rows = snapshot(self.database)[0]
        for mid in still:
            self.model.entries[mid].space = source.space_id
            if self.model.entries[mid].rev == record["rows"][mid][2] and \
                    (rows[mid][:3], rows[mid][3]) != (record["rows"][mid][:3], record["rows"][mid][3]):
                self.fail(f"Undo of a move: {mid} is {rows[mid]}, was {record['rows'][mid]}")
        self.count("undo space move")
        return f"undo move {still} -> {source.space_id}"

    # Model bookkeeping and checks -------------------------------------------------------------------------------

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def left_behind(self, mid: str, space: str, what: str) -> None:
        """Was a known gap (found by this test, 2026-11-19): the kept items of a memory moved to another space
        stayed in their old kept area when it was deleted. Fixed in v0.4.5 (V4): ``chain`` now takes them too, and
        the run's comparison fails if one is left, so there is nothing to count here any more."""
        return None

    def retire(self, mid: str, *, retracted: bool = False) -> None:
        entry = self.model.entries.pop(mid)
        if retracted:
            self.model.retracted[mid] = entry.space
        else:
            self.model.erased.add(mid)

    def check_forgotten(self, gone: set[str]) -> None:
        live_text = " ".join(text for mid, texts in self.model.texts.items() if mid not in self.model.erased
                             for text in texts)
        for mid in gone:
            token = self.model.tokens.get(mid)
            for space in self.spaces:
                for scope in (space.curated, space.inbox):
                    for hit in (self.store.search(scope, token, limit=50) if token else ()):
                        if hit.memory_id in gone:
                            self.fail(f"search in {scope} still finds forgotten {mid}")
                        if token not in live_text:
                            self.fail(f"search in {scope} finds forgotten {mid}'s word {token} in {hit.memory_id}")
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as raw:
            for table in ("memories", "revisions", "memory_fts"):
                marks = ",".join("?" * len(gone))
                left = raw.execute(f"SELECT memory_id FROM {table} WHERE memory_id IN ({marks})",
                                   sorted(gone)).fetchall()
                if left:
                    self.fail(f"forgotten ids {left} are still in {table}")

    def check(self, before) -> None:
        mem_before, rev_before = before
        mem_after, rev_after = snapshot(self.database)
        for rid, row in rev_before.items():
            if row[0] in self.allowed_gone:
                continue
            if rev_after.get(rid) != row:
                self.fail(f"revision {rid} of {row[0]} changed or disappeared: {row} -> {rev_after.get(rid)}")
        for mid, row in mem_before.items():
            if mid in self.allowed_gone:
                continue
            if mid not in mem_after:
                self.fail(f"memory row {mid} disappeared ({row})")
            if mem_after[mid][3] != row[3]:
                self.fail(f"memory {mid} created_at changed")
        expected: dict[tuple[str, str], dict[str, Entry]] = {}
        for mid, entry in self.model.entries.items():
            expected.setdefault((entry.space, entry.stage), {})[mid] = entry
        for space in self.spaces:
            for stage in (CURATED, INBOX, KEPT):
                scope = self.scope(space.space_id, stage)
                found: dict[str, object] = {}
                while True:
                    page = self.store.list_current(scope, limit=500, offset=len(found))
                    found.update((rev.memory_id, rev) for rev in page)
                    if len(page) < 500:
                        break
                want = expected.get((space.space_id, stage), {})
                missing = sorted(set(want) - set(found))
                extra = sorted(set(found) - set(want))
                if missing:
                    self.fail(f"LOSS: {stage} {missing} of {space.space_id} are not readable any more")
                if extra:
                    self.fail(f"{stage} {extra} are in {space.space_id} but the model has no such item")
                for mid, entry in want.items():
                    rev = found[mid]
                    if (rev.title, rev.content, rev.revision_id) != (entry.title, entry.content, entry.rev):
                        self.fail(f"{mid} reads {rev.title!r}/{rev.content!r} ({rev.revision_id}), model has "
                                  f"{entry.title!r}/{entry.content!r} ({entry.rev})")
        for mid in self.model.retracted:
            if mid not in mem_after:
                self.fail(f"retracted memory {mid} has no row (only forgetting removes it)")

    # Driver -----------------------------------------------------------------------------------------------------

    OPS = (("add", 14), ("host_saves", 18), ("edit", 10), ("delete", 9), ("discard", 5), ("to_memories", 8),
           ("suggestion", 6), ("space_move", 7), ("forget", 6), ("undo", 12))

    def run(self, operations: int) -> None:
        names = [name for name, _weight in self.OPS]
        weights = [weight for _name, weight in self.OPS]
        for step in range(operations):
            name = self.rng.choices(names, weights)[0]
            self.allowed_gone: set[str] = set()
            before = snapshot(self.database)
            try:
                done = getattr(self, f"op_{name}")()
                self.log.append(f"{step}: {done or name + ' (nothing to do)'}")
                self.count(name if done else f"{name} skipped")
                self.check(before)
            except Exception as exc:
                self.log.append(f"{step}: {name} FAILED: {exc!r}")
                raise Violation(self.report(f"step {step} ({name}): {exc!r}")) from exc
        self.allowed_gone = set()
        problems = [(path.name, integrity(path)) for path in (self.database, control_database_for(self.database))]
        bad = [(name, result) for name, result in problems if result != [("ok",)]]
        if bad:
            raise Violation(self.report(f"integrity_check: {bad}"))

    def report(self, what: str) -> str:
        return (f"seed {self.seed}: {what}\nReplay: BIO_CE_NIGHT_FUZZ_SEEDS={self.seed} "
                f"BIO_CE_NIGHT_FUZZ_OPS=<at least {len(self.log)}>\nOperation log:\n" + "\n".join(self.log))


def _seeds() -> tuple[int, ...]:
    raw = os.environ.get("BIO_CE_NIGHT_FUZZ_SEEDS", "").strip()
    return tuple(int(part) for part in raw.split(",") if part.strip()) if raw else DEFAULT_SEEDS


def _operations() -> int:
    raw = os.environ.get("BIO_CE_NIGHT_FUZZ_OPS", "").strip()
    return int(raw) if raw else DEFAULT_OPS


class NightRandomOpsTests(unittest.TestCase):
    def test_random_operations_keep_every_memory(self):
        operations = _operations()
        totals: dict[str, int] = {}
        notes: list[str] = []
        for seed in _seeds():
            with self.subTest(seed=seed), tempfile.TemporaryDirectory(prefix="bio-ce-night-fuzz-") as temp:
                started = time.perf_counter()
                ops = RandomOps(seed, Path(temp))
                try:
                    ops.run(operations)
                finally:
                    ops.close()
                for name, count in ops.counts.items():
                    totals[name] = totals.get(name, 0) + count
                notes += [note for note in ops.notes if note not in notes]
                for what, count in ops.orphaned.items():
                    totals[f"kept items left behind by {what} (known gap)"] = totals.get(
                        f"kept items left behind by {what} (known gap)", 0) + count
                print(f"seed {seed}: {operations} operations in {time.perf_counter() - started:.1f} s, "
                      f"{len(ops.model.entries)} items at the end")
        print("operation counts:", json.dumps(dict(sorted(totals.items()))))
        for note in notes:
            print("by design:", note)
        # The run must reach the operations it is about, or it proves little.
        for name in ("add", "edit", "delete", "undo delete", "to_memories", "undo to-memories", "space_move",
                     "undo space move", "forget", f"approve {MERGE}", f"undo {MERGE}"):
            self.assertGreater(totals.get(name, 0), 0, f"no {name!r} ran: {totals}")


class NightFoundReproTests(unittest.TestCase):
    """What the random run found (2026-11-19), reduced to fixed steps. Not fixed tonight: tests only."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-night-repro-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.store = self.service._store
        self.control = ControlStore(control_database_for(self.database))
        self.control.set_personal_enabled(True)
        self.general = self.control.spaces()[0]

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    def host_saves(self, space, title: str, content: str) -> str:
        revision = self.store.add(space.inbox, title=title, content=content, source=HOST)
        self.control.inbox_seen(revision.memory_id)
        return revision.memory_id

    # NIGHT 2026-11-19 DATA LOSS REPRO: forgetting a retracted memory erases an inbox item that is kept for another,
    # live memory. Steps: a host saves item A; "To memories" makes memory M1 from A; Undo retracts M1 and gives A
    # back (M1's last live revision still lists A as kept); "To memories" again, this time updating memory M2 with
    # A, so A is kept for M2; Forget completely on the retracted M1 (Deleted list). inbox.forget_memory seeds the
    # erase from M1's last live revision, finds A in the kept area and erases it. A's row is gone, and the Undo of
    # the second move then gives M2 its earlier text back but cannot return A to the inbox (A's text is lost).
    # Found by test_random_operations_keep_every_memory, seed 11 (step 208 of 300 before that path was left out).
    # Fixed in v0.4.4-rc4 (inbox.still_kept_for_others); a passing test since the rebase onto it.
    def test_forgetting_a_retracted_memory_keeps_what_another_memory_kept(self):
        self.service.use_space(self.general.curated)
        item = self.host_saves(self.general, "Ramen", "The user likes miso ramen with extra corn.")
        first = self.service.move_inbox(self.control, item, title="Ramen",
                                        content="The user likes miso ramen with extra corn.")
        self.service.undo_move_inbox(self.control, item, first)  # M1 retracted, A back in the inbox
        other = self.service.add(title="Food", content="The user likes noodles.", source_ref="test")
        second = self.service.move_inbox(self.control, item, title="Food",
                                         content="The user likes miso ramen with extra corn.", update=other)
        retracted = [r.last for r in self.service.retracted() if r.last.memory_id == first.memory_id]
        self.service.forget(retracted[0], control=self.control)
        # A is kept for M2: it must still be there, and the Undo of the second move must give it back.
        self.assertEqual(self.store.read(kept_scope(self.general.inbox), item).content,
                         "The user likes miso ramen with extra corn.")
        self.service.undo_move_inbox(self.control, item, second)
        self.assertEqual(self.service.read_inbox(item).content, "The user likes miso ramen with extra corn.")

    # NIGHT 2026-11-19 FORGET-LEAVES-TEXT REPRO (not data loss: text stays that should go): a memory made from an
    # inbox item and then moved to another space keeps its original in the old space's kept area. Deleting or
    # forgetting it in the new space looks only in the new space's kept area (inbox.kept_originals), so the kept
    # original, with the same text, stays in the file for good (no list shows it, no expiry removes it).
    # Fixed in v0.4.5 (V4, inbox._kept_chain finds kept items by id in any space's kept area): a passing test now.
    def test_kept_items_of_a_moved_memory_go_with_its_delete(self):
        alpha = self.control.create_space("Alpha")
        self.service.use_space(self.general.curated)
        item = self.host_saves(self.general, "Invoices", "Invoices go out on the first business day kmq7.")
        made = self.service.move_inbox(self.control, item, title="Invoices",
                                       content="Invoices go out on the first business day kmq7.")
        self.service.move_memories(self.control, [made.memory_id], alpha.curated)
        self.service.use_space(alpha.curated)
        self.service.forget(self.service.read(made.memory_id), control=self.control)
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as raw:
            left = raw.execute("SELECT namespace FROM memories WHERE memory_id = ?", (item,)).fetchall()
            text = raw.execute("SELECT count(*) FROM revisions WHERE content LIKE '%kmq7%'").fetchone()[0]
        self.assertEqual((left, text), ([], 0), "forgetting the memory left its kept original behind")


if __name__ == "__main__":
    unittest.main()
