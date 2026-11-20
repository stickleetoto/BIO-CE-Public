# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 stage C1 (2026-11-21): reading conversation files, from R2 §12 "C1 시험", on the C0 synthetic files.

- a new file is read from its start; with "only from now on" a file that already existed is read from its end;
- a continued file gives only its new part, and reading twice gives nothing twice;
- a last line without its line end is left for the next pass, then read once;
- a shorter file, or one whose start changed, is read again from the start;
- a Codex sub-agent or guardian thread gives nothing and is never opened again; Claude Code sub-agents are never
  listed;
- tool results, thinking, request copies, compaction, tagged notices and pasted parts give nothing (markers), and
  the same sentence typed by a person does (positive control);
- the AI's text is kept only for the reply right after it; a pass that stops between them still pairs them;
- "include the last 30 days" leaves out what was said before;
- reading never changes the file, a broken line raises nothing, and a big file without a person's text is
  unknown_format; the state keeps positions and hashes, never text.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.records import CLAUDE, CODEX
from bio_ce.capture.sources import BIG_LINE, find, new_state, read_new
from tests.capture_fixtures import CLAUDE_SESSION, CODEX_THREAD, MARK, append_claude, make

KEY = b"k" * 32


class SourcesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-c1-")
        self.fixture = make(Path(self.temp.name))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def claude_state(self, *, from_now=False):
        root = self.fixture.claude_dir
        (path,) = find(CLAUDE, root)
        return root, new_state(KEY, CLAUDE, root, path, from_now=from_now)

    def texts(self, result) -> list[str]:
        return [said.text for said in result.said]

    def test_claude_subagents_are_never_listed(self):
        (path,) = find(CLAUDE, self.fixture.claude_dir)
        self.assertEqual(path, self.fixture.claude_file)

    def test_a_new_file_is_read_from_its_start_and_only_what_a_person_typed(self):
        root, state = self.claude_state()
        result = read_new(state, root)
        self.assertEqual(self.texts(result), self.fixture.person["claude-code"])
        self.assertEqual(result.big_lines, 1)
        self.assertFalse([said for said in result.said if MARK in said.text])
        self.assertEqual({said.session_id for said in result.said}, {CLAUDE_SESSION})
        self.assertEqual(result.state.read_offset, self.fixture.claude_file.stat().st_size)

    def test_only_from_now_on_reads_nothing_said_before(self):
        root, state = self.claude_state(from_now=True)
        self.assertEqual(self.texts(read_new(state, root)), [])
        said = append_claude(self.fixture)
        self.assertEqual(self.texts(read_new(state, root)), [said])

    def test_a_continued_file_gives_only_its_new_part_and_twice_gives_nothing_twice(self):
        root, state = self.claude_state()
        state = read_new(state, root).state
        said = append_claude(self.fixture)
        again = read_new(state, root)
        self.assertEqual(self.texts(again), [said])
        self.assertEqual(self.texts(read_new(again.state, root)), [])

    def test_a_line_without_its_line_end_waits_for_the_next_pass(self):
        root, state = self.claude_state()
        state = read_new(state, root).state
        record = {"type": "user", "message": {"content": "The user prefers green tea."}, "uuid": "late",
                  "timestamp": "2026-12-04T09:00:00Z"}
        line = json.dumps(record).encode()
        with self.fixture.claude_file.open("ab") as handle:
            handle.write(line[:20])
        waiting = read_new(state, root)
        self.assertEqual(self.texts(waiting), [])
        self.assertEqual(waiting.state.read_offset, state.read_offset)
        with self.fixture.claude_file.open("ab") as handle:
            handle.write(line[20:] + b"\n")
        done = read_new(waiting.state, root)
        self.assertEqual(self.texts(done), ["The user prefers green tea."])
        self.assertEqual(self.texts(read_new(done.state, root)), [])

    def test_a_shorter_or_changed_file_is_read_again_from_the_start(self):
        root, state = self.claude_state()
        state = read_new(state, root).state
        data = self.fixture.claude_file.read_bytes()
        self.fixture.claude_file.write_bytes(data[: len(data) // 3].rsplit(b"\n", 1)[0] + b"\n")
        again = read_new(state, root)
        self.assertTrue(self.texts(again))
        self.assertEqual(self.texts(again), self.fixture.person["claude-code"][: len(self.texts(again))])

    def test_codex_reads_user_threads_and_skips_the_others_for_good(self):
        root = self.fixture.codex_home
        found = {}
        for path in find(CODEX, root):
            state = new_state(KEY, CODEX, root, path, from_now=False)
            result = read_new(state, root)
            found[path.name] = (result.state.state, self.texts(result))
            if result.state.state == "skipped":
                path.write_bytes(path.read_bytes() + b"not json at all\n")
                self.assertEqual(read_new(result.state, root).said, ())
        states = sorted(state for state, _ in found.values())
        self.assertEqual(states, ["active", "active", "skipped", "skipped"])
        people = [text for state, texts in found.values() for text in texts]
        self.assertEqual(sorted(people), sorted(self.fixture.person["codex"]))
        self.assertFalse([text for text in people if MARK in text])

    def test_codex_session_and_folder_come_from_its_first_line(self):
        root = self.fixture.codex_home
        state = new_state(KEY, CODEX, root, self.fixture.codex_file, from_now=False)
        result = read_new(state, root)
        self.assertEqual({said.session_id for said in result.said}, {CODEX_THREAD})
        self.assertEqual({said.cwd for said in result.said}, {"C:\\work\\garden-planner"})

    def test_the_ais_text_goes_only_with_the_reply_right_after_it(self):
        root, state = self.claude_state()
        result = read_new(state, root, with_ai=True)
        paired = {said.text: said.ai_before for said in result.said}
        self.assertEqual(paired["2번"], self.fixture.ai["claude-code"][0])
        self.assertIsNone(paired[self.fixture.person["claude-code"][0]])
        without = read_new(state, root)
        self.assertTrue(all(said.ai_before is None for said in without.said))

    def test_a_pass_that_stops_between_the_ais_text_and_the_reply_still_pairs_them(self):
        root, state = self.claude_state()
        state = read_new(state, root, with_ai=True).state
        ai = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Ship on Friday?"}]}}
        with self.fixture.claude_file.open("ab") as handle:
            handle.write(json.dumps(ai).encode() + b"\n")
        middle = read_new(state, root, with_ai=True)
        self.assertEqual(middle.said, ())
        self.assertIsNotNone(middle.state.last_assistant_offset)
        reply = {"type": "user", "message": {"content": "ㅇㅇ"}, "uuid": "r1", "timestamp": "2026-12-04T09:00:00Z"}
        with self.fixture.claude_file.open("ab") as handle:
            handle.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
        after = read_new(middle.state, root, with_ai=True)
        self.assertEqual([(said.text, said.ai_before) for said in after.said], [("ㅇㅇ", "Ship on Friday?")])

    def test_include_the_last_30_days_leaves_out_what_was_said_before(self):
        root, state = self.claude_state()
        append_claude(self.fixture)  # said on 2026-12-03
        result = read_new(state, root, since=datetime(2026, 12, 3, tzinfo=timezone.utc))
        self.assertEqual(self.texts(result), [self.fixture.person["claude-code"][-1]])

    def test_a_big_file_without_a_persons_text_is_unknown_format(self):
        folder = self.fixture.claude_dir / "projects" / "C--other"
        folder.mkdir(parents=True)
        path = folder / "s2.jsonl"
        line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}})
        path.write_text((line + "\n") * 201, encoding="utf-8")
        result = read_new(new_state(KEY, CLAUDE, self.fixture.claude_dir, path, from_now=False), self.fixture.claude_dir)
        self.assertEqual(result.state.state, "unknown_format")

    def test_reading_never_changes_a_file_and_the_state_holds_no_text(self):
        files = sorted(path for path in Path(self.temp.name).rglob("*") if path.is_file())
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
        root, state = self.claude_state()
        result = read_new(state, root, with_ai=True)
        for path in find(CODEX, self.fixture.codex_home):
            read_new(new_state(KEY, CODEX, self.fixture.codex_home, path, from_now=False), self.fixture.codex_home)
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}, before)
        kept = json.dumps(asdict(result.state), ensure_ascii=False)
        for text in self.fixture.person["claude-code"] + [MARK, "Two ways"]:
            self.assertNotIn(text, kept)

    def test_a_line_over_8_mb_is_skipped_by_its_size(self):
        self.assertEqual(BIG_LINE, 8 * 1024 * 1024)
        root, state = self.claude_state()
        self.assertEqual(read_new(state, root).big_lines, 1)


if __name__ == "__main__":
    unittest.main()
