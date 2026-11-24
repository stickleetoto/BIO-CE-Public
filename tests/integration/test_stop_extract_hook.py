# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Stage CS of design R2 (§5.6): the (c) spike, a Claude Code ``Stop`` hook that asks the host AI to save what the
user stated or confirmed. A spike for the owner's comparison, not a product feature:

- only with ``BIO_CE_STOP_EXTRACT=1``; without it nothing is registered and the hook prints nothing;
- Claude Code only (Codex code mode can't see BIO CE's tools); the connection must be Auto memory + Collect;
- never while ``stop_hook_active`` is set (no loop);
- once per session after 8 stops, or after 3 stops and 20 minutes since the last time;
- the count lives in ``runtime/extract/<hash of the session id>.json``: a number and a time, never conversation text;
- saving goes through the existing Collect path (the inbox): this hook writes no memory;
- the hook always exits 0.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce import host_hooks
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
from bio_ce.host_hooks import STOP, STOP_EXTRACT_ENV, STOP_INSTRUCTION, HookRequest, run_hook, stop_decision
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
ON = {STOP_EXTRACT_ENV: "1"}


class StopDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-stop-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def request(self, host: str = "claude") -> HookRequest:
        return HookRequest(STOP, host, self.database, self.grant.connection_id, self.token)

    def stops(self, count: int, *, start: datetime = T0, step: timedelta = timedelta(minutes=1), env=ON,
              payload=None) -> list[bool]:
        payload = payload or {"session_id": "sess-synthetic-1", "stop_hook_active": False}
        return [stop_decision(self.request(), payload, env=env, now=start + step * index) for index in range(count)]

    def test_the_eighth_stop_asks_once_and_the_count_starts_again(self):
        self.assertEqual(self.stops(8), [False] * 7 + [True])
        self.assertEqual(self.stops(8, start=T0 + timedelta(minutes=8)), [False] * 7 + [True])

    def test_three_stops_and_twenty_minutes_ask_too(self):
        self.assertEqual(self.stops(3, step=timedelta(minutes=10)), [False, False, True])  # 20 min at the third
        self.assertEqual(self.stops(2, start=T0 + timedelta(hours=1), step=timedelta(minutes=30)), [False, False])

    def test_without_the_environment_variable_it_never_asks(self):
        self.assertEqual(self.stops(20, env={}), [False] * 20)
        self.assertEqual(self.stops(20, env={STOP_EXTRACT_ENV: "0"}), [False] * 20)

    def test_while_the_host_is_already_continuing_it_never_asks_and_does_not_count(self):
        active = {"session_id": "sess-synthetic-1", "stop_hook_active": True}
        self.assertEqual(self.stops(20, payload=active), [False] * 20)
        self.assertFalse(self.state_files(), "nothing counted")

    def test_only_claude_code_with_auto_memory_and_collect(self):
        payload = {"session_id": "s", "stop_hook_active": False}
        for _ in range(8):
            self.assertFalse(stop_decision(self.request("codex"), payload, env=ON, now=T0))
        with ControlStore(control_database_for(self.database)) as control:
            control.set_connection_settings(self.grant.connection_id, save_mode="curated")
        # Rule change, v0.5 V1 (owner 2026-11-24): the hook is no longer tied to the inbox (Collect); Auto memory is
        # enough, so a Curated connection is asked at the 8th stop too.
        self.assertEqual(self.stops(10), [False] * 7 + [True] + [False] * 2)
        with ControlStore(control_database_for(self.database)) as control:
            control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)
            control.set_mode(self.grant.connection_id, "read_only")
        self.assertEqual(self.stops(10), [False] * 10)

    def test_a_wrong_token_or_no_session_never_asks(self):
        wrong = HookRequest(STOP, "claude", self.database, self.grant.connection_id, "not-the-token")
        payload = {"session_id": "s", "stop_hook_active": False}
        self.assertFalse(any(stop_decision(wrong, payload, env=ON, now=T0) for _ in range(10)))
        self.assertEqual(self.stops(10, payload={"stop_hook_active": False}), [False] * 10)

    def state_files(self) -> list[Path]:
        folder = self.database.parent / "runtime" / "extract"
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def test_the_count_file_holds_a_number_and_a_time_only(self):
        session = "sess-name-that-must-not-appear"
        self.stops(5, payload={"session_id": session, "stop_hook_active": False,
                               "transcript_path": "C:/synthetic/transcript.jsonl", "cwd": "C:/synthetic"})
        (state,) = self.state_files()
        self.assertNotIn(session, state.name)
        data = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"stops", "since", "asked"})
        self.assertEqual(data["stops"], 5)
        self.assertEqual(data["asked"], [])
        raw = state.read_bytes()
        for leaked in (session, "transcript", "synthetic"):
            self.assertNotIn(leaked.encode(), raw)

    def test_the_count_file_keeps_when_it_asked_for_the_comparison_tool(self):
        """R2 §5.7: the C3 tool finds the AI turn after each request by these times. Times only, the newest 200."""
        session = "sess-asked"
        self.stops(16, payload={"session_id": session, "stop_hook_active": False})
        (state,) = self.state_files()
        data = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(data["asked"], [(T0 + timedelta(minutes=7)).isoformat(),
                                         (T0 + timedelta(minutes=15)).isoformat()])
        data["asked"] = [(T0 - timedelta(minutes=index)).isoformat() for index in range(250, 0, -1)]
        state.write_text(json.dumps(data), encoding="utf-8")
        self.stops(8, start=T0 + timedelta(hours=2), payload={"session_id": session, "stop_hook_active": False})
        kept = json.loads(state.read_text(encoding="utf-8"))["asked"]
        self.assertEqual(len(kept), host_hooks.STOP_ASKED_KEPT)
        # The third stop asks: more than 20 minutes since the last time (T0 + 15 min).
        self.assertEqual(kept[-1], (T0 + timedelta(hours=2, minutes=2)).isoformat())

    def test_an_old_count_file_without_ask_times_still_counts(self):
        """A count file from the first spike build (``ac68f7b``) has no ``asked``: the count goes on."""
        session = "sess-old-file"
        self.stops(3, payload={"session_id": session, "stop_hook_active": False})
        (state,) = self.state_files()
        state.write_text(json.dumps({"stops": 7, "since": T0.isoformat()}), encoding="utf-8")
        self.assertEqual(self.stops(1, start=T0 + timedelta(minutes=5),
                                    payload={"session_id": session, "stop_hook_active": False}), [True])

    def test_the_count_file_holds_only_numbers_and_times_after_asking(self):
        session = "sess-name-that-must-not-appear"
        self.stops(8, payload={"session_id": session, "stop_hook_active": False, "cwd": "C:/synthetic"})
        (state,) = self.state_files()
        raw = state.read_bytes()
        for leaked in (session, "transcript", "synthetic"):
            self.assertNotIn(leaked.encode(), raw)


class StopHookOutputTests(StopDecisionTests):
    def run_stop(self, payload: dict) -> tuple[int, str]:
        out = io.StringIO()
        with patch.dict("os.environ", ON):
            code = run_hook(self.request(), io.StringIO(json.dumps(payload)), out)
        return code, out.getvalue()

    def test_the_hook_prints_the_block_decision_only_when_it_asks(self):
        payload = {"session_id": "sess-out", "stop_hook_active": False}
        outputs = [self.run_stop(payload) for _ in range(8)]
        self.assertEqual([code for code, _ in outputs], [0] * 8)
        self.assertEqual([text for _, text in outputs[:7]], [""] * 7)
        self.assertEqual(json.loads(outputs[7][1]), {"decision": "block", "reason": STOP_INSTRUCTION})

    def test_the_instruction_saves_only_what_the_user_stated_or_confirmed(self):
        self.assertIn("bio_memory_create", STOP_INSTRUCTION)
        self.assertIn("user_confirmed", STOP_INSTRUCTION)
        self.assertIn("Do not save one-off tasks, tool output, or file contents", STOP_INSTRUCTION)
        self.assertIn("stop without mentioning memory", STOP_INSTRUCTION)

    def test_while_the_host_is_already_continuing_the_hook_passes_at_once(self):
        """Owner 2026-11-20: stop_hook_active passes straight through (no loop): the control file is not even
        opened, nothing is counted or timed, and nothing is printed."""
        payload = {"session_id": "sess-active", "stop_hook_active": True}
        with patch("bio_ce.host_hooks.ControlStore", side_effect=AssertionError("opened the control file")), \
                patch.dict("os.environ", ON):
            for _ in range(20):
                out = io.StringIO()
                self.assertEqual(run_hook(self.request(), io.StringIO(json.dumps(payload)), out), 0)
                self.assertEqual(out.getvalue(), "")
                self.assertFalse(stop_decision(self.request(), payload, env=ON, now=T0))
        self.assertFalse((self.database.parent / "runtime" / "extract").exists(), "nothing counted or timed")

    def test_the_spike_times_itself_apart_for_asked_and_passed_stops(self):
        payload = {"session_id": "sess-timing", "stop_hook_active": False}
        for _ in range(8):
            self.run_stop(payload)
        timing = json.loads((self.database.parent / "runtime" / "extract" / "timing.json").read_text(encoding="utf-8"))
        self.assertEqual(set(timing), {"asked", "passed"})
        self.assertEqual((timing["asked"]["count"], timing["passed"]["count"]), (1, 7))
        for row in timing.values():
            self.assertEqual(set(row), {"count", "ms_total", "ms_max"})
            self.assertGreaterEqual(row["ms_total"], row["ms_max"])
        with patch.dict("os.environ", {STOP_EXTRACT_ENV: ""}):  # the spike off: nothing is timed
            run_hook(self.request(), io.StringIO(json.dumps(payload)), io.StringIO())
        again = json.loads((self.database.parent / "runtime" / "extract" / "timing.json").read_text(encoding="utf-8"))
        self.assertEqual(again, timing)

    def test_bad_input_never_fails_the_hook(self):
        out = io.StringIO()
        self.assertEqual(run_hook(self.request(), io.StringIO("{not json"), out), 0)
        self.assertEqual(out.getvalue(), "")


class StopHookRegistrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-stop-reg-")
        self.root = Path(self.temp.name)
        self.exe = self.root / "Programs" / "BIO-CE" / "MCP" / "BIO-CE-MCP.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"")
        self.command = host_hooks.HookCommand(self.exe, self.root / "data" / "memories.sqlite3", "conn_abc", "tok")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def install(self, host: str, **options) -> dict:
        path = self.root / host / "settings.json"
        host_hooks.install_hooks(host, path, self.command, **options)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_without_the_spike_no_stop_hook_is_registered(self):
        self.assertNotIn("Stop", self.install("claude")["hooks"])

    def test_with_the_spike_claude_code_gets_one_stop_hook_and_codex_none(self):
        data = self.install("claude", stop_extract=True)
        (group,) = data["hooks"]["Stop"]
        (handler,) = group["hooks"]
        # Since 2026-11-21 (owner 1-A, PROGRESS D-64) the Stop handler runs the program through cmd.exe so it can
        # never exit 2; the program's own arguments are inside the one line cmd.exe runs.
        self.assertEqual(handler["args"][:3], ["/d", "/s", "/c"])
        self.assertIn(" hook stop --host claude ", handler["args"][3])
        self.assertEqual(handler["timeout"], 10)
        self.assertNotIn("Stop", self.install("codex", stop_extract=True)["hooks"])

    def test_installing_again_and_removing_take_the_stop_hook_too(self):
        path = self.root / "claude" / "settings.json"
        host_hooks.install_hooks("claude", path, self.command, stop_extract=True)
        host_hooks.install_hooks("claude", path, self.command, stop_extract=True)
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]), 1)
        host_hooks.install_hooks("claude", path, self.command)  # the spike turned off again: no Stop left
        self.assertNotIn("Stop", json.loads(path.read_text(encoding="utf-8"))["hooks"])
        host_hooks.install_hooks("claude", path, self.command, stop_extract=True)
        self.assertTrue(host_hooks.remove_hooks(path, self.exe))
        self.assertNotIn("hooks", json.loads(path.read_text(encoding="utf-8")))

    def test_the_command_line_takes_the_stop_event(self):
        from bio_ce import cli

        seen = []
        arguments = self.command.arguments("claude", "stop")
        with patch("bio_ce.host_hooks.run_hook", side_effect=lambda request, *_: seen.append(request) or 0):
            self.assertEqual(cli.main(arguments), 0)
        self.assertEqual(seen[0].event, "stop")


if __name__ == "__main__":
    unittest.main()
