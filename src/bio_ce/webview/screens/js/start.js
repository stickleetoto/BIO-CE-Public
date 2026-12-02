// Copyright 2026 stickleetoto | Apache-2.0
// Before the screens: the first-run notice (nothing is created before it is accepted), a data file BIO CE refused to
// open (D-127, a full drive), and, once open, the first connection offer and the one-time migration question.
"use strict";

BIO.start = {
  page(title, ...children) {
    const root = BIO.clear(document.getElementById("view-start"));
    root.appendChild(BIO.el("section", { cls: "start" }, BIO.el("h1", { text: title }), ...children));
    BIO.show("start");
  },

  privacy() {
    this.page(BIO.t("start.privacy.title"),
      BIO.el("p", { cls: "start-body", text: BIO.t("start.privacy.body") }),
      BIO.el("div", { cls: "modal-actions" },
        BIO.button(BIO.t("start.privacy.accept"), async () => {
          const result = await BIO.call("acknowledge_privacy");
          if (result.ok) BIO.main.boot();
        }, "primary")));
  },

  problem(state, problem) {
    const kind = { refused: "refused", disk: "disk" }[state] || "failed";
    const files = (problem.files || []).map((file) => BIO.el("li", { cls: "path", text: file }));
    this.page(BIO.t("start." + kind + ".title"),
      BIO.el("p", { cls: "start-body", text: kind === "failed" ? (problem.detail || "") : BIO.t("start." + kind + ".body", { name: problem.name || "" }) }),
      files.length ? BIO.el("ul", { cls: "points" }, files) : null);
  },

  async firstSetup(hosts) {
    if (!hosts || !hosts.length) return;
    const values = await BIO.modal({ title: BIO.t("start.first.title"), message: BIO.t("start.first.message"),
      confirmText: BIO.t("start.first.connect"), cancelText: BIO.t("start.first.later"),
      fields: hosts.map((h) => ({ name: h.host, label: h.name, type: "checkbox", value: true })) });
    if (!values) return;
    BIO.main.go("connections");
    for (const h of hosts) {
      if (!values[h.host]) continue;
      BIO.connections.busy[h.host] = BIO.t("conn.connecting");
      await BIO.connections.load();
      const result = await BIO.call("connect", h.host);
      delete BIO.connections.busy[h.host];
      if (result.ok) BIO.toast(BIO.t("conn.connected", { name: h.name }), "success");
    }
    await BIO.connections.load();
  },

  async migration(counts, folder) {
    if (!counts) return;
    let target = folder;
    const folderLine = BIO.el("p", { cls: "muted small path", text: BIO.t("migration.folder", { folder: target }) });
    const body = BIO.el("div", {}, folderLine, BIO.button(BIO.t("migration.choose_folder"), async () => {
      const chosen = await BIO.call("choose_folder");
      if (chosen.ok && chosen.folder) { target = chosen.folder; folderLine.textContent = BIO.t("migration.folder", { folder: target }); }
    }, "link small"));
    let choice = null;
    const clear = BIO.button(BIO.t("migration.clear_all"), () => { choice = "clear_all"; document.querySelector(".modal-actions .primary").click(); }, "small");
    body.appendChild(clear);
    const ok = await BIO.modal({ title: BIO.t("migration.title"), message: BIO.t("migration.counts", counts),
      points: [BIO.t("migration.point_memories"), BIO.t("migration.point_not"), BIO.t("migration.point_file"), BIO.t("migration.point_undo")],
      body, confirmText: BIO.t("migration.to_memories"), cancelText: BIO.t("migration.later") });
    if (!ok) return;
    if (choice === "clear_all") {
      // rc2: "Clear all" asks once more, as the Tk dialog did (everything is still written to the file first).
      const sure = await BIO.modal({ title: BIO.t("migration.clear.title"), message: BIO.t("migration.clear.message", counts),
        points: [BIO.t("migration.point_file"), BIO.t("migration.point_undo")], confirmText: BIO.t("migration.clear_all"), danger: true });
      if (!sure) return;
    }
    const result = await BIO.call("migrate", choice || "to_memories", target);
    if (result.ok) {
      BIO.toast(BIO.t("migration.done", { made: result.made, skipped: result.skipped }), "success");
      await BIO.memories.load();
    }
  },
};
