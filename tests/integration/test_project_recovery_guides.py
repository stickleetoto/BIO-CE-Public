# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Keep project recovery warnings consistent across the user guides."""

from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
INSTALL = "docs/desktop-installation.md"
GUIDES = (
    INSTALL,
    "docs/project-backup-and-recovery.md",
    "docs/project-handoff.md",
    "docs/project-handoff.ko.md",
    "README.md",
    "README.ko.md",
)
AUTOMATIC = r"%LOCALAPPDATA%\BIO-CE\data\backups"
ACTIVATION = r"%LOCALAPPDATA%\BIO-CE\backups"


@pytest.mark.parametrize("guide", GUIDES)
def test_backup_locations_identify_the_right_pair(guide):
    lines = (ROOT / guide).read_text(encoding="utf-8").splitlines()
    label = "자동 백업" if guide.endswith(".ko.md") else "automatic backups"
    assert any(AUTOMATIC in line and label in line.lower() for line in lines)
    assert any(ACTIVATION in line and "before-projects-" in line for line in lines)
    assert not any(AUTOMATIC in line and "before-projects-" in line for line in lines)


@pytest.mark.parametrize("guide", GUIDES)
def test_enabled_folders_are_excluded_from_downgrade_advice(guide):
    text = (ROOT / guide).read_text(encoding="utf-8")
    if guide == INSTALL:
        _, heading, text = text.partition("### Going back to an earlier version, and up again")
        assert heading
        text = text.partition("\n## ")[0]
    prose = " ".join(text.split())
    if guide.endswith(".ko.md"):
        assert "이관한 데이터 폴더를 1.2 등 구판으로 열지 마세요." in prose
    else:
        assert "Do not open a migrated data folder with version 1.2 or any older release." in prose
    if guide == INSTALL:
        assert "If activation was interrupted or you are unsure, stop." in prose
        assert "only if project activation has never started" in prose
        assert "Keep a backup and run the earlier installer over the existing installation." not in prose
