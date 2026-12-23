# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The owner must see mixed-version and rollback limits before any migration."""

from unittest.mock import Mock

import pytest

from .test_project_entry import installed  # noqa: F401


@pytest.fixture
def notice(installed, monkeypatch):
    p = installed
    backup = p.tmp_path / "before.sqlite3"
    migrate = Mock()
    monkeypatch.setattr(p.entry, "migrate_projects", migrate)
    seen = []

    def decline(message):
        seen.append(message)
        return False

    assert not p.entry.enable_projects(p.database, backup, confirm=decline)
    migrate.assert_not_called()
    assert not backup.exists()
    message, = seen
    english, delimiter, korean = message.partition("이 데이터베이스에서")
    assert delimiter and "1.2" in english and "1.2" in korean
    return english.lower(), korean


@pytest.mark.parametrize("language,phrases", [
    (0, ("close", "server", "can keep writing", "executable path", "replaced", "suspended",
         "edit", "move", "retract", "delet", "approved state unavailable")),
    (1, ("종료", "서버", "계속 쓸 수", "실행 파일 경로", "대체된", "중단된",
         "수정", "이동", "철회", "삭제", "승인한 상태를 읽을 수 없")),
])
def test_old_host_writes_and_disclosure_are_explained_before_consent(notice, language, phrases):
    for phrase in phrases:
        assert phrase in notice[language]


@pytest.mark.parametrize("language,phrases", [
    (0, ("before enabling", "including this backup", "cannot restore", "no undo", "bypass",
         "empty store", "restart", "providers", "unmigrated")),
    (1, ("켜기 전", "이번 백업", "복원할 수 없", "되돌릴 수 없", "우회",
         "빈 저장소", "다시 시작", "서비스", "이관한 적 없는")),
])
def test_automatic_backup_is_not_an_in_app_rollback(notice, language, phrases):
    for phrase in phrases:
        assert phrase in notice[language]
