# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""1.0.0-rc1 (owner 2026-12-04): only these, no new features.

- D-156: an undo of a move that was refused said only "That didn't work"; the reason (moved again or deleted since,
  already undone, no such move) reaches the screen.
- D-157: Disconnect did not show the files another program changed meanwhile (host_setup's ``changed_meanwhile``:
  only BIO CE's items were taken out of them); it shows them now.
- Words: a Korean particle after a name is the right one ("Codex가", not "Codex이(가)"), in the page (BIO.t) and in
  the service messages; and the CLI-missing message names the tool ("Codex CLI", not "codex CLI").
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from bio_ce.host_setup import SetupResult
from bio_ce.webview import rules
from bio_ce.webview import texts as screen_texts
from tests.integration.test_d155_failure_reasons import MissingHosts, TimingOutHosts, _Fixture as _HostFixture
from tests.integration.test_webview_bridge import _Fixture

JS = rules.SCREEN_FOLDER / "js"


class MoveUndoReasonTests(_Fixture):
    """D-156."""

    def moved(self) -> str:
        self.assertEqual(self.bridge.move(self.general.space_id, self.tea.memory_id, self.alpha.space_id)["result"]["moved"], 1)
        return self.control.space_moves_of(self.tea.memory_id)[0]["move_id"]

    def test_a_memory_moved_again_says_why_the_undo_is_refused(self):
        first = self.moved()
        self.bridge.move(self.alpha.space_id, self.tea.memory_id, self.general.space_id)  # moved again since
        result = self.bridge.undo_move(first)
        self.assertFalse(result["ok"], result)
        self.assertIn("moved again or deleted", result["error"])

    def test_an_undone_move_says_it_was_undone_already(self):
        first = self.moved()
        self.assertTrue(self.bridge.undo_move(first)["ok"])
        again = self.bridge.undo_move(first)
        self.assertFalse(again["ok"], again)
        self.assertIn("already undone", again["error"])

    def test_the_reason_is_in_korean_on_korean_screens(self):
        self.control.set_ui_language("ko")
        first = self.moved()
        self.bridge.move(self.alpha.space_id, self.tea.memory_id, self.general.space_id)
        result = self.bridge.undo_move(first)
        self.assertFalse(result["ok"])
        self.assertIn("다시 옮겨졌거나 삭제되어", result["error"])


class _Manager:
    def __init__(self, changed=()):
        self.changed = tuple(changed)

    def disconnect_all(self, host, approved=False):
        return SetupResult(host, True, (), changed_meanwhile=self.changed)

    def close(self):
        pass


class DisconnectChangedFilesTests(_Fixture):
    """D-157."""

    def test_the_files_changed_meanwhile_reach_the_screen(self):
        files = (r"C:\Users\someone\.codex\config.toml", r"C:\Users\someone\.codex\hooks.json")
        self.bridge._ctx.connections = _Manager(files)
        result = self.bridge.disconnect("codex")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["changed"], list(files))

    def test_no_files_no_list(self):
        self.bridge._ctx.connections = _Manager()
        self.assertEqual(self.bridge.disconnect("codex").get("changed"), [])

    def test_the_page_shows_them(self):
        text = (JS / "connections.js").read_text(encoding="utf-8")
        start = text.index("async disconnect(card)")
        body = text[start:text.index("\n  },", start)]
        self.assertIn("result.changed", body)
        self.assertIn('BIO.t("conn.disconnect.changed', body)


class ParticleTests(unittest.TestCase):
    def test_the_particle_follows_the_last_sound(self):
        cases = {
            "Codex이(가) 30초": "Codex가 30초",
            "Claude Code이(가) 쓴 것": "Claude Code가 쓴 것",
            "Claude 앱이(가) 쓴 것": "Claude 앱이 쓴 것",
            "가져오기이(가) 쓴 것": "가져오기가 쓴 것",
            "Codex을(를) 연결할까요?": "Codex를 연결할까요?",
            "Claude 앱을(를) 연결할까요?": "Claude 앱을 연결할까요?",
            "일반(으)로 옮겼습니다": "일반으로 옮겼습니다",
            "프로젝트(으)로 옮겼습니다": "프로젝트로 옮겼습니다",
            "서울(으)로": "서울로",
            "General(으)로": "General로",
            "개인은(는)": "개인은",
            "“메모”을(를) 지웠습니다": "“메모”을(를) 지웠습니다",  # after a quote: left as written
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(screen_texts.particles(raw), want)

    @unittest.skipUnless(shutil.which("node"), "Node.js is not here (the page's BIO.t is checked in Node)")
    def test_the_page_picks_the_same_particles(self):
        dom = (JS / "dom.js").read_text(encoding="utf-8")
        script = ("globalThis.window = globalThis;\n"
                  "globalThis.document = {addEventListener() {}, getElementById() { return null; }};\n" + dom +
                  "\nBIO.texts = {a: '{who}이(가) 쓴 것', b: '{name}을(를) 연결할까요?', c: '{name}(으)로 옮겼습니다'};\n"
                  "console.log(JSON.stringify([BIO.t('a', {who: 'Codex'}), BIO.t('a', {who: 'Claude 앱'}),"
                  " BIO.t('b', {name: 'Claude Code'}), BIO.t('c', {name: '일반'}), BIO.t('c', {name: '프로젝트'})]));\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.js"
            path.write_text(script, encoding="utf-8")
            done = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout.strip().splitlines()[-1]),
                         ["Codex가 쓴 것", "Claude 앱이 쓴 것", "Claude Code를 연결할까요?", "일반으로 옮겼습니다",
                          "프로젝트로 옮겼습니다"])

    def test_the_bridge_texts_pick_particles_too(self):
        texts = screen_texts.texts("ko")
        self.assertIn("이(가)", texts["bulk.title"], "the table keeps the two-way form; the right one is picked when shown")


class ServiceMessageWordsTests(_HostFixture):
    def test_the_timeout_message_has_the_right_particle(self):
        manager = self.manager(TimingOutHosts)
        with mock.patch("bio_ce.connections.subprocess.run",
                        side_effect=lambda command, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(command, 30))):
            result = self.bridge(manager).connect("codex")
        self.assertIn("Codex가 30초 안에", result["error"])
        self.assertNotIn("(가)", result["error"])

    def test_the_cli_missing_message_names_the_tool(self):
        result = self.bridge(self.manager(MissingHosts)).connect("codex")
        self.assertIn("Codex CLI", result["error"])
        self.assertNotIn("codex CLI", result["error"])


if __name__ == "__main__":
    unittest.main()
