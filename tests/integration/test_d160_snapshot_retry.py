# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-160 (owner 2026-12-05, v1.1 backlog → v1.1): a screen read that meets another program's write in the middle
(``SnapshotChangedError``) is read once more; if that fails too, the screen says to try again, not a raw error. A
write is never run a second time. The endurance test saw this once in four hours (no data lost). Synthetic data only.
"""

from __future__ import annotations

import unittest
from unittest import mock

from bio_ce.core.models import SnapshotChangedError
from tests.integration.test_webview_bridge import _Fixture


def _changed() -> SnapshotChangedError:
    return SnapshotChangedError("memory changed during read; retry the request")


class SnapshotRetryTests(_Fixture):
    def retry_text(self) -> str:
        return self.bridge._t("error.retry")

    def test_a_read_that_meets_a_write_is_read_again(self):
        real = self.service.list
        calls = []

        def once_changed(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise _changed()
            return real(*args, **kwargs)

        with mock.patch.object(self.service, "list", side_effect=once_changed):
            answer = self.bridge.memories(self.general.space_id)
        self.assertTrue(answer["ok"], answer)
        self.assertIn("Tea", [row["title"] for row in answer["rows"]])

    def test_a_read_that_meets_writes_twice_asks_to_try_again(self):
        with mock.patch.object(self.service, "list", side_effect=_changed()):
            answer = self.bridge.memories(self.general.space_id)
        self.assertEqual(answer, {"ok": False, "error": self.retry_text()})
        self.assertNotIn("SnapshotChangedError", answer["error"])
        self.assertNotIn("retry the request", answer["error"])

    def test_a_write_is_not_run_again(self):
        with mock.patch.object(self.service, "flag_wrong", side_effect=_changed()) as write:
            answer = self.bridge.flag_wrong(self.general.space_id, self.tea.memory_id)
        self.assertEqual(write.call_count, 1)
        self.assertEqual(answer, {"ok": False, "error": self.retry_text()})

    def test_the_words_exist_in_both_languages(self):
        from bio_ce.webview import texts

        for language in ("ko", "en"):
            with self.subTest(language=language):
                self.assertIn("error.retry", texts.texts(language))


if __name__ == "__main__":
    unittest.main()
