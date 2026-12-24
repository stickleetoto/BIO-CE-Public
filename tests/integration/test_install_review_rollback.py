# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installation review must keep rollback tests away from migrated databases."""

from pathlib import Path


GUIDE = Path(__file__).resolve().parents[2] / "docs" / "project-install-trust.md"


def test_installation_review_limits_rollback_to_unmigrated_pairs():
    guide = GUIDE.read_text(encoding="utf-8")
    before, _, rest = guide.partition("## What to check before approving")
    recovery, _, checklist = rest.partition("## Release review checklist")
    assert "only if project activation has never started" in " ".join(before.split())
    assert "Do not open a migrated data folder with version 1.2 or any older release." in " ".join(
        recovery.split()
    )
    assert "project-backup-and-recovery.md#when-the-result-is-uncertain" in recovery
    assert "Use a separate, never-migrated synthetic pair for downgrade tests." in " ".join(
        checklist.split()
    )
