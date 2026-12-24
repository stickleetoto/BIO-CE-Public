# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An old AI proposal is not a new, individual owner decision on a wrong mark."""

from unittest import mock

from bio_ce import migration
from bio_ce.control_store import ControlStoreError, control_database_for, ControlStore
from bio_ce.core.models import RevisionConflictError
from tests.integration.test_flag_cutover import install, legacy_close
from tests.integration.test_v3_migration import GENERAL, _Fixture


class TestLegacyMarks(_Fixture):
    def mark(self, control):
        return control.flag_wrong(self.base.memory_id, self.base.revision_id,
                                  project=GENERAL.project, namespace=GENERAL.namespace)

    def unchanged(self, flag):
        self.assertEqual(self.service._store.read(GENERAL, self.base.memory_id), self.base)
        self.assertIn(flag, [row["flag_id"] for row in self.control.open_flags()])

    def check_batch(self, flag):
        outcome = migration.to_memories(self.service, self.control, self.export_folder)
        self.unchanged(flag)
        self.assertIn(self.update_id, [row["review_id"] for row in outcome.not_applied])
        self.assertEqual(self.control.review(self.update_id).status, "failed")
        self.assertNotIn(self.base.memory_id, [row["memory_id"] for row in outcome.made])
        self.assertTrue(outcome.backup.is_file())
        self.assertTrue(any(row["kind"] == "review_update" for row in self.exported(outcome)))
        self.assertEqual(self.control.review(self.create_id).status, "approved")

    def test_marked_before_bulk_approval(self):
        self.check_batch(self.mark(self.control))

    def test_effective_mark_after_old_ai_closure(self):
        from bio_ce.storage.project_migration import migrate_projects

        # A completed transition has both the control boundary and the
        # matching memory schema. Exercise the real transition before the
        # old client writes, including the backup made by the batch.
        flag = self.mark(self.control)
        migrate_projects(self.database, self.root / "before-projects.sqlite3")
        legacy_close(self.control, mid=self.base.memory_id)
        self.check_batch(flag)

    def test_control_only_boundary_preserves_mark_and_blocks_the_batch(self):
        from bio_ce.storage.backup import BackupError

        flag = self.mark(self.control)
        install(self.control)
        legacy_close(self.control, mid=self.base.memory_id)
        with self.assertRaises(BackupError):
            migration.to_memories(self.service, self.control, self.export_folder)
        self.unchanged(flag)
        for key in (self.create_id, self.update_id, self.retract_id):
            self.assertEqual(self.control.review(key).status, "pending")

    def test_marked_by_another_writer_after_the_item_was_loaded(self):
        old = migration.ReviewService._pending
        marks = []

        def interleave(service, key):
            item = old(service, key)
            if key == self.update_id and not marks:
                with ControlStore(control_database_for(self.database)) as peer:
                    marks.append(self.mark(peer))
            return item

        with mock.patch.object(migration.ReviewService, "_pending", interleave):
            outcome = migration.to_memories(self.service, self.control, self.export_folder)
        self.assertEqual(len(marks), 1)
        self.unchanged(marks[0])
        self.assertIn(self.update_id, [row["review_id"] for row in outcome.not_applied])

    def test_explicit_user_clear_before_migration_is_effective(self):
        self.mark(self.control)
        self.assertTrue(self.control.close_flag(self.base.memory_id, "cleared", closed_by="user_app"))
        migration.to_memories(self.service, self.control, self.export_folder)
        self.assertEqual(self.service._store.read(GENERAL, self.base.memory_id).content,
                         "The user deploys on Thursdays.")

    def test_legacy_retract_helper_has_no_power_to_clear_a_mark(self):
        flag = self.mark(self.control)
        with self.assertRaises(RevisionConflictError):
            migration.ReviewService(self.service._store, self.control, GENERAL).approve(self.retract_id)
        self.unchanged(flag)

    def test_flag_read_error_leaves_the_update_pending(self):
        flag = self.mark(self.control)

        def broken():
            self.assertTrue(self.control._connection.in_transaction)
            raise ControlStoreError("synthetic read failure")

        with mock.patch.object(self.control, "open_flags", broken), self.assertRaises(ControlStoreError):
            migration.ReviewService(self.service._store, self.control, GENERAL).approve(self.update_id)
        self.unchanged(flag)
        self.assertEqual(self.control.review(self.update_id).status, "pending")

    def test_an_existing_mark_cannot_be_copied_around_the_guard_as_a_new_item(self):
        flag = self.mark(self.control)
        def revisions():
            with self.service._store._read_transaction():
                return tuple(map(tuple, self.service._store._connection.execute(
                    "SELECT memory_id,revision_id FROM revisions ORDER BY rowid")))

        before = revisions()
        with self.assertRaises(RevisionConflictError):
            migration.ReviewService(self.service._store, self.control, GENERAL).approve(self.update_id, as_new=True)
        self.assertEqual(before, revisions())
        self.unchanged(flag)

    def test_missing_cutover_in_an_activated_store_cannot_be_treated_as_unmarked(self):
        from bio_ce.storage.project_schema import ensure_schema

        ensure_schema(self.service._store, initialize=True)
        with self.assertRaises(ControlStoreError):
            migration.ReviewService(self.service._store, self.control, GENERAL).approve(self.update_id)
        self.assertEqual(self.service._store.read(GENERAL, self.base.memory_id), self.base)
        self.assertEqual(self.control.review(self.update_id).status, "pending")
