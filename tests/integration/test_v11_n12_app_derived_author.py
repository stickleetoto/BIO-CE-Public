# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 N12 (owner 2026-12-05): the app shows the author BIO CE works out for a revision an AI connection wrote
before authors were recorded, marked as estimated, as the AI tools see it (E-9). The stored revision is unchanged.
Synthetic data only."""

from __future__ import annotations

import unittest

from bio_ce.core.models import SourceProvenance
from tests.integration.test_webview_bridge import _Fixture


class DerivedAuthorOnScreenTests(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.old = self.store.add(self.general.curated, title="Old coffee", content="The user liked coffee black.",
                                  source=SourceProvenance("ai-auto-memory", "claude:conn_x", {"host": "claude"}))

    def test_the_list_and_the_memory_show_the_estimated_author(self):
        answer = self.bridge.memories(self.general.space_id)
        self.assertTrue(answer["ok"], answer)
        row = next(item for item in answer["rows"] if item["title"] == "Old coffee")
        estimated = self.bridge._t("author.estimated", name=self.bridge._t("author.claude"))
        self.assertEqual(row["author"], estimated)
        self.assertIn(self.bridge._t("author.claude"), estimated)
        self.assertNotEqual(estimated, self.bridge._t("author.claude"), "marked as estimated")
        tea = next(item for item in answer["rows"] if item["title"] == "Tea")
        self.assertEqual(tea["author"], self.bridge._t("author.claude"), "a recorded author is shown as it is")
        self.assertNotIn("author", self.store.read(self.general.curated, self.old.memory_id).source.metadata)

    def test_the_words_exist_in_both_languages(self):
        from bio_ce.webview import texts

        for language in ("ko", "en"):
            with self.subTest(language=language):
                self.assertIn("{name}", texts.texts(language)["author.estimated"])


if __name__ == "__main__":
    unittest.main()
