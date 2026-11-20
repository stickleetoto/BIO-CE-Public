# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 stage C0 (2026-11-21): synthetic conversation files of both hosts, which records hold a person's text
(§3.4) and the AI's text (§3.5), and the format check that counts them (§3.7). Completion criteria: the synthetic
files cover every case of §2.2 and §2.3, and the check's output has no conversation text (tested with markers)."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture import format_check
from bio_ce.capture.records import (
    CLAUDE,
    CODEX,
    claude_ai_text,
    claude_person_text,
    codex_ai_text,
    codex_person_text,
    codex_thread_source,
    worth_parsing,
)
from tests.capture_fixtures import CLAUDE_SESSION, CODEX_THREAD, MARK, append_claude, make


def claude_texts(path: Path) -> tuple[list[str], list[str]]:
    people, ai = [], []
    for line in path.read_bytes().splitlines():
        if len(line) > format_check.BIG_LINE or not worth_parsing(CLAUDE, line):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (text := claude_person_text(record)) is not None:
            people.append(text)
        elif (text := claude_ai_text(record)) is not None:
            ai.append(text)
    return people, ai


def codex_texts(path: Path) -> tuple[list[str], list[str]]:
    people, ai, source = [], [], None
    for line in path.read_bytes().splitlines():
        record = json.loads(line)
        meta = codex_thread_source(record)
        if meta is not None:
            source = source or meta
            continue
        if source != "user":
            continue
        if (text := codex_person_text(record)) is not None:
            people.append(text)
        elif (text := codex_ai_text(record)) is not None:
            ai.append(text)
    return people, ai


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-c0-")
        self.fixture = make(Path(self.temp.name))

    def tearDown(self) -> None:
        self.temp.cleanup()


class C0RecordTests(_Fixture):
    def test_claude_code_person_and_ai_texts_are_exactly_the_typed_ones(self):
        people, ai = claude_texts(self.fixture.claude_file)
        self.assertEqual(people, self.fixture.person["claude-code"])
        self.assertEqual(ai, self.fixture.ai["claude-code"])
        self.assertFalse([text for text in people + ai if MARK in text])

    def test_a_continued_conversation_adds_its_new_texts(self):
        said = append_claude(self.fixture)
        people, ai = claude_texts(self.fixture.claude_file)
        self.assertEqual(people[-1], said)
        self.assertEqual(people, self.fixture.person["claude-code"])
        self.assertEqual(ai, self.fixture.ai["claude-code"])

    def test_codex_only_user_threads_and_only_untagged_input(self):
        sessions = self.fixture.codex_home / "sessions"
        people, ai = [], []
        for path in sorted(sessions.rglob("rollout-*.jsonl")):
            found_people, found_ai = codex_texts(path)
            people += found_people
            ai += found_ai
        self.assertEqual(sorted(people), sorted(self.fixture.person["codex"]))
        self.assertEqual(ai, self.fixture.ai["codex"])
        self.assertFalse([text for text in people + ai if MARK in text])

    def test_a_paste_or_a_reminder_inside_a_persons_text_is_cut_out(self):
        record = {"type": "user", "message": {"content": f"<pasted_content id=\"x\">{MARK}</pasted_content> keep this "
                                                          f"<system-reminder>{MARK}</system-reminder> and this"}}
        self.assertEqual(claude_person_text(record), "keep this and this")
        self.assertIsNone(claude_person_text({"type": "user", "message": {"content": f"<command-name>{MARK}"}}))

    def test_line_breaks_stay_so_a_secret_line_never_takes_the_next_one(self):
        """2026-11-21: all whitespace was joined into one line, so a secret on one line dropped the clean sentence
        on the next one too, and code fences could not be found."""
        from bio_ce.capture.sanitize import clean_person

        text = claude_person_text({"type": "user", "message": {"content": "my token is " + "ghp_" + "A1b2C3d4E5f6G7h8"
                                                                          "I9j0K1l2M3n4O5p6Q7r8\n다크   모드는 별로야"}})
        self.assertEqual(text.splitlines()[1], "다크 모드는 별로야")
        self.assertEqual([s.text for s in clean_person(text, profile=None).sentences], ["다크 모드는 별로야"])

    def test_unknown_records_are_ignored_never_an_error(self):
        for record in ({}, {"type": "user"}, {"type": "user", "message": "text"}, {"type": "assistant", "message": []},
                       {"type": "response_item", "payload": "x"}, {"type": "session_meta", "payload": None}):
            self.assertIsNone(claude_person_text(record))
            self.assertIsNone(claude_ai_text(record))
            self.assertIsNone(codex_person_text(record))
            self.assertIsNone(codex_ai_text(record))

    def test_lines_are_filtered_by_bytes_before_parsing(self):
        self.assertFalse(worth_parsing(CLAUDE, b'{"type":"api-request-blob","body":"x"}'))
        self.assertTrue(worth_parsing(CLAUDE, b'{"isSidechain":false,"type":"user","message":{}}'))
        self.assertFalse(worth_parsing(CODEX, b'{"type":"response_item","payload":{"type":"reasoning"}}'))
        self.assertTrue(worth_parsing(CODEX, b'{"type":"response_item","payload":{"type":"message"}}'))


class C0FormatCheckTests(_Fixture):
    def test_the_check_counts_every_case(self):
        append_claude(self.fixture)
        result = format_check.check(self.fixture.claude_dir, self.fixture.codex_home)
        claude, codex = result[CLAUDE], result[CODEX]
        self.assertEqual((claude["files"], claude["subagent_files_left_out"]), (1, 1))
        self.assertEqual(claude["person_texts"], len(self.fixture.person["claude-code"]))
        self.assertEqual(claude["ai_texts"], len(self.fixture.ai["claude-code"]))
        self.assertEqual(claude["big_lines"], 1)
        self.assertIn("api-request-blob", claude["records"])
        self.assertIn("system:stop_hook_summary", claude["records"])
        self.assertEqual(claude["versions"], ["2.1.329"])
        self.assertEqual(codex["files"], 4)
        self.assertEqual(codex["thread_sources"], {"user": 2, "subagent": 1, "guardian_review": 1})
        self.assertEqual(codex["person_texts"], len(self.fixture.person["codex"]))
        self.assertEqual(codex["versions"], ["0.169.0"])
        self.assertIn("compacted", codex["records"])

    def test_a_long_file_without_any_persons_text_is_unknown_format(self):
        folder = self.fixture.claude_dir / "projects" / "C--other"
        folder.mkdir(parents=True)
        lines = [json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}})] * 201
        (folder / "s2.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(format_check.check(self.fixture.claude_dir, self.fixture.codex_home)[CLAUDE]
                         ["unknown_format_files"], 1)

    def test_what_it_prints_and_writes_has_no_conversation_text_names_or_ids(self):
        append_claude(self.fixture)
        out, saved = io.StringIO(), Path(self.temp.name) / "check.json"
        with redirect_stdout(out):
            self.assertEqual(format_check.main(["--claude-dir", str(self.fixture.claude_dir), "--codex-home",
                                                str(self.fixture.codex_home), "--json", str(saved)]), 0)
        forbidden = [MARK, CLAUDE_SESSION, CODEX_THREAD, "garden", "Fridays", "보리차", "dark editor", "탭은",
                     str(self.temp.name)]
        forbidden += self.fixture.person["claude-code"] + self.fixture.person["codex"]
        for text in (out.getvalue(), saved.read_text(encoding="utf-8")):
            for item in forbidden:
                self.assertNotIn(item, text)

    def test_it_never_changes_the_files_it_reads(self):
        files = sorted(path for path in Path(self.temp.name).rglob("*") if path.is_file())
        before = {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in files}
        format_check.check(self.fixture.claude_dir, self.fixture.codex_home)
        self.assertEqual({path: (path.stat().st_size, path.stat().st_mtime_ns) for path in files}, before)


if __name__ == "__main__":
    unittest.main()
