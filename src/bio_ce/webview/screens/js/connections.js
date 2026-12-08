// Copyright 2026 stickleetoto | Apache-2.0
// The Connections screen: every connection looks the same (no host ratings); refusals and brakes, update notices,
// mode, hooks, spaces and Personal, undo what it wrote, disconnect; then the recent AI activity.
"use strict";

BIO.connections = {
  busy: {},

  async load() {
    const root = BIO.clear(document.getElementById("view-connections"));
    root.appendChild(BIO.el("div", { cls: "page-head" },
      BIO.el("h1", { text: BIO.t("conn.title") }), BIO.el("span", { cls: "spacer" }),
      BIO.button(BIO.t("conn.pause_all"), () => this.pauseAll())));
    const grid = BIO.el("div", { cls: "cards" });
    root.appendChild(grid);
    const activity = BIO.el("section", { cls: "activity" });
    root.appendChild(activity);
    const [cards, rows, servers] = await Promise.all([BIO.call("connections"), BIO.call("activity"), BIO.call("servers")]);
    this.servers = servers.ok ? servers : null;
    if (this.servers && this.servers.total) {
      root.insertBefore(BIO.el("div", { cls: "notice info" },
        BIO.el("span", { text: BIO.t("conn.servers.summary", { count: this.servers.total, idle: this.servers.idle, hours: this.servers.idle_hours }) }),
        BIO.button(BIO.t("conn.servers.end"), () => this.endIdle(), "small")), grid);
    }
    if (cards.ok) for (const card of cards.cards) grid.appendChild(this.card(card));
    if (cards.ok) grid.appendChild(this.otherSection(cards.others || []));
    if (rows.ok) this.renderActivity(activity, rows.rows);
  },

  // v1.2 (owner 2026-12-07): "Other AI tool". BIO CE makes the connection and shows the settings to paste once; it
  // never writes the other tool's files (no hooks, no skill, no tool approvals, so no "update guidance").
  otherSection(others) {
    const node = BIO.el("section", { cls: "card host other-tools" });
    node.appendChild(BIO.el("div", { cls: "card-head" },
      BIO.el("h2", { text: BIO.t("conn.other.title") }), BIO.el("span", { cls: "spacer" }),
      BIO.button(BIO.t("conn.other.create"), () => this.createOther(), "primary small")));
    node.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("conn.other.intro") }));
    if (!others.length) node.appendChild(BIO.el("p", { cls: "muted", text: BIO.t("conn.other.none") }));
    for (const item of others) node.appendChild(this.otherCard(item));
    return node;
  },

  otherCard(item) {
    const node = BIO.el("div", { cls: "other-item" });
    node.appendChild(BIO.el("div", { cls: "card-head" },
      BIO.el("h3", { text: item.name }), BIO.el("span", { cls: "spacer" }),
      BIO.el("span", { cls: "chip " + (item.used ? "ok" : ""), text: BIO.t(item.used ? "conn.other.state.used" : "conn.other.state.unused") })));
    // Owner 2026-12-08 (B): the uninstaller blocked the token; the card stays and a new token makes it work again.
    if (item.token_blocked) {
      node.appendChild(BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("conn.other.warn.token_blocked") }),
        BIO.button(BIO.t("conn.other.reissue"), () => this.reissueOther(item), "small")));
    }
    if (item.other_client) {
      node.appendChild(BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("conn.other.warn.other_client", { client: item.other_client.name || "?" }) })));
    }
    if (item.install_moved) {
      node.appendChild(BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("conn.other.warn.install_moved") }),
        BIO.button(BIO.t("conn.other.reissue"), () => this.reissueOther(item), "small")));
    }
    if (item.brakes && item.brakes.length) {
      node.appendChild(BIO.el("div", { cls: "notice warn" },
        BIO.el("span", { text: BIO.t("conn.brake", { kinds: item.brakes.map((k) => BIO.t("conn.brake." + k)).join(", ") }) }),
        BIO.button(BIO.t("conn.brake.release"), () => this.releaseOther(item), "small")));
    }
    node.appendChild(BIO.el("div", { cls: "segmented", attrs: { role: "radiogroup" } }, ["read_only", "auto_memory", "paused"].map((mode) =>
      BIO.el("button", { cls: "seg" + (item.mode === mode ? " on" : ""), text: BIO.t("conn.mode." + mode),
        attrs: { type: "button", role: "radio", "aria-checked": item.mode === mode ? "true" : "false" },
        on: { click: () => this.setOtherMode(item, mode) } }))));
    const rows = BIO.el("dl", { cls: "kv" });
    const add = (label, value) => {
      rows.appendChild(BIO.el("dt", { text: label }));
      rows.appendChild(BIO.el("dd", {}, BIO.el("span", { text: value })));
    };
    if (item.first_client) {
      const client = [item.first_client.name, item.first_client.version].filter(Boolean).join(" ") || "?";
      add(BIO.t("conn.other.row.first"), BIO.t("conn.other.first", { client, when: BIO.when(item.first_client.at, true) }));
    }
    add(BIO.t("conn.row.refusals"), item.refusals ? BIO.t("conn.refusals.count", { count: item.refusals }) : BIO.t("conn.refusals.none"));
    if (this.servers) {
      const count = (this.servers.per_connection || {})[item.connection_id] || 0;
      add(BIO.t("conn.row.servers"), count ? BIO.t("conn.servers.count", { count }) : BIO.t("conn.servers.none"));
    }
    node.appendChild(rows);
    node.appendChild(BIO.el("div", { cls: "card-actions" },
      item.used ? BIO.button(BIO.t("conn.bulk"), () => BIO.bulk.open(item.connection_id, item.name), "small") : null,
      BIO.button(BIO.t("conn.other.rename"), () => this.renameOther(item), "link small"),
      BIO.button(BIO.t("conn.other.reissue"), () => this.reissueOther(item), "link small"),
      BIO.el("span", { cls: "spacer" }),
      item.used ? BIO.button(BIO.t("conn.disconnect"), () => this.disconnectOther(item), "link small")
        : BIO.button(BIO.t("conn.other.delete"), () => this.deleteOther(item), "link small")));
    return node;
  },

  // The settings to paste, with the token: shown once, then gone from the page.
  async showSnippets(name, snippets) {
    const block = (label, text) => {
      const area = BIO.el("textarea", { cls: "snippet", attrs: { readonly: true, rows: Math.min(12, text.split("\n").length + 1), spellcheck: "false" } });
      area.value = text;
      return BIO.el("div", { cls: "snippet-block" },
        BIO.el("div", { cls: "snippet-head" }, BIO.el("span", { text: label }), BIO.el("span", { cls: "spacer" }),
          BIO.button(BIO.t("conn.other.copy"), () => this.copy(text), "small")),
        area);
    };
    const body = BIO.el("div", { cls: "snippets" },
      BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("conn.other.snippet.secret") })),
      BIO.el("p", { cls: "muted small", text: BIO.t("conn.other.snippet.same_name") }),
      block(BIO.t("conn.other.snippet.json"), snippets.json),
      block(BIO.t("conn.other.snippet.toml"), snippets.toml),
      block(BIO.t("conn.other.snippet.command"), snippets.command_line),
      block(BIO.t("conn.other.snippet.env", { env: snippets.env_name }), snippets.env_name + "=" + snippets.env_value));
    await BIO.modal({ title: BIO.t("conn.other.snippet.title", { name }), body, confirmText: BIO.t("conn.other.snippet.close"), cancel: false });
  },

  async copy(text) {
    if ((await BIO.call("copy_text", text)).ok) BIO.toast(BIO.t("conn.other.copied"), "success");
  },

  async createOther() {
    const values = await BIO.modal({ title: BIO.t("conn.other.create.title"), confirmText: BIO.t("conn.other.create.confirm"),
      fields: [{ name: "name", label: BIO.t("conn.other.create.name"), type: "text", value: "", maxlength: 60 }],
      validate: (v) => (v.name.trim() ? "" : BIO.t("conn.other.create.name")) });
    if (!values) return;
    const result = await BIO.call("create_other_connection", values.name);
    if (!result.ok) return;
    await this.load();
    BIO.toast(BIO.t("conn.other.created", { name: result.name }), "success");
    await this.showSnippets(result.name, result.snippets);
  },

  async renameOther(item) {
    const values = await BIO.modal({ title: BIO.t("conn.other.rename.title"), confirmText: BIO.t("common.save"),
      fields: [{ name: "name", label: BIO.t("conn.other.rename.name"), type: "text", value: item.name, maxlength: 60 }],
      validate: (v) => (v.name.trim() ? "" : BIO.t("conn.other.rename.name")) });
    if (!values) return;
    if ((await BIO.call("rename_other_connection", item.connection_id, values.name)).ok) await this.load();
  },

  async setOtherMode(item, mode) {
    if (item.mode === mode) return;
    if (mode === "auto_memory") {
      const ok = await BIO.modal({ title: BIO.t("conn.mode.auto.title", { name: item.name }), message: BIO.t("conn.mode.auto.message", { name: item.name }), confirmText: BIO.t("conn.mode.auto_memory") });
      if (!ok) return;
    }
    if ((await BIO.call("set_other_mode", item.connection_id, mode)).ok) await this.load();
  },

  async reissueOther(item) {
    const ok = await BIO.modal({ title: BIO.t("conn.other.reissue.title", { name: item.name }), message: BIO.t("conn.other.reissue.message"),
      confirmText: BIO.t("conn.other.reissue"), danger: true });
    if (!ok) return;
    const result = await BIO.call("reissue_other_token", item.connection_id);
    if (!result.ok) return;
    await this.load();
    await this.showSnippets(result.name, result.snippets);
  },

  async disconnectOther(item) {
    const ok = await BIO.modal({ title: BIO.t("conn.other.disconnect.title", { name: item.name }), message: BIO.t("conn.other.disconnect.message"),
      confirmText: BIO.t("conn.disconnect"), danger: true });
    if (!ok) return;
    if ((await BIO.call("disconnect_other", item.connection_id)).ok) {
      BIO.toast(BIO.t("conn.other.disconnected", { name: item.name }), "success");
      await this.load();
    }
  },

  async deleteOther(item) {
    const ok = await BIO.modal({ title: BIO.t("conn.other.delete.title", { name: item.name }), message: BIO.t("conn.other.delete.message"),
      confirmText: BIO.t("conn.other.delete"), danger: true });
    if (!ok) return;
    if ((await BIO.call("delete_other_connection", item.connection_id)).ok) {
      BIO.toast(BIO.t("conn.other.deleted", { name: item.name }), "success");
      await this.load();
    }
  },

  async releaseOther(item) {
    if ((await BIO.call("release_other_brake", item.connection_id)).ok) { BIO.toast(BIO.t("conn.brake.released"), "success"); await this.load(); }
  },

  async endIdle() {
    const servers = await BIO.call("servers");
    if (!servers.ok) return;
    if (!servers.idle) { BIO.toast(BIO.t("conn.servers.none_idle", { hours: servers.idle_hours }), "info"); return; }
    const ok = await BIO.modal({ title: BIO.t("conn.servers.end.title", { count: servers.idle }),
      message: BIO.t("conn.servers.end.message", { hours: servers.idle_hours }), confirmText: BIO.t("conn.servers.end.confirm"), danger: true });
    if (!ok) return;
    const result = await BIO.call("end_idle_servers");
    if (result.ok) BIO.toast(BIO.t("conn.servers.ended", { count: result.ended }), "success");
    await this.load();
  },

  async saveZip() {
    const ok = await BIO.modal({ title: BIO.t("conn.zip.title"), message: BIO.t("conn.zip.message"), confirmText: BIO.t("conn.zip.confirm") });
    if (!ok) return;
    const result = await BIO.call("save_skill_zip", "claude_desktop");
    if (result.ok && !result.cancelled) BIO.toast(BIO.t("conn.zip.saved"), "success");
  },

  stateText(card) {
    if (!card.installed && !card.connected) return BIO.t("conn.state.not_installed");
    if (card.conflict) return BIO.t("conn.state.conflict");
    if (card.stale) return BIO.t("conn.state.stale");
    if (card.legacy) return BIO.t("conn.state.legacy");
    return BIO.t(card.connected ? "conn.state.connected" : "conn.state.not_connected");
  },

  card(card) {
    const node = BIO.el("section", { cls: "card host" });
    node.appendChild(BIO.el("div", { cls: "card-head" },
      BIO.el("h2", { text: card.name }), BIO.el("span", { cls: "spacer" }),
      BIO.el("span", { cls: "chip " + (card.connected ? "ok" : ""), text: this.stateText(card) })));
    if (this.busy[card.host]) { node.appendChild(BIO.el("p", { cls: "muted", text: this.busy[card.host] })); return node; }
    if (!card.connected) {
      if (card.installed && !card.conflict) node.appendChild(BIO.button(BIO.t(card.stale ? "conn.reconnect" : "conn.connect"), () => this.connect(card), "primary"));
      return node;
    }
    const modes = BIO.el("div", { cls: "segmented", attrs: { role: "radiogroup" } }, ["read_only", "auto_memory", "paused"].map((mode) =>
      BIO.el("button", { cls: "seg" + (card.mode === mode ? " on" : ""), text: BIO.t("conn.mode." + mode),
        attrs: { type: "button", role: "radio", "aria-checked": card.mode === mode ? "true" : "false" },
        on: { click: () => this.setMode(card, mode) } })));
    node.appendChild(modes);
    if (card.brakes && card.brakes.length) {
      node.appendChild(BIO.el("div", { cls: "notice warn" },
        BIO.el("span", { text: BIO.t("conn.brake", { kinds: card.brakes.map((k) => BIO.t("conn.brake." + k)).join(", ") }) }),
        BIO.button(BIO.t("conn.brake.release"), () => this.release(card), "small")));
    }
    // v1.2 H7 (owner 2026-12-08, E1): a client whose name does not fit this tool used the connection. Shown only.
    if (card.other_program) {
      node.appendChild(BIO.el("div", { cls: "notice warn" }, BIO.el("span", { text: BIO.t("conn.warn.other_program", { name: card.name, client: card.other_program.name || "?" }) })));
    }
    const notices = [];
    if (card.skill === "outdated") notices.push(BIO.t("conn.notice.outdated"));
    if (card.approvals_outdated) notices.push(BIO.t("conn.notice.approvals"));
    if (notices.length) {
      node.appendChild(BIO.el("div", { cls: "notice info" }, BIO.el("span", { text: notices.join(" · ") }),
        BIO.button(BIO.t("conn.update"), () => this.update(card, false), "small")));
    }
    if (card.code_mode === "missing") {
      node.appendChild(BIO.el("div", { cls: "notice info" }, BIO.el("span", { text: BIO.t("conn.notice.code_mode") }),
        BIO.button(BIO.t("conn.code_mode.apply"), () => this.codeMode(card), "small")));
    }
    const rows = BIO.el("dl", { cls: "kv" });
    const add = (label, value, action) => {
      rows.appendChild(BIO.el("dt", { text: label }));
      rows.appendChild(BIO.el("dd", {}, BIO.el("span", { text: value }), action || null));
    };
    add(BIO.t("conn.row.refusals"), card.refusals ? BIO.t("conn.refusals.count", { count: card.refusals }) : BIO.t("conn.refusals.none"));
    if (card.hooks === null) add(BIO.t("conn.row.hooks"), BIO.t("conn.hooks.none"));
    else add(BIO.t("conn.row.hooks"), BIO.t(card.hooks ? "conn.hooks.on" : "conn.hooks.off"),
      BIO.button(BIO.t(card.hooks ? "conn.hooks.turn_off" : "conn.hooks.turn_on"), () => this.hooks(card), "link small"));
    if (card.host !== "claude_desktop") {
      const skill = card.skill === "modified"
        ? BIO.button(BIO.t("conn.update.replace"), () => this.update(card, true), "link small") : null;
      add(BIO.t("conn.row.skill"), BIO.t("conn.skill." + (card.skill || "absent")), skill);
    } else {
      add(BIO.t("conn.row.skill"), "", BIO.button(BIO.t("conn.zip.save"), () => this.saveZip(), "link small"));
    }
    if (this.servers && card.connection_id) {
      const count = (this.servers.per_connection || {})[card.connection_id] || 0;
      add(BIO.t("conn.row.servers"), count ? BIO.t("conn.servers.count", { count }) : BIO.t("conn.servers.none"));
    }
    add(BIO.t("conn.row.spaces"), BIO.t(card.all_projects ? "conn.spaces.all" : "conn.spaces.general"),
      BIO.button(BIO.t("conn.spaces.toggle"), () => this.spaces(card), "link small"));
    if (card.personal && card.personal !== "off") {
      add(BIO.t("conn.row.personal"), BIO.t("conn.personal." + card.personal),
        BIO.button(BIO.t("conn.personal.change"), () => this.personal(card), "link small"));
    }
    if (card.hooks !== null) add(BIO.t("conn.row.recall"), card.missed ? BIO.t("conn.recall.missed", { count: card.missed }) : BIO.t("conn.recall.ok"));
    if (card.code_mode === "applied" || card.code_mode === "user_set") add(BIO.t("conn.row.code_mode"), BIO.t("conn.code_mode.on"));
    node.appendChild(rows);
    if (card.host === "claude_desktop") node.appendChild(BIO.el("p", { cls: "muted small", text: BIO.t("conn.desktop_restart") }));
    node.appendChild(BIO.el("div", { cls: "card-actions" },
      card.connection_id ? BIO.button(BIO.t("conn.bulk"), () => BIO.bulk.open(card.connection_id, card.name), "small") : null,
      BIO.el("span", { cls: "spacer" }),
      BIO.button(BIO.t("conn.disconnect"), () => this.disconnect(card), "link small")));
    return node;
  },

  async run(card, busyKey, call, success) {
    this.busy[card.host] = BIO.t(busyKey);
    await this.load();
    const result = await call();
    delete this.busy[card.host];
    if (result.ok && success) BIO.toast(success, "success");
    await this.load();
    return result;
  },

  async connect(card) {
    const ok = await BIO.modal({ title: BIO.t("conn.connect.title", { name: card.name }), message: BIO.t("conn.connect.message"), confirmText: BIO.t("conn.connect") });
    if (ok) await this.run(card, "conn.connecting", () => BIO.call("connect", card.host), BIO.t("conn.connected", { name: card.name }));
  },

  async disconnect(card) {
    const ok = await BIO.modal({ title: BIO.t("conn.disconnect.title", { name: card.name }), message: BIO.t("conn.disconnect.message", { name: card.name }), confirmText: BIO.t("conn.disconnect"), danger: true });
    if (!ok) return;
    const result = await this.run(card, "common.loading", () => BIO.call("disconnect", card.host), BIO.t("conn.disconnected", { name: card.name }));
    // D-157: files another program changed meanwhile (BIO CE took out only its own items there).
    if (result.ok && (result.changed || []).length) {
      await BIO.modal({ title: BIO.t("conn.disconnect.changed.title"), message: BIO.t("conn.disconnect.changed.message", { name: card.name }),
        points: result.changed, confirmText: BIO.t("common.ok"), cancel: false });
    }
  },

  async setMode(card, mode) {
    if (card.mode === mode) return;
    if (mode === "auto_memory") {
      const ok = await BIO.modal({ title: BIO.t("conn.mode.auto.title", { name: card.name }), message: BIO.t("conn.mode.auto.message", { name: card.name }), confirmText: BIO.t("conn.mode.auto_memory") });
      if (!ok) return;
    }
    if ((await BIO.call("set_mode", card.host, mode)).ok) await this.load();
  },

  async hooks(card) {
    if (!card.hooks) {
      const ok = await BIO.modal({ title: BIO.t("conn.hooks.title", { name: card.name }), message: BIO.t("conn.hooks.message"), confirmText: BIO.t("conn.hooks.turn_on") });
      if (!ok) return;
    }
    await this.run(card, "common.loading", () => BIO.call("set_hooks", card.host, !card.hooks), BIO.t("common.done"));
  },

  async update(card, replaceEdited) {
    const ok = await BIO.modal({ title: BIO.t("conn.update.title", { name: card.name }), message: BIO.t("conn.update.message"),
      confirmText: replaceEdited ? BIO.t("conn.update.replace") : BIO.t("conn.update"), danger: replaceEdited });
    if (ok) await this.run(card, "common.loading", () => BIO.call("update_guidance", card.host, replaceEdited), BIO.t("conn.updated", { name: card.name }));
  },

  async codeMode(card) {
    const ok = await BIO.modal({ title: BIO.t("conn.code_mode.title"), message: BIO.t("conn.code_mode.message"), confirmText: BIO.t("conn.code_mode.apply") });
    if (ok) await this.run(card, "common.loading", () => BIO.call("apply_code_mode"), BIO.t("common.done"));
  },

  async release(card) {
    if ((await BIO.call("release_brake", card.host)).ok) { BIO.toast(BIO.t("conn.brake.released"), "success"); await this.load(); }
  },

  async spaces(card) {
    if ((await BIO.call("set_all_projects", card.host, !card.all_projects)).ok) await this.load();
  },

  async personal(card) {
    const values = await BIO.modal({ title: BIO.t("conn.personal.title", { name: card.name }), confirmText: BIO.t("common.save"),
      fields: [{ name: "level", label: BIO.t("conn.row.personal"), type: "select", value: card.personal,
        options: ["none", "read", "write"].map((v) => ({ value: v, label: BIO.t("conn.personal." + v) })) },
        { name: "consent", label: BIO.t("conn.personal.consent", { name: card.name }), type: "checkbox", value: card.personal !== "none" }],
      validate: (v) => (v.level !== "none" && !v.consent ? BIO.t("conn.personal.consent", { name: card.name }) : "") });
    if (!values) return;
    if ((await BIO.call("set_personal_access", card.host, values.level)).ok) await this.load();
  },

  async pauseAll() {
    // rc2: asked first, as the Tk screen did.
    const ok = await BIO.modal({ title: BIO.t("conn.pause_all.title"), message: BIO.t("conn.pause_all.message"),
      confirmText: BIO.t("conn.pause_all"), danger: true });
    if (!ok) return;
    if ((await BIO.call("pause_all")).ok) { BIO.toast(BIO.t("conn.pause_all.done"), "success"); await this.load(); }
  },

  outcome(row) {
    const known = ["created", "updated", "retracted", "rejected", "moved", "duplicate", "denied", "rate_limited"];
    const key = row.outcome === "rate-limited" ? "rate_limited" : row.outcome;
    return BIO.t("conn.activity." + (known.includes(key) ? key : "other"));
  },

  renderActivity(root, rows) {
    root.appendChild(BIO.el("h2", { text: BIO.t("conn.activity") }));
    if (!rows.length) { root.appendChild(BIO.el("p", { cls: "muted", text: BIO.t("conn.activity.none") })); return; }
    const table = BIO.el("table", { cls: "table" });
    for (const row of rows) {
      table.appendChild(BIO.el("tr", {},
        BIO.el("td", { cls: "nowrap muted", text: BIO.when(row.at, true) }),
        BIO.el("td", { cls: "nowrap", text: row.host }),
        BIO.el("td", { cls: "nowrap" }, BIO.el("span", { cls: "chip " + (row.outcome === "rejected" ? "warn" : ""), text: this.outcome(row) })),
        BIO.el("td", { text: row.title })));
    }
    root.appendChild(table);
  },
};
