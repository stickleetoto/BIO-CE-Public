# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-159 (owner 2026-12-04): what the MCP server and the hooks say when the BIO CE data is not there.

They never make the data folder or a database, also not while they run: an AI app packaged with MSIX (the Claude
desktop app, the Codex app) moves a new top-level folder its programs make in LocalAppData into its own private
storage, where BIO CE and the other AI apps never see it, and the memories would split. Setup makes the empty folder;
the BIO CE app makes the data when its first-run notice is accepted (closing the notice creates nothing, owner
2026-12-05 D1). The connections' grants were in the removed folder too, so the AI app is connected again on BIO CE's
Connections screen (the card says it was disconnected). Small on purpose: the hooks import it and run before every
prompt.
"""

from __future__ import annotations

from pathlib import Path

CODE = "data_folder_missing"
NEXT_STEP = ("Ask the user to do this: Open the BIO CE app and accept its first-run notice, connect this AI app again "
             "on BIO CE's Connections screen, then restart this AI app (BIO CE 앱을 열어 첫 안내를 확인하고, 연결 "
             "화면에서 이 AI 앱을 다시 연결한 뒤 이 AI 앱을 다시 시작해 주세요).")
TOOL_MESSAGE = (f"{CODE}: BIO CE's data folder or memories file is not there (it was removed while this server ran). "
                f"Nothing was read or written. Next step: {NEXT_STEP}")
HOOK_CONTEXT = (f"BIO CE ({CODE}): the user's BIO CE data folder is not there, so no memories were added and nothing "
                f"was saved. Next step: {NEXT_STEP}")


# Owner 2026-12-05 (question 3): the data is there but has no such connection (its grant went with a removed data
# folder). The hook says so in one line; a connection the data knows (paused, disconnected, a wrong token) and
# "Pause all AI access" stay quiet (host_hooks.unknown_here).
UNKNOWN_CONNECTION_CODE = "connection_unknown"
UNKNOWN_CONNECTION_CONTEXT = (
    f"BIO CE ({UNKNOWN_CONNECTION_CODE}): the user's BIO CE does not know this AI app's connection (it was removed "
    "with the data folder or replaced), so no memories were added and nothing was saved. Next step: Ask the user to "
    "do this: connect this AI app again on BIO CE's Connections screen, then restart this AI app (BIO CE 연결 화면에서 "
    "이 AI 앱을 다시 연결한 뒤 이 AI 앱을 다시 시작해 주세요).")


def present(database: str | Path) -> bool:
    """The data folder and its memories file are both there (what the server needs to start, v0.4.3 E)."""
    path = Path(database)
    return path.parent.is_dir() and path.is_file()
