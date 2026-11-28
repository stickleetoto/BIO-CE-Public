# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Connections page controls for Auto memory, against a real control database."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.connections import CodeModeResult, ConnectionResult, HostStatus, SkillResult
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, MODE_PAUSED, control_database_for
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.dialogs import ReviewEditDialog
from bio_ce.ui.hub.data import REVIEWS, HubItem
from tests.integration.test_desktop_ui_redesign import new_root


def review_item(app, review_id) -> HubItem:
    """The Reviews tab's item for a review, also for one already handled (a stale card)."""
    review = app.connection_manager.control.review(int(review_id))
    general = next(space for space in app.spaces() if space.is_general)
    return HubItem(REVIEWS, f"{REVIEWS}:{review.review_id}", str(review.review_id), general, review.title,
                   review.content or "", review.created_at, review)


def _all_widgets(widget):
    for child in widget.winfo_children():
        yield child
        yield from _all_widgets(child)


class FakeManagedConnections:
    """Real grants and review queue; no host CLI or settings file is touched."""

    def __init__(self, database: Path) -> None:
        self.control = ControlStore(control_database_for(database))
        self.grant, _token = self.control.create_grant("codex")
        self.hooks = False
        self.skill = "absent"
        self.code_mode = "missing"
        self.desktop_installed = True
        self.calls: list[tuple] = []

    def skill_zip(self, host: str) -> bytes:
        from bio_ce import memory_skill
        self.calls.append(("skill_zip", host))
        return memory_skill.skill_zip()

    def status(self, host: str) -> HostStatus:
        if host == "claude":
            return HostStatus("claude", True, True, legacy=True, mode="read_only")
        if host == "claude_desktop":
            return HostStatus("claude_desktop", self.desktop_installed, False)
        grant = self.control.grant(self.grant.connection_id)
        return HostStatus("codex", True, grant.active, mode=grant.mode, connection_id=grant.connection_id,
                          hooks_installed=self.hooks, code_mode=self.code_mode, skill=self.skill)

    def set_mode(self, host: str, mode: str):
        self.calls.append(("set_mode", mode))
        return self.control.set_mode(self.grant.connection_id, mode)

    def connection_settings(self, host: str):
        return self.control.connection_settings(self.grant.connection_id)

    def set_connection_settings(self, host: str, **values):
        self.calls.append(("set_connection_settings", values))
        return self.control.set_connection_settings(self.grant.connection_id, **values)

    def personal_access(self, host: str):
        return self.control.personal_access(self.grant.connection_id) if host == "codex" else None

    def set_personal_access(self, host: str, **values):
        self.calls.append(("set_personal_access", values))
        return self.control.set_personal_access(self.grant.connection_id, **values)

    def install_hooks(self, host: str, *, approved: bool = False):
        assert approved is True
        self.calls.append(("install_hooks", host))
        self.hooks = True

    def remove_hooks(self, host: str, *, approved: bool = False):
        assert approved is True
        self.calls.append(("remove_hooks", host))
        self.hooks = False

    def connect(self, host: str, *, approved: bool = False) -> ConnectionResult:
        self.calls.append(("connect", host))
        return ConnectionResult(host, True, False, None)

    def disconnect(self, host: str, *, approved: bool = False, remove_skill: bool = False,
                   remove_modified_skill: bool = False) -> ConnectionResult:
        self.calls.append(("disconnect", host, remove_skill))
        return ConnectionResult(host, False, False, None)

    # Design R2 D22: one-step setup (the real one is in bio_ce.host_setup, tested in test_host_setup).
    def connect_all(self, host: str, *, approved: bool = False):
        from bio_ce.host_setup import SetupResult, Step

        assert approved is True
        self.calls.append(("connect_all", host))
        if host == "codex":
            self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            self.control.set_connection_settings(self.grant.connection_id, save_mode="curated")
            self.hooks, self.skill = True, "current"
        return SetupResult(host, True, (Step("register", "done"),))

    def disconnect_all(self, host: str, *, approved: bool = False):
        from bio_ce.host_setup import SetupResult

        assert approved is True
        self.calls.append(("disconnect_all", host))
        return SetupResult(host, True, ())

    def is_automatic(self, host: str, status=None) -> bool:
        status = status or self.status(host)
        if not status.connected or status.legacy or status.mode != MODE_AUTO_MEMORY:
            return False
        settings = self.connection_settings(host) or {}
        return settings.get("save_mode") == "curated" and (host == "claude_desktop" or (
            status.hooks_installed and status.skill in ("current", "modified")))

    def memory_skill_path(self, host: str) -> Path:
        return Path(f"C:/fake/{host}/skills/bio-ce-memory/SKILL.md")

    def install_memory_skill(self, host: str, *, approved: bool = False, replace_modified: bool = False,
                             agents_md: bool = False):
        assert approved is True
        self.calls.append(("install_skill", host, agents_md, replace_modified))
        self.skill = "current"
        return SkillResult("installed", self.memory_skill_path(host)), None

    def remove_memory_skill(self, host: str, *, approved: bool = False, remove_modified: bool = False):
        assert approved is True
        self.calls.append(("remove_skill", host))
        self.skill = "absent"
        return SkillResult("removed", self.memory_skill_path(host)), None

    def apply_codex_code_mode(self, *, approved: bool = False):
        assert approved is True
        self.calls.append(("apply_code_mode", "codex"))
        self.code_mode = "applied"
        return CodeModeResult("applied", "BIO CE's tools and instructions are now shown in Codex code mode.")

    def diagnose(self, host: str, *, run_server_check: bool = True):
        return ()

    def close(self) -> None:
        self.control.close()


class AutoMemoryConnectionsPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-auto-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_mode_controls_hooks_and_legacy_reconnect(self):
        app = self.app
        app.show_page("connections")
        codex, claude = app.connections.cards["codex"], app.connections.cards["claude"]
        self.assertTrue(codex.access.winfo_manager(), "managed connections show access controls")
        self.assertEqual(codex.mode_buttons["read_only"].variant, "primary")
        self.assertFalse(claude.access.winfo_manager(), "v0.2 entries have no permission controls")
        self.assertEqual(claude.primary.text, "Reconnect")

        with patch.object(app, "confirm", return_value=False) as declined:
            app.connections.set_mode("codex", MODE_AUTO_MEMORY)
        self.assertIn("Auto memory", declined.call_args.kwargs["title"])
        # Rule change, v0.5 V1 (owner 2026-11-24): no host is rated; Codex is asked like any other host.
        self.assertFalse(any("may not use Auto memory" in point for point in declined.call_args.kwargs["points"]))
        self.assertEqual(self.connections.grant.mode, "read_only")
        self.assertEqual(self.connections.status("codex").mode, "read_only")
        with patch.object(app, "confirm", return_value=True):
            app.connections.set_mode("codex", MODE_AUTO_MEMORY)
        self.root.update()
        self.assertEqual(self.connections.status("codex").mode, MODE_AUTO_MEMORY)
        self.assertEqual(codex.mode_buttons[MODE_AUTO_MEMORY].variant, "primary")
        self.assertIn("Auto memory", codex.pill.cget("text"))
        # Rule change, v0.5 V1: every connection looks the same (no "limited", no support pill).
        self.assertNotIn("limited", codex.pill.cget("text").lower())
        self.assertFalse(hasattr(codex, "support_pill"))
        with patch.object(app, "confirm", return_value=False) as warned:
            app.connections.set_mode("claude", MODE_AUTO_MEMORY)
        self.assertFalse(any("may not use Auto memory" in point for point in warned.call_args.kwargs.get("points", ())))

        with patch.object(app, "confirm", return_value=True) as asked:
            app.connections.toggle_hooks("codex")
        self.assertIn("/hooks", " ".join(asked.call_args.kwargs["points"]), "Codex users are told to trust hooks")
        app.tasks.wait(10)
        self.root.update()
        self.assertTrue(self.connections.hooks)
        self.assertEqual(codex.hooks_button.text, "Remove")

        with patch.object(app, "confirm", return_value=True):
            app.connections.pause_all()
        self.assertEqual(self.connections.status("codex").mode, MODE_PAUSED)

    def test_code_mode_skill_rows_and_notes(self):
        app = self.app
        app.show_page("connections")
        page = app.connections
        codex, claude = page.cards["codex"], page.cards["claude"]
        self.root.update()
        texts = " ".join(str(w.cget("text")) for w in _all_widgets(page) if "text" in w.keys())
        self.assertIn("You can close the BIO CE app: connected hosts keep using your memories.", texts)
        self.assertIn("The Claude desktop chat app has its own card below.", texts)
        self.assertIn("Codex", texts)  # one name on every screen (rc3); its card says the CLI and the app share it
        self.assertNotIn("0.164", texts)

        self.assertEqual(codex.code_mode_label.cget("text"), "Off")
        self.assertTrue(codex.code_mode_button.winfo_manager(), "Apply is offered while the option is missing")
        self.assertIsNone(claude.code_mode_label, "only Codex has a code mode row")
        with patch.object(app, "confirm", return_value=True) as asked:
            page.apply_code_mode("codex")
        self.assertIn("0.166 or later", " ".join(asked.call_args.kwargs["points"]))
        app.tasks.wait(10)
        self.root.update()
        self.assertIn(("apply_code_mode", "codex"), self.connections.calls)
        self.assertTrue(codex.code_mode_label.cget("text").startswith("On"))
        self.assertFalse(codex.code_mode_button.winfo_manager())
        # Rule change, v0.5 V1: no support level is shown (decision F1's "Limited" is gone); the facts are in Diagnose.
        self.assertFalse(hasattr(codex, "support_pill"))

        self.assertEqual(codex.skill_label.cget("text"), "Not installed")
        self.assertEqual(codex.skill_button.text, "Install")
        with patch.object(app, "confirm", return_value=True) as asked:
            page.toggle_skill("codex")
        self.assertTrue(asked.call_args.kwargs["links"], "the skill can be previewed before installing")
        app.tasks.wait(10)
        self.root.update()
        self.assertIn(("install_skill", "codex", False, False), self.connections.calls)
        self.assertEqual(codex.skill_label.cget("text"), "Installed")
        self.assertEqual(codex.skill_button.text, "Remove")

        # D22-6 (owner 2026-11-21): Disconnect takes out everything connecting added, so there is no "also remove
        # the skill" box any more (was: checked for an unedited skill, unchecked for an edited one). A skill the user
        # edited is still kept (host_setup._remove_ours; test_host_setup).
        with patch.object(app, "confirm", return_value=False) as asked:
            page.disconnect_host("codex")
        self.assertNotIn("options", asked.call_args.kwargs)
        self.assertIn("only loses BIO CE's items", " ".join(asked.call_args.kwargs["points"]))


if __name__ == "__main__":
    unittest.main()
