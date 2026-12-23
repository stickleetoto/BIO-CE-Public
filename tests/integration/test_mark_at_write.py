# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Deterministic peer writes just before acquiring the real control writer lock."""

from contextlib import contextmanager
from unittest.mock import patch

from bio_ce.control_store import AccessDenied, ControlStore, MODE_PAUSED
from tests.integration.test_v1_brakes_and_retract import _Fixture, GENERAL


class TestUserMarkAtWrite(_Fixture):
    def _race(self, action, change):
        row = self.users[0]
        cid = self.grant.connection_id
        acquire = self.control.held_write

        @contextmanager
        def after_peer():
            with ControlStore(self.control.path) as other:
                if change == "flag":
                    other.flag_wrong(row.memory_id, row.revision_id, project=GENERAL.project,
                                     namespace=GENERAL.namespace)
                elif change == "brake":
                    other.trip_brake(cid, "edit")
                elif change == "pause":
                    other.set_mode(cid, MODE_PAUSED)
                elif change == "rate":
                    for _ in range(self.writer.max_writes_per_hour):
                        other.record(host="codex", connection_id=cid, action="create", outcome="created")
            with acquire():
                yield

        with patch.object(self.control, "held_write", after_peer):
            def write():
                if action == "update":
                    return self.update(row.memory_id, "The user corrected the number of daily backups to four.")
                return self.retract(row.memory_id)

            if change == "pause":
                with self.assertRaises(AccessDenied):
                    write()
            else:
                result = write()
                code = {"brake": "brake", "rate": "rate_limited", "flag": "marked_wrong"}[change]
                self.assertEqual((result.get("status"), result.get("code")), ("refused", code))
        self.assertEqual(self.current(row.memory_id).revision_id, row.revision_id)
        if change == "flag":
            self.assertTrue(self.service.flag_of(self.control, row.memory_id))
        if change == "brake":
            self.assertIn("edit", self.control.brakes(cid))

    def test_mark_during_update(self):
        self._race("update", "flag")

    def test_mark_during_retraction(self):
        self._race("retract", "flag")

    def test_limit_during_update(self):
        self._race("update", "rate")

    def test_limit_during_retraction(self):
        self._race("retract", "rate")

    def test_brake_during_update(self):
        self._race("update", "brake")

    def test_brake_during_retraction(self):
        self._race("retract", "brake")

    def test_pause_during_update(self):
        self._race("update", "pause")

    def test_pause_during_retraction(self):
        self._race("retract", "pause")
