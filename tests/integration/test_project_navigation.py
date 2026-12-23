# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic native notifications and page logic. No real windows, desktop input or IPC."""

import shutil
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from bio_ce.storage.project_schema import ensure_schema
from bio_ce.webview import app as webapp, rules
from .test_desktop_projects import app  # noqa: F401 - synthetic menu, DB and controls
from .test_webview_projects import Signal


@pytest.mark.parametrize("action", ["enable", "relationships"])
def test_native_change_invalidates_the_page_without_passing_review_data(app, action):
    changes = []
    app.context._project_changed = lambda: changes.append("refresh")
    if action == "relationships":
        ensure_schema(app.store, initialize=True)
        with app.context.control.held_write():
            app.context.control.install_flag_cutover()
    app.context.state = "ready"
    app.runtime.tick()
    assert not changes
    if action == "enable":
        app.attached[action]()
        assert not changes
        app.confirm.return_value = True
    app.attached[action]()
    app.runtime.tick()
    assert changes == ["refresh"]
    app.runtime.close()
    app.attached[action]()
    assert changes == ["refresh"]


def test_owner_posts_a_fixed_event_and_ignores_late_callbacks_after_close(app, monkeypatch):
    scripts = []
    core = SimpleNamespace(ExecuteScriptAsync=scripts.append)
    app.window.browser = SimpleNamespace(webview=SimpleNamespace(CoreWebView2=core))
    app.window.FormClosing = Signal()

    class Timer:
        Tick = Signal()

        def Start(self):
            pass

        def Stop(self):
            pass

        def Dispose(self):
            pass

    monkeypatch.setitem(sys.modules, "System.Windows.Forms", SimpleNamespace(Timer=Timer))
    app.context.state = "ready"
    app.confirm.return_value = True
    active = set()
    webapp._project_pump(SimpleNamespace(native=app.window), app.context, active, Event())
    try:
        app.attached["enable"]()
        assert len(scripts) == 1
        assert "bio-projects-changed" in scripts[0]
        assert str(app.database) not in scripts[0] and "pywebview" not in scripts[0]
        late = app.context._project_changed
    finally:
        app.window.FormClosing.fire(None, None)
    late()
    assert len(scripts) == 1 and not active


_HARNESS = """
const assert = require("node:assert/strict");
const events = {};
const elements = {};
const make = () => ({
  children: [], hidden: false,
  get firstChild() { return this.children[0]; },
  appendChild(child) { this.children.push(child); return child; },
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
  setAttribute() {}, addEventListener() {},
});
globalThis.window = globalThis;
globalThis.addEventListener = (name, fn) => { (events[name] ||= []).push(fn); };
globalThis.document = {
  getElementById(id) { return elements[id] ||= make(); },
  createElement: make, querySelectorAll: () => [], addEventListener() {},
};
const text = node => [node.textContent || "", ...node.children.map(text)].join(" ");
const drain = () => new Promise(resolve => setImmediate(resolve));
const send = async () => {
  for (const fn of events["bio-projects-changed"] || []) await fn(new Event("bio-projects-changed"));
  await drain();
};
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required to exercise the page without a desktop")
@pytest.mark.parametrize("scenario", [
    "native-change", "late-list", "late-drawer", "suspended", "superseded", "failed-refresh",
])
def test_page_never_redisplays_a_stale_or_unlabelled_memory(tmp_path, scenario):
    folder = rules.SCREEN_FOLDER / "js"
    source = "\n".join((folder / name).read_text(encoding="utf-8")
                       for name in ("dom.js", "drawer.js", "memories.js", "main.js"))
    script = tmp_path / "project-navigation.js"
    script.write_text(_HARNESS + source + """
(async () => {
  const scenario = process.argv[2];
  const m = BIO.memories, d = BIO.drawer;
  const list = document.getElementById("list"), drawer = d.node();
  const old = {id:"previous", space_id:"general", title:"Former note", space:"General"};
  const current = {...old, id:"new", title:"New note"};
  const rows = row => ({ok:true, rows:[row], total:1});
  const detail = (row, status) => ({
    ok:true, memory:{...row, status, content:row.title}, first:{}, now:{}, flag:{on:false},
    versions:[{latest:true, status, current:status === "current"}], moves:[], targets:[],
  });
  BIO.when = () => "today";
  BIO.call = async name => {
    if (name === "spaces") return {ok:true, spaces:[], current_only:true, total:1, deleted:0};
    if (name === "memories") return rows(current);
    if (name === "memory") return detail(old, "superseded");
    throw Error("unexpected bridge call: " + name);
  };
  if (scenario === "native-change") {
    m.renderList(rows(old));
    m.selected = old;
    d.current = {row:old, deleted:false};
    d.render(detail(old, "current"));
    await send();
    assert.equal(m.canViewHistory, true);
    assert.match(text(list), /New note/);
    assert.doesNotMatch(text(list), /Former note/);
    assert.ok(drawer.hidden || !text(drawer).includes("Former note") || text(drawer).includes("row.superseded"));
  } else if (scenario === "late-list") {
    let finish;
    BIO.call = () => new Promise(resolve => { finish = resolve; });
    m.includeHistory = true;
    const first = m.loadList();
    const release = finish;
    BIO.call = async () => rows(current);
    m.includeHistory = false;
    await m.loadList();
    release(rows(old));
    await first;
    assert.match(text(list), /New note/);
    assert.doesNotMatch(text(list), /Former note/);
  } else if (scenario === "late-drawer") {
    let release;
    BIO.call = () => new Promise(resolve => { release = resolve; });
    const first = d.open(old, false);
    BIO.call = async () => detail(current, "current");
    await d.open(current, false);
    release(detail(old, "current"));
    await first;
    assert.match(text(drawer), /New note/);
    assert.doesNotMatch(text(drawer), /Former note/);
  } else if (scenario === "failed-refresh") {
    m.renderList(rows(old));
    BIO.call = async () => ({ok:false});
    await m.loadList();
    assert.doesNotMatch(text(list), /Former note/);
  } else {
    d.tab = "moves";
    d.render(detail(old, scenario));
    assert.ok(text(drawer).includes("row." + scenario));
    assert.doesNotMatch(text(drawer), /drawer.now/);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
""", encoding="utf-8")
    run = subprocess.run(["node", str(script), scenario], capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert run.returncode == 0, run.stderr
