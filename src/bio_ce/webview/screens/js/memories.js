// Copyright 2026 stickleetoto | Apache-2.0
// The Memories screen (owner 2026-11-30): spaces on the left (all spaces first, then always, projects, Personal; new,
// rename and archive right there), one-line memory rows in the middle, one search box above, sort and filter folded.
// The person writes no memory here: no add, no edit.
"use strict";

BIO.memories = {
  space: "all",
  view: "memories", // or "deleted"
  query: "",
  sort: "changed",
  flaggedOnly: false,
  canViewHistory: false,
  includeHistory: false,
  optionsOpen: false,
  spaces: [],
  totals: { total: 0, deleted: 0 },
  selected: null,
  searchTimer: null,
  spaceRequest: 0,
  listRequest: 0,

  async load() {
    this.listRequest++;
    if (await this.loadSpaces()) await this.loadList();
  },

  async loadSpaces() {
    const ticket = ++this.spaceRequest;
    const result = await BIO.call("spaces");
    if (ticket !== this.spaceRequest) return false;
    if (!result.ok) {
      this.listRequest++;
      this.spaces = [];
      BIO.clear(document.getElementById("spaces"));
      BIO.clear(document.getElementById("list"));
      BIO.drawer.close();
      return false;
    }
    this.spaces = result.spaces;
    this.canViewHistory = result.current_only === true;
    if (!this.canViewHistory) this.includeHistory = false;
    this.totals = { total: result.total, deleted: result.deleted };
    if (this.space !== "all" && !this.spaces.some((s) => s.id === this.space)) this.space = "all";
    this.renderSpaces();
    return true;
  },

  spaceRow(label, count, active, onClick, extra) {
    const row = BIO.el("div", { cls: "space-row" + (active ? " on" : "") },
      BIO.el("button", { cls: "space-name", attrs: { type: "button", "aria-current": active ? "true" : false }, on: { click: onClick } },
        BIO.el("span", { cls: "name", text: label }), BIO.el("span", { cls: "count", text: String(count) })),
      extra || null);
    return row;
  },

  renderSpaces() {
    const root = BIO.clear(document.getElementById("spaces"));
    root.appendChild(this.spaceRow(BIO.t("spaces.all"), this.totals.total,
      this.view === "memories" && this.space === "all", () => this.choose("all")));
    const groups = [["always", "spaces.group.always"], ["project", "spaces.group.project"], ["personal", "spaces.group.personal"]];
    const scroll = BIO.el("div", { cls: "space-scroll" });
    for (const [kind, label] of groups) {
      const members = this.spaces.filter((s) => s.kind === kind);
      if (!members.length) continue;
      scroll.appendChild(BIO.el("div", { cls: "space-group", text: BIO.t(label) }));
      for (const space of members) {
        const menu = space.general || space.personal ? null : BIO.el("button", {
          cls: "space-menu", text: "⋯", title: BIO.t("spaces.menu", { name: space.name }),
          attrs: { type: "button", "aria-label": BIO.t("spaces.menu", { name: space.name }) },
          on: { click: (event) => { event.stopPropagation(); this.openMenu(space, event.currentTarget); } } });
        scroll.appendChild(this.spaceRow(space.name, space.count, this.view === "memories" && this.space === space.id,
          () => this.choose(space.id), menu));
      }
    }
    root.appendChild(scroll);
    const bottom = BIO.el("div", { cls: "space-bottom" });
    bottom.appendChild(this.spaceRow(BIO.t("spaces.deleted"), this.totals.deleted, this.view === "deleted",
      () => this.showDeleted()));
    bottom.appendChild(BIO.button(BIO.t("spaces.new"), () => this.newSpace(), "link new-space"));
    root.appendChild(bottom);
  },

  openMenu(space, anchor) {
    document.querySelectorAll(".popup").forEach((p) => p.remove());
    const popup = BIO.el("div", { cls: "popup", attrs: { role: "menu" } },
      BIO.button(BIO.t("spaces.rename"), () => { popup.remove(); this.rename(space); }, "menu-item"),
      BIO.button(BIO.t("spaces.archive"), () => { popup.remove(); this.archive(space); }, "menu-item"));
    anchor.parentElement.appendChild(popup);
    setTimeout(() => document.addEventListener("click", function off() { popup.remove(); document.removeEventListener("click", off); }), 0);
  },

  async newSpace() {
    const values = await BIO.modal({
      title: BIO.t("spaces.new.title"), confirmText: BIO.t("spaces.new.create"),
      fields: [{ name: "name", label: BIO.t("spaces.new.name"), maxlength: 80 },
        { name: "description", label: BIO.t("spaces.new.description"), maxlength: 200 },
        { name: "always", label: BIO.t("spaces.new.always"), type: "checkbox", value: false }],
      validate: (v) => (v.name.trim() ? "" : BIO.t("spaces.failed_name")),
    });
    if (!values) return;
    const result = await BIO.call("create_space", values.name, values.description, values.always);
    if (result.ok) { this.space = result.space.id; this.view = "memories"; await this.load(); }
  },

  async rename(space) {
    const values = await BIO.modal({
      title: BIO.t("spaces.rename"), confirmText: BIO.t("common.save"),
      fields: [{ name: "name", label: BIO.t("spaces.new.name"), value: space.name, maxlength: 80 }],
      validate: (v) => (v.name.trim() ? "" : BIO.t("spaces.failed_name")),
    });
    if (!values) return;
    const result = await BIO.call("rename_space", space.id, values.name);
    if (result.ok) await this.loadSpaces();
  },

  async archive(space) {
    const ok = await BIO.modal({ title: BIO.t("spaces.archive.title", { name: space.name }),
      message: BIO.t("spaces.archive.message"), confirmText: BIO.t("spaces.archive") });
    if (!ok) return;
    const result = await BIO.call("archive_space", space.id);
    if (result.ok) { if (this.space === space.id) this.space = "all"; await this.load(); }
  },

  choose(spaceId) {
    this.space = spaceId;
    this.view = "memories";
    BIO.drawer.close();
    this.renderSpaces();
    this.loadList();
  },

  showDeleted() {
    this.view = "deleted";
    BIO.drawer.close();
    this.renderSpaces();
    this.loadList();
  },

  search(query) {
    clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => { this.query = query; this.loadList(); }, 200);
  },

  spaceLabel() {
    if (this.view === "deleted") return BIO.t("spaces.deleted");
    if (this.space === "all") return BIO.t("spaces.all");
    const space = this.spaces.find((s) => s.id === this.space);
    return space ? space.name : "";
  },

  async loadList() {
    const ticket = ++this.listRequest;
    const result = this.view === "deleted"
      ? await BIO.call("deleted", "all")
      : await BIO.call("memories", this.space, this.query, this.sort, this.flaggedOnly, this.includeHistory);
    if (ticket !== this.listRequest) return;
    if (!result.ok) {
      BIO.clear(document.getElementById("list"));
      BIO.drawer.close();
      return;
    }
    this.renderList(result);
  },

  renderOptions() {
    if (!this.optionsOpen || this.view === "deleted") return null;
    const sort = BIO.el("select", { attrs: { "aria-label": BIO.t("list.sort") }, on: { change: (e) => { this.sort = e.target.value; this.loadList(); } } },
      ["changed", "created"].map((key) => {
        const option = BIO.el("option", { text: BIO.t("list.sort." + key), attrs: { value: key } });
        option.selected = this.sort === key;
        return option;
      }));
    const flagged = BIO.el("input", { attrs: { type: "checkbox" }, on: { change: (e) => { this.flaggedOnly = e.target.checked; this.loadList(); } } });
    flagged.checked = this.flaggedOnly;
    const history = BIO.el("input", { attrs: { type: "checkbox" }, on: { change: (e) => {
      this.includeHistory = e.target.checked;
      this.loadList();
    } } });
    history.checked = this.includeHistory;
    return BIO.el("div", { cls: "list-options" },
      BIO.el("label", { cls: "inline" }, BIO.el("span", { text: BIO.t("list.sort") }), sort),
      BIO.el("label", { cls: "inline" }, flagged, BIO.el("span", { text: BIO.t("list.filter.flagged") })),
      this.canViewHistory ? BIO.el("label", { cls: "inline" }, history,
        BIO.el("span", { text: BIO.t("list.filter.history") })) : null);
  },

  renderList(result) {
    const root = BIO.clear(document.getElementById("list"));
    const space = this.spaces.find((s) => s.id === this.space);
    const head = BIO.el("div", { cls: "list-head" },
      BIO.el("h1", { text: this.spaceLabel() }),
      BIO.el("span", { cls: "muted", text: BIO.t("list.count", { count: result.total }) }),
      BIO.el("span", { cls: "spacer" }),
      this.view === "deleted" ? null : BIO.button(BIO.t("list.options") + (this.optionsOpen ? " ▴" : " ▾"),
        () => { this.optionsOpen = !this.optionsOpen; this.renderList(result); }, "link small"));
    root.appendChild(head);
    if (space && space.description && this.view === "memories") root.appendChild(BIO.el("p", { cls: "space-description", text: space.description }));
    const options = this.renderOptions();
    if (options) root.appendChild(options);
    if (this.view === "deleted") root.appendChild(BIO.el("p", { cls: "note", text: BIO.t("drawer.deleted_note") }));
    const rows = BIO.el("div", { cls: "rows", attrs: { role: "list" } });
    if (!result.rows.length) {
      rows.appendChild(BIO.el("p", { cls: "empty", text: this.query ? BIO.t("list.empty_search") : BIO.t("list.empty") }));
    }
    for (const row of result.rows) rows.appendChild(this.rowNode(row));
    root.appendChild(rows);
  },

  rowNode(row) {
    const deleted = this.view === "deleted";
    const meta = [];
    if (this.space === "all" || deleted) meta.push(row.space);
    meta.push(deleted ? BIO.t("row.deleted_at", { when: BIO.when(row.deleted_at) }) : BIO.when(row.changed_at));
    meta.push(row.author);
    const selected = this.selected && this.selected.id === row.id && this.selected.space_id === row.space_id;
    return BIO.el("button", {
      cls: "row" + (selected ? " on" : ""), attrs: { type: "button", role: "listitem" },
      on: { click: (event) => this.open(row, deleted, event.currentTarget) } },
      BIO.el("span", { cls: "row-title", text: row.title }),
      row.summary ? BIO.el("span", { cls: "row-summary", text: row.summary }) : null,
      BIO.el("span", { cls: "row-meta" }, BIO.el("span", { text: meta.join(" · ") }),
        row.status === "superseded" ? BIO.el("span", { cls: "chip info", text: BIO.t("row.superseded") }) : null,
        row.status === "suspended" ? BIO.el("span", { cls: "chip warn", text: BIO.t("row.suspended") }) : null,
        row.flagged ? BIO.el("span", { cls: "chip warn", text: BIO.t("row.flagged") }) : null));
  },

  open(row, deleted, node) {
    this.selected = { id: row.id, space_id: row.space_id };
    document.querySelectorAll(".row.on").forEach((n) => n.classList.remove("on"));
    if (node) node.classList.add("on");
    BIO.drawer.open(row, deleted);
  },

  async refresh() {
    await this.load();
    if (this.selected && BIO.drawer.current) await BIO.drawer.reload();
  },
};
