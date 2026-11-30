# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""One version string everywhere: app sidebar and About, MCP server info, installer, memory skill."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import Client, StdioServerParameters, stdio_client

import bio_ce
from bio_ce import display_version
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.demo_fixture import DEMO_NAMESPACE, DEMO_PROJECT, seed_synthetic_mcp_demo
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.webview.bridge import Bridge, Context

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packaging"))
import build_assets  # noqa: E402


class VersionDisplayTests(unittest.TestCase):
    def test_display_form_matches_the_installer(self):
        for version in ("0.4.1", "0.4.1rc1", "0.5.0b2", "0.5.0a1", "0.6.0.dev3", bio_ce.__version__):
            with self.subTest(version=version):
                self.assertEqual(display_version(version), build_assets.display_version(version))
        self.assertEqual(display_version("0.4.1rc1"), "0.4.1-rc1")
        self.assertEqual(display_version(), build_assets.display_version(bio_ce.__version__))

    def test_mcp_server_info_reports_the_display_version(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-version-") as scratch:
            database = Path(scratch) / "version.sqlite3"
            seed_synthetic_mcp_demo(database)
            parameters = StdioServerParameters(command=sys.executable, args=[
                "-m", "bio_ce", "mcp-stdio", "--db", str(database),
                "--project", DEMO_PROJECT, "--namespace", DEMO_NAMESPACE])
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stderr:
                async def exercise() -> tuple[str, str]:
                    async with Client(stdio_client(parameters, errlog=stderr)) as client:
                        info = client.server_info
                        return info.name, info.version

                name, version = asyncio.run(asyncio.wait_for(exercise(), timeout=40))
        self.assertEqual(name, "BIO CE Memory")
        self.assertEqual(version, display_version())

    def test_app_shows_the_display_version(self):
        # v0.5 V7: the webview screens get the version from the bridge (start state and Settings → Diagnostics).
        with tempfile.TemporaryDirectory(prefix="bio-ce-version-ui-") as scratch:
            paths = AppDataPaths.under(scratch)
            service = DesktopMemoryService(paths.user_database)
            control = ControlStore(control_database_for(paths.user_database))
            try:
                bridge = Bridge(Context(paths=paths, dialogs=None, service=service, control=control))
                self.assertEqual(bridge.overview()["version"], display_version())
                self.assertEqual(bridge.settings()["diagnostics"]["app"], display_version())
            finally:
                service.close()
                control.close()


if __name__ == "__main__":
    unittest.main()
