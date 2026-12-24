# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A surviving activation record must not expose superseded memories after schema loss."""

import pytest

from bio_ce import host_hooks as hooks
from bio_ce.storage import project_schema
from tests.integration.test_current_recall_hooks import CURRENT, OLD, setup  # noqa: F401


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
def test_lost_project_schema_cannot_downgrade_a_managed_hook_to_plain_recall(setup, event):
    s = setup
    assert OLD in s.recall(event)
    s.install()
    protected = s.recall(event)
    assert OLD not in protected and CURRENT in protected
    with s.store.together():
        for sql in reversed(project_schema._DDL):
            _, kind, name, *_ = sql.split()
            s.store._connection.execute(f"DROP {kind} {name}")
    s.control.require_flag_cutover()
    assert not project_schema._installed(s.store._connection)
    assert s.recall(event) == ""
    # Reopening a second time cannot install DDL or erase the surviving evidence.
    assert s.recall(event) == ""
    s.control.require_flag_cutover()
    assert not project_schema._installed(s.store._connection)
