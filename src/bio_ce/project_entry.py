# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Project entry points. Only a trusted user action in the installed app can opt a store in."""

from contextlib import contextmanager, ExitStack
from pathlib import Path
import sys

from bio_ce import display_version
from bio_ce.control_store import (
    ControlStore, DEFAULT_PROJECT, DEFAULT_NAMESPACE, control_database_for,
)
from bio_ce.handoff_install import InstalledTrust, installed_anchor
from bio_ce.handoff_peer import local_identity
from bio_ce.storage.project_migration import migrate_projects
from bio_ce.storage.project_schema import _installed, ensure_schema
from bio_ce.storage.project_session import ProjectReader, repository_id
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def _installed_client():
    if not getattr(sys, "frozen", False):
        return None
    verify = InstalledTrust(installed_anchor, display_version())
    try:
        return verify, local_identity("mcp", verify)
    except Exception:
        verify.close()
        return None


def current_mode(context):
    """Check each time. Opt-in may happen while the original window stays open."""
    if not getattr(sys, "frozen", False) or context.state != "ready" or context.service is None:
        return False
    return confirm_filtering(context.service._store, context.control)


def resume_moves(control, store) -> int:
    """Desktop startup only. Never initialize the schema or recreate missing consent."""
    from bio_ce.flag_cutover import resume_erasure
    from bio_ce.storage.activation_recovery import finish, require_original_control
    from bio_ce.storage.move_receipts import recover_moves

    finish(control, store)
    with store._read_transaction():
        active = _installed(store._connection)
    if not active:
        require_original_control(control)
        return 0
    resume_erasure(control, store)
    control.require_flag_cutover()
    return recover_moves(control, store)


def filtering_required(database) -> bool | None:
    """None means the installed server must confirm the layout before dispatching any tool."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        with SQLiteMemoryStore(database, read_only=True) as store:
            with ControlStore(control_database_for(database), read_only=True) as control:
                return confirm_filtering(store, control)
    except Exception:
        return None


def confirm_filtering(store, control) -> bool:
    """Resolve an inconclusive startup probe using the server's live read-only memory handle."""
    from bio_ce import flag_cutover

    version = store.data_version()
    stamp = control.access_stamp() if control is not None else None
    with store._read_transaction():
        active = _installed(store._connection)
    if control is not None:
        with control._lock, flag_cutover.snapshot(control._connection):
            boundary = flag_cutover.read(control._connection, required=active)
        if active != (boundary is not None) or control.access_stamp() != stamp:
            raise RuntimeError("Memory layout is unavailable.")
    elif active:
        raise RuntimeError("A managed connection is required.")
    if store.data_version() != version:
        raise RuntimeError("Memory layout changed.")
    return active


def _eligible(database, cid, token):
    if not cid or not token:
        return False
    with ControlStore(control_database_for(database), read_only=True) as control:
        stamp = control.access_stamp()
        grant = control.authenticate(cid, token)
        if not grant.can_read or (grant.project, grant.namespace) != (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
            return False
        with SQLiteMemoryStore(database, read_only=True) as store:
            ensure_schema(store)
        control.require_flag_cutover()
        return stamp == control.access_stamp()


@contextmanager
def host_projects(database, connection_id, token):
    with ExitStack() as stack:
        adapter = None
        try:
            if _eligible(database, connection_id, token):
                identity = _installed_client()
                if identity is not None:
                    verify, peer = identity
                    if isinstance(verify, InstalledTrust):
                        stack.callback(verify.close)
                    if peer.role == "mcp" and verify(peer) is True:
                        from bio_ce.handoff_runtime import HandoffClient

                        adapter = stack.enter_context(HandoffClient(database, connection_id, token, verify))
        except Exception:
            adapter = None
        yield adapter


def hook_reader(request):
    """Short-lived read only. No approvals, UI, transport, installer reads or writes in a hook."""
    try:
        if getattr(sys, "frozen", False) and _eligible(request.database, request.connection_id, request.token):
            return ProjectReader(request.database, request.connection_id, request.token)
    except Exception:
        pass
    return None


def enable_projects(database, backup, *, confirm):
    """Opt in once, never on startup. A failed or uncertain migration needs a fresh inspection."""
    try:
        path = Path(database).resolve(strict=True)
        original = repository_id(path)
        with SQLiteMemoryStore(path, read_only=True) as store, store._read_transaction():
            if _installed(store._connection):
                return False
        message = (
            "Enable project handoff and memory replacements for this database?\n\n"
            "Close older BIO CE apps, servers and connected AI tools first. "
            "Check the MCP and hook executable paths in each tool.\n\n"
            "After enabling, do not reopen this folder with 1.2. Permanently deleting a marked memory there "
            "can block access. A running 1.2 server can keep writing and may send "
            "replaced memories or memories with suspended links to AI tools. "
            "Version 1.2 cannot show project state. If you edit, move, retract or delete supporting memories, "
            "this may break links or make approved state unavailable.\n\n"
            "Use only the original, unmigrated pair. BIO CE will back up and verify both databases before adding "
            "tables, indexes and triggers. There is no undo in the app. You cannot restore backups made before "
            "enabling, including this backup, over the enabled store. An enabled backup cannot restore projects "
            "into an empty store. Do not restore with 1.2 as it bypasses these checks.\n\n"
            "Interrupted setup can lock the app and tools out of this folder. An unresolved pending move can "
            "block backups. Preserve both files and their backups. Do not retry an interrupted setup.\n\n"
            "BIO CE records open wrong marks, pending moves and identifiers for interrupted deletions. "
            "Only you can clear marks after enabling. Approved state and links stay on this PC. AI tools with "
            "read access may send state to their providers. Proposals need your approval. "
            "Restart connected tools after enabling.\n\n"
            "이 데이터베이스에서 프로젝트 인수인계와 기억 대체를 사용하시겠습니까?\n\n"
            "먼저 구판 BIO CE 앱과 서버, 연결된 AI 도구를 종료하고 각 도구의 MCP와 훅 실행 파일 경로를 확인하세요.\n\n"
            "켠 뒤에는 이 폴더를 1.2로 다시 열지 마세요. 구판에서 틀림으로 표시한 기억을 완전히 삭제하면 접근이 막힐 수 있습니다. "
            "실행 중인 1.2 서버는 계속 쓸 수 있고, 대체된 기억이나 관계가 중단된 기억을 AI에 보여 줄 수 있습니다. "
            "1.2에서는 프로젝트 상태가 보이지 않습니다. 근거 기억을 수정·이동·철회·삭제하면 "
            "관계가 끊기거나 승인한 상태를 읽을 수 없는 경우가 생깁니다.\n\n"
            "이관한 적 없는 원본 두 파일로만 진행하세요. 두 데이터베이스를 백업하고 검증한 뒤 표·색인·트리거를 추가합니다. "
            "앱에서 이관을 되돌릴 수 없습니다. 이번 백업을 포함해 켜기 전에 만든 백업은 이관한 저장소에 복원할 수 없습니다. "
            "켠 뒤 만든 백업으로도 빈 저장소에 프로젝트를 복원할 수 없습니다. 1.2로 복원하면 검사를 우회하므로 사용하지 마세요.\n\n"
            "이관이 중단되면 앱과 도구가 이 폴더를 열지 못할 수 있습니다. 미완료 이동 기록을 확인할 수 없으면 백업이 차단됩니다. "
            "원본 두 파일을 보존하고 백업도 따로 보관하세요. 중단된 이관을 재시도하지 마세요.\n\n"
            "열린 틀림 표시 번호와 미완료 이동 기록, 삭제 중단 시 확인할 식별자를 보관합니다. 켠 뒤 틀림 표시는 사용자만 해제합니다. "
            "승인한 상태와 관계는 이 PC에 저장됩니다. 읽기를 허용한 AI 도구는 상태를 해당 서비스에 보낼 수 있습니다. "
            "초안은 승인해야 저장됩니다. 완료 후 연결된 도구를 다시 시작하세요."
        )
        if confirm(message) is not True or repository_id(path) != original:
            return False
        destination = Path(backup).resolve()
        return migrate_projects(path, destination) == destination and repository_id(path) == original
    except Exception:
        return False
