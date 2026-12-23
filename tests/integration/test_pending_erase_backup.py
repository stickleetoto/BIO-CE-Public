# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An intact old-client erase marker must never cross a desktop backup boundary."""

from contextlib import closing
import sqlite3

import pytest

from bio_ce import flag_cutover
from bio_ce.storage import backup
from bio_ce.storage.project_migration import migrate_projects
from .test_handoff_restore import append, live, snapshot  # noqa: F401


def _interrupt(db, flag, key):
    # Stop after the old client's first write. The real trigger records the
    # deletion, while both memory files still contain the same intact evidence.
    assert db.execute("DELETE FROM memory_flags WHERE memory_id=?", (key,)).rowcount == 1
    boundary = flag_cutover.read(db, required=True, recovering=True)
    assert boundary.erased == ((flag, key),)


def _control_rows(db):
    return tuple(tuple(tuple(row) for row in db.execute(sql)) for sql in (
        "SELECT * FROM memory_flags ORDER BY flag_id",
        "SELECT * FROM app_settings WHERE key='flags.cutover.v1'",
        "SELECT * FROM curation_items ORDER BY item_id",
    ))


@pytest.mark.parametrize("where", ["publish", "live", "selected"])
def test_pending_flag_erase_blocks_publication_and_restore_without_mutation(live, where):
    p = live
    migrate_projects(p.path, p.path.parent / "original.sqlite3")
    scope = p.app.scope
    flag = p.control.flag_wrong(p.a.memory_id, p.a.revision_id, project=scope.project, namespace=scope.namespace)
    assert p.app.create_backup(p.backup) == p.backup
    paired = backup.pair_path(p.backup)
    # Make a successful replacement observable even if both memory IDs survive.
    append(p, None, "New live decision")
    if where == "selected":
        with closing(sqlite3.connect(paired, isolation_level=None)) as db:
            _interrupt(db, flag, p.a.memory_id)
    else:
        with p.control.held_write():
            _interrupt(p.control._connection, flag, p.a.memory_id)

    assert backup.check_pair(p.backup) == (backup.PAIR_MATCHED, paired)
    before = snapshot(p), _control_rows(p.control._connection)
    hashes = backup.file_sha256(p.backup), backup.file_sha256(paired)
    if where == "publish":
        target = p.backup.with_name("pending.sqlite3")
        with pytest.raises(backup.BackupError):
            p.app.create_backup(target)
        assert not target.exists() and not backup.pair_path(target).exists()
    else:
        with pytest.raises(backup.BackupError):
            p.app.restore_backup(p.backup, control=p.control)
    assert (snapshot(p), _control_rows(p.control._connection)) == before
    assert (backup.file_sha256(p.backup), backup.file_sha256(paired)) == hashes
