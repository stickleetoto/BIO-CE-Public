# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The hosted job cannot declare ordinary IPC coverage."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests import windows_ci as ci


def test_process_classification_requires_a_known_session_and_integrity():
    assert ci.classify(0, 0x2000, 3, True) is False
    assert ci.classify(1, 0x3000, 1, True) is True
    assert ci.classify(1, 0x3000, 0, False) is True
    for evidence in [(0, 0x2000, 0, True), (0, 0x2000, 1, False), (1, 0x2000, 1, True),
                     (0, 0x3000, 1, True), (1, 0x4000, 1, True), (2, 0x3000, 1, True)]:
        with pytest.raises(pytest.UsageError):
            ci.classify(*evidence)


def test_partition_keeps_offline_and_runtime_checks_in_both_lanes():
    nodes = [SimpleNamespace(nodeid=n) for n in sorted(ci.NORMAL | ci.SHARED)]
    extra = SimpleNamespace(nodeid="tests/integration/test_something_else.py::test_unrelated")
    common, normal = ci.partition(nodes + [extra])
    assert len(normal) == 20 and len(common) == 4
    assert extra in common
    assert set(n.nodeid for n in normal).isdisjoint(ci.SHARED)
    assert sum(n.nodeid.endswith("[offline]") for n in common) == 1
    assert {n.nodeid for n in common + normal} == {n.nodeid for n in nodes + [extra]}
    for bad in (nodes[1:], nodes + nodes[:1], nodes + [SimpleNamespace(nodeid=nodes[0].nodeid + "_extra")]):
        with pytest.raises(pytest.UsageError):
            ci.partition(bad)


def test_unknown_privilege_cannot_route_tests(monkeypatch):
    def broken():
        raise OSError("unavailable")
    monkeypatch.setattr(ci, "elevated", broken)
    with pytest.raises(OSError):
        ci.mode()


def test_ordinary_keeps_the_whole_collection(monkeypatch):
    monkeypatch.setattr(ci, "elevated", lambda: False)
    assert ci.mode() == "ordinary"
    items = [SimpleNamespace(nodeid=n) for n in sorted(ci.NORMAL | ci.SHARED | ci.PROBES)]
    start = items.copy()
    config = Mock()
    ci.pytest_collection_modifyitems(config, items)
    config.pluginmanager.register.assert_called_once()
    config.hook.pytest_deselected.assert_not_called()
    assert items == start


def test_elevated_keeps_every_other_case_and_requires_both_boundary_probes(monkeypatch):
    monkeypatch.setattr(ci, "mode", lambda: "elevated")
    items = [SimpleNamespace(nodeid=n, get_closest_marker=lambda name: None)
             for n in sorted(ci.NORMAL | ci.SHARED | ci.PROBES | {"unrelated"})]
    config = Mock()
    ci.pytest_collection_modifyitems(config, items)
    assert {item.nodeid for item in items} == ci.SHARED | ci.PROBES | {"unrelated"}
    routed = config.hook.pytest_deselected.call_args.kwargs["items"]
    assert {item.nodeid for item in routed} == ci.NORMAL and len(routed) == 20
    results = config.pluginmanager.register.call_args.args[0]
    session = SimpleNamespace(exitstatus=0)
    results.pytest_sessionfinish(session, 0)
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    for item in items:
        for phase in ("setup", "call", "teardown"):
            results.pytest_runtest_logreport(SimpleNamespace(nodeid=item.nodeid, when=phase, passed=True))
    session.exitstatus = 0
    results.pytest_sessionfinish(session, 0)
    assert session.exitstatus == 0


def test_data_safety_marker_prevents_transfer(monkeypatch):
    monkeypatch.setattr(ci, "mode", lambda: "elevated")
    items = [SimpleNamespace(nodeid=n, get_closest_marker=lambda name: True)
             for n in sorted(ci.NORMAL | ci.SHARED | ci.PROBES)]
    with pytest.raises(pytest.UsageError):
        ci.pytest_collection_modifyitems(Mock(), items)
    assert len(items) == 25


def test_incomplete_boundary_checks_never_qualify():
    for lane, required in (("elevated", ci.SHARED | ci.PROBES),
                           ("ordinary", ci.NORMAL | ci.SHARED | ci.PROBES)):
        reports = list(required)
        assert ci.complete(lane, reports)
        assert not ci.complete(lane, reports[:-1])
        assert not ci.complete(lane, reports + reports[:1])
    assert not ci.complete("unknown", list(ci.SHARED | ci.PROBES))


def test_elevated_split_requires_the_actual_hosted_checkout(monkeypatch):
    monkeypatch.setattr(ci, "elevated", lambda: True)
    monkeypatch.setattr(ci, "checkout", lambda: ("a" * 40, "b" * 40))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    with pytest.raises(pytest.UsageError):
        ci.mode()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ci.mode() == "elevated"
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    with pytest.raises(pytest.UsageError):
        ci.mode()


@pytest.mark.parametrize("bad", ["missing", "extra", "skipped", "xpass", "teardown"])
def test_incomplete_or_retried_phase_is_not_ipc_evidence(bad):
    session = SimpleNamespace(exitstatus=0)
    results = ci._Results("ordinary")
    for node in sorted(ci.NORMAL | ci.SHARED | ci.PROBES):
        for phase in ("setup", "call", "teardown"):
            report = SimpleNamespace(nodeid=node, when=phase, passed=True)
            if node == min(ci.NORMAL):
                if phase == "call":
                    if bad == "missing":
                        continue
                    if bad == "extra":
                        results.pytest_runtest_logreport(report)
                    if bad == "skipped":
                        report.passed = False
                    if bad == "xpass":
                        report.wasxfail = "unexpected success"
                if phase == "teardown" and bad == "teardown":
                    report.passed = False
            results.pytest_runtest_logreport(report)
    results.pytest_sessionfinish(session, 0)
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_collection_cannot_omit_or_duplicate_a_privilege_probe(monkeypatch):
    monkeypatch.setattr(ci, "mode", lambda: "elevated")
    nodes = [SimpleNamespace(nodeid=n, get_closest_marker=lambda name: None)
             for n in sorted(ci.NORMAL | ci.SHARED | ci.PROBES)]
    one = next(n for n in nodes if n.nodeid in ci.PROBES)
    for invalid in (nodes + [one], [n for n in nodes if n is not one]):
        with pytest.raises(pytest.UsageError):
            ci.pytest_collection_modifyitems(Mock(), invalid)
