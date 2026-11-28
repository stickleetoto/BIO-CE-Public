# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Revision authors survive a rollback to the published v0.4.4-rc4 and an upgrade again (work A-7, owner
2026-11-21; sandbox paths and synthetic data only).

This version writes memories with authors (an AI connection, the user in the app, an inbox move, an undo that is a
revert, a review queued with its author), and one from before authors were recorded. Then v0.4.4-rc4's own code
(``git archive`` of the tag) opens the same files and works with them: it reads every memory's history, edits one in
the app, approves the queued review, and moves an inbox item. Then this version again:

- every revision written before the rollback is byte for byte as it was (text, the old source fields, the authors);
- the revisions rc4 wrote read as "unknown" (rc4 records no author) and keep rc4's own source fields;
- the revert still names the revision it put back, whose text it has;
- the database stays at user_version 1, the control file at 2, and both pass an integrity check.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest

from bio_ce.authorship import author_of
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests import legacy_v04

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"
GENERAL = MemoryScope("bio-ce-personal", "default")
CLIENT = {"name": "codex-mcp-client", "version": "0.170.0"}


def rows(database: Path) -> dict[str, tuple]:
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as db:
        return {row[0]: row for row in db.execute(
            "SELECT revision_id, memory_id, revision_number, kind, title, content, source_type, source_ref, "
            "source_metadata_json, recorded_at, previous_revision_id FROM revisions")}


def pragma(database: Path, name: str) -> object:
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as db:
        return db.execute(f"PRAGMA {name}").fetchone()[0]


RC4_SCRIPT = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import bio_ce
from pathlib import Path
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.desktop import DesktopMemoryService
database = Path(sys.argv[2])
plan = json.loads(sys.argv[3])
scope = MemoryScope('bio-ce-personal', 'default')
service = DesktopMemoryService(database)
control = ControlStore(control_database_for(database))
out = {'version': bio_ce.__version__, 'module': bio_ce.__file__, 'histories': {}}
for memory_id in plan['memories']:
    out['histories'][memory_id] = [[r.revision_number, r.title, r.content] for r in service.history(memory_id)]
current = service.read(plan['edit'])
out['edited'] = service.revise(current, title=current.title, content='Changed in v0.4.4 after the rollback.',
                               source_ref='v044').revision_id
out['approved'] = service.approve_review(control, plan['review']).revision_id
item = service.read_inbox(plan['inbox'])
out['moved'] = service.move_inbox(control, item.memory_id, title=item.title, content=item.content or '').revision_id
control.close()
service.close()
print(json.dumps(out))
"""


class AuthorsRollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-authors-rc4-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"

    def export_tag_src(self) -> Path:
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{TAG} is not in this clone")
        archive = self.root / "rc4.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), TAG, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "rc4", filter="data")
        return self.root / "rc4" / "src"

    def build(self) -> dict:
        """What this version writes before the rollback."""
        store = SQLiteMemoryStore(self.database)
        legacy = store.add(GENERAL, title="Indent", content="Four spaces, never tabs.",
                           source=SourceProvenance("user-entered", "bio-ce-desktop"))
        store.close()
        control = ControlStore(control_database_for(self.database))
        grant, _token = control.create_grant("codex")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        writer = AutoMemoryWriter(self.database, control, scope=GENERAL, connection_id=grant.connection_id,
                                  client=CLIENT)
        saved = writer.create(title="Deploy day", content="The user deploys only on Fridays.", category="decision",
                              confidence="high", evidence="user_stated", model="gpt-5.5-codex")
        # Rule change, v0.5 V4 (BIO_CE_V05_MODEL.md §1.1): a guess is refused now, so the queued review is one an
        # earlier version wrote, with its author as that version recorded it (AutoMemoryWriter._queue).
        from bio_ce.authorship import AUTHOR, ai_author
        queued = {"review_id": legacy_v04.enqueue_review(
            control, host="codex", connection_id=grant.connection_id, kind="create", title="Theme",
            content="The user seems to like dark themes.",
            review_reason="not stated or confirmed by the user with high confidence",
            metadata={"category": "preference", "confidence": "medium", "evidence": "inferred",
                      "project": GENERAL.project, "namespace": GENERAL.namespace,
                      AUTHOR: ai_author("codex", grant.connection_id, client=CLIENT)})}
        service = DesktopMemoryService(self.database)
        first = service.read(saved["memory_id"])
        changed = service.revise(first, title=first.title, content="The user deploys on Fridays, at noon.",
                                 source_ref="test")
        store = SQLiteMemoryStore(self.database)
        source = SourceProvenance("ai-auto-memory", f"codex:{grant.connection_id}",
                                  {"host": "codex", "author": {"kind": "ai", "host": "codex",
                                                               "connection_id": grant.connection_id}})
        to_undo = store.add(inbox_scope(GENERAL), title="Deploy day", content="The user deploys on Thursdays now.",
                            source=source)
        for_rc4 = store.add(inbox_scope(GENERAL), title="Units", content="The user measures in metric units.",
                            source=source)
        store.close()
        # v0.5 V5: the v0.4 move and its Undo (tests.legacy_v04, the writes the removed code made).
        moved = legacy_v04.move_inbox(service, control, to_undo.memory_id, title=to_undo.title,
                                      content=to_undo.content or "", update=changed)
        reverted = legacy_v04.undo_move_inbox(service, control, to_undo.memory_id, moved)
        # LLM-only stage 1 (owner 2026-11-22): a memory deleted and brought back, and one marked wrong.
        phone = service.add(title="Phone", content="The phone number was 555-0100.", source_ref="test")
        service.retract(phone)
        service.restore_retracted(phone.memory_id)
        service.flag_wrong(control, legacy.memory_id)
        # v0.5 V2 (added only): a space with a description, "always", an alias, and a recorded move.
        alpha = control.create_space("Alpha")
        control.set_space_description(alpha.space_id, "The Alpha project.")
        control.set_space_recall(alpha.space_id, "always")
        control.add_space_alias(alpha.space_id, "알파")
        control.record_space_move(memory_id=phone.memory_id, source=GENERAL, target=alpha.curated,
                                  connection_id=None)
        self.alpha_id = alpha.space_id
        service.close()
        control.close()
        return {"legacy": legacy.memory_id, "saved": saved["memory_id"], "review": int(queued["review_id"]),
                "inbox": for_rc4.memory_id, "changed": changed.revision_id, "reverted": reverted.revision_id,
                "phone": phone.memory_id}

    def test_rollback_to_rc4_and_upgrade_again_keep_texts_sources_authors_and_reverts(self):
        old_src = self.export_tag_src()
        made = self.build()
        before = rows(self.database)
        authors_before = {revision_id: author_of(json.loads(row[8])) for revision_id, row in before.items()}
        self.assertEqual(authors_before[made["reverted"]], {"kind": "revert", "reverted_to": made["changed"]})
        plan = {"memories": [made["legacy"], made["saved"], made["phone"]], "edit": made["legacy"],
                "review": made["review"], "inbox": made["inbox"]}
        done = subprocess.run([sys.executable, "-c", RC4_SCRIPT, str(old_src), str(self.database), json.dumps(plan)],
                              capture_output=True, text=True, timeout=180, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        old = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(old["version"], "0.4.4rc4")
        self.assertTrue(Path(old["module"]).resolve().is_relative_to(old_src.resolve()), old["module"])
        self.assertEqual([entry[0] for entry in old["histories"][made["saved"]]], [1, 2, 3, 4],
                         "rc4 reads every revision written with authors")
        self.assertEqual(old["histories"][made["phone"]][-1][2], "The phone number was 555-0100.",
                         "rc4 reads a memory brought back after it was deleted")

        # This version again.
        after = rows(self.database)
        for revision_id, row in before.items():
            self.assertEqual(after[revision_id], row, f"revision {revision_id} changed during the round trip")
        rc4_made = set(after) - set(before)
        self.assertEqual(rc4_made, {old["edited"], old["approved"], old["moved"]})
        for revision_id in rc4_made:
            self.assertEqual(author_of(json.loads(after[revision_id][8])), {"kind": "unknown"})
        self.assertEqual(after[old["edited"]][6], "user-entered", "rc4's own source fields are kept")
        service = DesktopMemoryService(self.database)
        self.addCleanup(service.close)
        history = {revision.revision_id: revision for revision in service.history(made["saved"])}
        self.assertEqual(history[made["reverted"]].content, history[made["changed"]].content,
                         "the revert has the text of the revision it names")
        self.assertEqual(author_of(history[made["changed"]]), {"kind": "user_app"})
        self.assertEqual([author["kind"] for _id, _number, author in service.authors(made["saved"])],
                         ["ai", "user_app", "ai", "revert"])
        again = service.revise(service.read(made["legacy"]), title="Indent", content="Four spaces, also in YAML.",
                               source_ref="test")
        self.assertEqual(author_of(again), {"kind": "user_app"}, "authors are recorded again after the upgrade")
        # v0.5 V2: rc4 opened a control file with the new columns and tables and they are intact afterwards.
        with ControlStore(control_database_for(self.database)) as control:
            alpha = control.space(self.alpha_id)
            self.assertEqual((alpha.description, alpha.recall_kind), ("The Alpha project.", "always"))
            self.assertEqual(control.space_aliases()[self.alpha_id], ["알파"])
            self.assertEqual(len(control.space_moves_of(made["phone"])), 1)
        self.assertEqual(pragma(self.database, "user_version"), 1)
        self.assertEqual(pragma(control_database_for(self.database), "user_version"), 2)
        self.assertEqual(pragma(self.database, "integrity_check"), "ok")
        self.assertEqual(pragma(control_database_for(self.database), "integrity_check"), "ok")


if __name__ == "__main__":
    unittest.main()
