// Copyright 2026 stickleetoto | Apache-2.0
// Shared helpers of the BIO CE screens. Rule 1 (BIO_CE_V05_MODEL.md §8): every text reaches the page through
// textContent or a text node; this code never assigns markup.
"use strict";

const BIO = (window.BIO = { texts: {}, lang: "ko", state: {} });

BIO.t = function (key, values) {
  let text = Object.prototype.hasOwnProperty.call(BIO.texts, key) ? BIO.texts[key] : key;
  if (values) {
    for (const name of Object.keys(values)) text = text.split("{" + name + "}").join(String(values[name]));
    text = BIO.particles(text);
  }
  return text;
};

// Korean particles after a name (1.0.0-rc1, the same rule as bio_ce.webview.texts.particles): the texts keep the
// two-way form ("이(가)") and the one that fits the name's last sound is picked here: "Codex가", "Claude 앱이",
// "일반으로". After anything else (a quote mark, a bracket) the two-way form stays.
BIO.particles = function (text) {
  const forms = { "이(가)": ["이", "가"], "을(를)": ["을", "를"], "은(는)": ["은", "는"], "과(와)": ["과", "와"],
    "와(과)": ["과", "와"], "(으)로": ["으로", "로"] };
  const digits = { "0": "other", "1": "rieul", "3": "other", "6": "other", "7": "rieul", "8": "rieul" };
  const final = (before) => {
    const ch = before.slice(-1);
    const code = ch.charCodeAt(0);
    if (code >= 0xac00 && code <= 0xd7a3) {
      const jong = (code - 0xac00) % 28;
      return jong === 0 ? "vowel" : (jong === 8 ? "rieul" : "other");
    }
    if (/[0-9]/.test(ch)) return digits[ch] || "vowel";
    const word = (before.match(/[A-Za-z]+$/) || [""])[0].toLowerCase();
    if (word.endsWith("ng") || /[mn]$/.test(word)) return "other";
    return word.endsWith("l") ? "rieul" : "vowel";
  };
  return text.replace(/([0-9A-Za-z가-힣])(이\(가\)|을\(를\)|은\(는\)|과\(와\)|와\(과\)|\(으\)로)/g,
    (whole, last, form, offset, all) => {
      const sound = final(all.slice(0, offset + last.length));
      const [consonant, vowel] = forms[form];
      if (form === "(으)로") return last + (sound === "vowel" || sound === "rieul" ? vowel : consonant);
      return last + (sound === "vowel" ? vowel : consonant);
    });
};

// el("div", {cls: "row", text: "…", title: "…", attrs: {…}, on: {click: fn}}, child, "text", …)
BIO.el = function (tag, props, ...children) {
  const node = document.createElement(tag);
  const p = props || {};
  if (p.cls) node.className = p.cls;
  if (p.text !== undefined && p.text !== null) node.textContent = String(p.text);
  if (p.title) node.title = String(p.title);
  if (p.attrs) for (const [name, value] of Object.entries(p.attrs)) {
    if (value === false || value === null || value === undefined) continue;
    node.setAttribute(name, value === true ? "" : String(value));
  }
  if (p.on) for (const [name, handler] of Object.entries(p.on)) node.addEventListener(name, handler);
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  return node;
};

BIO.clear = function (node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
};

BIO.button = function (label, onClick, cls) {
  return BIO.el("button", { cls: "btn " + (cls || ""), text: label, attrs: { type: "button" }, on: { click: onClick } });
};

// Calls a bridge method. A failure shows its message and returns the result (with ok: false).
// D-158 (owner 2026-12-04): after a navigation the screens block, pywebview empties window.pywebview.api for a moment
// and fills it again; a call then failed with "... is not a function". Wait for the function, up to five seconds;
// if it never comes, the call fails as before.
BIO.API_WAIT_MS = 5000;
BIO.api = async function (name) {
  const started = Date.now();
  for (;;) {
    const api = window.pywebview && window.pywebview.api;
    if (api && typeof api[name] === "function") return api;
    if (Date.now() - started >= BIO.API_WAIT_MS) return api || {};
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
};

BIO.call = async function (name, ...args) {
  let result;
  try {
    const api = await BIO.api(name);
    result = await api[name](...args);
  } catch (error) {
    result = { ok: false, error: String(error && error.message ? error.message : error) };
  }
  if (result && result.ok === false && !result.refused && !result.quiet) BIO.toast(BIO.t("toast.error", { message: result.error || "" }), "error");
  return result || { ok: false, error: "" };
};

BIO.when = function (iso, withTime) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  const locale = BIO.lang === "ko" ? "ko-KR" : "en-US";
  if (sameDay) return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  const options = { month: "short", day: "numeric" };
  if (date.getFullYear() !== now.getFullYear()) options.year = "numeric";
  if (withTime) { options.hour = "2-digit"; options.minute = "2-digit"; }
  return date.toLocaleDateString(locale, options);
};

BIO.toast = function (message, kind) {
  const root = document.getElementById("toast-root");
  const item = BIO.el("div", { cls: "toast " + (kind || "info"), text: message, attrs: { role: "status" } });
  root.appendChild(item);
  setTimeout(() => item.remove(), kind === "error" ? 9000 : 5000);
};

// A dialog inside the page. fields: [{name, label, type: "text"|"checkbox"|"select"|"textarea", value, options}].
// Resolves to the field values (or {} without fields) on confirm, null on cancel.
BIO.modal = function (spec) {
  return new Promise((resolve) => {
    const root = document.getElementById("modal-root");
    const inputs = {};
    // Dialogs stack (rc2): a confirmation opened from a dialog closes only itself and leaves the one under it.
    const close = (value) => { back.remove(); document.removeEventListener("keydown", onKey, true); resolve(value); };
    const confirm = () => {
      const values = {};
      for (const [name, input] of Object.entries(inputs)) values[name] = input.type === "checkbox" ? input.checked : input.value;
      if (spec.validate) {
        const problem = spec.validate(values);
        if (problem) { error.textContent = problem; return; }
      }
      close(values);
    };
    const onKey = (event) => {
      if (root.lastChild !== back) return;  // only the dialog on top answers keys
      if (event.key === "Escape") { event.stopPropagation(); close(null); }
      if (event.key === "Enter" && event.target.tagName !== "TEXTAREA" && event.target.tagName !== "BUTTON") { event.preventDefault(); confirm(); }
    };
    const fields = (spec.fields || []).map((field) => {
      let input;
      if (field.type === "checkbox") {
        input = BIO.el("input", { attrs: { type: "checkbox" } });
        input.checked = Boolean(field.value);
        inputs[field.name] = input;
        return BIO.el("label", { cls: "field check" }, input, BIO.el("span", { text: field.label }));
      }
      if (field.type === "select") {
        input = BIO.el("select");
        for (const option of field.options) {
          const node = BIO.el("option", { text: option.label, attrs: { value: option.value } });
          if (option.value === field.value) node.selected = true;
          input.appendChild(node);
        }
      } else if (field.type === "textarea") {
        input = BIO.el("textarea", { attrs: { rows: 3 } });
        input.value = field.value || "";
      } else {
        input = BIO.el("input", { attrs: { type: "text", maxlength: field.maxlength || 200 } });
        input.value = field.value || "";
      }
      inputs[field.name] = input;
      return BIO.el("label", { cls: "field" }, BIO.el("span", { text: field.label }), input);
    });
    const error = BIO.el("div", { cls: "modal-error", attrs: { role: "alert" } });
    const points = (spec.points || []).length ? BIO.el("ul", { cls: "points" }, spec.points.map((p) => BIO.el("li", { text: p }))) : null;
    const box = BIO.el("div", { cls: "modal", attrs: { role: "dialog", "aria-modal": "true" } },
      BIO.el("h2", { text: spec.title }),
      spec.message ? BIO.el("p", { cls: "modal-message", text: spec.message }) : null,
      points, spec.body || null, ...fields, error,
      BIO.el("div", { cls: "modal-actions" },
        spec.cancel === false ? null : BIO.button(spec.cancelText || BIO.t("common.cancel"), () => close(null)),
        spec.confirmText ? BIO.button(spec.confirmText, confirm, spec.danger ? "danger" : "primary") : null));
    const back = BIO.el("div", { cls: "modal-back" }, box);
    root.appendChild(back);
    document.addEventListener("keydown", onKey, true);
    const first = box.querySelector("input, select, textarea") || box.querySelector(".modal-actions .btn:last-child");
    if (first) first.focus();
  });
};

// The mark (bio_ce.brand): an SVG built element by element.
BIO.mark = function (container, mark, size) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("width", String(size || 22));
  svg.setAttribute("height", String(size || 22));
  svg.setAttribute("aria-hidden", "true");
  const [x0, y0, x1, y1] = mark.tile;
  const tile = document.createElementNS(ns, "rect");
  for (const [k, v] of [["x", x0], ["y", y0], ["width", x1 - x0], ["height", y1 - y0], ["rx", mark.radius], ["class", "mark-tile"]]) tile.setAttribute(k, String(v));
  svg.appendChild(tile);
  for (const [a, b, c, d] of mark.lines) {
    const line = document.createElementNS(ns, "rect");
    for (const [k, v] of [["x", a], ["y", b], ["width", c - a], ["height", d - b], ["class", "mark-line"]]) line.setAttribute(k, String(v));
    svg.appendChild(line);
  }
  BIO.clear(container).appendChild(svg);
};

// No page may open another window or leave the app's files (rule 2; the window also cancels such navigation).
window.open = function () { return null; };
document.addEventListener("click", (event) => {
  const link = event.target.closest && event.target.closest("a[href]");
  if (link) event.preventDefault();
}, true);
