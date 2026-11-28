# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_disk_full.py for a feature v0.5 removes (the
capture pass), moved here unchanged. The V5 delete commit deletes this file.
"""

from __future__ import annotations

from contextlib import closing
import sqlite3

from bio_ce.control_store import ControlStore, control_database_for
from tests.integration.test_disk_full import _Fixture, full_drive, history


class CaptureTests(_Fixture):
    def test_a_capture_pass_on_a_full_drive_loses_nothing_and_works_again(self):
        from bio_ce.capture.collector import run_pass
        from tests.capture_fixtures import make
        import json
        from datetime import datetime, timedelta, timezone

        fixture = make(self.root / "hosts")
        control = ControlStore(control_database_for(self.database))
        self.addCleanup(control.close)
        control.create_grant("claude")
        control.set_capture_setting("capture.enabled.claude-code", "1")
        control.set_capture_setting("capture.consent.claude-code", json.dumps(
            {"version": 1, "at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), "backfill_days": 30}))
        before = history(self.database)
        with full_drive(self.folder, self.service._store._connection, control._connection):
            from bio_ce.storage.sidecars import DiskSpaceError

            try:
                run_pass(self.database, {"claude-code": fixture.claude_dir}, ["claude-code"])
            except (sqlite3.OperationalError, OSError, DiskSpaceError):
                pass  # a clear error is fine (since item B, the disk-space one); what matters is below
        self.assertEqual(history(self.database), before)
        run_pass(self.database, {"claude-code": fixture.claude_dir}, ["claude-code"])
        with closing(sqlite3.connect(control.path)) as raw:
            found = raw.execute("SELECT COUNT(*) FROM capture_candidates").fetchone()[0]
        self.assertGreater(found, 0, "once there is room, the pass reads the conversations")
