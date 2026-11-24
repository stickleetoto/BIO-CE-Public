# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The About card opens LICENSE and NOTICE (owner's license decision, 2026-11-22), in Korean and English."""

from __future__ import annotations

import tempfile
import tkinter  # noqa: F401 - the case below opens a Tk window; this import marks the module "ui" (tests/bundles.py)
import unittest

from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import language, set_language, t
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root


class AboutLicenseTests(unittest.TestCase):
    def test_the_about_card_opens_license_and_notice(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-license-ui-") as scratch:
            paths = AppDataPaths.under(scratch)
            service = DesktopMemoryService(paths.user_database)
            root = new_root()
            app = BIOCEDesktop(root, service, paths, FakeManagedConnections(paths.user_database))
            try:
                root.update()
                app.show_page("settings")
                root.update()
                page = app.pages["settings"]
                for button, path in ((page.license_button, page.license_path), (page.notice_button, page.notice_path)):
                    self.assertTrue(path.is_file(), path)
                    self.assertTrue(button.enabled)
                self.assertEqual(page.notice_path.name, "NOTICE")
                self.assertEqual(page.notice_button.text, t("settings.about.view_notice"))
                shown = []
                page.view_file = lambda title, path: shown.append((title, path))
                page.notice_button.invoke()
                self.assertEqual(shown, [(t("settings.about.notice_name"), page.notice_path)])
            finally:
                app.tasks.wait(10)
                app.close()

    def test_both_languages_name_the_notice(self):
        before = language()
        try:
            for code, label in (("ko", "저작권 고지 보기"), ("en", "View notice")):
                set_language(code)
                self.assertEqual(t("settings.about.view_notice"), label)
                self.assertEqual(t("settings.about.notice_name"), "NOTICE")
        finally:
            set_language(before)


if __name__ == "__main__":
    unittest.main()
