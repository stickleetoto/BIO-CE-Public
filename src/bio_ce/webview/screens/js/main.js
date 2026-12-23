// Copyright 2026 stickleetoto | Apache-2.0
// Start-up, the three screens (Memories, Connections, Settings; no dashboard), the search box and the shortcuts.
"use strict";

BIO.show = function (view) {
  for (const name of ["memories", "connections", "settings", "start"]) {
    document.getElementById("view-" + name).hidden = name !== view;
  }
  document.getElementById("search-wrap").hidden = view !== "memories";
  document.getElementById("nav").hidden = view === "start";
  for (const button of document.querySelectorAll("#nav button")) {
    const on = button.dataset.view === view;
    button.classList.toggle("on", on);
    button.setAttribute("aria-current", on ? "page" : "false");
  }
};

BIO.main = {
  view: "memories",

  async go(view) {
    this.view = view;
    BIO.show(view);
    if (view === "memories") await BIO.memories.load();
    if (view === "connections") await BIO.connections.load();
    if (view === "settings") await BIO.settings.load();
  },

  async boot() {
    const words = await BIO.call("texts");
    if (!words.ok) return;
    BIO.texts = words.texts;
    BIO.lang = words.language;
    document.documentElement.lang = words.language;
    for (const node of document.querySelectorAll("[data-t]")) node.textContent = BIO.t(node.dataset.t);
    document.getElementById("search").placeholder = BIO.t("search.placeholder");
    BIO.mark(document.getElementById("mark"), words.mark, 22);
    const overview = await BIO.call("overview");
    if (!overview.ok) return;
    if (overview.state === "privacy") { BIO.start.privacy(); return; }
    if (overview.state !== "ready") { BIO.start.problem(overview.state, overview.problem || {}); return; }
    await this.go("memories");
    if (overview.problem && overview.problem.move_pending) BIO.toast(BIO.t("start.move.pending"), "error");
    await BIO.start.migration(overview.migration, overview.migration_folder);
    await BIO.start.firstSetup(overview.first_setup);
  },
};

document.addEventListener("DOMContentLoaded", () => {
  for (const button of document.querySelectorAll("#nav button")) button.addEventListener("click", () => BIO.main.go(button.dataset.view));
  document.getElementById("search").addEventListener("input", (event) => BIO.memories.search(event.target.value));
  document.addEventListener("keydown", (event) => {
    if (document.getElementById("modal-root").firstChild) return;
    if ((event.ctrlKey && event.key.toLowerCase() === "f") || (event.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName))) {
      event.preventDefault();
      if (BIO.main.view !== "memories") BIO.main.go("memories");
      document.getElementById("search").focus();
    }
    if (event.key === "Escape" && BIO.drawer.current) BIO.drawer.close();
    if (event.ctrlKey && ["1", "2", "3"].includes(event.key)) BIO.main.go(["memories", "connections", "settings"][Number(event.key) - 1]);
    if (event.key === "F5") { event.preventDefault(); BIO.drawer.close(); BIO.main.go(BIO.main.view); }
  });
});

// The native owner only requests a refresh. The page never receives a draft or decision.
window.addEventListener("bio-projects-changed", () => {
  BIO.drawer.close();
  BIO.clear(document.getElementById("list"));
  BIO.clear(document.getElementById("spaces"));
  if (BIO.main.view === "memories") return BIO.memories.load();
  BIO.memories.listRequest++;
  BIO.memories.spaceRequest++;
});

window.addEventListener("pywebviewready", () => BIO.main.boot());
