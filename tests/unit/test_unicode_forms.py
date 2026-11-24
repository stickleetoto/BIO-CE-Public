# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item F: search and the duplicate checks agree on how Korean text is written.

The same words can arrive composed (NFC), decomposed (NFD: some Mac and web copies), or in full-width letters and
digits. The duplicate checks compare NFKC forms, so they call all of these the same; search used to find a
decomposed memory only with a decomposed query, so a host saving the composed text again got a second copy.
Compatibility jamo typed one by one ("ㅈㅏㅈㅓㄴㄱㅓ") is a different text for both. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unicodedata
import unittest

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.importer import EXISTS, NEW, ImportPlanner, parse_text
from bio_ce.memory_policy import normalize
from bio_ce.retrieval.fts5 import query_terms, search_terms
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "day-f")
TEXTS = [("자전거", "사용자는 주말마다 자전거를 탄다."), ("커피", "사용자는 아침에 커피를 두 잔 마신다."),
         ("회의", "팀 회의는 매주 월요일 10시에 한다."), ("단축키", "사용자는 Ctrl 단축키를 자주 쓴다.")]


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def full_width(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else ("　" if c == " " else c) for c in text)


def jamo(text: str) -> str:
    lead, vowel = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ", "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
    tail = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
    out = []
    for ch in text:
        code = ord(ch) - 0xAC00
        out.append(lead[code // 588] + vowel[(code % 588) // 28] + tail[code % 28].strip()
                   if 0 <= code < 11172 else ch)
    return "".join(out)


FORMS = {"nfc": nfc, "nfd": nfd, "full_width": full_width, "jamo": jamo}


class UnicodeFormTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-f-")
        self.addCleanup(self.temp.cleanup)  # registered first, so it runs after every store is closed
        self.root = Path(self.temp.name)

    def fresh(self, name: str) -> tuple[SQLiteMemoryStore, ControlStore, Path]:
        database = self.root / name / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        self.addCleanup(control.close)
        self.addCleanup(store.close)
        return store, control, database

    def test_search_and_the_duplicate_check_agree_for_every_pair_of_forms(self):
        for stored_name, stored in FORMS.items():
            store, _control, _database = self.fresh(stored_name)
            ids = [store.add(SCOPE, title=stored(t), content=stored(c), source=USER).memory_id for t, c in TEXTS]
            for asked_name, asked in FORMS.items():
                for (title, content), memory_id in zip(TEXTS, ids):
                    with self.subTest(stored=stored_name, asked=asked_name, title=title):
                        found = any(hit.memory_id == memory_id for hit in store.search(SCOPE, asked(title), limit=5))
                        same = normalize(stored(content)) == normalize(asked(content))
                        self.assertEqual(found, same)
        # Positive control: the two "different" outcomes really occur, and the "same" ones too.
        self.assertNotEqual(normalize(jamo("자전거")), normalize("자전거"))
        self.assertEqual(normalize(nfd("자전거")), normalize(full_width("자전거")))

    def test_a_stem_prefix_finds_a_decomposed_memory(self):
        store, _control, _database = self.fresh("prefix")
        target = store.add(SCOPE, title=nfd("주말"), content=nfd("자전거를 타고 강변을 달린다."), source=USER)
        for query in ("자전거", "자전거는", nfd("자전거"), "강변"):
            with self.subTest(query=query):
                self.assertIn(target.memory_id, [hit.memory_id for hit in store.search(SCOPE, query, limit=5)])

    def test_saving_the_composed_text_again_is_a_duplicate_of_the_decomposed_one(self):
        store, control, database = self.fresh("mcp")
        for title, content in TEXTS:
            store.add(SCOPE, title=nfd(title), content=nfd(content), source=USER)
        grant, _token = control.create_grant("codex")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        writer = AutoMemoryWriter(database, control, scope=SCOPE, connection_id=grant.connection_id)
        for title, content in TEXTS:
            result = writer.create(title=title, content=content, category="preference", confidence="high",
                                   evidence="user_stated")
            self.assertEqual(result["status"], "already_exists", (title, result))  # rule change, V4b (§10)
        other = writer.create(title="고양이", content="사용자는 고양이 두 마리를 키운다.", category="preference",
                              confidence="high", evidence="user_stated")
        self.assertEqual(other["status"], "created")  # positive control
        self.assertEqual(store.count_current(SCOPE), len(TEXTS) + 1)

    def test_the_import_preview_sees_a_decomposed_memory_as_already_there(self):
        store, control, _database = self.fresh("import")
        general = control.spaces()[0]
        store.add(general.curated, title=nfd("자전거"), content=nfd("사용자는 주말마다 자전거를 탄다."), source=USER)
        preview = ImportPlanner(store, control.spaces()).preview(
            parse_text("[2025-01-02] - 사용자는 주말마다 자전거를 탄다.\n[2025-01-03] - 사용자는 고양이를 키운다."),
            source="other", destination=general.space_id)
        self.assertEqual([item.state for item in preview.items], [EXISTS, NEW])

    def test_only_hangul_gets_a_second_form(self):
        self.assertEqual(search_terms(nfc("café")), query_terms(nfc("café")))  # not counted twice
        self.assertEqual(search_terms("monitors"), query_terms("monitors"))
        terms = search_terms("자전거를")
        self.assertEqual(terms[:len(query_terms("자전거를"))], query_terms("자전거를"))  # the usual terms first
        self.assertIn(f'"{nfd("자전거를")}"', terms)
        self.assertIn(f'"{nfd("자전거")}"*', terms)
        decomposed = search_terms(nfd("자전거를"))
        self.assertIn('"자전거"*', decomposed)  # a decomposed query gets the composed stem prefix too


if __name__ == "__main__":
    unittest.main()
