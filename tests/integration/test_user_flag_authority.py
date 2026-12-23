# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only the person using the app may end a wrong mark. Synthetic stores only."""

from contextlib import closing
import json
import sqlite3

from bio_ce.control_store import control_database_for
from . import test_question_permissions as fixtures


class TestUserFlagAuthority(fixtures._Data):
    def arguments(self, key, outcome):
        values = {"memory_id": fixtures.MEMORIES[key][0], "outcome": outcome,
                  "reason": "Synthetic proposal reason qxonlyreason", "model": "qxonlymodel"}
        if outcome != "kept":
            values["expected_revision_id"] = self.revisions[key]
        if outcome == "fixed":
            values.update(title="Synthetic correction", content="The user specified qxonlycorrection.",
                          confidence="high", evidence="user_confirmed")
        return values

    def test_a_proposal_neither_resolves_nor_persists_any_outcome(self):
        for outcome in ("kept", "fixed", "retract"):
            with self.subTest(outcome=outcome):
                database = self.copy("alpha")
                call = self.server(database, "full")
                arguments = self.arguments("alpha", outcome)
                before = self.flag_row(database, "alpha")
                with closing(sqlite3.connect(database)) as raw:
                    original = list(raw.iterdump())
                failed, text = call("bio_memory_resolve_flag", **arguments)
                self.assertFalse(failed, text)
                self.assertEqual(self.flag_row(database, "alpha"), before)
                with closing(sqlite3.connect(database)) as raw:
                    self.assertEqual(list(raw.iterdump()), original)
                result = json.loads(text)
                self.assertEqual(result["status"], "user_action_required")
                self.assertEqual(result["memory_id"], arguments["memory_id"])
                self.assertIn("BIO CE", result["next_step"])
                self.assertIn("Memories", result["next_step"])
                self.assertNotIn("qxonly", text)
                with closing(sqlite3.connect(control_database_for(database))) as raw:
                    self.assertNotIn("qxonly", "\n".join(raw.iterdump()))
                # Repeating the same request must not consume the mark or create a queue.
                self.assertEqual(call("bio_memory_resolve_flag", **arguments), (False, text))
                self.assertEqual(self.flag_row(database, "alpha"), before)

    def test_an_unreadable_mark_has_no_side_channel_for_any_outcome(self):
        for outcome in ("kept", "fixed", "retract"):
            with self.subTest(outcome=outcome):
                hidden, absent = self.copy("beta"), self.copy()
                args = self.arguments("beta", outcome)
                before = self.flag_row(hidden, "beta")
                answer = self.server(hidden, "lim_row")("bio_memory_resolve_flag", **args)
                self.assertEqual(answer, self.server(absent, "lim_row")("bio_memory_resolve_flag", **args))
                self.assertFalse(answer[0])
                self.assertEqual(json.loads(answer[1]), {"status": "no_flag", "memory_id": args["memory_id"]})
                self.assertEqual(self.flag_row(hidden, "beta"), before)

    def test_a_readable_but_unwritable_space_cannot_receive_action_guidance(self):
        database = self.copy("beta")
        before = self.flag_row(database, "beta")
        for outcome in ("kept", "fixed", "retract"):
            with self.subTest(outcome=outcome):
                failed, text = self.server(database, "ro_space")("bio_memory_resolve_flag",
                                                                  **self.arguments("beta", outcome))
                self.assertNotIn("user_action_required", text)
                self.assertTrue(failed or json.loads(text)["status"] == "no_flag")
                self.assertEqual(self.flag_row(database, "beta"), before)
