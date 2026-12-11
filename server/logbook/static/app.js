/* Agent Logbook web UI – plain JavaScript, no build step. */
"use strict";

// ---------- Helpers ----------
const $ = (sel, el = document) => el.querySelector(sel);
const LS = window.localStorage;
let LANG = LS.getItem("lang") || ((navigator.language || "en").toLowerCase().startsWith("de") ? "de" : "en");

function t(key, vars = {}) {
  const s = (I18N[LANG] && I18N[LANG][key]) || I18N.en[key] || key;
  return s.replace(/\{(\w+)\}/g, (_, k) => (k in vars ? vars[k] : ""));
}

/** Build an element: h("div", {class: "x", onclick: fn}, "text", child) */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style") for (const [sk, sv] of Object.entries(v)) { if (sk.startsWith("--")) el.style.setProperty(sk, sv); else el.style[sk] = sv; }
    else if (k === "html") el.innerHTML = v;   // only for strings built by esc()/md()
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) el.append(c.nodeType ? c : String(c));
  return el;
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtTokens(n) {
  n = Number(n || 0);
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(n >= 1e4 ? 0 : 1).replace(/\.0$/, "") + "k";
  return String(n);
}

function ago(iso) {
  if (!iso) return "";
  const rtf = new Intl.RelativeTimeFormat(LANG, { numeric: "auto" });
  const s = (new Date(iso) - Date.now()) / 1000;
  const units = [["year", 31536000], ["month", 2592000], ["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [u, sec] of units) if (Math.abs(s) >= sec) return rtf.format(Math.round(s / sec), u);
  return rtf.format(0, "minute");
}
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString(LANG, { dateStyle: "medium", timeStyle: "short" }) : "–");
const fmtTime = (iso) => {
  if (!iso) return "";
  const d = new Date(iso), today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit" })
               : d.toLocaleString(LANG, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
};

const AGENTS = {
  claude_code: { label: "Claude Code", color: "var(--c-claude)" },
  codex: { label: "Codex", color: "var(--c-codex)" },
  opencode: { label: "OpenCode", color: "var(--c-opencode)" },
};
const agentLabel = (a) => (AGENTS[a] ? AGENTS[a].label : a);

/** "claude-opus-4-5-20251101" → "Opus 4.5"; other names are shortened a little. */
function modelLabel(m) {
  if (!m) return "";
  const one = m.replace(/\[1m\]$/, "");
  let x = one.match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/);
  if (x) return cap(x[1]) + " " + x[2] + (x[3] ? "." + x[3] : "") + (m.endsWith("[1m]") ? " 1M" : "");
  x = one.match(/^claude-(\d+)(?:-(\d))?-([a-z]+)/);
  if (x) return cap(x[3]) + " " + x[1] + (x[2] ? "." + x[2] : "");
  return one.replace(/-\d{8}$/, "");
}
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

/** The model that matters most for a session: the largest Claude tier, else the first one. */
function mainModel(models) {
  if (!models || !models.length) return "";
  const rank = (m) => (/opus|fable/.test(m) ? 3 : /sonnet/.test(m) ? 2 : /haiku/.test(m) ? 1 : 0);
  return [...models].sort((a, b) => rank(b) - rank(a))[0];
}

function ctxClass(p) { return p >= 0.85 ? "bad" : p >= 0.6 ? "warn" : ""; }

function toast(msg, bad = false) {
  const el = h("div", { class: "toast" + (bad ? " bad" : "") }, msg);
  $("#toasts").append(el);
  setTimeout(() => el.remove(), 3200);
}

// VS Code: the Claude Code extension opens a session with vscode://anthropic.claude-code/open?session=<id>,
// but only if the session's folder is open. So step 1 opens the folder, step 2 (a second click, because
// browsers allow an app link only right after a click) opens the session.
function vscodeFolderUrl(cwd) {
  const path = cwd.replace(/\\/g, "/");
  return "vscode://file" + (path.startsWith("/") ? "" : "/") + encodeURI(path);
}

function vscodeButton(s) {
  const btn = h("button", { class: "btn btn--small btn--primary", title: t("vscode_tip", { m: s.machine || "" }) });
  let timer = null;
  const reset = () => { btn.textContent = "◧ " + t("vscode_open"); btn.dataset.step = "1"; };
  reset();
  btn.addEventListener("click", () => {
    if (btn.dataset.step === "1") {
      location.href = vscodeFolderUrl(s.cwd);
      btn.textContent = "② " + t("vscode_session");
      btn.dataset.step = "2";
      toast(t("vscode_step2"));
      clearTimeout(timer);
      timer = setTimeout(reset, 60000);
    } else {
      location.href = "vscode://anthropic.claude-code/open?session=" + encodeURIComponent(s.external_id);
      clearTimeout(timer);
      reset();
    }
  });
  return btn;
}

// The Claude desktop app has no documented link to one session (and claude:// links start a new session),
// so only copy the title; the user pastes it into the app's search.
async function findInApp(s) {
  await copyText(s.title || "", t("find_in_app_copied"));
}

async function copyText(text, msg) {
  try { await navigator.clipboard.writeText(text); toast(msg || t("copied")); }
  catch { window.prompt("", text); }
}

// ---------- API ----------
async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  const r = await fetch(path, init);
  if (r.status === 401 && !opts.allow401) { showLogin(); toast(t("session_expired")); throw new Error("401"); }
  if (r.status === 204) return null;
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (!r.ok) {
    const detail = data && data.detail;
    const msg = typeof detail === "string" ? detail : t("error");
    if (!opts.quiet) toast(msg, true);
    const e = new Error(msg); e.status = r.status; throw e;
  }
  return data;
}

// ---------- State ----------
const S = {
  me: null, folders: [], byId: new Map(), inboxCount: 0, trashCount: 0, total: 0,
  route: {}, sessions: [], selected: new Set(), session: null,
  msgFirst: null, msgLast: null, moreBefore: false, moreAfter: false, listKey: "", detailKey: "",
  open: new Set(JSON.parse(LS.getItem("openFolders") || "[]")),
};

// ---------- Texts and theme ----------
function applyTexts() {
  document.documentElement.lang = LANG;
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll("[data-tip]").forEach((el) => { el.title = t(el.dataset.tip); el.setAttribute("aria-label", t(el.dataset.tip)); });
  $("#q").placeholder = t("search_ph");
  $("#lang").textContent = LANG === "de" ? "EN" : "DE";
  $("#lang").title = LANG === "de" ? "English" : "Deutsch";
  $("#dlg-cancel").textContent = t("cancel");
  updateThemeButton();
}

function applyTheme() {
  const th = LS.getItem("theme") || "auto";
  if (th === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = th;
  updateThemeButton();
}
function updateThemeButton() {
  const th = LS.getItem("theme") || "auto";
  $("#theme").innerHTML = ICONS[th];
  $("#theme").title = t("theme_" + th);
}

const svg = (d) => `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICONS = {
  auto: svg('<circle cx="12" cy="12" r="9"/><path d="M12 3v18" /><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>'),
  light: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  dark: svg('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
};

// ---------- Login ----------
let pendingRecovery = null;

function showLogin() {
  $("#app").hidden = true;
  $("#login").hidden = false;
  $("#f-pass").hidden = false;
  $("#f-code").hidden = true;
  $("#recovery").hidden = true;
  $("#login-error").textContent = "";
  $("#f-pass").reset();
  setTimeout(() => $("#f-pass [name=username]").focus(), 0);
}

function setupLogin() {
  $("#f-pass").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#login-error").textContent = "";
    const f = new FormData(e.target);
    try {
      const r = await api("/api/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") }, allow401: true, quiet: true });
      $("#f-pass").hidden = true;
      $("#f-code").hidden = false;
      $("#enroll").hidden = r.step !== "enroll";
      $("#code-intro").hidden = r.step === "enroll";
      if (r.step === "enroll") {
        $("#enroll-qr").src = r.qr;
        $("#enroll-secret").textContent = r.secret.replace(/(.{4})/g, "$1 ").trim();
      }
      $("#f-code").reset();
      $("#f-code [name=code]").focus();
    } catch (err) { $("#login-error").textContent = err.message; }
  });
  $("#f-code").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#login-error").textContent = "";
    try {
      const r = await api("/api/login/code", { method: "POST", body: { code: new FormData(e.target).get("code") }, allow401: true, quiet: true });
      if (r.recovery_codes) {
        pendingRecovery = r.recovery_codes;
        $("#f-code").hidden = true;
        $("#recovery").hidden = false;
        $("#recovery-list").replaceChildren(...r.recovery_codes.map((c) => h("li", {}, c)));
        return;
      }
      if (r.recovery_codes_left !== undefined) toast(`${r.recovery_codes_left} recovery codes left`);
      start();
    } catch (err) { $("#login-error").textContent = err.message; }
  });
  $("#code-back").addEventListener("click", showLogin);
  $("#recovery-copy").addEventListener("click", () => copyText(pendingRecovery.join("\n")));
  $("#recovery-done").addEventListener("click", () => { pendingRecovery = null; start(); });
}

// ---------- Routing (state lives in the URL hash) ----------
function parseHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  return { f: p.get("f") || "all", s: p.get("s") ? Number(p.get("s")) : null, m: p.get("m") ? Number(p.get("m")) : null,
           q: p.get("q") || "", scope: p.get("scope") || "", v: p.get("v") || "" };
}
function go(changes, replace = false) {
  const r = { ...S.route, ...changes };
  if (changes.s) r.v = "";                         // opening a session leaves the usage page
  const p = new URLSearchParams();
  if (r.v && !r.s) p.set("v", r.v);
  if (r.f && r.f !== "all") p.set("f", r.f);
  if (r.q) p.set("q", r.q);
  if (r.q && r.scope) p.set("scope", r.scope);
  if (r.s) p.set("s", r.s);
  if (r.s && r.m) p.set("m", r.m);
  const hash = "#" + p.toString();
  if (hash === location.hash || (hash === "#" && !location.hash)) { route(); return; }
  if (replace) { history.replaceState(null, "", hash); route(); } else location.hash = hash;
}

async function route() {
  S.route = parseHash();
  const r = S.route;
  $("#q").value = r.q;
  $("#q-clear").hidden = !r.q;
  markActiveNav();
  const listKey = JSON.stringify([r.f, r.q, r.scope]);
  if (listKey !== S.listKey) { S.listKey = listKey; await loadList(); }
  else highlightActiveCard();
  const usage = r.v === "usage" && !r.s;
  $("#usage-page").hidden = !usage;
  $("#usage-link").classList.toggle("active", usage);
  if (usage) { S.detailKey = "usage"; $("#detail").hidden = true; $("#detail-empty").hidden = true; loadUsage(); }
  else {
    const detailKey = JSON.stringify([r.s, r.m]);
    if (detailKey !== S.detailKey) { S.detailKey = detailKey; await openSession(r.s, r.m); }
  }
  $("#app").classList.toggle("show-detail", !!r.s || usage);
  $("#app").classList.remove("nav-open");
}

// ---------- Folders ----------
async function loadFolders() {
  const r = await api("/api/folders");
  S.folders = r.folders;
  S.inboxCount = r.inbox_count;
  S.trashCount = r.trash_count || 0;
  S.byId = new Map(r.folders.map((f) => [f.id, f]));
  S.total = r.folders.reduce((n, f) => n + Number(f.session_count), 0) + r.inbox_count;
  renderTree();
}

function children(parentId) { return S.folders.filter((f) => (f.parent_id ?? null) === parentId); }

function folderPath(id) {
  const parts = [];
  let f = S.byId.get(id), guard = 0;
  while (f && guard++ < 50) { parts.unshift(f.name); f = S.byId.get(f.parent_id); }
  return parts.join(" › ");
}
function subtreeCount(id) {
  return Number(S.byId.get(id)?.session_count || 0) + children(id).reduce((n, c) => n + subtreeCount(c.id), 0);
}

function renderTree() {
  $("#count-all").textContent = S.total || "";
  $("#count-inbox").textContent = S.inboxCount || "";
  $("#count-trash").textContent = S.trashCount || "";
  const build = (parentId) => children(parentId).map((f) => {
    const kids = children(f.id);
    const open = S.open.has(f.id);
    const count = open ? Number(f.session_count) : subtreeCount(f.id);
    const row = h("div", { class: "tree-row drop", "data-folder": f.id, draggable: "true", role: "treeitem", tabindex: "0",
      "aria-expanded": kids.length ? String(open) : null,
      onclick: () => go({ f: String(f.id), q: "", s: null }),
      onkeydown: (e) => { if (e.key === "Enter") go({ f: String(f.id), q: "", s: null }); },
    },
      h("button", { class: "caret" + (kids.length ? (open ? " open" : "") : " none"), tabindex: "-1", "aria-hidden": "true",
        onclick: (e) => { e.stopPropagation(); toggleFolder(f.id); } }, "▶"),
      h("span", { class: "name", title: f.name }, f.name),
      h("em", {}, count || ""),
      h("button", { class: "icon-btn more", "aria-label": "menu", onclick: (e) => { e.stopPropagation(); folderMenu(e.currentTarget, f); } }, "⋯"),
    );
    row.addEventListener("dragstart", (e) => { e.stopPropagation(); e.dataTransfer.setData("text/x-folder", String(f.id)); e.dataTransfer.effectAllowed = "move"; });
    return h("li", {}, row, kids.length && open ? h("ul", { role: "group" }, build(f.id)) : null);
  });
  $("#tree").replaceChildren(...build(null));
  $("#tree-empty").hidden = S.folders.length > 0;
  markActiveNav();
}

function toggleFolder(id) {
  S.open.has(id) ? S.open.delete(id) : S.open.add(id);
  LS.setItem("openFolders", JSON.stringify([...S.open]));
  renderTree();
}

function markActiveNav() {
  const f = S.route.q ? null : S.route.f;
  document.querySelectorAll("[data-folder]").forEach((el) => el.classList.toggle("active", el.dataset.folder === f));
}

function folderMenu(anchor, f) {
  menu(anchor, [
    [t("new_subfolder"), () => newFolder(f.id)],
    [t("rename"), async () => {
      const name = await ask(t("rename"), t("folder_name"), f.name);
      if (name) { await api(`/api/folders/${f.id}`, { method: "PATCH", body: { name } }); await loadFolders(); refreshListTitle(); }
    }],
    [t("delete"), async () => {
      if (!(await confirmDlg(t("delete"), t("delete_folder_q", { name: f.name })))) return;
      await api(`/api/folders/${f.id}`, { method: "DELETE" });
      if (S.route.f === String(f.id)) go({ f: "inbox" });
      await refreshAll();
    }, "danger"],
  ]);
}

async function newFolder(parentId = null) {
  const name = await ask(parentId ? t("new_subfolder") : t("new_folder"), t("folder_name"), "");
  if (!name) return;
  await api("/api/folders", { method: "POST", body: { name, parent_id: parentId } });
  if (parentId) S.open.add(parentId), LS.setItem("openFolders", JSON.stringify([...S.open]));
  await loadFolders();
}

// ---------- Moving (drag & drop and "Move to…") ----------
async function moveSessions(ids, folderId) {
  await api("/api/sessions/move", { method: "POST", body: { session_ids: ids, folder_id: folderId } });
  const name = folderId ? folderPath(folderId) : t("inbox");
  toast(ids.length > 1 ? t("moved", { n: ids.length }) + " · " + name : t("dropped_here", { name }));
  S.selected.clear();
  await refreshAll();
}

// ---------- Trash ----------
async function trashSessions(ids) {
  if (!ids.length || !(await confirmDlg(t("really_delete"), t("trash_q", { n: ids.length })))) return;
  await api("/api/sessions/trash", { method: "POST", body: { session_ids: ids } });
  toast(t("trashed", { n: ids.length }));
  S.selected.clear();
  if (ids.includes(S.route.s)) go({ s: null, m: null });
  await refreshAll();
}

async function restoreSessions(ids) {
  await api("/api/sessions/restore", { method: "POST", body: { session_ids: ids } });
  toast(t("restored", { n: ids.length }));
  S.selected.clear();
  if (ids.includes(S.route.s)) go({ s: null, m: null });
  await refreshAll();
}

async function purgeSessions(ids) {   // ids = null: empty the whole trash
  const n = ids ? ids.length : S.trashCount;
  if (!n || !(await confirmDlg(t("purge"), t("purge_q", { n })))) return;
  const r = await api("/api/sessions/purge", { method: "POST", body: ids ? { session_ids: ids } : {} });
  toast(t("purged", { n: r.purged }));
  S.selected.clear();
  go({ s: null, m: null });
  await refreshAll();
}

async function moveFolder(id, target) {
  if (target === "root") await api(`/api/folders/${id}`, { method: "PATCH", body: { move_to_root: true } });
  else {
    if (Number(target) === id) return;
    await api(`/api/folders/${id}`, { method: "PATCH", body: { parent_id: Number(target) } });
    S.open.add(Number(target)); LS.setItem("openFolders", JSON.stringify([...S.open]));
  }
  await loadFolders();
}

function setupDrop() {
  const side = $("#side");
  const target = (e) => e.target.closest && e.target.closest(".drop");
  const accepts = (el, types) => {
    const f = el.dataset.folder;
    if (types.includes("text/x-sessions")) return f !== "all" && f !== "root";
    if (types.includes("text/x-folder")) return f === "root" || /^\d+$/.test(f);
    return false;
  };
  side.addEventListener("dragover", (e) => {
    const el = target(e);
    if (!el || !accepts(el, [...e.dataTransfer.types])) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    document.querySelectorAll(".drop-over").forEach((x) => x !== el && x.classList.remove("drop-over"));
    el.classList.add("drop-over");
  });
  side.addEventListener("dragleave", (e) => { const el = target(e); if (el && !el.contains(e.relatedTarget)) el.classList.remove("drop-over"); });
  side.addEventListener("drop", async (e) => {
    const el = target(e);
    document.querySelectorAll(".drop-over").forEach((x) => x.classList.remove("drop-over"));
    if (!el) return;
    e.preventDefault();
    const f = el.dataset.folder;
    const sess = e.dataTransfer.getData("text/x-sessions");
    const fold = e.dataTransfer.getData("text/x-folder");
    if (sess && f === "trash") await trashSessions(JSON.parse(sess));
    else if (sess) await moveSessions(JSON.parse(sess), f === "inbox" ? null : Number(f));
    else if (fold) await moveFolder(Number(fold), f);
  });
  // On small screens the sidebar is a drawer: open it while dragging over the edge
  document.addEventListener("dragend", () => document.querySelectorAll(".drop-over,.dragging").forEach((x) => x.classList.remove("drop-over", "dragging")));
}

async function pickFolder(title, currentId) {
  const items = [[null, t("to_inbox"), 0]];
  const walk = (pid, depth) => children(pid).forEach((f) => { items.push([f.id, f.name, depth]); walk(f.id, depth + 1); });
  walk(null, 0);
  return new Promise((resolve) => {
    let chosen;
    const list = h("div", { class: "pick" }, items.map(([id, name, depth]) =>
      h("button", { type: "button", class: id === currentId ? "current" : "", style: { paddingLeft: 0.6 + depth * 1.1 + "rem" },
        onclick: () => { chosen = { id }; $("#dlg").close("ok"); } },
        id === null ? "⇩ " : "▸ ", name)));
    dialog(title, list, null, (ok) => resolve(ok === "ok" && chosen ? chosen : null));
  });
}

async function moveDialog(ids, currentId) {
  const r = await pickFolder(t("move_to"), currentId);
  if (r) await moveSessions(ids, r.id);
}

// ---------- Session list ----------
function refreshListTitle() {
  const r = S.route;
  const scopeEl = $("#scope");
  if (r.q) {
    scopeEl.hidden = !(/^\d+$/.test(r.f) && S.byId.has(Number(r.f)));
    if (!scopeEl.hidden) {
      $("#scope-label").textContent = t("only_folder", { name: S.byId.get(Number(r.f)).name });
      $("#scope-folder").checked = !!r.scope;
    }
    return;
  }
  scopeEl.hidden = true;
  $("#list-title").textContent = r.f === "all" ? t("all_sessions") : r.f === "inbox" ? t("inbox") : r.f === "trash" ? t("trash") : folderPath(Number(r.f)) || t("folders");
  $("#empty-trash").hidden = !(r.f === "trash" && S.trashCount);
}

async function loadList() {
  const r = S.route;
  refreshListTitle();
  S.selected.clear();
  updateBulk();
  const list = $("#list");
  $("#select-all").hidden = true;
  if (r.q) return runSearch();
  const params = new URLSearchParams({ folder: r.f, limit: "200" });
  const data = await api("/api/sessions?" + params);
  S.sessions = data.sessions;
  if (!S.sessions.length) {
    list.replaceChildren(h("p", { class: "list-empty" }, t(r.f === "inbox" ? "empty_inbox" : r.f === "all" ? "empty_all" : r.f === "trash" ? "empty_trash_list" : "empty_folder")));
    return;
  }
  list.replaceChildren(...S.sessions.map(card));
  updateBulk();
  highlightActiveCard();
}

function badges(s, compact = false) {
  const out = [];
  const a = AGENTS[s.agent];
  out.push(h("span", { class: "badge badge--agent", style: { "--c": a ? a.color : "var(--accent)" } }, agentLabel(s.agent)));
  const models = compact ? [mainModel(s.models)].filter(Boolean) : (s.models || []);
  models.forEach((m) => out.push(h("span", { class: "badge badge--model", title: m }, modelLabel(m))));
  if (s.account_label) out.push(h("span", { class: "badge", title: t("f_account") }, s.account_label));
  if (s.origin === "cloud") out.push(h("span", { class: "badge badge--cloud" }, "☁ " + t("origin_cloud")));
  else if (s.machine) out.push(h("span", { class: "badge", title: t("f_machine") }, "⌂ " + s.machine));
  else if (s.origin === "upload") out.push(h("span", { class: "badge" }, t("origin_upload")));
  return h("div", { class: "badges" }, out);
}

function contextMeter(s) {
  if (!s.context_window) return null;
  const p = Math.min(1, s.context_tokens / s.context_window);
  return [h("span", { class: "meter", title: t("f_context") }, h("i", { class: ctxClass(p), style: { width: (p * 100).toFixed(1) + "%" } })),
          h("span", {}, `${Math.round(p * 100)} % · ${fmtTokens(s.context_tokens)}/${fmtTokens(s.context_window)}`)];
}

function card(s) {
  const sel = h("input", { type: "checkbox", class: "sel", "aria-label": "select", onclick: (e) => e.stopPropagation(),
    onchange: (e) => { e.target.checked ? S.selected.add(s.id) : S.selected.delete(s.id); el.classList.toggle("selected", e.target.checked); updateBulk(); } });
  const showFolder = S.route.f === "all" || S.route.q || String(s.folder_id) !== S.route.f;
  const folder = showFolder ? (s.folder_id ? folderPath(s.folder_id) : t("inbox")) : "";
  const el = h("article", { class: "card", draggable: "true", "data-id": s.id, tabindex: "0",
    onclick: () => go({ s: s.id, m: null }),
    onkeydown: (e) => { if (e.key === "Enter") go({ s: s.id, m: null }); },
  },
    sel,
    h("div", { class: "card-title" }, s.title || t("untitled")),
    h("div", { class: "card-sub" }, folder ? h("span", { class: "folder" }, (s.folder_id ? "▸ " : "⇩ ") + folder) : null,
      h("time", { datetime: s.last_activity_at || "", title: fmtDate(s.last_activity_at) }, ago(s.last_activity_at))),
    badges(s, true),
    h("div", { class: "card-meter" }, contextMeter(s),
      h("span", { style: { marginLeft: "auto" }, title: t("f_messages") }, "✉ " + s.message_count),
      h("span", { title: t("f_tokens") + " (" + t("tok_out") + ")" }, "↗ " + fmtTokens(s.output_tokens))),
  );
  el.addEventListener("dragstart", (e) => {
    const ids = S.selected.has(s.id) ? [...S.selected] : [s.id];
    e.dataTransfer.setData("text/x-sessions", JSON.stringify(ids));
    e.dataTransfer.setData("text/plain", s.title || "");
    e.dataTransfer.effectAllowed = "move";
    el.classList.add("dragging");
    if (window.matchMedia("(max-width: 1180px)").matches) $("#app").classList.add("nav-open");
  });
  el.addEventListener("dragend", () => el.classList.remove("dragging"));
  return el;
}

function highlightActiveCard() {
  document.querySelectorAll(".card").forEach((c) => c.classList.toggle("active", Number(c.dataset.id) === S.route.s));
  document.querySelectorAll(".hit").forEach((c) => c.classList.toggle("active", Number(c.dataset.m) === S.route.m));
}

// One toggle above the list: marks every session shown, or clears the marks when all are marked.
function setAllSelected(on) {
  document.querySelectorAll(".card").forEach((c) => {
    const id = Number(c.dataset.id), box = c.querySelector(".sel");
    if (on) S.selected.add(id); else S.selected.delete(id);
    if (box) box.checked = on;
    c.classList.toggle("selected", on);
  });
  updateBulk();
}
function updateBulk() {
  const cards = [...document.querySelectorAll(".card")];
  const all = cards.length > 0 && cards.every((c) => S.selected.has(Number(c.dataset.id)));
  $("#select-all").hidden = cards.length < 2;
  $("#select-all").textContent = all ? t("select_none") : t("select_all");
  $("#select-all").dataset.all = all ? "1" : "";
  $("#bulk").hidden = S.selected.size === 0;
  const inTrash = S.route.f === "trash" && !S.route.q;
  $("#bulk-trash").hidden = inTrash;
  $("#bulk-restore").hidden = !inTrash;
  $("#bulk-purge").hidden = !inTrash;
  $("#bulk-count").textContent = t("selected", { n: S.selected.size });
}

// ---------- Search ----------
/** Snippet from the server: plain text with U+E000/U+E001 around matches. */
function snippetHtml(text) {
  return esc(text).replace(//g, "<mark>").replace(//g, "</mark>");
}

function highlightWords(text, q) {
  let out = esc(text);
  const words = q.split(/\s+/).map((w) => w.replace(/^["'-]+|["']+$/g, "")).filter((w) => w.length >= 2 && !/^(or|and|oder|und)$/i.test(w));
  for (const w of words) out = out.replace(new RegExp(`(${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})(?![^<]*>)`, "gi"), "<mark>$1</mark>");
  return out;
}

async function runSearch() {
  const r = S.route;
  const params = new URLSearchParams({ q: r.q, limit: "100" });
  if (r.scope && /^\d+$/.test(r.f)) params.set("folder", r.f);
  const data = await api("/api/search?" + params);
  const hits = data.hits;
  $("#list-title").textContent = hits.length ? t("hits", { n: hits.length, q: r.q }) : t("no_hits", { q: r.q });
  // group by session, keeping the order of each session's best hit
  const groups = new Map();
  for (const hit of hits) {
    if (!groups.has(hit.session_id)) groups.set(hit.session_id, { s: hit, hits: [] });
    groups.get(hit.session_id).hits.push(hit);
  }
  const els = [...groups.values()].map(({ s, hits: hs }) => h("section", { class: "hit-group" },
    h("header", { onclick: () => go({ s: s.session_id, m: null }) },
      h("strong", {}, s.title || t("untitled")),
      h("div", { class: "card-sub" },
        h("span", { class: "folder" }, (s.folder_id ? "▸ " + folderPath(s.folder_id) : "⇩ " + t("inbox")) + " · " + agentLabel(s.agent) + (s.account_label ? " · " + s.account_label : "")),
        h("time", {}, hs.length > 1 ? hs.length + "×" : ""))),
    hs.slice(0, 5).map((hit) => h("button", { class: "hit", "data-m": hit.message_id, onclick: () => go({ s: hit.session_id, m: hit.message_id }) },
      h("span", { class: "who" }, h("span", {}, hit.role === "user" ? t("you") : "Agent"), h("span", {}, fmtTime(hit.ts)),
        hit.match === "similar" ? h("span", { class: "badge" }, "≈ " + t("similar")) : null),
      h("span", { class: "snip", html: hit.match === "similar" ? highlightWords(hit.snippet, r.q) + "…" : snippetHtml(hit.snippet) }))),
  ));
  $("#list").replaceChildren(...(els.length ? els : [h("p", { class: "list-empty" }, t("no_hits", { q: r.q }))]));
  highlightActiveCard();
}

function setupSearch() {
  let timer;
  const input = $("#q");
  const submit = () => {
    const q = input.value.trim();
    if (q === S.route.q) return;
    go({ q, scope: "", m: null }, !!S.route.q && !!q);
  };
  $("#search-form").addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); submit(); input.blur(); });
  input.addEventListener("input", () => {
    $("#q-clear").hidden = !input.value;
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length >= 3 || !q) timer = setTimeout(submit, 450);
  });
  $("#q-clear").addEventListener("click", () => { input.value = ""; go({ q: "", scope: "", m: null }); input.focus(); });
  $("#scope-folder").addEventListener("change", (e) => go({ scope: e.target.checked ? "1" : "" }, true));
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/INPUT|TEXTAREA/.test(document.activeElement.tagName) && !$("#dlg").open) { e.preventDefault(); input.focus(); input.select(); }
    if (e.key === "Escape" && document.activeElement === input && input.value) { input.value = ""; go({ q: "", scope: "", m: null }); }
  });
}

// ---------- Session detail and transcript ----------
async function openSession(id, around) {
  if (!id) { $("#detail").hidden = true; $("#detail-empty").hidden = false; S.session = null; highlightActiveCard(); return; }
  highlightActiveCard();
  let s;
  try { s = await api(`/api/sessions/${id}`); } catch { return; }
  S.session = s;
  $("#detail-empty").hidden = true;
  $("#detail").hidden = false;
  renderDetailHead(s);
  const tr = $("#transcript");
  tr.replaceChildren();
  tr.scrollTop = 0;
  const params = new URLSearchParams({ limit: "80" });
  if (around) params.set("around", around);
  const data = await api(`/api/sessions/${id}/messages?` + params);
  const msgs = data.messages;
  S.msgFirst = msgs[0]?.id ?? null;
  S.msgLast = msgs[msgs.length - 1]?.id ?? null;
  const idx = around ? msgs.findIndex((m) => m.id === around) : -1;
  S.moreBefore = idx >= 40;                       // the server sent a full half before the hit
  S.moreAfter = around ? msgs.length - Math.max(idx, 0) >= 40 : msgs.length >= 80;
  renderTranscript(msgs, around);
}

function renderDetailHead(s) {
  $("#d-title").textContent = s.title || t("untitled");
  const tl = $(".detail-title");
  tl.querySelector(".lock")?.remove();
  if (s.title_locked) tl.append(h("span", { class: "lock", title: t("title_locked") }, "🔒"));
  $("#d-badges").replaceChildren(...badges(s).childNodes,
    ...(s.context_window ? [h("span", { class: "badge", title: t("f_context") }, t("f_context") + " " + t("ctx_of", { a: fmtTokens(s.context_tokens), b: fmtTokens(s.context_window) }))] : []));
  const acts = [];
  if (s.resume_url) {
    // codex://threads/… opens the Codex app; OpenCode opens its local web UI in a new tab
    const web = /^https?:\/\//.test(s.resume_url);
    const label = { codex: "open_codex", opencode: "open_opencode" }[s.agent] || "open_claude";
    acts.push(h("a", { class: "btn btn--small btn--primary", href: s.resume_url, target: web ? "_blank" : null, rel: "noopener noreferrer",
                       title: s.agent === "opencode" ? t("open_opencode_tip") : null }, "↗ " + t(label)));
  }
  if (s.agent === "claude_code" && s.origin !== "cloud" && s.cwd) acts.push(vscodeButton(s));
  if (s.app_session_id) acts.push(h("button", { class: "btn btn--small", title: t("find_in_app_tip", { m: s.machine || "" }),
    onclick: () => findInApp(s) }, "⌕ " + t("find_in_app")));
  if (s.resume_command) acts.push(h("button", { class: "btn btn--small", onclick: () => copyText(s.resume_command, t("resume_copied")) }, "⧉ " + t("copy_resume")));
  acts.push(h("button", { class: "btn btn--small", onclick: () => moveDialog([s.id], s.folder_id) }, "▸ " + t("move_to")));
  if (s.deleted_at) {
    acts.push(h("button", { class: "btn btn--small", onclick: () => restoreSessions([s.id]) }, "↺ " + t("restore")));
    acts.push(h("button", { class: "btn btn--small btn--danger", onclick: () => purgeSessions([s.id]) }, t("purge")));
  } else acts.push(h("button", { class: "btn btn--small btn--ghost", title: t("to_trash"), onclick: () => trashSessions([s.id]) }, "🗑 " + t("to_trash")));
  $("#d-actions").replaceChildren(...acts);

  const facts = [];
  const add = (k, v) => { if (v !== null && v !== undefined && v !== "") facts.push(h("dt", {}, t(k)), h("dd", {}, v)); };
  add("f_agent", agentLabel(s.agent));
  add("f_models", (s.models || []).join(", "));
  add("f_account", s.account_label ? `${s.account_label} (${s.account_provider})` : "");
  add("f_origin", t("origin_" + s.origin));
  add("f_machine", s.machine);
  add("f_cwd", s.cwd ? h("code", {}, s.cwd) : "");
  add("f_branch", s.git_branch);
  add("f_started", fmtDate(s.started_at));
  add("f_last", fmtDate(s.last_activity_at));
  add("f_messages", String(s.message_count));
  add("f_tokens", `${fmtTokens(s.input_tokens)} ${t("tok_in")} · ${fmtTokens(s.output_tokens)} ${t("tok_out")} · ${fmtTokens(Number(s.cache_read_tokens) + Number(s.cache_creation_tokens))} ${t("tok_cache")}`);
  if (s.context_window) add("f_context", t("ctx_of", { a: fmtTokens(s.context_tokens), b: fmtTokens(s.context_window) }) + ` (${Math.round((100 * s.context_tokens) / s.context_window)} %)`);
  if (Number(s.cost_usd)) add("f_cost", "$" + Number(s.cost_usd).toFixed(2));
  add("f_id", h("code", {}, s.external_id));
  if (s.titles && s.titles.length > 1)
    add("f_titles", h("ol", { class: "titles" }, s.titles.map((x) => h("li", {}, x.title, " ", h("small", {}, `(${t("reason_" + x.reason)}, ${fmtDate(x.created_at)})`)))));
  if (s.title_locked) add("title_locked", h("button", { class: "btn btn--small", onclick: unlockTitle }, t("unlock_title")));
  $("#d-facts").replaceChildren(...facts);
}

async function unlockTitle() {
  const s = await api(`/api/sessions/${S.session.id}`, { method: "PATCH", body: { unlock_title: true } });
  S.session = s;
  renderDetailHead(s);
}

async function renameSession() {
  if (!S.session) return;
  const title = await ask(t("rename_session"), "", S.session.title || "");
  if (!title || title === S.session.title) return;
  const s = await api(`/api/sessions/${S.session.id}`, { method: "PATCH", body: { title } });
  S.session = s;
  renderDetailHead(s);
  const c = document.querySelector(`.card[data-id="${s.id}"] .card-title`);
  if (c) c.textContent = title;
}

/** Light Markdown: code fences, inline code, bold, headings, links. Input is escaped first. */
function md(text) {
  const parts = String(text).split(/```/);
  return parts.map((part, i) => {
    if (i % 2 === 1) {
      const nl = part.indexOf("\n");
      const body = nl >= 0 && /^[\w+#.-]*$/.test(part.slice(0, nl).trim()) ? part.slice(nl + 1) : part;
      return `<pre><code>${esc(body.replace(/\n$/, ""))}</code></pre>`;
    }
    return esc(part)
      .replace(/`([^`\n]+)`/g, '<code class="inl">$1</code>')
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/^(#{1,6}) (.+)$/gm, '<span class="h">$2</span>')
      .replace(/(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g, (u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`);
  }).join("");
}

function messageEl(m, isTarget) {
  const body = h("div", { class: "msg-body", html: md(m.text) });
  const el = h("div", { class: `msg ${m.role}` + (m.sidechain ? " sidechain" : "") + (isTarget ? " target" : ""), id: "m" + m.id },
    h("div", { class: "msg-head" },
      h("b", {}, m.role === "user" ? t("you") : m.model ? modelLabel(m.model) : "Agent"),
      h("time", { datetime: m.ts || "", title: fmtDate(m.ts) }, fmtTime(m.ts)),
      m.sidechain ? h("span", { class: "side-tag" }, "sub-agent") : null),
    body,
    m.tool_names && m.tool_names.length ? h("div", { class: "tools" }, m.tool_names.map((n) => h("span", {}, "⚙ " + n))) : null);
  if (S.route.q && isTarget) highlightIn(body, S.route.q);
  if (m.text.length > 1800 && !isTarget) {
    body.classList.add("clamped");
    const btn = h("button", { class: "msg-more", onclick: () => { const c = body.classList.toggle("clamped"); btn.textContent = c ? t("show_more") : t("show_less"); } }, t("show_more"));
    el.append(btn);
  }
  return el;
}

/** Mark the search words inside an already rendered element (text nodes only). */
function highlightIn(root, q) {
  const words = q.split(/\s+/).map((w) => w.replace(/^["'-]+|["']+$/g, "")).filter((w) => w.length >= 2 && !/^(or|and|oder|und)$/i.test(w));
  if (!words.length) return;
  const pattern = "(" + words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")";
  const re = new RegExp(pattern, "gi"), has = new RegExp(pattern, "i");
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const n of nodes) {
    if (!has.test(n.nodeValue)) continue;
    const frag = document.createDocumentFragment();
    let last = 0;
    n.nodeValue.replace(re, (match, _g, idx) => {
      frag.append(n.nodeValue.slice(last, idx), h("mark", {}, match));
      last = idx + match.length;
    });
    frag.append(n.nodeValue.slice(last));
    n.replaceWith(frag);
  }
}

function renderTranscript(msgs, around) {
  const tr = $("#transcript");
  const items = [];
  if (S.moreBefore) items.push(h("button", { class: "btn btn--small load-btn", id: "load-before", onclick: loadBefore }, "↑ " + t("load_earlier")));
  items.push(...msgs.map((m) => messageEl(m, m.id === around)));
  if (S.moreAfter) items.push(h("button", { class: "btn btn--small load-btn", id: "load-after", onclick: loadAfter }, "↓ " + t("load_more")));
  tr.replaceChildren(...items);
  if (around) {
    const target = document.getElementById("m" + around);
    if (target) requestAnimationFrame(() => { tr.style.scrollBehavior = "auto"; target.scrollIntoView({ block: "center" }); tr.style.scrollBehavior = ""; });
  }
}

async function loadAfter() {
  const s = S.session;
  const data = await api(`/api/sessions/${s.id}/messages?` + new URLSearchParams({ after: S.msgLast, limit: "100" }));
  $("#load-after")?.remove();
  const tr = $("#transcript");
  data.messages.forEach((m) => tr.append(messageEl(m, false)));
  if (data.messages.length) S.msgLast = data.messages[data.messages.length - 1].id;
  S.moreAfter = data.messages.length >= 100;
  if (S.moreAfter) tr.append(h("button", { class: "btn btn--small load-btn", id: "load-after", onclick: loadAfter }, "↓ " + t("load_more")));
}

async function loadBefore() {
  const s = S.session;
  const data = await api(`/api/sessions/${s.id}/messages?` + new URLSearchParams({ before: S.msgFirst, limit: "100" }));
  const tr = $("#transcript");
  const btn = $("#load-before");
  const anchor = btn?.nextElementSibling;
  const prevTop = anchor ? anchor.getBoundingClientRect().top : 0;
  btn?.remove();
  const els = data.messages.map((m) => messageEl(m, false));
  if (data.messages.length) S.msgFirst = data.messages[0].id;
  S.moreBefore = data.messages.length >= 100;
  tr.prepend(...(S.moreBefore ? [h("button", { class: "btn btn--small load-btn", id: "load-before", onclick: loadBefore }, "↑ " + t("load_earlier"))] : []), ...els);
  if (anchor) { tr.style.scrollBehavior = "auto"; tr.scrollTop += anchor.getBoundingClientRect().top - prevTop; tr.style.scrollBehavior = ""; }
}

// ---------- Usage ----------
// Like the Claude app: "21:30" today, otherwise "Wed, 05:00" (a relative "tomorrow" was misleading)
function fmtReset(iso) {
  const d = new Date(iso), now = new Date();
  const time = d.toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return time;
  if (d - now < 6 * 86400000) return d.toLocaleDateString(LANG, { weekday: "short" }) + ", " + time;
  return d.toLocaleDateString(LANG, { day: "numeric", month: "short" }) + ", " + time;
}
// Own page in the detail pane, one section per provider; the sidebar only has the "Usage" link.
const USAGE_PROVIDERS = [
  { key: "anthropic", name: "Anthropic · Claude Code" },
  { key: "openai", name: "OpenAI · Codex" },
  { key: "opencode", name: "OpenCode" },
];
async function loadUsage() {
  if ($("#usage-page").hidden) return;
  let data;
  try { data = await api("/api/usage", { quiet: true }); } catch { return; }
  const order = { five_hour: 0, seven_day: 1, seven_day_opus: 2, monthly: 3 };
  const known = new Set(USAGE_PROVIDERS.map((p) => p.key));
  const providers = [...USAGE_PROVIDERS,
    ...[...new Set(data.usage.map((u) => u.provider))].filter((k) => !known.has(k)).map((k) => ({ key: k, name: k }))];
  $("#usage-list").replaceChildren(...providers.map((pv) => {
    const rows = data.usage.filter((u) => u.provider === pv.key);
    const costs = (data.costs || []).filter((c) => c.provider === pv.key);
    const accounts = new Map();
    for (const u of rows) { if (!accounts.has(u.label)) accounts.set(u.label, []); accounts.get(u.label).push(u); }
    return h("section", { class: "usage-section" }, h("h3", {}, pv.name),
      rows.length ? [...accounts].map(([label, list]) => h("div", { class: "usage-group" },
        h("div", { class: "usage-head" }, label),
        ...list.sort((a, b) => (order[a.window_name] ?? 9) - (order[b.window_name] ?? 9)).map(usageRow)))
        : costs.length ? null : h("p", { class: "usage-empty" }, t("no_usage")),
      costs.map(costGroup));
  }));
}

// Price the agent reports per session (OpenCode, API list prices): sums per period.
function costGroup(c) {
  const usd = (v) => "$" + Number(v).toLocaleString(LANG, { minimumFractionDigits: 2, maximumFractionDigits: Number(v) < 1 ? 3 : 2 });
  const row = (label, v) => h("div", { class: "usage-row" }, h("div", { class: "lbl" }, h("span", {}, label), h("small", {}, usd(v))));
  return h("div", { class: "usage-group" },
    h("div", { class: "usage-head" }, c.label + " · " + t("cost_head")),
    row(t("cost_day"), c.day), row(t("cost_week"), c.week), row(t("cost_month"), c.month),
    h("small", { class: "usage-reset" }, t("cost_note", { n: c.sessions })));
}

function usageRow(u) {
  const winLabel = (w) => ({ five_hour: LANG === "de" ? "5 Stunden" : "5 hours", seven_day: LANG === "de" ? "Woche" : "Week",
    seven_day_opus: LANG === "de" ? "Woche Opus" : "Week Opus", monthly: LANG === "de" ? "Monat" : "Month" }[w] || w);
  // The window has started over since the last reading: the current value is unknown, not 0 %.
  const stale = u.resets_at && new Date(u.resets_at) < new Date();
  const p = stale || u.utilization === null || u.utilization === undefined ? null : Math.min(1, Number(u.utilization));
  return h("div", { class: "usage-row" + (stale ? " stale" : "") },
    h("div", { class: "lbl" }, h("span", {}, winLabel(u.window_name)),
      h("small", {}, stale ? t("usage_stale") : p !== null ? Math.round(p * 100) + " %" : u.amount ?? "")),
    p !== null ? h("div", { class: "bar" }, h("i", { style: { width: p * 100 + "%", background: p >= 0.85 ? "var(--bad)" : p >= 0.6 ? "var(--warn)" : "" } })) : null,
    h("small", { class: "usage-reset" },
      stale ? t("usage_seen", { t: fmtReset(u.observed_at) })
            : [u.resets_at ? t("resets", { t: fmtReset(u.resets_at) }) + " · " : "", t("usage_seen", { t: ago(u.observed_at) })].join("")));
}

// ---------- Resizable columns ----------
// Drag the edge of the sidebar or of the session list; double-click resets. Widths are kept per browser.
function initResize(handleSel, prop, key, min, max, offset) {
  const app = $("#app"), handle = $(handleSel);
  const get = () => parseInt(getComputedStyle(app).getPropertyValue(prop));
  const apply = (w) => app.style.setProperty(prop, Math.round(Math.min(max, Math.max(min, w))) + "px");
  const save = () => LS.setItem(key, get());
  const saved = Number(LS.getItem(key));
  if (saved) apply(saved);
  handle.tabIndex = 0;
  handle.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    app.classList.add("resizing"); handle.classList.add("dragging");
    const start = app.getBoundingClientRect().left + offset();
    const move = (ev) => apply(ev.clientX - start);
    const up = () => {
      handle.removeEventListener("pointermove", move);
      app.classList.remove("resizing"); handle.classList.remove("dragging");
      save();
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up, { once: true });
    handle.addEventListener("pointercancel", up, { once: true });
  });
  handle.addEventListener("dblclick", () => { app.style.removeProperty(prop); LS.removeItem(key); });
  handle.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    apply(get() + (e.key === "ArrowRight" ? 16 : -16)); save();
  });
}
function initSideResize() {
  const sideShown = () => getComputedStyle($("#side-resize")).display !== "none";
  initResize("#side-resize", "--side-w", "sideWidth", 200, 560, () => 0);
  initResize("#list-resize", "--list-w", "listWidth", 320, 900, () => sideShown() ? $("#side").getBoundingClientRect().width : 0);
}

// ---------- Dialogs and menus ----------
let dlgDone = null;
function dialog(title, bodyEl, okLabel, done) {
  $("#dlg-title").textContent = title;
  $("#dlg-body").replaceChildren(bodyEl);
  $("#dlg-ok").hidden = !okLabel;
  $("#dlg-ok").textContent = okLabel || "";
  dlgDone = done;
  $("#dlg").returnValue = "";
  $("#dlg").showModal();
  const focus = bodyEl.querySelector ? bodyEl.querySelector("input, button") : null;
  if (focus) setTimeout(() => { focus.focus(); if (focus.select) focus.select(); }, 0);
}

function ask(title, label, value) {
  return new Promise((resolve) => {
    const input = h("input", { type: "text", value: value || "", maxlength: "300", required: true, "aria-label": label || title });
    dialog(title, h("label", { class: "stack" }, label ? h("span", {}, label) : null, input), t("save"),
      (rv) => resolve(rv === "ok" ? input.value.trim() : null));
  });
}

// Yes/No question; "No" is focused, so Enter or Escape never deletes anything by accident.
function confirmDlg(title, text, yes = t("yes_delete")) {
  $("#dlg-cancel").textContent = t("no");
  return new Promise((resolve) => {
    dialog(title, h("p", {}, text), yes, (rv) => { $("#dlg-cancel").textContent = t("cancel"); resolve(rv === "ok"); });
    setTimeout(() => $("#dlg-cancel").focus(), 0);
  });
}

function menu(anchor, items) {
  document.querySelector(".menu")?.remove();
  const m = h("div", { class: "menu", role: "menu" }, items.map(([label, fn, cls]) =>
    h("button", { role: "menuitem", class: cls || "", onclick: () => { m.remove(); fn(); } }, label)));
  document.body.append(m);
  const r = anchor.getBoundingClientRect();
  m.style.top = Math.min(r.bottom + 4, window.innerHeight - m.offsetHeight - 8) + "px";
  m.style.left = Math.min(r.left, window.innerWidth - m.offsetWidth - 8) + "px";
  setTimeout(() => document.addEventListener("click", function close(e) { if (!m.contains(e.target)) { m.remove(); document.removeEventListener("click", close); } }), 0);
}

// ---------- Start ----------
async function refreshAll() {
  await loadFolders();
  S.listKey = "";
  await route();
}

let started = false;
async function start() {
  try { S.me = await api("/api/me", { allow401: true, quiet: true }); }
  catch { showLogin(); return; }
  $("#login").hidden = true;
  $("#app").hidden = false;
  $("#me").textContent = S.me.username;
  fetch("/healthz").then((r) => r.json()).then((d) => { if (d.version) $("#ver").textContent = "v" + d.version; }).catch(() => {});
  if (!started) {
    started = true;
    window.addEventListener("hashchange", route);
    setInterval(() => { if (!document.hidden) { loadUsage(); loadFolders(); } }, 60000);
  }
  await loadFolders();
  loadUsage();
  S.listKey = ""; S.detailKey = "";
  await route();
}

function setupApp() {
  $("#add-folder").addEventListener("click", (e) => { e.stopPropagation(); newFolder(null); });
  const setOpen = (ids) => { S.open = new Set(ids); LS.setItem("openFolders", JSON.stringify([...S.open])); renderTree(); };
  $("#expand-all").addEventListener("click", (e) => { e.stopPropagation(); setOpen(S.folders.filter((f) => children(f.id).length).map((f) => f.id)); });
  $("#collapse-all").addEventListener("click", (e) => { e.stopPropagation(); setOpen([]); });
  $("#menu").addEventListener("click", () => $("#app").classList.add("nav-open"));
  $("#scrim").addEventListener("click", () => $("#app").classList.remove("nav-open"));
  $("#back").addEventListener("click", () => go({ s: null, m: null }));
  $("#usage-back").addEventListener("click", () => go({ v: "" }));
  initSideResize();
  $("#d-rename").addEventListener("click", renameSession);
  $("#bulk-move").addEventListener("click", () => moveDialog([...S.selected], null));
  $("#bulk-trash").addEventListener("click", () => trashSessions([...S.selected]));
  $("#bulk-restore").addEventListener("click", () => restoreSessions([...S.selected]));
  $("#bulk-purge").addEventListener("click", () => purgeSessions([...S.selected]));
  $("#empty-trash").addEventListener("click", () => purgeSessions(null));
  $("#select-all").addEventListener("click", (e) => setAllSelected(!e.currentTarget.dataset.all));
  $("#bulk-clear").addEventListener("click", () => { S.selected.clear(); document.querySelectorAll(".card .sel").forEach((c) => (c.checked = false)); document.querySelectorAll(".card.selected").forEach((c) => c.classList.remove("selected")); updateBulk(); });
  $("#logout").addEventListener("click", async () => { await api("/api/logout", { method: "POST", allow401: true }); showLogin(); });
  $("#theme").addEventListener("click", () => {
    const order = ["auto", "light", "dark"];
    LS.setItem("theme", order[(order.indexOf(LS.getItem("theme") || "auto") + 1) % 3]);
    applyTheme();
  });
  $("#lang").addEventListener("click", () => {
    LANG = LANG === "de" ? "en" : "de";
    LS.setItem("lang", LANG);
    applyTexts();
    S.listKey = ""; S.detailKey = "";
    renderTree(); loadUsage(); route();
  });
  $("#dlg-cancel").addEventListener("click", (e) => { e.preventDefault(); $("#dlg").close("cancel"); });
  $("#dlg").addEventListener("close", () => { const d = dlgDone; dlgDone = null; if (d) d($("#dlg").returnValue); });
  setupDrop();
  setupSearch();
}

applyTheme();
applyTexts();
setupLogin();
setupApp();
start();
