# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-152 (owner 2026-11-28; data_safety): "is that process still running" is answered by one check everywhere, and a
process that has ended is never taken for running.

Before the fix, the D-127 guard asked "can the process be opened" (``sidecars._process_started``): on Windows a process
that has ended can still be opened, with its start time, while any program holds a handle to it. The guard then took a
killed writer for a running one and skipped every check of the file (an older copy over its own crash -wal opened).
``server_lifetime.process_alive`` read the exit code: a process that ended with code 259 (STILL_ACTIVE) read as running.
A process that can't be checked (access denied) counted as running for the guard (owner item 2, option B: no more).

Now ``bio_ce.process_status`` waits for the process with a zero timeout (an ended process is signalled). The guard tests
over real files are in ``test_foreign_sidecars.py`` (ProcessCheckGuardTests). Windows only, like BIO CE.
"""

from __future__ import annotations

import unittest

from bio_ce import server_lifetime
from bio_ce.storage import sidecars
from tests import process_cases


class EndedProcessTests(unittest.TestCase):
    def test_an_ended_writer_whose_parent_holds_its_handle_is_not_running(self):
        child = process_cases.ended_but_held(9)
        started = process_cases.start_time(child)
        self.assertFalse(sidecars._alive({"pid": child.pid, "started": started}),
                         "the guard: a killed writer is not a live writer, even while its handle is held")
        self.assertFalse(sidecars._alive({"pid": child.pid}))
        self.assertFalse(server_lifetime.process_alive(child.pid))

    def test_an_ended_process_whose_exit_code_is_259_is_not_running(self):
        """259 is STILL_ACTIVE: the exit code alone can't tell this one from a running process."""
        child = process_cases.ended_but_held(259)
        self.assertEqual(child.returncode, 259)
        self.assertFalse(server_lifetime.process_alive(child.pid))
        self.assertFalse(sidecars._alive({"pid": child.pid, "started": process_cases.start_time(child)}))

    def test_a_running_process_is_running(self):
        """The positive control: the same checks say "running" for a process that runs, with its own start time."""
        child = process_cases.running()
        self.addCleanup(process_cases.stop, child)
        self.assertTrue(sidecars._alive({"pid": child.pid, "started": process_cases.start_time(child)}))
        self.assertTrue(sidecars._alive({"pid": child.pid}))
        self.assertTrue(server_lifetime.process_alive(child.pid))


class UncheckableProcessTests(unittest.TestCase):
    def test_a_process_that_cannot_be_checked_is_not_taken_for_a_live_writer(self):
        """Owner item 2 (option B): access denied is not "running"; the guard goes on to its next check."""
        child = process_cases.uncheckable()
        self.addCleanup(process_cases.stop, child)
        self.assertFalse(sidecars._alive({"pid": child.pid, "started": process_cases.start_time(child)}))
        self.assertFalse(sidecars._alive({"pid": child.pid}))


class ReusedProcessIdTests(unittest.TestCase):
    def test_a_process_id_now_used_by_another_program_is_not_the_recorded_writer(self):
        """The recorded writer ended and another program got its ID: another start time, so not that writer."""
        child = process_cases.running()
        self.addCleanup(process_cases.stop, child)
        recorded = process_cases.start_time(child) - 10_000_000  # the writer that had this ID started a second earlier
        self.assertFalse(sidecars._alive({"pid": child.pid, "started": recorded}))


class ProcessStatusTests(unittest.TestCase):
    """The one check itself (after the fix): three answers, and the start time."""

    def test_the_three_answers(self):
        from bio_ce import process_status as status

        running = process_cases.running()
        self.addCleanup(process_cases.stop, running)
        ended = process_cases.ended_but_held(259)
        started = process_cases.start_time(running)
        self.assertEqual(status.process_state(running.pid), status.RUNNING)
        self.assertEqual(status.process_state(running.pid, started), status.RUNNING)
        self.assertEqual(status.process_started(running.pid), started)
        self.assertEqual(status.process_state(running.pid, started - 1), status.ENDED, "its ID, another process")
        self.assertEqual(status.process_state(ended.pid), status.ENDED)
        self.assertIsNone(status.process_started(ended.pid))
        for pid in (0, -1):
            self.assertEqual(status.process_state(pid), status.ENDED)
        self.assertEqual(status.THIS_PROCESS_STARTED, status.process_started(__import__("os").getpid()))

    def test_the_third_answer_unknown(self):
        """The third answer, apart: the access-denied child can't be made under an administrator with debug rights."""
        from bio_ce import process_status as status

        uncheckable = process_cases.uncheckable()
        self.addCleanup(process_cases.stop, uncheckable)
        self.assertEqual(status.process_state(uncheckable.pid), status.UNKNOWN)
        self.assertIsNone(status.process_started(uncheckable.pid))
        self.assertFalse(status.process_alive(uncheckable.pid))

    def test_a_server_whose_parent_cannot_be_checked_does_not_end(self):
        """The parent watch ends the server only when its parent has ended, not when it can't be checked."""
        child = process_cases.uncheckable()
        self.addCleanup(process_cases.stop, child)
        reasons: list[str] = []
        lifetime = server_lifetime.ServerLifetime(reasons.append, idle_seconds=0, parent_pid=child.pid)
        lifetime._watch_parent()  # returns at once: it can't wait on that process
        self.assertEqual(reasons, [])

    def test_a_server_whose_parent_has_ended_ends(self):
        reasons: list[str] = []
        ended = process_cases.ended_but_held(9)
        server_lifetime.ServerLifetime(reasons.append, idle_seconds=0, parent_pid=ended.pid)._watch_parent()
        self.assertEqual(reasons, ["the process that started it has ended"])


if __name__ == "__main__":
    unittest.main()
