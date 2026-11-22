"""The owner's license decision (2026-11-22): Apache-2.0, copyright "stickleetoto", the product name "BIO CE".

LICENSE is the Apache License 2.0 text unchanged; NOTICE has two lines; the README says the license grants no right
to the name or logo; contributions come under Apache-2.0; the installed app carries LICENSE, NOTICE, and a table of
every bundled component, and its About card opens LICENSE and NOTICE."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sys
import tomllib
import unittest

REPOSITORY = Path(__file__).resolve().parents[2]
PACKAGING = REPOSITORY / "packaging"
sys.path.insert(0, str(PACKAGING))

# The Apache License 2.0 as published at https://www.apache.org/licenses/LICENSE-2.0.txt (also GitHub's
# Apache-2.0 template: git blob d645695673349e3947e8e5ae42332d0ac3164cd7).
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
NOTICE_TEXT = "BIO CE\nCopyright 2026 stickleetoto\n"


def _locked(lock: str) -> list[tuple[str, str]]:
    pins = []
    for line in (REPOSITORY / lock).read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.-]+)==([^;\s]+)", line.strip())
        if match:
            pins.append((match.group(1), match.group(2)))
    return pins


def _section(text: str, heading: str) -> str:
    match = re.search(rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text)
    return match.group(1) if match else ""


class LicenseFileTests(unittest.TestCase):
    def test_license_is_the_apache_2_0_text_unchanged(self):
        data = (REPOSITORY / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha256(data).hexdigest(), APACHE_2_0_SHA256)

    def test_notice_has_the_two_lines(self):
        self.assertEqual((REPOSITORY / "NOTICE").read_bytes().decode("utf-8").replace("\r\n", "\n"), NOTICE_TEXT)

    def test_package_metadata_is_apache_2_0_with_license_and_notice(self):
        project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["license"], "Apache-2.0")
        self.assertEqual(project["license-files"], ["LICENSE", "NOTICE"])

    def test_readme_license_section_keeps_the_name_and_logo_out_of_the_license(self):
        section = _section((REPOSITORY / "README.md").read_text(encoding="utf-8"), "License")
        self.assertIn("The code is licensed under Apache-2.0; the license does not grant permission to use the "
                      "\"BIO CE\" name or logo.", " ".join(section.split()))
        self.assertIn("[NOTICE](NOTICE)", section)
        self.assertIn("[third-party notices](THIRD_PARTY_NOTICES.md)", section)

    def test_contributions_come_under_apache_2_0(self):
        text = " ".join((REPOSITORY / "CONTRIBUTING.md").read_text(encoding="utf-8").split())
        self.assertIn("Contributions to BIO CE are provided under the Apache License 2.0", text)
        self.assertIn("Section 5", text)


class ThirdPartyTableTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (REPOSITORY / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.rows = {}
        for line in self.text.splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if line.startswith("|") and len(cells) >= 3 and not set(cells[0]) <= {"-", ":"}:
                self.rows.setdefault(cells[0].lower(), []).append(cells)

    def test_every_locked_runtime_package_has_a_row_with_its_version_and_license(self):
        for name, version in _locked("requirements-mcp.lock.txt"):
            with self.subTest(name=name):
                rows = self.rows.get(name.lower())
                self.assertTrue(rows, f"{name} has no row")
                self.assertEqual(rows[0][1], version)
                self.assertTrue(rows[0][2])

    def test_components_outside_the_lock_have_rows(self):
        for name in ("CPython", "Tcl/Tk", "Microsoft Visual C++ runtime", "PyInstaller bootloader", "Inno Setup",
                     "autocommand (inside setuptools)"):
            with self.subTest(name=name):
                self.assertIn(name.lower(), self.rows)

    def test_the_licenses_that_need_the_owner_are_listed_first(self):
        first = self.text.split("\n## ", 2)[1]
        for name in ("autocommand", "validate-pyproject", "PyInstaller bootloader"):
            self.assertIn(name, first)

    def test_the_installed_notices_start_with_the_same_table(self):
        import collect_runtime_notices as notices

        lines = notices.summary_lines(REPOSITORY / "requirements-mcp.lock.txt")
        text = "\n".join(lines)
        for name, version in _locked("requirements-mcp.lock.txt"):
            if name == "pywin32" and sys.platform != "win32":
                continue
            with self.subTest(name=name):
                self.assertRegex(text, rf"(?mi)^{re.escape(name)}\s+{re.escape(version)}\s+\S")
        for name in ("CPython", "Tcl/Tk", "PyInstaller bootloader", "Inno Setup"):
            self.assertIn(name, text)


class InstalledFilesTests(unittest.TestCase):
    def test_the_build_puts_license_and_notice_beside_the_app(self):
        build = (PACKAGING / "build_windows.ps1").read_text(encoding="utf-8")
        for name in ("LICENSE", "NOTICE"):
            self.assertIn(f"Copy-Item -LiteralPath (Join-Path $repo '{name}') -Destination $payloadRoot -Force", build)

    def test_the_release_check_requires_license_and_notice(self):
        import verify_release

        self.assertEqual(verify_release.LEGAL_FILES, ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"))


if __name__ == "__main__":
    unittest.main()
