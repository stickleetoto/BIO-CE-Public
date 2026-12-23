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
    store = context.service._store
    with store._read_transaction():
        active = _installed(store._connection)
    if active:
        context.control.require_flag_cutover()
    return active


def resume_moves(control, store) -> int:
    """Desktop startup only. Never initialize the schema or recreate missing consent."""
    from bio_ce.flag_cutover import resume_erasure
    from bio_ce.storage.move_receipts import recover_moves

    with store._read_transaction():
        if not _installed(store._connection):
            return 0
    resume_erasure(control, store)
    control.require_flag_cutover()
    return recover_moves(control, store)


def filtering_required(database) -> bool | None:
    """None means the installed server must confirm the layout before dispatching any tool."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        with SQLiteMemoryStore(database, read_only=True) as store, store._read_transaction():
            return _installed(store._connection)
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
            "BIO CE will create and verify a backup of both local databases, then add project tables, "
            "indexes and triggers. It will record the wrong marks now open and keep pending move history "
            "until both databases agree. Only you can clear a mark after enabling. "
            "An interrupted deletion may leave identifiers for the app to verify. "
            "Approved state and links stay on this PC. AI tools allowed to read "
            "the project may send its state to their providers. Each proposed change needs your approval. "
            "Version 1.2 cannot show these records or filter replaced memories. Its edits may suspend links. "
            "Restart connected AI tools after enabling. Continue only with an original, unmigrated pair.\n\n"
            "이 데이터베이스에서 프로젝트 인수인계와 기억 대체를 사용하시겠습니까?\n\n"
            "두 데이터베이스의 백업을 검증한 뒤 표·색인·트리거를 추가합니다. 현재 열린 틀림 표시의 번호와 "
            "두 파일에 반영을 마치지 못한 이동 기록을 보관합니다. 전환 후 틀림 표시는 사용자만 해제할 수 있습니다. "
            "삭제 도중 중단되면 앱에서 확인할 때까지 표시 번호와 기억 ID가 남을 수 있습니다. "
            "승인한 상태와 관계는 이 PC에 저장됩니다. "
            "읽기를 허용한 AI 도구는 상태를 해당 서비스에 전송할 수 있습니다. 초안은 승인해야 저장됩니다. "
            "1.2에서는 새 기록을 표시하거나 대체된 기억을 걸러내지 못하며, 수정으로 관계가 중단될 수 있습니다. "
            "이관한 적 없는 원본 두 파일이 맞을 때만 진행하세요. 완료 후 연결된 AI 도구를 다시 시작하세요."
        )
        if confirm(message) is not True or repository_id(path) != original:
            return False
        destination = Path(backup).resolve()
        return migrate_projects(path, destination) == destination and repository_id(path) == original
    except Exception:
        return False
