# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The two user guides are copied into the installer, before its digest exists."""
import re
import runpy
import tomllib
import unittest
from pathlib import Path

from bio_ce import __version__, display_version


ROOT = Path(__file__).resolve().parents[2]
INSTALL = (ROOT / "docs" / "desktop-installation.md").read_text(encoding="utf-8")
SECURITY = (ROOT / "docs" / "desktop-security.md").read_text(encoding="utf-8")


def matches_setup_example(text: str, version: str) -> bool:
    expected = f"BIO-CE-Setup-v{version}.exe"
    examples = re.findall(r"BIO-CE-Setup-[^\s\x60]+\.exe", text, re.I)
    return examples == [expected] and "Get-FileHash -Algorithm SHA256 .\\" + expected in text


class BundledGuidesTests(unittest.TestCase):
    def test_installer_command_matches_the_packaged_version(self):
        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        self.assertEqual(version, __version__)
        installer_version = runpy.run_path(str(ROOT / "packaging" / "build_assets.py"))["display_version"]
        self.assertEqual(installer_version(version), display_version())
        self.assertTrue(matches_setup_example(INSTALL, installer_version(version)))
        self.assertNotIn("bio-ce-setup-", SECURITY.lower())
        self.assertIn("https://github.com/stickleetoto/BIO-CE-Public/releases/latest", INSTALL)
        self.assertIn("SHA256SUMS.txt", INSTALL)

    def test_missing_stale_and_mixed_examples_are_rejected(self):
        command = r"Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v9.8.7.exe"
        stale = command.replace("9.8.7", "9.8.6")
        for example in ("", stale, command + "\n" + stale, command + "\n" + command):
            with self.subTest(example=example):
                self.assertFalse(matches_setup_example(example, "9.8.7"))

    def test_guides_do_not_pin_a_release_or_embed_their_own_installer_digest(self):
        for name, guide in (("installation", INSTALL), ("security", SECURITY)):
            with self.subTest(guide=name):
                self.assertNotRegex(guide, r"(?i)\b[0-9a-f]{64}\b")
                self.assertNotRegex(guide, r"(?i)\b(?:unreleased|RC\d+|current release|not yet released)\b")
                prose = guide.replace(f"BIO-CE-Setup-v{display_version()}.exe", "")
                self.assertNotRegex(prose, r"(?i)\bv?\d+\.\d+\.\d+\b.{0,16}\b(?:current|latest|unpublished)\b")
                self.assertNotRegex(prose, r"(?i)\bv\d+\.\d+\.\d+\b")
                self.assertNotRegex(guide, r"(?i)\b\d[\d,]+ bytes\b")

    def test_links_work_without_a_repository_checkout(self):
        for name, guide in (("installation", INSTALL), ("security", SECURITY)):
            with self.subTest(guide=name):
                for url in re.findall(r"\]\(([^)]+)\)", guide):
                    self.assertTrue(url.startswith(("https://", "#")), url)


def test_security_guide_covers_the_per_user_installation_record():
    setup = (ROOT / "packaging" / "BIO-CE.iss").read_text(encoding="utf-8-sig")
    key = re.search(r"HandoffKey\s*=\s*'([^']+)'", setup)
    assert key and "HKCU\\" + key.group(1) in SECURITY
    names = set(re.findall(r"RegWriteStringValue\(HKCU, HandoffKey, '([^']+)'", setup))
    assert names == {"InstallRoot", "Version", "ManifestSHA256"}
    for name in names:
        assert name in SECURITY
    assert "same account" in SECURITY and "uninstaller" in SECURITY and "local pipe" in SECURITY
