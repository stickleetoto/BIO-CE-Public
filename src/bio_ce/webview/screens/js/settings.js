// Copyright 2026 stickleetoto | Apache-2.0
// Settings: space details (description, aliases, folder links, always-recall), Personal, backup and restore, import
// and export, the migration (with its undo), diagnostics, language, notices.
"use strict";

BIO.settings = {
  data: null,

  async load() {
    const result = await BIO.call("settings");
    if (!result.ok) return;
    this.data = result;
    this.render();
  },

  section(title, ...children) {
    return BIO.el("section", { cls: "card" }, BIO.el("h2", { text: title }), ...children);
  },

  render() {
    const d = this.data;
    const root = BIO.clear(document.getElementById("view-settings"));
    root.appendChild(BIO.el("div", { cls: "page-head" }, BIO.el("h1", { text: BIO.t("set.title") })));
    const columns = BIO.el("div", { cls: "settings" });
    const left = BIO.el("div", { cls: "column" });
    const right = BIO.el("div", { cls: "column" });
    left.appendChild(this.spacesSection(d));
    left.appendChild(this.personalSection(d));
    right.appendChild(this.backupSection(d));
    right.appendChild(this.dataSection());
    right.appendChild(this.migrationSection(d));
    right.appendChild(this.diagnosticsSection(d));
    right.appendChild(this.languageSection(d));
    columns.appendChild(left);
    columns.appendChild(right);
    root.appendChild(columns);
  },

  spacesSection(d) {
    const list = BIO.el("div", { cls: "space-details" });
    for (const space of d.spaces) list.appendChild(this.spaceCard(space));
    return this.section(BIO.t("set.spaces"), BIO.el("p", { cls: "muted small", text: BIO.t("set.spaces.note") }), list);
  },

  spaceCard(space) {
    const kind = BIO.el("span", { cls: "chip " + (space.kind === "always" ? "info" : ""), text: BIO.t("spaces.kind." + space.kind) });
    const folders = BIO.el("div", { cls: "folders" });
    if (!space.folders.length) folders.appendChild(BIO.el("span", { cls: "muted small", text: BIO.t("set.spaces.no_folder") }));
    for (const folder of space.folders) {
      folders.appendChild(BIO.el("span", { cls: "folder" }, BIO.el("span", { cls: "path", text: folder.label }),
        BIO.button(BIO.t("set.spaces.unlink"), async () => {
          if ((await BIO.call("unlink_folder", space.id, folder.key)).ok) this.load();
        }, "link small")));
    }
    return BIO.el("div", { cls: "space-card" },
      BIO.el("div", { cls: "space-card-head" }, BIO.el("b", { text: space.name }), kind, BIO.el("span", { cls: "spacer" }),
        BIO.button(BIO.t("common.edit"), () => this.editSpace(space), "small")),
      BIO.el("div", { cls: "small", text: space.description || "—" }),
      space.aliases.length ? BIO.el("div", { cls: "muted small", text: BIO.t("set.spaces.aliases") + ": " + space.aliases.join(", ") }) : null,
      BIO.el("div", { cls: "row-line" }, space.folders.length ? BIO.el("span", { cls: "muted small", text: BIO.t("set.spaces.folders") + ":" }) : null, folders,
        BIO.button(BIO.t("set.spaces.link"), async () => {
          if ((await BIO.call("link_folder", space.id)).ok) this.load();
        }, "link small")));
  },

  async editSpace(space) {
    const values = await BIO.modal({ title: space.name, confirmText: BIO.t("common.save"),
      fields: [{ name: "description", label: BIO.t("set.spaces.description"), value: space.description, maxlength: 200 },
        { name: "aliases", label: BIO.t("set.spaces.aliases"), value: space.aliases.join(", "), maxlength: 400 },
        { name: "always", label: BIO.t("set.spaces.always"), type: "checkbox", value: space.kind === "always" }] });
    if (!values) return;
    const aliases = values.aliases.split(",").map((a) => a.trim()).filter(Boolean);
    if ((await BIO.call("set_space_details", space.id, values.description, aliases, values.always)).ok) {
      BIO.toast(BIO.t("set.spaces.saved"), "success");
      this.load();
    }
  },

  personalSection(d) {
    return this.section(BIO.t("set.personal"),
      BIO.el("div", { cls: "row-line" },
        BIO.el("span", { text: BIO.t(d.personal_enabled ? "set.personal.on" : "set.personal.off") }), BIO.el("span", { cls: "spacer" }),
        BIO.button(BIO.t(d.personal_enabled ? "set.personal.turn_off" : "set.personal.turn_on"), async () => {
          // rc2: asked first, with what changes (the Tk card did).
          const key = d.personal_enabled ? "set.personal.off_confirm" : "set.personal.on_confirm";
          const ok = await BIO.modal({ title: BIO.t(key + ".title"), points: [BIO.t(key + ".point1"), BIO.t(key + ".point2")],
            confirmText: BIO.t(d.personal_enabled ? "set.personal.turn_off" : "set.personal.turn_on"), danger: d.personal_enabled });
          if (!ok) return;
          if ((await BIO.call("set_personal_enabled", !d.personal_enabled)).ok) { await this.load(); BIO.memories.loadSpaces(); }
        }, "small")));
  },

  backupSection(d) {
    const keep = BIO.el("select", { attrs: { "aria-label": BIO.t("set.backup.keep") }, on: { change: (e) => BIO.call("set_backup_keep", Number(e.target.value)) } },
      [3, 5, 10, 20, 50].concat([d.backup_keep]).filter((v, i, a) => a.indexOf(v) === i).sort((a, b) => a - b).map((n) => {
        const option = BIO.el("option", { text: BIO.t("set.backup.keep_value", { count: n }), attrs: { value: n } });
        option.selected = n === d.backup_keep;
        return option;
      }));
    return this.section(BIO.t("set.backup"), BIO.el("p", { cls: "muted small", text: BIO.t("set.backup.note") }),
      BIO.el("div", { cls: "row-line" },
        BIO.button(BIO.t("set.backup.create"), async () => {
          const r = await BIO.call("create_backup");
          if (r.ok && !r.cancelled) BIO.toast(BIO.t("set.backup.created", { path: r.path }), "success");
        }, "small"),
        BIO.button(BIO.t("set.backup.restore"), async () => {
          const ok = await BIO.modal({ title: BIO.t("set.backup.restore.title"), message: BIO.t("set.backup.restore.message"), confirmText: BIO.t("set.backup.restore"), danger: true });
          if (!ok) return;
          const r = await BIO.call("restore_backup");
          if (r.refused) { BIO.start.problem("refused", r.refused); return; }  // rc2: as the start screen explains it
          if (r.ok && !r.cancelled) { BIO.toast(BIO.t("set.backup.restored"), "success"); BIO.memories.load(); }
        }, "small")),
      BIO.el("label", { cls: "inline" }, BIO.el("span", { cls: "muted small", text: BIO.t("set.backup.keep") }), keep));
  },

  dataSection() {
    const history = BIO.el("div", { cls: "imports" });
    this.loadImports(history);
    return this.section(BIO.t("set.data"),
      BIO.el("div", { cls: "stack" },
        BIO.button(BIO.t("set.data.export"), () => this.exportMemories(), "link"),
        BIO.button(BIO.t("set.data.import"), () => BIO.importer.open(), "link"),
        BIO.button(BIO.t("set.data.copy"), () => this.copyContext(), "link")),
      history);
  },

  // rc2: the recent imports and "Undo import" (the release notes promise an import can be undone).
  async loadImports(container) {
    const result = await BIO.call("imports");
    BIO.clear(container);
    if (!result.ok || !result.rows.length) return;
    container.appendChild(BIO.el("h3", { cls: "small-head", text: BIO.t("set.imports") }));
    for (const row of result.rows.slice(0, 5)) {
      const line = BIO.el("div", { cls: "row-line" },
        BIO.el("span", { cls: "small", text: BIO.t("set.imports.row", { date: BIO.when(row.created_at, true),
          source: BIO.t("import.source." + (["chatgpt", "claude"].includes(row.source) ? row.source : "other")),
          count: row.memories }) }),
        BIO.el("span", { cls: "spacer" }));
      if (row.can_undo) line.appendChild(BIO.button(BIO.t("set.imports.undo"), () => this.undoImport(row, container), "link small"));
      else line.appendChild(BIO.el("span", { cls: "muted small", text: BIO.t("set.imports.undone") }));
      container.appendChild(line);
    }
  },

  async undoImport(row, container) {
    const ok = await BIO.modal({ title: BIO.t("set.imports.undo.title"), message: BIO.t("set.imports.undo.message", { count: row.memories }),
      points: [BIO.t("set.imports.undo.point_kept"), BIO.t("set.imports.undo.point_back")],
      confirmText: BIO.t("set.imports.undo"), danger: true });
    if (!ok) return;
    const result = await BIO.call("import_undo", row.batch_id);
    if (!result.ok) return;
    BIO.toast(BIO.t("set.imports.undo.done", { count: result.retracted, kept: result.kept }), "success");
    await BIO.memories.load();
    this.loadImports(container);
  },

  spaceOptions() {
    return BIO.memories.spaces.map((s) => ({ value: s.id, label: s.name, personal: s.personal }));
  },

  async exportMemories() {
    // rc2: the person chooses the spaces; Personal can be chosen but starts unchecked (the Tk export dialog did so).
    const spaces = this.spaceOptions();
    const values = await BIO.modal({ title: BIO.t("export.title"), confirmText: BIO.t("export.save"),
      message: spaces.some((s) => s.personal) ? BIO.t("export.personal_warning") : "",
      fields: spaces.map((s) => ({ name: "space:" + s.value, label: s.label, type: "checkbox", value: !s.personal })),
      validate: (v) => (spaces.some((s) => v["space:" + s.value]) ? "" : BIO.t("export.none")) });
    if (!values) return;
    const r = await BIO.call("export_memories", spaces.filter((s) => values["space:" + s.value]).map((s) => s.value));
    if (r.ok && !r.cancelled) BIO.toast(BIO.t("set.data.exported", { path: r.path }), "success");
  },

  async copyContext() {
    const spaces = this.spaceOptions();
    const values = await BIO.modal({ title: BIO.t("copy.title"), confirmText: BIO.t("copy.copy"),
      message: spaces.some((s) => s.personal) ? BIO.t("copy.personal_warning") : "",
      fields: spaces.map((s) => ({ name: "space:" + s.value, label: s.label, type: "checkbox", value: !s.personal }))
        .concat([{ name: "short", label: BIO.t("copy.short"), type: "checkbox", value: false }]) });
    if (!values) return;
    const chosen = spaces.filter((s) => values["space:" + s.value]).map((s) => s.value);
    const r = await BIO.call("copy_context", chosen, values.short);
    if (r.ok) BIO.toast(BIO.t("set.data.copied"), "success");
  },

  migrationSection(d) {
    const m = d.migration;
    const children = [];
    if (!m) children.push(BIO.el("p", { cls: "muted small", text: BIO.t("set.migration.none") }));
    else {
      children.push(BIO.el("p", { cls: "small", text: BIO.t("set.migration.state", { when: BIO.when(m.at, true), choice: BIO.t("set.migration.choice." + m.choice), made: m.made }) }));
      if (m.file) children.push(BIO.el("p", { cls: "muted small path", text: BIO.t("set.migration.file", { path: m.file }) }));
      if (m.undone_at) children.push(BIO.el("p", { cls: "muted small", text: BIO.t("drawer.move.undone") + " · " + BIO.when(m.undone_at, true) }));
      else if (m.choice === "to_memories" && m.made > 0) {
        children.push(BIO.button(BIO.t("set.migration.undo"), async () => {
          const ok = await BIO.modal({ title: BIO.t("set.migration.undo.title"), message: BIO.t("set.migration.undo.message"), confirmText: BIO.t("set.migration.undo") });
          if (!ok) return;
          const r = await BIO.call("undo_migration");
          if (r.ok) { BIO.toast(BIO.t("set.migration.undone", { undone: r.undone, skipped: r.skipped }), "success"); this.load(); }
        }, "small"));
      } else children.push(BIO.el("p", { cls: "muted small", text: BIO.t("set.migration.nothing") }));
    }
    return this.section(BIO.t("set.migration"), ...children);
  },

  diagnosticsSection(d) {
    const g = d.diagnostics;
    const kv = BIO.el("dl", { cls: "kv" });
    for (const [label, value, cls] of [["set.diag.app", g.app], ["set.diag.webview", g.webview], ["set.diag.sqlite", g.sqlite], ["set.diag.data", g.data, "path"]]) {
      kv.appendChild(BIO.el("dt", { text: BIO.t(label) }));
      kv.appendChild(BIO.el("dd", { cls: cls || "", text: value || "—" }));
    }
    const rows = [["Claude Code", "set.diag.yes", "set.diag.folder", ""], ["Codex", "set.diag.yes", "set.diag.folder", "set.diag.codex_extra"],
      [BIO.lang === "ko" ? "Claude 앱" : "Claude app", "set.diag.no", "set.diag.zip", "set.diag.desktop_extra"]];
    const table = BIO.el("table", { cls: "table" },
      BIO.el("tr", {}, ["set.diag.tool", "set.diag.hooks", "set.diag.skill_kind", "set.diag.extra"].map((k) => BIO.el("th", { text: BIO.t(k) }))),
      rows.map(([tool, hooks, skill, extra]) => BIO.el("tr", {}, BIO.el("td", { text: tool }), BIO.el("td", { text: BIO.t(hooks) }),
        BIO.el("td", { text: BIO.t(skill) }), BIO.el("td", { text: extra ? BIO.t(extra) : "—" }))));
    return this.section(BIO.t("set.diag"), kv, BIO.el("h3", { text: BIO.t("set.diag.tools") }), table,
      BIO.button(BIO.t("set.licenses.open"), () => BIO.call("open_notices"), "link small"));
  },

  languageSection(d) {
    const select = BIO.el("select", { attrs: { "aria-label": BIO.t("set.language") }, on: { change: async (e) => {
      if ((await BIO.call("set_language", e.target.value)).ok) window.location.reload();
    } } }, [["auto", "Windows"], ["ko", "한국어"], ["en", "English"]].map(([value, label]) => {
      const option = BIO.el("option", { text: label, attrs: { value } });
      option.selected = value === d.language;
      return option;
    }));
    return this.section(BIO.t("set.language"), select, BIO.el("p", { cls: "muted small", text: BIO.t("set.language.note") }));
  },
};

// Import from another AI: source, space, file → preview → import.
BIO.importer = {
  async open() {
    const spaces = BIO.settings.spaceOptions();
    const values = await BIO.modal({ title: BIO.t("import.title"), confirmText: BIO.t("import.file"),
      fields: [{ name: "source", label: BIO.t("import.source"), type: "select", value: "chatgpt",
        options: ["chatgpt", "claude", "other"].map((v) => ({ value: v, label: BIO.t("import.source." + v) })) },
        { name: "space", label: BIO.t("import.into"), type: "select", value: spaces[0] ? spaces[0].value : "general", options: spaces }] });
    if (!values) return;
    const preview = await BIO.call("import_preview", values.source, values.space);
    if (!preview.ok || preview.cancelled) return;
    if (!preview.items.length) { BIO.toast(BIO.t("import.empty"), "info"); return; }
    const counts = preview.counts;
    const skipped = Object.entries(counts).filter(([k]) => k !== "new" && k !== "exists").reduce((a, [, v]) => a + v, 0);
    const list = BIO.el("ul", { cls: "bulk-list" }, preview.items.map((item) => BIO.el("li", {},
      BIO.el("span", { cls: "chip " + (item.state === "new" ? "ok" : ""), text: BIO.t("import.state." + (["new", "exists"].includes(item.state) ? item.state : "skipped")) }),
      item.sensitive ? BIO.el("span", { cls: "chip warn", text: BIO.t("import.state.sensitive") }) : null,
      BIO.el("span", { text: " " + item.content }))));
    const ok = await BIO.modal({ title: BIO.t("import.title") + " · " + preview.file,
      message: BIO.t("import.preview", { new: counts.new || 0, exists: counts.exists || 0, skipped }), body: list,
      points: preview.replaced ? [BIO.t("import.replaced", { count: preview.replaced })] : undefined,
      confirmText: preview.ready ? BIO.t("import.commit") : null });
    if (!ok || !preview.ready) return;
    const done = await BIO.call("import_commit", preview.token);
    if (done.ok) { BIO.toast(BIO.t("import.done", { count: done.count }), "success"); BIO.memories.load(); }
  },
};
