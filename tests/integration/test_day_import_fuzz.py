# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item E: random import files, through reading, parsing, preview, save and undo.

Files are built from random pieces: dated and undated entries, continuation lines, headings, code fences, notes
around the list, broken dates, mixed line endings (CRLF, LF, CR), a BOM, CP949 and UTF-16 files, very long lines,
empty files, emoji (skin tones, ZWJ families, flags), combining marks and decomposed Hangul, zero-width and
control characters. Synthetic data only, in temporary folders.

Invariants (each file):

1. Reading gives the exact text that was written, or an explicit ``ImportRejected``; never other text.
2. Nothing is lost while parsing: every non-blank line is an entry, a continuation inside the entry above it, a
   heading, a fence, a source note, or an unreadable line shown to the user.
3. The line endings don't change the result (CRLF, CR, and mixed give what LF gives).
4. The preview has one row per entry with its text untouched (never cut), and a known state.
5. Saving stores exactly the selected new entries' text, character for character, in the inbox, or the result
   says it is partial with an error; nothing already stored changes. Undo removes what it saved.

``BIO_CE_DAY_FUZZ_FILES=<n>`` makes each seed build ``n`` files (default 25) for a longer run.
"""

from __future__ import annotations

import os
from pathlib import Path
import random
import tempfile
import unicodedata
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.importer import (
    _CONTROL,
    _FENCE,
    _HEADING,
    BLOCKED,
    NEW,
    STATE_LABELS,
    TOO_LONG,
    ImportPlanner,
    ImportRejected,
    ImportService,
    parse_text,
    read_import_file,
)
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

FILES = int(os.environ.get("BIO_CE_DAY_FUZZ_FILES", "0") or 0) or 25
USER = SourceProvenance("user-entered", "day-fuzz")
GENERAL = MemoryScope("bio-ce-personal", "default")

DATES = ("2025-01-12", "2025-1-2", "2025/03/04", "2025.05.06", "2025-07", "2025년 8월 9일", "2025년 10월",
         "March 3, 2025", "3 March 2025", "Feb 2025", "unknown", "", "날짜 없음", "2025-07-08T10:11:12Z",
         # broken
         "2025-13-45", "2025-02-30", "1899-01-01", "2101-01-01", "Feb 30, 2025", "2025년 13월 1일", "20250101",
         "??", "2025-00-10", "Smarch 3, 2025", "２０２５－０１－０２", "2025--01", "x" * 40)
WORDS = ("tea", "bike", "deploy", "notes", "Fridays", "커피", "자전거를", "회의", "보고서는", "매주", "선호한다",
         "좋아해", "Python", "SQLite", "日本語", "数据", "Ελληνικά", "עברית", "عربى")
ODD = ("👍🏽", "👨‍👩‍👧", "🇰🇷", "😀", "e\u0301", "\u1112\u1161\u11ab", "\u200b", "\u200d", "\u2028", "\ufeff",
       "\t", "\x00", "\x0b", "\x0c", "\u00a0", "ＡＢＣ", "ｶﾀｶﾅ", "\U0001F9D1\u200D\U0001F4BB", "\ud7a3", "\u0301")


def _words(rng: random.Random, low: int = 2, high: int = 9) -> str:
    parts = [rng.choice(WORDS) for _ in range(rng.randint(low, high))]
    for _ in range(rng.randint(0, 3)):
        parts.insert(rng.randrange(len(parts) + 1), rng.choice(ODD))
    text = " ".join(parts)
    if rng.random() < 0.15:
        text = unicodedata.normalize("NFD", text)
    return text


def _line(rng: random.Random) -> str:
    kind = rng.random()
    marker = rng.choice(("", "- ", "* ", "• ", "1. ", "12) "))
    if kind < 0.45:
        return f"{marker}[{rng.choice(DATES)}] {rng.choice(('- ', ': ', '— ', ''))}{_words(rng)}"
    if kind < 0.55:
        return f"{rng.choice(('- ', '* ', '3. '))}{_words(rng)}"
    if kind < 0.62:
        return "   " + _words(rng, 1, 4)  # a continuation (or a stray indented line)
    if kind < 0.66:
        return f"## {_words(rng, 1, 3)}"
    if kind < 0.69:
        return "```"
    if kind < 0.73:
        return rng.choice(("Note: dates are approximate.", "참고: 날짜는 대략입니다.", "Here are the memories:"))
    if kind < 0.78:
        return ""
    if kind < 0.83:  # very long entry: past the size limit sometimes
        return f"- [{rng.choice(DATES[:6])}] " + ("긴 기억 " * rng.randint(400, 3000)).strip()
    if kind < 0.88:
        return _words(rng)  # plain text, not a list entry
    return f"[{rng.choice(DATES)}]"  # a date without text


def _file(rng: random.Random) -> tuple[str, str]:
    """(text written as LF, the same text with random line endings)."""
    if rng.random() < 0.06:
        return "", ""
    lines = [_line(rng) for _ in range(rng.randint(1, 60))]
    endings = [rng.choice(("\n", "\r\n", "\r")) for _ in lines]
    for index in range(len(lines) - 1):  # CR, then an empty line ending in LF, is one CRLF: not two lines
        if endings[index] == "\r" and not lines[index + 1] and endings[index + 1] == "\n":
            endings[index] = "\r\n"
    mixed = "".join(line + ending for line, ending in zip(lines, endings))
    return "\n".join(lines) + "\n", mixed


class ImportFuzzTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-e-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.set_personal_enabled(True)
        self.spaces = (*self.control.spaces(), PERSONAL_SPACE)
        self.store.add_many([(GENERAL, f"Existing {n}", f"An existing memory {n} about tea and bikes.", USER)
                             for n in range(30)] +
                            [(PERSONAL_SPACE.curated, f"Mine {n}", f"A personal memory {n} 커피 자전거를 탄다.", USER)
                             for n in range(30)])
        self.before = self.snapshot()
        self.findings: list[str] = []

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def snapshot(self) -> dict:
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories now, so "existing" means the
        # memories no import made.
        found = {}
        for scope in (GENERAL, PERSONAL_SPACE.curated):
            found[scope] = sorted((r.memory_id, r.revision_id, r.content) for r in
                                  self.store.list_current(scope, limit=500) if not r.source.metadata.get("batch_id"))
        return found

    # The invariants ------------------------------------------------------------------------------------------

    def check_read(self, rng: random.Random, number: int, lf: str, mixed: str) -> str | None:
        encoding = rng.choice(("utf-8", "utf-8", "utf-8-sig", "cp949", "utf-16"))
        try:
            data = mixed.encode(encoding)
        except UnicodeEncodeError:
            encoding, data = "utf-8", mixed.encode("utf-8")
        path = self.root / f"f{number}.{rng.choice(('txt', 'md'))}"
        path.write_bytes(data)
        try:
            text, _label = read_import_file(path)
        except ImportRejected:
            return None  # explicit
        # A text whose first character is U+FEFF, saved as plain UTF-8, can't be told from one with a BOM.
        expected = mixed[1:] if mixed.startswith("\ufeff") and encoding == "utf-8" else mixed
        if text != mixed and text != expected:
            self.findings.append(f"file {number} ({encoding}): read back as different text")
            return None
        return text

    def check_parse(self, number: int, lf: str, text: str):
        parsed = parse_text(text)
        if lf.startswith("﻿") and not text.startswith("﻿"):
            lf = lf[1:]  # read as a BOM (see check_read)
        same = parse_text(lf)
        self.assertEqual((parsed.entries, parsed.source_notes, parsed.unreadable),
                         (same.entries, same.source_notes, same.unreadable), f"file {number}: line endings matter")
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        covered = {entry.line_no for entry in parsed.entries}
        covered |= {n for n, _t in parsed.source_notes} | {n for n, _t in parsed.unreadable}
        entries = sorted(parsed.entries, key=lambda e: e.line_no)
        for number_1, line in enumerate(lines, start=1):
            if number_1 in covered or not line.strip() or _FENCE.match(line) or _HEADING.match(line):
                continue
            above = [entry for entry in entries if entry.line_no < number_1]
            kept = _CONTROL.sub(" ", line).strip()  # control characters the store can't hold are spaces
            self.assertTrue(above and (kept in above[-1].content or line.strip() in above[-1].content),
                            f"file {number}, line {number_1} is lost: {line[:80]!r}")
        return parsed

    def check_preview_save_undo(self, rng: random.Random, number: int, parsed) -> None:
        planner = ImportPlanner(self.store, self.spaces, profile=r"C:\Users\someone")
        destination = rng.choice(("personal", self.spaces[0].space_id))
        preview = planner.preview(parsed, source=rng.choice(("chatgpt", "claude", "other")), destination=destination)
        self.assertEqual(len(preview.items), len(parsed.entries))
        for item, entry in zip(preview.items, parsed.entries):
            self.assertEqual(item.content, entry.content, f"file {number}: the preview changed an entry's text")
            self.assertIn(item.state, STATE_LABELS, item.state)
            if len(item.content) > planner.size_limit:
                self.assertIn(item.state, BLOCKED)  # explicit, never cut
            if item.state == TOO_LONG:
                self.assertFalse(item.checked)
        chosen = preview.selected()
        service = ImportService(self.store, self.control, self.spaces)
        if not chosen:
            with self.assertRaises(ImportRejected):
                service.commit(preview)
            return
        result = service.commit(preview)
        batch = self.control.import_batch(result.batch_id)
        saved = {memory_id for _key, memory_id in batch["memory_ids"]}
        wanted = {item.key: item.content for item in chosen if item.state == NEW}
        space = next(space for space in self.spaces if space.space_id == destination)
        # Rule change, v0.5 V4c (§3): the entries are memories of the space (they were in its inbox).
        stored = {r.memory_id: r for r in self.store.list_current(space.curated, limit=500)
                  if r.source.metadata.get("batch_id") == result.batch_id}
        if result.status != "complete":
            self.assertTrue(result.error, f"file {number}: partial without an error")
            self.findings.append(f"file {number}: partial import ({result.error})")
        else:
            self.assertEqual(len(stored), len(wanted), f"file {number}: saved count")
        self.assertEqual(set(stored), saved, f"file {number}: the batch row and the inbox differ")
        by_line = {r.source.metadata.get("line_no"): r.content for r in stored.values()}
        for key, content in by_line.items():
            self.assertEqual(content, wanted.get(key), f"file {number}, line {key}: stored text differs")
        self.assertEqual(self.snapshot(), self.before, f"file {number}: an existing memory changed")
        service.undo(result.batch_id)
        left = [r for r in self.store.list_current(space.curated, limit=500)
                if r.source.metadata.get("batch_id") == result.batch_id]  # V4c: retracted, so no longer current
        self.assertEqual(left, [], f"file {number}: undo left items")
        self.assertEqual(self.snapshot(), self.before)

    def run_seed(self, seed: int) -> None:
        rng = random.Random(seed)
        for number in range(FILES):
            lf, mixed = _file(rng)
            text = self.check_read(rng, number, lf, mixed)
            if text is None:
                continue
            parsed = self.check_parse(number, lf, text)
            if not lf:
                self.assertEqual(parsed.entries, ())
            self.check_preview_save_undo(rng, number, parsed)
        self.assertEqual(self.findings, [])

    def test_seed_1(self):
        self.run_seed(1)

    def test_seed_2(self):
        self.run_seed(2)

    def test_seed_3(self):
        self.run_seed(3)

    def test_an_empty_file_is_an_explicit_nothing(self):
        path = self.root / "empty.txt"
        path.write_bytes(b"")
        text, _label = read_import_file(path)
        parsed = parse_text(text)
        self.assertEqual(parsed.entries, ())
        preview = ImportPlanner(self.store, self.spaces).preview(parsed, source="other", destination="personal")
        with self.assertRaises(ImportRejected):
            ImportService(self.store, self.control, self.spaces).commit(preview)

    def test_one_entry_with_control_characters_does_not_stop_the_import(self):
        # Found by the fuzz run: the store refuses these characters, so this entry looked New in the preview and
        # then failed its whole chunk of 100 at saving, and the import stopped there (partial).
        rng = random.Random(5)
        lines = [f"[2025-01-{(n % 28) + 1:02d}] - " + " ".join(
            "".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3)) for _ in range(5))
            for n in range(150)]
        lines[3] = "[2025-01-04] - Likes\x00tea\x0bwith\x1bmilk\tand honey."
        parsed = parse_text("\n".join(lines))
        self.assertEqual(parsed.entries[3].content, "Likes tea with milk\tand honey.")
        preview = ImportPlanner(self.store, self.spaces).preview(parsed, source="other", destination="personal")
        self.assertEqual(preview.items[3].state, NEW)
        result = ImportService(self.store, self.control, self.spaces).commit(preview)
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): the entries are memories at once ("stored", was to_inbox).
        self.assertEqual((result.status, result.stored, result.error), ("complete", 150, None))
        stored = {r.content for r in self.store.list_current(PERSONAL_SPACE.curated, limit=500)}
        self.assertIn("Likes tea with milk\tand honey.", stored)

    def test_a_bom_and_crlf_give_the_same_entries_as_plain_lf(self):
        body = "[2025-01-02] - Likes tea 👍🏽.\n[2025-02-03] - 자전거를 탄다 e\u0301.\n"
        plain, odd = self.root / "plain.txt", self.root / "odd.md"
        plain.write_bytes(body.encode("utf-8"))
        odd.write_bytes(body.replace("\n", "\r\n").encode("utf-8-sig"))
        first, second = (parse_text(read_import_file(path)[0]) for path in (plain, odd))
        self.assertEqual(first.entries, second.entries)
        self.assertEqual([e.content for e in first.entries], ["Likes tea 👍🏽.", "자전거를 탄다 e\u0301."])


if __name__ == "__main__":
    unittest.main()
