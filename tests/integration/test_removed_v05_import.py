# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_import.py for a feature v0.5 removes (imports into
the inbox becoming merge suggestions), moved here unchanged. The V5 delete commit deletes this file.
"""

from __future__ import annotations

import unittest

from bio_ce.importer import NEW
from tests.integration.test_import import _Fixture


class PreviewTests(_Fixture):
    # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3, §9.3): imports no longer go to the inbox, and merge suggestions
    # (curation) are removed in V5; this test of the two together is one §9.3 splits off and deletes.
    @unittest.skip("v0.5 V4: imports no longer go to the inbox; curation is deleted in V5 (§9.3)")
    def test_near_repeats_of_inbox_items_import_and_become_merge_suggestions(self):
        """The GUI checklist's merge-sample (2026-11-16): lines that add to an inbox item import as New and give a
        Merge suggestion with that item; a line on another topic gives none."""
        from bio_ce.curation import MERGE, CurationService
        first = ("회의록을 마크다운으로 쓴다.", "아침에 30분 달리기를 한다.", "주말에 자전거를 탄다.",
                 "탭보다 스페이스를 선호한다.")
        second = ("회의록을 마크다운으로 쓰고 매주 금요일에 팀과 공유한다.", "아침에 30분 달리기를 하고 저녁에는 스트레칭을 한다.",
                  "주말에 자전거를 타고 한강 공원까지 간다.", "들여쓰기에 탭보다 스페이스 네 칸을 선호한다.")
        other = "고양이 두 마리를 키운다."
        self.service.commit(self.preview("\n".join(f"[2025-06-30] - 시험용: 사용자는 {line}" for line in first)))
        preview = self.preview("\n".join(f"[2025-07-05] - 시험용: 사용자는 {line}" for line in (*second, other)))
        self.assertEqual({item.state for item in preview.items}, {NEW})
        self.service.commit(preview)
        curation = CurationService(self.store, self.control, self.spaces)
        self.assertEqual(curation.find(), 4)
        pairs = sorted(tuple(sorted(s.draft_content.split(". "))) for s in curation.suggestions())
        self.assertTrue(all(s.action == MERGE for s in curation.suggestions()))
        self.assertFalse(any(other in s.draft_content for s in curation.suggestions()))
        self.assertEqual(len(pairs), 4)
