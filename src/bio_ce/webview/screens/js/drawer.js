// Copyright 2026 stickleetoto | Apache-2.0
// The drawer of one memory: versions, moves, authors, the wrong mark, going back to a version, moving it to another
// space, undoing what one tool wrote, and Forget completely (Windows asks once more: rule 4). A deleted memory shows
// Bring back and Forget completely.
"use strict";

BIO.drawer = {
  request: 0,
  current: null, // {row, deleted}
  tab: "versions",

  node() { return document.getElementById("drawer"); },

  close() {
    this.request++;
    this.current = null;
    const node = this.node();
    node.hidden = true;
    BIO.clear(node);
    document.querySelectorAll(".row.on").forEach((n) => n.classList.remove("on"));
    BIO.memories.selected = null;
  },

  async open(row, deleted) {
    this.current = { row, deleted };
    this.tab = "versions";
    await this.reload();
  },

  async reload() {
    if (!this.current) return;
    const ticket = ++this.request;
    const { row, deleted } = this.current;
    const node = BIO.clear(this.node());
    node.hidden = false;
    if (deleted) { this.renderDeleted(row); return; }
    const result = await BIO.call("memory", row.space_id, row.id);
    if (ticket !== this.request) return;
    if (!result.ok) { this.close(); return; }
    this.render(result);
  },

  header(spaceName) {
    return BIO.el("div", { cls: "drawer-head" },
      BIO.el("span", { cls: "chip", text: spaceName }), BIO.el("span", { cls: "spacer" }),
      BIO.button(BIO.t("drawer.close"), () => this.close(), "link small"));
  },

  render(data) {
    const m = data.memory;
    const root = BIO.clear(this.node());
    root.appendChild(this.header(m.space));
    root.appendChild(BIO.el("h2", { cls: "drawer-title", text: m.title }));
    root.appendChild(BIO.el("p", { cls: "muted small", text:
      BIO.t("drawer.first", { who: data.first.name, when: BIO.when(m.created_at) }) + " · " +
      (m.status === "flagged" ? BIO.t("row.flagged") : m.status === "suspended" ? BIO.t("row.suspended") :
        m.status === "superseded" ? BIO.t("row.superseded") :
        BIO.t("drawer.now", { who: data.now.name, number: m.number, when: BIO.when(m.changed_at) })) }));
    root.appendChild(BIO.el("div", { cls: "drawer-body", text: m.content }));
    if (data.flag.on) {
      root.appendChild(BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("drawer.flag.on") }),
        BIO.button(BIO.t("drawer.flag.clear"), () => this.clearFlag(m, data.flag.id), "small")));
    }
    // One row of actions; the move picker opens on demand (no stacked control rows).
    const actions = BIO.el("div", { cls: "drawer-actions" });
    if (!data.flag.on) actions.appendChild(BIO.button(BIO.t("drawer.flag"), () => this.flag(m), "small"));
    if (data.targets.length) actions.appendChild(BIO.button(BIO.t("drawer.move"), () => this.move(m, data.targets), "small"));
    if (data.bulk) actions.appendChild(BIO.button(BIO.t("drawer.bulk", { who: data.bulk.name }), () => BIO.bulk.open(data.bulk.connection_id, data.bulk.name), "small"));
    root.appendChild(actions);
    const tabs = BIO.el("div", { cls: "tabs", attrs: { role: "tablist" } },
      [["versions", BIO.t("drawer.versions") + " " + data.versions.length], ["moves", BIO.t("drawer.moves") + " " + data.moves.length]].map(([key, label]) =>
        BIO.el("button", { cls: "tab" + (this.tab === key ? " on" : ""), text: label, attrs: { type: "button", role: "tab", "aria-selected": this.tab === key ? "true" : "false" },
          on: { click: () => { this.tab = key; this.render(data); } } })));
    root.appendChild(tabs);
    const list = BIO.el("div", { cls: "drawer-list" });
    if (this.tab === "versions") {
      for (const version of data.versions) list.appendChild(this.versionNode(m, version));
    } else {
      if (!data.moves.length) list.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("common.never") }));
      for (const move of data.moves) list.appendChild(this.moveNode(move));
    }
    root.appendChild(list);
    root.appendChild(BIO.el("div", { cls: "danger-zone" },
      BIO.button(BIO.t("drawer.forget"), () => this.forget(m.space_id, m.id), "danger small"),
      BIO.el("span", { cls: "muted small", text: BIO.t("drawer.forget.note") })));
  },

  versionNode(m, version) {
    return BIO.el("div", { cls: "version" },
      BIO.el("div", { cls: "version-head" },
        BIO.el("b", { text: BIO.t("drawer.version", { number: version.number }) }),
        version.current ? BIO.el("span", { cls: "chip info", text: BIO.t("drawer.current") }) : null,
        BIO.el("span", { cls: "muted small", text: version.author + " · " + BIO.when(version.at, true) }),
        BIO.el("span", { cls: "spacer" }),
        version.latest && !version.current ? BIO.el("span", { cls: "chip info", text: BIO.t("drawer.latest") }) : null,
        version.status === "superseded" ? BIO.el("span", { cls: "chip info", text: BIO.t("row.superseded") }) : null,
        version.status === "flagged" ? BIO.el("span", { cls: "chip warn", text: BIO.t("row.flagged") }) : null,
        version.status === "suspended" ? BIO.el("span", { cls: "chip warn", text: BIO.t("row.suspended") }) : null,
        version.current || version.latest ? null : BIO.button(BIO.t("drawer.revert"), () => this.revert(m, version), "small")),
      BIO.el("div", { cls: "version-text", text: version.content }));
  },

  moveNode(move) {
    return BIO.el("div", { cls: "version" },
      BIO.el("div", { cls: "version-head" },
        BIO.el("b", { text: BIO.t("drawer.move.row", { source: move.source, target: move.target }) }),
        BIO.el("span", { cls: "muted small", text: BIO.t("drawer.move.by", { who: move.by, when: BIO.when(move.at, true) }) + " · " + BIO.t("drawer.move.not_version") }),
        BIO.el("span", { cls: "spacer" }),
        move.undone ? BIO.el("span", { cls: "chip", text: BIO.t("drawer.move.undone") })
          : move.undoes ? null : BIO.button(BIO.t("drawer.move.undo"), () => this.undoMove(move), "small")));
  },

  renderDeleted(row) {
    const root = BIO.clear(this.node());
    root.appendChild(this.header(row.space));
    root.appendChild(BIO.el("h2", { cls: "drawer-title", text: row.title }));
    root.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("row.deleted_at", { when: BIO.when(row.deleted_at, true) }) + " · " + row.author }));
    root.appendChild(BIO.el("div", { cls: "drawer-body", text: row.summary }));
    root.appendChild(BIO.el("p", { cls: "note", text: BIO.t("drawer.deleted_note") }));
    root.appendChild(BIO.el("div", { cls: "drawer-actions" }, BIO.button(BIO.t("drawer.restore"), () => this.restore(row), "primary small")));
    root.appendChild(BIO.el("div", { cls: "danger-zone" },
      BIO.button(BIO.t("drawer.forget"), () => this.forget(row.space_id, row.id), "danger small"),
      BIO.el("span", { cls: "muted small", text: BIO.t("drawer.forget.note") })));
  },

  async flag(m) {
    const ok = await BIO.modal({ title: BIO.t("drawer.flag.title"), message: BIO.t("drawer.flag.message"), confirmText: BIO.t("drawer.flag") });
    if (!ok) return;
    if ((await BIO.call("flag_wrong", m.space_id, m.id)).ok) await BIO.memories.refresh();
  },

  async clearFlag(m, flagId) {
    if ((await BIO.call("clear_flag", m.space_id, m.id, m.revision_id, flagId)).ok) await BIO.memories.refresh();
  },

  async revert(m, version) {
    const ok = await BIO.modal({ title: BIO.t("drawer.revert.title", { number: version.number }),
      message: BIO.t("drawer.revert.message"), confirmText: BIO.t("drawer.revert") });
    if (!ok) return;
    if ((await BIO.call("revert_to", m.space_id, m.id, m.revision_id, version.id)).ok) await BIO.memories.refresh();
  },

  async move(m, targets) {
    const values = await BIO.modal({ title: BIO.t("drawer.move"), confirmText: BIO.t("drawer.move.button"),
      fields: [{ name: "target", label: BIO.t("drawer.move.to"), type: "select", value: targets[0].id,
        options: targets.map((t) => ({ value: t.id, label: t.name })) }] });
    if (!values) return;
    const result = await BIO.call("move", m.space_id, m.id, values.target);
    if (!result.ok) return;
    const r = result.result;
    if (r.moved) {
      BIO.toast(BIO.t("drawer.move.done", { name: result.target }), "success");
      this.current.row = { ...this.current.row, space_id: values.target };
      BIO.memories.selected = { id: m.id, space_id: values.target };
    } else if (r.already) BIO.toast(BIO.t("drawer.move.same_text", { name: result.target }), "info");
    else if (r.refused.length) BIO.toast(BIO.t("drawer.move.marked"), "info");
    await BIO.memories.refresh();
  },

  async undoMove(move) {
    const result = await BIO.call("undo_move", move.id);
    if (!result.ok) return;
    if (result.result && result.result.status === "undone") {
      await BIO.memories.loadSpaces();
      await BIO.memories.loadList();
      this.close();
    } else BIO.toast(BIO.t("common.failed"), "error");
  },

  async restore(row) {
    if ((await BIO.call("restore", row.space_id, row.id)).ok) {
      BIO.toast(BIO.t("drawer.restore.done"), "success");
      this.close();
      await BIO.memories.load();
    }
  },

  async forget(spaceId, memoryId) {
    // Rule 4: the bridge shows Windows' own confirmation before anything is erased; this page only asks for it.
    const result = await BIO.call("forget", spaceId, memoryId);
    if (result.refused) { BIO.toast(BIO.t("drawer.forget.refused"), "info"); return; }
    if (!result.ok) return;
    BIO.toast(BIO.t(result.completed ? "drawer.forget.done" : "drawer.forget.pending", { title: result.title }), "success");
    this.close();
    await BIO.memories.load();
  },
};

// "Undo what one tool wrote" (LLM-only stage 2): a period, a preview, one confirmation, and earlier batches.
BIO.bulk = {
  async open(connectionId, name) {
    let period = "today";
    const body = BIO.el("div", { cls: "bulk" });
    const draw = async () => {
      const preview = await BIO.call("bulk_preview", connectionId, period);
      BIO.clear(body);
      const periods = BIO.el("div", { cls: "segmented" }, ["hour", "today", "week", "month"].map((key) =>
        BIO.el("button", { cls: "seg" + (key === period ? " on" : ""), text: BIO.t("bulk.period." + key), attrs: { type: "button" },
          on: { click: () => { period = key; draw(); } } })));
      body.appendChild(periods);
      if (!preview.ok) return;
      const anyMove = (preview.moves || []).some((m) => m.action === "undo");
      body.appendChild(BIO.el("p", { cls: "strong", text: preview.items.length ? BIO.t("bulk.will", { count: preview.items.length })
        : (anyMove ? BIO.t("bulk.will", { count: 0 }) : BIO.t("bulk.none", { who: name })) }));
      const list = BIO.el("ul", { cls: "bulk-list" }, preview.items.slice(0, 50).map((item) =>
        BIO.el("li", { text: item.title + " — " + BIO.t("bulk.action." + item.action) })));
      body.appendChild(list);
      if (preview.skipped.length) body.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("bulk.skipped", { count: preview.skipped.length }) }));
      // Owner 2026-11-30 (dev6): the moves in the period, and the spaces this tool made that would be left empty.
      const moves = (preview.moves || []).filter((m) => m.action === "undo");
      const movesSkipped = (preview.moves || []).length - moves.length;
      if (moves.length) {
        body.appendChild(BIO.el("p", { cls: "strong", text: BIO.t("bulk.moves", { count: moves.length }) }));
        body.appendChild(BIO.el("ul", { cls: "bulk-list" }, moves.slice(0, 50).map((m) =>
          BIO.el("li", { text: BIO.t("bulk.move.line", { title: m.title || "—", from: m.to, to: m.from }) }))));
      }
      if (movesSkipped) body.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("bulk.move.skipped", { count: movesSkipped }) }));
      if ((preview.archive || []).length) {
        body.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("bulk.archive", { names: preview.archive.map((s) => s.name).join(", ") }) }));
      }
      if (moves.length || (preview.archive || []).length) body.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("bulk.moves.note") }));
      if (preview.items.length || moves.length || (preview.archive || []).length) {
        body.appendChild(BIO.button(BIO.t("bulk.apply"), async () => {
          // rc2: a second confirmation with the counts, as the Tk dialog had (dialogs stack: this one closes alone).
          const sure = await BIO.modal({ title: BIO.t("bulk.confirm.title", { who: name }),
            message: BIO.t("bulk.confirm.message", { count: preview.items.length, moved: moves.length,
              archived: (preview.archive || []).length }), confirmText: BIO.t("bulk.apply"), danger: true });
          if (!sure) return;
          const done = await BIO.call("bulk_apply", preview.token);
          if (done.ok) {
            BIO.toast(BIO.t("bulk.done.all", { count: done.done, moved: done.moves_undone, archived: done.archived }), "success");
            await BIO.memories.refresh(); draw();
          }
        }, "primary"));
      }
      if (preview.batches.length) {
        body.appendChild(BIO.el("h3", { text: BIO.t("bulk.batches") }));
        for (const batch of preview.batches) {
          body.appendChild(BIO.el("div", { cls: "batch" },
            BIO.el("span", { text: BIO.when(batch.at, true) + " · " + batch.count }),
            batch.undone ? BIO.el("span", { cls: "chip", text: BIO.t("drawer.move.undone") })
              : BIO.button(BIO.t("bulk.undo"), async () => {
                const undone = await BIO.call("bulk_undo", batch.id);
                if (undone.ok) { await BIO.memories.refresh(); draw(); }
              }, "small")));
        }
      }
    };
    await draw();
    await BIO.modal({ title: BIO.t("bulk.title", { who: name }), message: BIO.t("bulk.intro", { who: name }), body, cancelText: BIO.t("common.close") });
  },
};
