# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the forced-kill tests of test_night_kill_recovery.py for a feature
v0.5 removes (merging inbox items through a curation suggestion), moved here unchanged with their constant. The child
process script (its "merge" branch) stays in test_night_kill_recovery.py. The V5 delete commit deletes this file.
"""

from __future__ import annotations

import json
from pathlib import Path
import random

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError
from bio_ce.curation import CurationService, kept_scope
from bio_ce.spaces import PERSONAL_SPACE
from tests.integration.test_night_kill_recovery import GENERAL_INBOX, HOST, RANDOM_KILLS, _KillHarness, _report


# Merge ---------------------------------------------------------------------------------------------------------

MERGE_GROUPS = 40


class MergeKillTests(_KillHarness):
    """Unit: one suggestion. approve() revises the newest item (memories transaction 1), moves the others to the
    inbox's kept area (transaction 2), then marks the suggestion approved (control file). Undo needs the mark.
    All or nothing: a suggestion is either approved with its result and kept items, or not approved with every
    item in the inbox as it was. Never lost: every item's text is still in BIO CE (current or in History)."""

    @classmethod
    def build(cls, store, control, database) -> None:
        rng = random.Random(40)

        def word() -> str:  # a made-up word, so no two groups share vocabulary
            return "".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3))

        for group in range(MERGE_GROUPS):
            vocabulary = [word() for _ in range(10)]
            base = " ".join(vocabulary[:8])
            for extra in ("", " " + vocabulary[8], " " + vocabulary[9]):
                revision = store.add(GENERAL_INBOX, title=vocabulary[0].title(), content=base + extra + ".",
                                     source=HOST)
                control.inbox_seen(revision.memory_id)
        spaces = (*control.spaces(), PERSONAL_SPACE)
        CurationService(store, control, spaces).find()
        merges = [s for s in CurationService(store, control, spaces).suggestions() if s.action == "merge"]
        assert len(merges) >= MERGE_GROUPS // 2, len(merges)
        store_items = {s.proposal_id: list(s.items) for s in merges}
        (database.parent / "night-merge.json").write_text(json.dumps(store_items), encoding="utf-8")

    def check(self, db: Path) -> dict:
        self.integrity(db)
        plan = {int(k): v for k, v in json.loads((db.parent / "night-merge.json").read_text("utf-8")).items()}
        # The suggestion status as the kill left it, before startup marks anything stale.
        before = ControlStore(control_database_for(db))
        try:
            status = {pid: before.curation_proposal(pid)["status"] for pid in plan}
        finally:
            before.close()
        service, control = self.startup(db, "night team")
        store = service._store
        aside = kept_scope(GENERAL_INBOX)
        half = []
        for pid, items in plan.items():
            where = {}
            for memory_id, revision_id in items:
                for scope in (GENERAL_INBOX, aside):
                    try:
                        where[memory_id] = (scope, store.read(scope, memory_id))
                        break
                    except MemoryNotFoundError:
                        continue
                self.assertIn(memory_id, where, f"suggestion {pid}: an item is gone")  # never lost
                scope, _current = where[memory_id]
                self.assertIn(revision_id, {r.revision_id for r in store.history(scope, memory_id)})
            untouched = all(where[m][0] == GENERAL_INBOX and where[m][1].revision_id == r for m, r in items)
            marked = [m for m, _r in items if where[m][1].source.metadata.get("suggestion") == pid]
            approved = (status[pid] == "approved" and len(marked) == 1 and where[marked[0]][0] == GENERAL_INBOX
                        and all(where[m][0] == aside for m, _r in items if m != marked[0]))
            if not (untouched or approved):
                half.append({"proposal": pid, "status": status[pid], "marked": len(marked),
                             "aside": sum(where[m][0] == aside for m, _r in items)})
        self.integrity(db)
        return {"approved": sum(s == "approved" for s in status.values()), "half": half}

    def scenario(self, name: str, runs: list[dict]) -> dict:
        tally = {"kills": 0, "finished": 0, "half_written": 0, "points": set()}
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "merge", **spec)
            result = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.1f}s")
            tally["half_written"] += len(result["half"])
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_during_merges(self):
        rng = random.Random(7)
        self.scenario("merge_random", [{"delay": rng.uniform(0.0, 1.5)} for _ in range(RANDOM_KILLS)])

    def test_kill_after_a_suggestion_is_marked_approved_is_all_or_nothing(self):
        hook = ("bio_ce.control_store:ControlStore", "set_curation_proposal_status", "after", 2)
        tally = self.scenario("merge_after_status", [{"hook": hook, "wait_for": "AT set_curation_proposal_status"}])
        self.assertEqual(tally["half_written"], 0)

    # NIGHT 2026-11-19 DATA LOSS REPRO: not a loss, a half-written merge. A kill after the newest item is revised
    # to the merged text and before the others move aside (or before the suggestion is marked approved) leaves the
    # suggestion unapproved: startup marks it stale, so it can't be undone, while the merge is half applied (the
    # merged text and the originals side by side in the inbox, or the originals aside with no undo).
    # DAY 2026-11-19 item B: fixed (approve's revise and move are one memories transaction, store.together(); a
    # result left without its status is marked approved by mark_stale); expectedFailure removed.
    def test_kill_inside_an_approval_leaves_a_half_merge(self):
        found = []
        for name in ("revise", "move"):
            db = self.fresh()
            hook = ("bio_ce.storage.sqlite_store:SQLiteMemoryStore", name, "after", 1)
            self.assertEqual(self.run_child(db, "merge", hook=hook, wait_for=f"AT {name}"), "killed-at-hook")
            found.extend(self.check(db)["half"])
        _report("merge_inside_approval", {"half": found})
        self.assertEqual(found, [])
