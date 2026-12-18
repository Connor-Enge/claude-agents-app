// The Agents app's page. It polls the local server for what every agent is doing and
// draws it; nothing here is trusted as HTML except what markdown() builds from escaped text.
(() => {
"use strict";

const meta = n => document.querySelector(`meta[name="${n}"]`).content;
const TOKEN = meta("vibe-token"), FTOKEN = meta("vibe-ftoken");
const params = new URLSearchParams(location.search);
const PEEK = Boolean(params.get("peek"));
const WS = (params.get("ws") || "").replace(/[^\w-]/g, "");      // this window shows one named set of folders ("" = every agent)               // a test copy looking on: it must not send notifications of its own
if (params.get("theme")) document.documentElement.dataset.theme = params.get("theme");
const APP = window.agentsApp || null;                 // present inside the desktop app (notifications, menus)
if (APP) document.documentElement.classList.add("in-app");
const $ = id => document.getElementById(id);
const keep = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { /* private window */ } return null; };

// The replies typed most often across past conversations, one tap each.
// Choices about how the app behaves, set in Settings and kept on this Mac.
const PREF_DEFAULT = {quick: ["continue", "progress?", "link me", "show me a screenshot", "yes, do it"], busyEnter: "queue", slash: true,
  alertDone: true, alertAsk: true, alertQuiet: true, quietMin: 15, notify: true, brief: true, briefMin: 10, cards: 12};
const PREF = Object.assign({}, PREF_DEFAULT, (() => { try { return JSON.parse(localStorage.getItem("vibe-prefs") || "{}"); } catch (e) { return {}; } })());
const VIEWS = ["desk", "focus", "wall", "history"];

const S = {
  agents: [], fetchedAt: 0, spent: 0, helpers: 0, booted: false, cards: {}, handled: [], ideas: [], windows: [], orders: "",
  view: VIEWS.includes(params.get("view")) ? params.get("view") : "focus",
  sel: params.get("sel") ? +params.get("sel") : null,
  mode: keep("vibe-mode2") === "terminal" ? "terminal" : "talk", modeFor: {},      // agents open on the conversation unless he chose the terminal (a new key: the old one was set before this was a choice)
  inspector: keep("vibe-inspector") !== "0",
  detail: null, detailRev: "", detailAt: 0, ipaneSig: "",
  follow: keep("vibe-follow") !== "0", lastHere: null, more: {}, seenAt: +keep("vibe-seen") || Date.now(), awayFrom: 0, asks: new Map(), quiets: new Set(), fit: keep("vibe-fit") === "actual" ? "actual" : "desktop",
  pending: null,        // {title} or {sid}: an agent that was just started, moved or reopened; select it when it appears
  groups: new Map(),    // pid -> last seen state, to notice an agent finishing
  failedSeen: new Set(),  // starts that failed and have been reported
};

function el(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? (k.startsWith("aria-") ? "true" : "") : v);   // aria states are the word "true"; the styles look for it
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) n.append(kid);
  return n;
}
// Fill an element: lists are unpacked and missing entries dropped. (The browser's own replaceChildren
// would print a list as "[object HTMLDivElement]" and a missing entry as "null".)
const put = (node, ...kids) => node.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));
function svg(tag, attrs, ...kids) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) n.setAttribute(k, v);
  n.append(...kids);
  return n;
}

async function api(path, body) {
  const r = await fetch(path, {
    signal: AbortSignal.timeout(body ? 90000 : 15000),      // never wait for ever: a request can go unanswered across a sleep
    method: body ? "POST" : "GET",
    headers: Object.assign({"X-Vibe-Token": TOKEN}, body ? {"Content-Type": "application/json"} : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 403) {            // the server restarted and has a new key: reload to pick it up
    const last = +sessionStorage.getItem("vibe-reload") || 0;
    if (Date.now() - last > 10000) { sessionStorage.setItem("vibe-reload", Date.now()); location.reload(); }
    throw new Error("This page is out of date. Reload it.");
  }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

let toastTimer, toastGo = null;
function toast(text, error, go, stay) {        // stay: keep it up until it is clicked
  if (!text) return;
  const t = $("toast");
  t.textContent = text;
  t.className = "toast show" + (error ? " error" : "");
  toastGo = go || null;
  clearTimeout(toastTimer);
  if (!stay) toastTimer = setTimeout(() => { t.className = "toast"; }, error || go ? 6000 : 2200);
}
$("toast").addEventListener("click", () => { if (toastGo) toastGo(); $("toast").className = "toast"; });
const act = (name, body) => api("/api/" + name, body).then(r => { toast(r.ok); return r; }, e => { toast(e.message, true); return null; });

// ---------------------------------------------------------------- wording
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
function ago(ms) {            // "14 min", "2 h 5 min", "3 days"
  if (ms == null) return "";
  const m = Math.floor(ms / 60000);
  if (m < 1) return "just now";
  if (m < 60) return m + " min";
  const h = Math.floor(m / 60);
  if (h < 24) return h + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
  const d = Math.floor(h / 24);
  return d + (d === 1 ? " day" : " days");
}
function brief(ms) {          // "now", "14m", "2h 5m", "3d"
  const m = Math.floor(ms / 60000);
  if (m < 1) return "now";
  if (m < 60) return m + "m";
  const h = Math.floor(m / 60);
  if (h < 24) return h + "h" + (m % 60 && h < 3 ? " " + (m % 60) + "m" : "");
  return Math.floor(h / 24) + "d";
}
const span = secs => secs < 60 ? Math.max(1, Math.round(secs)) + " sec" : ago(secs * 1000);
const sinceWords = ms => ms < 60000 ? "just now" : ago(ms) + " ago";     // "finished 5 min ago", never "just now ago"
const forWords = ms => ms < 60000 ? "a moment" : ago(ms);                 // "working for 5 min", never "for just now"
function clock(at) {
  if (!at) return "";
  const d = new Date(at * 1000), now = new Date();
  const time = d.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"}).toLowerCase();
  return d.toDateString() === now.toDateString() ? time : d.toLocaleDateString([], {month: "short", day: "numeric"}) + ", " + time;
}
const money = n => n == null ? "" : "$" + (n >= 100 ? Math.round(n).toLocaleString() : n.toFixed(2));
const live = ms => ms + (Date.now() - S.fetchedAt);
const plain = s => (s || "").replace(/```[\s\S]*?```/g, " ").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
  .replace(/[#*`>|_]/g, "").replace(/\s+/g, " ").trim();
const many = (n, one, more) => n + " " + (n === 1 ? one : more || one + "s");
const has = (a, feature) => (a.features || []).includes(feature);      // what the program this agent runs on can do (engines/README.md)

function chips(a) {
  const out = [];
  if (a.ready === "ready") out.push(["good", "Ready for review"]);
  else if (a.ready === "notready") out.push(["bad", "Not ready"]);
  else if (a.ready === "stale") out.push(["warn", "Ready check out of date"]);
  else if (a.ready === "skipped") out.push(["warn", "Ready check skipped"]);
  if (a.pr && a.pr !== "no PR yet")
    out.push([/failing|changes requested/.test(a.pr) ? "bad" : /approved|merged|passing/.test(a.pr) ? "good" : "", cap(a.pr)]);
  if (a.size) out.push(["", cap(a.size) + " change"]);
  return out;
}

// ---------------------------------------------------------------- markdown
// Escapes everything first and only ever emits its own tags, so text an agent
// wrote can't inject markup.
const esc = s => s.replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push("<code>" + esc(c) + "</code>"); return "\u0000" + (codes.length - 1) + "\u0000"; });
  s = esc(s);
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+[^\s<).,;:!?])/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>").replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[\s(])\*([^*\s][^*\n]*)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => codes[+i]);
}
const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const isRule = s => /^\s*([-*_])\s*(\1\s*){2,}$/.test(s);
const isTableRule = s => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(s);
const cells = s => s.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
function markdown(src) {
  const lines = src.replace(/\r\n?/g, "\n").split("\n"), out = [];
  const tableAt = i => lines[i].includes("|") && i + 1 < lines.length && isTableRule(lines[i + 1]);
  let i = 0, m;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const buf = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) buf.push(lines[i]);
      i++;
      out.push("<pre><code>" + esc(buf.join("\n")) + "</code></pre>");
    } else if (tableAt(i)) {
      const head = cells(line), rows = [];
      for (i += 2; i < lines.length && lines[i].trim() && lines[i].includes("|"); i++) rows.push(cells(lines[i]));
      out.push('<div class="tablewrap"><table><thead><tr>' + head.map(c => "<th>" + inline(c) + "</th>").join("") +
        "</tr></thead><tbody>" + rows.map(r => "<tr>" + head.map((_, k) => "<td>" + inline(r[k] || "") + "</td>").join("") + "</tr>").join("") +
        "</tbody></table></div>");
    } else if ((m = /^(#{1,6})\s+(.*)$/.exec(line))) {
      const level = Math.min(m[1].length + 1, 5);
      out.push(`<h${level}>${inline(m[2])}</h${level}>`);
      i++;
    } else if (isRule(line)) {
      out.push("<hr>");
      i++;
    } else if (/^\s*>/.test(line)) {
      const buf = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) buf.push(lines[i].replace(/^\s*>\s?/, ""));
      out.push("<blockquote>" + markdown(buf.join("\n")) + "</blockquote>");
    } else if (LIST.test(line)) {
      const items = [];
      for (; i < lines.length; i++) {
        if ((m = LIST.exec(lines[i])) && !isRule(lines[i])) {
          const box = /^\[( |x|X)\]\s+(.*)$/.exec(m[3]);
          items.push({indent: m[1].length, ordered: /\d/.test(m[2]), text: box ? (box[1] === " " ? "☐ " : "☑ ") + box[2] : m[3]});
        } else if (items.length && /^\s{2,}\S/.test(lines[i])) items[items.length - 1].text += " " + lines[i].trim();
        else break;
      }
      let html = "";
      const stack = [];
      for (const it of items) {
        while (stack.length && it.indent < stack[stack.length - 1].indent) html += "</li></" + stack.pop().tag + ">";
        if (!stack.length || it.indent > stack[stack.length - 1].indent) {
          stack.push({indent: it.indent, tag: it.ordered ? "ol" : "ul"});
          html += "<" + stack[stack.length - 1].tag + "><li>" + inline(it.text);
        } else html += "</li><li>" + inline(it.text);
      }
      while (stack.length) html += "</li></" + stack.pop().tag + ">";
      out.push(html);
    } else if (!line.trim()) {
      i++;
    } else {
      const buf = [line];
      for (i++; i < lines.length && lines[i].trim() && !/^\s*```/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i]) &&
           !LIST.test(lines[i]) && !/^\s*>/.test(lines[i]) && !tableAt(i); i++) buf.push(lines[i]);
      out.push("<p>" + inline(buf.join(" ")) + "</p>");
    }
  }
  return out.join("\n");
}

function csv(text, sep) {
  const rows = [[]];
  let cell = "", quoted = false;
  for (let i = 0; i < text.length && rows.length <= 201; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === sep) { rows[rows.length - 1].push(cell); cell = ""; }
    else if (c === "\n") { rows[rows.length - 1].push(cell); cell = ""; rows.push([]); }
    else if (c !== "\r") cell += c;
  }
  if (cell || rows[rows.length - 1].length) rows[rows.length - 1].push(cell);
  return rows.filter(r => r.length);
}

// ---------------------------------------------------------------- how it looks
// Text sizes, the terminal's font, and light or dark: chosen in the Appearance panel, kept on this Mac.
const LOOK_DEFAULT = {theme: "system", term: 13, termFont: "", read: 14};
const LOOK = Object.assign({}, LOOK_DEFAULT, (() => { try { return JSON.parse(keep("vibe-look") || "{}"); } catch (e) { return {}; } })());
const TERM_FONTS = ["Menlo", "Monaco", "JetBrains Mono", "Fira Code", "Source Code Pro", "IBM Plex Mono", "Cascadia Code", "Berkeley Mono", "Hack", "Courier New"];
const termFamily = () => (LOOK.termFont ? `"${LOOK.termFont}", ` : "") + '"SF Mono", ui-monospace, Menlo, monospace';
function hasFont(name) {      // installed on this Mac? (text set in a missing font falls back, and the two fallbacks differ in width)
  const c = hasFont.c || (hasFont.c = document.createElement("canvas").getContext("2d"));
  const wide = family => { c.font = "40px " + family; return c.measureText("mmmmmmmmlli10OQ@#").width; };
  return wide(`"${name}", serif`) === wide(`"${name}", monospace`);
}
function applyLook() {
  const root = document.documentElement;
  if (!params.get("theme")) { if (LOOK.theme === "light" || LOOK.theme === "dark") root.dataset.theme = LOOK.theme; else delete root.dataset.theme; }
  root.style.setProperty("--read", LOOK.read + "px");
  let t = null;
  try { t = T; } catch (e) { /* the terminal isn't set up yet on first run */ }
  if (t) { t.term.options.fontSize = LOOK.term; t.term.options.fontFamily = termFamily(); requestAnimationFrame(() => t.fit()); }
}
function setLook(changes) {
  Object.assign(LOOK, changes);
  keep("vibe-look", JSON.stringify(LOOK));
  applyLook(); drawLook();
}
function drawLook() {
  const step = (k, min, max) => el("div", {class: "stepper"},
    el("button", {type: "button", text: "−", title: "Smaller", "aria-label": "Smaller", disabled: LOOK[k] <= min, onclick: () => setLook({[k]: LOOK[k] - 1})}),
    el("output", {text: LOOK[k] + " px"}),
    el("button", {type: "button", text: "+", title: "Larger", "aria-label": "Larger", disabled: LOOK[k] >= max, onclick: () => setLook({[k]: LOOK[k] + 1})}));
  const row = (title, sub, control, sample) => el("div", {class: "look-row"}, el("div", {}, el("b", {text: title}), el("small", {text: sub})), control, sample);
  const fonts = TERM_FONTS.filter(hasFont);
  const termSample = el("div", {class: "sample term", text: "❯ claude   Reading 3 files… 0123456789  ->  !="});
  termSample.style.font = `${LOOK.term}px/1.4 ${termFamily()}`;
  put($("look-body"), 
    row("Light or dark", "Follow the Mac, or always one", el("div", {class: "pills"}, [["system", "Follow the Mac"], ["light", "Light"], ["dark", "Dark"]].map(([k, text]) =>
      el("button", {type: "button", text, "aria-pressed": LOOK.theme === k, onclick: () => setLook({theme: k})})))),
    row("Terminal text size", "The agent's live terminal", step("term", 10, 22)),
    row("Terminal font", fonts.length ? "Fonts for code that are installed on this Mac" : "No other code fonts are installed on this Mac",
      el("select", {onchange: e => setLook({termFont: e.target.value})}, el("option", {value: "", text: "SF Mono (the usual)", selected: !LOOK.termFont}),
        fonts.map(f => el("option", {value: f, text: f, selected: LOOK.termFont === f}))), termSample),
    row("Reading text size", "Conversations, documents and the message box", step("read", 12, 22),
      el("div", {class: "sample read", text: "The boxed layout is fixed and live on the pod. I checked all 30 page types at desktop and phone width."})));
  const same = Object.keys(LOOK_DEFAULT).every(k => LOOK[k] === LOOK_DEFAULT[k]);
  $("look-reset").disabled = same;
}
function openLook() {
  if (document.querySelector("dialog[open]")) return;
  closeMenu();
  drawLook();
  $("look").showModal();
}
function setPref(changes) {
  Object.assign(PREF, changes);
  keep("vibe-prefs", JSON.stringify(PREF));
  drawPrefs();
  S.quiets.clear(); M.sig = "";
  const a = current();
  if (ST) { drawQuick(); ST.qsig = ""; }
  if (a && S.view === "focus") { renderStage(a); renderInspector(); }
}
// Settings, in tabs. Each tab is a list of row builders: to add a setting, push one onto its tab's rows,
// e.g. prefTab("sending").rows.push(k => k.row("Daily limit", k.pills("limit", [["$50", 50], ["$100", 100]]))).
// k gives the builders every tab uses: group, row, pills (a choice kept in PREF), sw (an on/off kept in PREF), go (opens a panel).
const PREF_TABS = [
  {id: "look", name: "Look", blurb: "Text, fonts, light or dark, what opens first", rows: [
    k => k.group("How things look", el("div", {class: "prefs-links"}, k.go("Appearance: text size, fonts, light or dark", openLook), k.go("Conversation view: what it shows and its style", openConv))),
    k => k.group("Opening an agent",
      k.row("Show first", el("div", {class: "pills"}, [["Conversation", "talk"], ["Terminal", "terminal"]].map(([text, v]) =>
        el("button", {type: "button", text, "aria-pressed": S.mode === v, onclick: () => { S.mode = v; keep("vibe-mode2", v); S.modeFor = {}; S.bodySig = ""; drawPrefs(); }})))),
      el("p", {class: "conv-hint", text: "Switching with the tabs above an agent changes this too. The other one is always a click away."})),
    k => k.group("What it made", k.row("Cards shown before “Show all”", k.pills("cards", [["6", 6], ["12", 12], ["24", 24], ["48", 48]]))),
    k => windowsGroup(k.group)]},
  {id: "sending", name: "Sending", blurb: "Enter, commands, quick replies", rows: [
    k => k.group("Sending",
      k.row("Enter, while the agent is busy", k.pills("busyEnter", [["Lines it up", "queue"], ["Sends it now", "now"]])),
      k.sw("slash", "Suggest commands when I type /", "Every Claude Code command and skill, with what it does"),
      el("div", {class: "prefs-block"}, el("b", {text: "Quick replies"}), el("small", {text: "One per line. They sit above the message box; a tap sends one."}),
        el("textarea", {class: "quick-edit", rows: String(Math.max(3, PREF.quick.length + 1)), text: PREF.quick.join("\n"), spellcheck: "false",
          onchange: e => setPref({quick: e.target.value.split("\n").map(x => x.trim()).filter(Boolean).slice(0, 12)})})))]},
  {id: "alerts", name: "Alerts", blurb: "When it tells you, and how", rows: [
    k => k.group("Alerts",
      k.sw("alertDone", "When an agent finishes and is waiting on me"),
      k.sw("alertAsk", "When an agent asks me a question"),
      k.sw("alertQuiet", "When a working agent goes quiet"),
      PREF.alertQuiet ? k.row("Quiet for", k.pills("quietMin", [["5 min", 5], ["15 min", 15], ["30 min", 30], ["1 h", 60]])) : null,
      k.sw("notify", "Also as a Mac notification when the app isn't in front"),
      k.sw("brief", "Catch me up when I come back"),
      PREF.brief ? k.row("After being away", k.pills("briefMin", [["5 min", 5], ["10 min", 10], ["30 min", 30], ["1 h", 60]])) : null),
    k => spendGroup(k.group, k.row)]},
  {id: "accounts", name: "Accounts", blurb: "The plans your agents run on", rows: [k => accountsGroup(k.group, k.row)]},
  {id: "manager", name: "Manager", blurb: "What it watches and may do", rows: [k => watchGroup(k.group, k.row)]},
  {id: "health", name: "Is everything working?", blurb: "Accounts, phone, daily checks, disk", rows: [k => healthPane()]},
];
const prefTab = id => PREF_TABS.find(t => t.id === id);
let PREF_AT = "look";
function drawPrefs() {
  if (!$("prefs").open) return;
  const pills = (k, opts) => el("div", {class: "pills"}, opts.map(([text, v]) => el("button", {type: "button", text, "aria-pressed": PREF[k] === v, onclick: () => setPref({[k]: v})})));
  const sw = (k, title, sub) => el("label", {class: "sw"}, el("input", {type: "checkbox", checked: PREF[k], onchange: e => setPref({[k]: e.target.checked})}), el("span", {}, el("b", {text: title}), sub ? el("small", {text: sub}) : null));
  const group = (title, ...kids) => el("section", {class: "conv-group"}, el("div", {class: "kicker", text: title}), kids);
  const row = (title, control) => el("div", {class: "conv-row"}, el("b", {text: title}), control);
  const go = (text, open) => el("button", {type: "button", class: "btn quiet", text, onclick: () => { $("prefs").close(); open(); }});
  const kit = {group, row, pills, sw, go};
  const tab = prefTab(PREF_AT) || PREF_TABS[0];
  const worst = HEALTH.data ? HEALTH.data.worst : "good";
  put($("prefs-tabs"), PREF_TABS.map(t => el("button", {type: "button", class: "start" + (t.id === "health" && worst !== "good" ? " hflag " + worst : ""), "aria-pressed": t.id === tab.id,
    onclick: () => { PREF_AT = t.id; $("prefs-body").scrollTop = 0; drawPrefs(); if (t.id === "health") loadHealth(true); }},
    el("b", {}, t.id === "health" && HEALTH.data ? el("span", {class: "hdot inline " + worst}) : null, t.name), el("span", {text: t.blurb}))));
  $("prefs-title").textContent = tab.id === "health" ? "Is everything working?" : tab.name;
  const keepAt = $("prefs-body").scrollTop;
  put($("prefs-body"), tab.rows.map(f => f(kit)));
  $("prefs-body").scrollTop = keepAt;
  $("prefs-reset").hidden = tab.id === "health" || tab.id === "accounts" || tab.id === "manager";
  $("prefs-reset").disabled = JSON.stringify(PREF) === JSON.stringify(Object.assign({}, PREF, PREF_DEFAULT)) && S.mode === "talk";
}
function openPrefs(tab) {
  if (document.querySelector("dialog[open]")) return;
  WRULES = null; WINS = null;
  if (typeof tab === "string" && prefTab(tab)) PREF_AT = tab;
  else if (HEALTH.data && HEALTH.data.worst === "bad") PREF_AT = "health";      // something is broken: show that first
  closeMenu();
  $("prefs").showModal();
  drawPrefs();
  loadHealth(true);
}

// ---- is everything working? Checked by the server without spending anything; a dot on Settings when not.
const HEALTH = {data: null, at: 0, busy: false};
async function loadHealth(now) {
  if (HEALTH.busy || (!now && Date.now() - HEALTH.at < 60000)) return;
  HEALTH.busy = true;
  try { HEALTH.data = await api("/api/health"); HEALTH.at = Date.now(); } catch (e) { /* the next tick tries again */ }
  HEALTH.busy = false;
  drawHealthDot();
  if ($("prefs").open && !$("prefs").contains(document.activeElement && document.activeElement.matches("input, textarea") ? document.activeElement : null)) drawPrefs();
}
function drawHealthDot() {
  const d = HEALTH.data, dot = $("health-dot");
  const bad = d ? d.checks.filter(c => c.state !== "good") : [];
  dot.hidden = !bad.length;
  dot.className = "hdot " + (d ? d.worst : "");
  $("prefs-open").title = bad.length ? `Settings. ${many(bad.length, "thing needs", "things need")} a look: ` + bad.map(c => c.what).join(" ")
                                     : "Settings: sending, quick replies, alerts, and how everything looks";
}
function healthPane() {
  const d = HEALTH.data;
  if (!d) return el("div", {class: "empty"}, el("strong", {text: "Checking…"}), "This takes a second.");
  const bad = d.checks.filter(c => c.state === "bad").length, warn = d.checks.filter(c => c.state === "warn").length;
  const word = {good: "Working", warn: "Worth a look", bad: "Not working"};
  const doIt = c => c.act && c.act.tab ? el("button", {class: "btn quiet", type: "button", text: "Go to " + prefTab(c.act.tab).name, onclick: () => { PREF_AT = c.act.tab; drawPrefs(); }})
    : c.act && c.act.do === "phone-reach" ? el("button", {class: "btn primary", type: "button", text: "Switch them on", onclick: () => act("phone-reach", {on: true}).then(() => loadHealth(true))}) : null;
  return [
    el("div", {class: "health-sum " + d.worst},
      el("span", {class: "hdot big " + d.worst}),
      el("div", {}, el("b", {text: bad ? `${many(bad, "thing isn't", "things aren't")} working` + (warn ? `, ${warn} worth a look` : "") : warn ? `Everything works. ${many(warn, "thing is", "things are")} worth a look.` : "Everything is working."}),
        el("small", {text: "Checked " + clock(d.at) + ". Nothing here spends money: no agent or model is run to check."})),
      el("button", {class: "btn quiet", type: "button", text: HEALTH.busy ? "Checking…" : "Check again", disabled: HEALTH.busy, onclick: () => { HEALTH.at = 0; loadHealth(true); }})),
    el("div", {class: "health-list"}, d.checks.map(c => el("div", {class: "hrow " + c.state},
      el("span", {class: "hdot " + c.state, title: word[c.state]}),
      el("div", {class: "hwhat"}, el("span", {text: c.what}), c.state !== "good" && c.fix ? el("small", {text: c.fix}) : null),
      c.state !== "good" ? doIt(c) : null)))];
}
$("prefs-open").addEventListener("click", () => openPrefs());
$("prefs-reset").addEventListener("click", () => { S.mode = "talk"; keep("vibe-mode2", "talk"); S.modeFor = {}; S.bodySig = ""; setPref(JSON.parse(JSON.stringify(PREF_DEFAULT))); });
$("prefs-done").addEventListener("click", () => $("prefs").close());
$("prefs").addEventListener("click", e => { if (e.target === $("prefs")) $("prefs").close(); });
$("look-reset").addEventListener("click", () => setLook(LOOK_DEFAULT));
$("look-done").addEventListener("click", () => $("look").close());
$("look").addEventListener("click", e => { if (e.target === $("look")) $("look").close(); });
applyLook();

// ---------------------------------------------------------------- top bar
const current = () => S.agents.find(a => a.pid === S.sel) || (S.allAgents || []).find(a => a.pid === S.sel && a.helper) || null;     // a helper is not listed, but can still be opened
// What each agent wants from you, worked out once by the server and used everywhere (the Manager header, the Focus
// rail, the Wall, the Dock badge): decide (a question for you), look (it finished something you have not opened), idle, working.
const needOf = a => a.need || (a.group === "working" ? "working" : a.hush ? "idle" : "look");
// The same words for an agent's state on every tab, from the server's one answer to "what needs me".
const stateWords = a => { const n = needOf(a); return a.signin ? "Needs you to finish signing in" : a.asking ? "Asking you a question" : n === "decide" ? "Needs your decision"
  : n === "look" ? "Finished, look when you can" : n === "working" ? cap(a.label || "working") : "Idle, stopped"; };
const waitingList = () => S.agents.filter(a => needOf(a) === "decide");
const lookList = () => S.agents.filter(a => needOf(a) === "look");

function renderTop() {
  const waiting = waitingList().length;
  document.title = (waiting ? `(${waiting}) ` : "") + "Agents";      // the Dock badge reads this number
  const color = waiting ? "%23C79A2E" : "%232E7D4F";
  $("favicon").href = `data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><circle cx='8' cy='8' r='6' fill='${color}'/></svg>`;
  for (const b of document.querySelectorAll(".views button")) b.setAttribute("aria-pressed", b.dataset.view === S.view);
  const day = $("day");
  day.replaceChildren();
  drawSpendTop(day);
}

// ---------------------------------------------------------------- spend: today, the pace right now, the limit
// Worked out on the server from every conversation file on this Mac (spend.py): list prices on the tokens used.
const cash = n => n == null ? "" : "$" + (n >= 10 ? Math.round(n).toLocaleString() : n.toFixed(2));
const toks = n => n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M tokens" : n >= 1e3 ? Math.round(n / 1e3) + "k tokens" : many(n, "token");
function spendLevel() {           // "over" the limit, on a "pace" to pass it, or ""
  const v = S.spend, lim = (S.spendCfg || {}).limit;
  if (!v || !lim) return "";
  return v.today >= lim ? "over" : v.projected >= lim ? "pace" : "";
}
function drawSpendTop(day) {
  const v = S.spend;
  if (!v) { if (S.spent) day.append(el("b", {text: money(S.spent)}), " spent by open agents"); return; }      // until the first count is in
  const lvl = spendLevel(), lim = (S.spendCfg || {}).limit;
  const tip = `Spent today on this Mac, all agents and their helpers, at list prices: ${money(v.today)}. Right now ${money(v.per_hour)} an hour (the last 30 minutes, doubled).`
    + (lvl === "over" ? ` Past your ${money(lim)} daily limit.` : lvl === "pace" ? ` At this pace today would pass your ${money(lim)} limit.` : "") + " Click for who is spending it.";
  day.append(el("button", {type: "button", class: "spend-top" + (lvl ? " " + lvl : ""), "aria-expanded": Boolean(SP.node), title: tip, onclick: e => openSpend(e.currentTarget)},
    el("b", {text: cash(v.today)}), " today", el("span", {class: "sep", text: "·"}), el("b", {text: cash(v.per_hour)}), "/h"));
  if (SP.node) drawSpend();
}
const SP = {node: null, anchor: null};
function closeSpend() { if (SP.node) { SP.node.remove(); SP.node = null; const b = document.querySelector(".spend-top"); if (b) b.setAttribute("aria-expanded", "false"); } }
function openSpend(anchor) {
  if (SP.node) return closeSpend();
  closeMenu();
  SP.anchor = anchor;
  SP.node = el("div", {class: "menu spend-pop", role: "dialog", "aria-label": "Spend today"});
  document.body.append(SP.node);
  anchor.setAttribute("aria-expanded", "true");
  drawSpend();
}
function openAgentFromSpend(r) {
  const a = S.agents.find(x => x.sid === r.sid) || (S.allAgents || []).find(x => x.sid === r.sid);
  if (!a) return;
  closeSpend(); select(a.pid, true); setView("focus");
}
function spendRow(r, value, sub) {
  const can = r.open && S.agents.some(x => x.sid === r.sid);
  return el(can ? "button" : "div", {class: "sp-row" + (can ? " go" : ""), type: can ? "button" : null, title: can ? "Open " + r.title : null, onclick: can ? () => openAgentFromSpend(r) : null},
    el("span", {class: "sp-name"}, el("b", {text: r.title}), sub ? el("small", {text: sub}) : null), el("span", {class: "sp-num", text: value}));
}
function planLines(p) {           // what one plan has used: dollars where they can be worked out, else tokens
  return p.priced ? [["Today", money(p.today)], ["Last 5 hours", money(p.five)], ["Last 7 days", money(p.week)]]
    : [["Today", toks(p.tok_today)], ["Last 5 hours", toks(p.tok_five)], ["Last 7 days", toks(p.tok_week)]];
}
const PLAN_NOTE = "Worked out from the tokens each agent used, at list prices: an equivalent, not a bill. Your plans' real limits can't be read from here.";
function drawSpend() {
  const v = S.spend, cfg = S.spendCfg || {}, box = SP.node;
  if (!v || !box) return closeSpend();
  const top = box.scrollTop, lvl = spendLevel();
  const lim = cfg.limit;
  const limitLine = lim ? (lvl === "over" ? `Past your ${money(lim)} daily limit.` : lvl === "pace" ? `At this pace today ends near ${money(v.projected)}, past your ${money(lim)} limit.` : `Your daily limit is ${money(lim)}. At this pace today ends near ${money(v.projected)}.`) : "";
  const agents = v.agents || [], shown = agents.slice(0, 10), rest = agents.slice(10);
  const many1 = (v.plans || []).length > 1;
  put(box,
    el("div", {class: "sp-hero" + (lvl ? " " + lvl : "")}, el("div", {class: "sp-big"}, el("b", {text: money(v.today)}), el("span", {text: "today"})),
      el("div", {class: "sp-rate"}, el("b", {text: money(v.per_hour) + " an hour"}), " right now", el("small", {text: "The last 30 minutes, doubled. Everything on this Mac since midnight: every agent, closed ones too, their helpers, the manager and background runs."})),
      limitLine ? el("div", {class: "sp-limit", text: limitLine}) : null),
    v.top && v.top.length ? el("section", {class: "sp-sect"}, el("div", {class: "kicker", text: "Spending most right now"}),
      v.top.map(r => spendRow(r, money(r.per_hour) + "/h", money(r.hour) + " in the last hour"))) : null,
    agents.length ? el("section", {class: "sp-sect"}, el("div", {class: "kicker", text: "Today by agent"}),
      shown.map(r => spendRow(r, !r.priced && !r.today ? toks(r.tokens) : r.today < 0.01 ? "under $0.01" : money(r.today), [r.open || !r.sid || r.title === "A closed conversation" ? "" : "closed", r.helpers >= 0.01 ? money(r.helpers) + " by its helpers" : "", r.priced ? "" : toks(r.tokens)].filter(Boolean).join(" · "))),
      rest.length ? el("div", {class: "sp-row dim"}, el("span", {class: "sp-name"}, el("b", {text: "and " + rest.length + " more"})), el("span", {class: "sp-num", text: (t => t < 0.01 ? "under $0.01" : money(t))(rest.reduce((t, r) => t + r.today, 0))})) : null) : null,
    (v.plans || []).length ? el("section", {class: "sp-sect"}, el("div", {class: "kicker", text: many1 ? "By plan" : "Your plan"}),
      v.plans.map(p => el("div", {class: "sp-plan"}, el("div", {class: "sp-pname"}, el("b", {text: p.name}), el("small", {text: [p.agents ? many(p.agents, "agent") + " open" : "no agents open", p.priced ? "" : "tokens only: no list price for its models here", v.least === p.id ? "least used right now" : ""].filter(Boolean).join(" · ")})),
        el("div", {class: "sp-grid"}, planLines(p).map(([k, n]) => el("span", {}, el("small", {text: k}), el("b", {text: n})))))),
      el("p", {class: "sp-fine", text: PLAN_NOTE})) : null,
    el("section", {class: "sp-sect sp-foot"},
      S.spent ? el("div", {class: "sp-kv"}, el("span", {text: "Open agents, whole lifetime"}), el("b", {text: money(S.spent)})) : null,
      v.reads && v.reads.n ? el("div", {class: "sp-kv"}, el("span", {text: `Manager's reads today (${v.reads.n})`}), el("b", {text: money(v.reads.cost || 0)})) : null,
      el("button", {type: "button", class: "linkish", text: lim ? "Change the daily limit" : "Set a daily limit", onclick: () => { closeSpend(); openPrefs("alerts"); requestAnimationFrame(() => { const g = document.getElementById("spend-prefs"); if (g) g.scrollIntoView({block: "start"}); }); }})));
  const r = SP.anchor && SP.anchor.isConnected ? SP.anchor.getBoundingClientRect() : (document.querySelector(".spend-top") || document.body).getBoundingClientRect();
  box.style.top = r.bottom + 8 + "px";
  box.style.left = Math.max(12, Math.min(window.innerWidth - box.offsetWidth - 12, r.right - box.offsetWidth)) + "px";
  box.scrollTop = top;
}
document.addEventListener("mousedown", e => { if (SP.node && !SP.node.contains(e.target) && !e.target.closest(".spend-top")) closeSpend(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && SP.node) { e.stopPropagation(); closeSpend(); } }, true);
window.addEventListener("resize", () => { if (SP.node) drawSpend(); });
// Settings: the daily limit and the hourly amount for one agent. Kept on the server: the alert runs there, app open or not.
function spendGroup(group, row) {
  const cfg = S.spendCfg || {}, v = S.spend;
  const save = body => act("spend-settings", body).then(r => { clearTimeout(timer); tick().then(drawPrefs); return r; });
  const dollars = (k, ph, label) => el("span", {class: "sp-input"}, el("span", {text: "$"}), el("input", {type: "number", min: "1", step: "1", inputmode: "decimal", placeholder: ph, "aria-label": label,
    value: cfg[k] == null ? "" : String(Math.round(cfg[k] * 100) / 100),
    onchange: e => { const t = e.target.value.trim(); if (t && !(+t > 0)) { toast("Give an amount above $0, or leave it empty for none.", true); return; } save({[k]: t ? +t : null}); }}));
  const g = group("Spending",
    el("p", {class: "conv-hint", text: v ? `Today so far: ${money(v.today)}, ${money(v.per_hour)} an hour right now. You hear about it once each time, here in the Manager tab, as a Mac notification, and on your phone if “Alert my phone” is on. Nothing is ever stopped for you.` : "You hear about it once each time, in the Manager tab, as a Mac notification, and on your phone if “Alert my phone” is on. Nothing is ever stopped for you."}),
    row("Daily limit", dollars("limit", "None", "Daily limit in dollars; empty for none")),
    cfg.limit ? el("label", {class: "sw"}, el("input", {type: "checkbox", checked: cfg.warn !== false, onchange: e => save({warn: e.target.checked})}),
      el("span", {}, el("b", {text: "Warn me when the pace would pass it"}), el("small", {text: "When today's spend so far, plus the last 30 minutes' pace until midnight, would go over the limit"}))) : null,
    row("Tell me when one agent spends more than this in an hour", dollars("hot", "Never", "Dollars in an hour for one agent; empty for never")),
    el("p", {class: "conv-hint", text: "Amounts are list prices worked out from the tokens used. On a subscription plan that is an equivalent, not a bill."}));
  g.id = "spend-prefs";
  return g;
}

function setView(view) {
  if (!VIEWS.includes(view)) return;
  S.view = view;
  for (const v of VIEWS) $(v).hidden = v !== view;
  closeSheet();
  renderTop();
  if (view === "wall") renderWall(true);
  if (view === "desk") renderDesk(true);
  if (view === "history") openHistory();
  if (view === "focus") { const a = current(); if (a) { renderStage(a); renderInspector(); } if (T) requestAnimationFrame(() => { if (T) { T.fit(); T.term.focus(); } }); }
}
for (const b of document.querySelectorAll(".views button")) b.addEventListener("click", () => setView(b.dataset.view));

// ---------------------------------------------------------------- the rail: who needs you, who is working
function sparkPath(vals, w, h) {
  const max = Math.max(4, ...vals), step = (w - 2) / (vals.length - 1);
  return vals.map((v, i) => (i ? "L" : "M") + (1 + i * step).toFixed(1) + " " + (h - 2 - (v / max) * (h - 5)).toFixed(1)).join(" ");
}

function renderHero() {
  const waiting = waitingList(), look = lookList(), working = S.agents.filter(a => needOf(a) === "working").length;
  const hero = $("hero");
  if (!S.agents.length) { hero.className = "hero clear"; put(hero, el("div", {class: "count", text: "0"}), el("div", {class: "what", text: "agents running"})); return; }
  hero.className = "hero " + (waiting.length ? "waiting" : look.length ? "look" : "clear");
  const longest = waiting.length ? Math.max(...waiting.map(a => live(a.age))) : 0;
  const n = waiting.length || look.length || working;
  put(hero,
    el("div", {class: "count", text: String(n)}),
    el("div", {class: "what", text: waiting.length ? (n === 1 ? "needs your decision" : "need your decision") : look.length ? "finished, look when you can" : (n === 1 ? "agent working" : "agents working")}),
    waiting.length || look.length ? el("div", {class: "sub", text: [waiting.length ? `Longest wait ${forWords(longest)}` : "", waiting.length && look.length ? `${look.length} finished, look when you can` : "",
      working && !waiting.length ? `${working} working` : ""].filter(Boolean).join(" · ")}) : null);
}

const rows = new Map();
let railOrder = "";
function renderRail() {
  renderHero();
  const rail = $("rail"), seen = new Set(), order = [];
  let lastGroup = "";
  // Most pressing first: what needs you, then what is working right now, then finished, then idle. The number keys follow this order.
  const railTier = a => a.signin || a.asking || needOf(a) === "decide" ? 0 : a.group === "working" ? 1 : needOf(a) === "look" ? 2 : 3;
  const RAIL_HEADS = ["Needs you", "Working now", "Finished, to look at", "Idle"];
  S.agents = S.agents.map((a, i) => [a, i]).sort((x, y) => railTier(x[0]) - railTier(y[0]) || x[1] - y[1]).map(x => x[0]);
  const tiersUsed = new Set(S.agents.map(railTier));
  S.agents.forEach((a, i) => {
    seen.add(a.pid);
    let r = rows.get(a.pid);
    if (!r) {
      r = {dot: el("span", {class: "dot"}), title: el("b"), plan: el("span", {class: "plan", hidden: true}), helpers: el("span", {class: "helpers", hidden: true}), line: el("span", {class: "line"}),
           path: svg("path", {}), pill: el("span", {class: "pill"}), key: el("span", {class: "key"})};
      r.root = el("button", {class: "row", onclick: () => { select(a.pid, true); if (S.view !== "focus") setView("focus"); }},
        el("span", {class: "name"}, r.dot, r.title, r.plan, r.helpers), r.pill, r.line, r.spark = svg("svg", {class: "spark", viewBox: "0 0 62 20"}, r.path), r.key);
      rows.set(a.pid, r);
    }
    r.root.className = "row " + a.group + (a.manager ? " mgr" : "");
    r.root.setAttribute("aria-current", a.pid === S.sel);
    r.title.textContent = a.title;
    r.title.title = a.title;          // the whole name on hover when it is too long for the rail
    r.plan.hidden = !a.plan;          // only when there is more than one account
    r.plan.textContent = a.plan || "";
    r.plan.title = a.plan ? "Runs on the “" + a.plan + "” plan" : "";
    const waitingIdeas = (S.ideas || []).filter(i => i.sid === a.sid).length;
    r.helpers.hidden = !(a.helpers || a.queue.length || waitingIdeas);
    r.helpers.textContent = [waitingIdeas ? waitingIdeas + " suggested" : "", a.helpers ? "+" + a.helpers : "", a.queue.length ? a.queue.length + " next" : ""].filter(Boolean).join(" · ");
    r.helpers.title = [a.helpers ? many(a.helpers, "helper") + " running" : "", a.queue.length ? many(a.queue.length, "instruction") + " lined up" : ""].filter(Boolean).join(", ");
    if (a.signin) put(r.line, el("em", {class: "ask", text: "Finish signing in, in its terminal"}));
    else if (a.asking) put(r.line, el("em", {class: "ask", text: "Asking you a question"}));
    else if (needOf(a) === "decide") put(r.line, el("em", {class: "ask", text: "Needs your decision, in the Manager tab"}));
    else if (a.group === "working" && a.now) put(r.line, el("em", {text: (a.quiet >= 600 ? `Quiet ${brief(a.quiet * 1000)} · ` : "") + a.now}));
    else r.line.textContent = a.place + (a.snippet ? " · " + plain(a.snippet).slice(0, 140) : "");
    const busy = a.pulse.some(Boolean);
    r.spark.style.display = busy ? "" : "none";
    if (busy) r.path.setAttribute("d", sparkPath(a.pulse, 62, 20));
    r.pill.textContent = brief(live(a.age));
    r.pill.title = stateWords(a) + " for " + forWords(live(a.age));
    r.key.textContent = i < 9 ? String(i + 1) : "";
    const tier = railTier(a);
    if (tier !== lastGroup) {
      lastGroup = tier;
      if (tiersUsed.size > 1) order.push(["g:" + tier, () => el("div", {class: "group", text: RAIL_HEADS[tier]})]);
    }
    order.push(["a:" + a.pid, () => r.root]);
  });
  for (const [pid, r] of rows) if (!seen.has(pid)) { r.root.remove(); rows.delete(pid); }
  const sig = order.map(o => o[0]).join(",");
  if (sig !== railOrder) { railOrder = sig; put(rail, ...order.map(o => o[1]())); }
}

// ---------------------------------------------------------------- pictures and files on a message
// Paste a screenshot, drop files, or pick them. Each is copied to the app's attachments folder and
// handed to the agent with the message: pictures as attached images, other files by name to open.
const ATT = {};      // where the message is going ("a" + agent, or "start" for a starter) -> [{path, name, picture, url}]
const attOf = key => ATT[key] || (ATT[key] = []);
async function addFiles(key, files, redraw) {
  for (const file of files) {
    const kind = ((file.type || "image/png").split("/")[1] || "png").replace("jpeg", "jpg").replace(/[^a-z0-9]/gi, "").slice(0, 5) || "png";
    const name = file.name || `pasted-${new Date().toTimeString().slice(0, 8).replace(/:/g, "")}.${kind}`;
    try {
      const r = await fetch("/api/attach?name=" + encodeURIComponent(name), {method: "POST", headers: {"X-Vibe-Token": TOKEN, "Content-Type": "application/octet-stream"}, body: file});
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || "Couldn't attach that.");
      attOf(key).push({path: d.path, name: d.name, picture: d.picture, url: d.picture ? URL.createObjectURL(file) : ""});
    } catch (e) { toast(e.message, true); }
    redraw();
  }
}
function attChips(key, redraw) {
  const items = attOf(key);
  return items.map((x, i) => el("span", {class: "att", title: x.name}, x.picture ? el("img", {src: x.url, alt: ""}) : el("i", {text: (x.name.includes(".") ? x.name.split(".").pop() : "file").slice(0, 4)}),
    el("span", {text: x.name}), el("button", {type: "button", text: "✕", title: "Remove", "aria-label": "Remove " + x.name, onclick: () => { items.splice(i, 1); redraw(); }})));
}
const filesIn = e => [...((e.clipboardData || e.dataTransfer || {}).files || [])];
const clipIcon = () => svg("svg", {viewBox: "0 0 16 16", "aria-hidden": "true"}, svg("path", {d: "M13.2 7.4 7.9 12.7a3.1 3.1 0 0 1-4.4-4.4l5.6-5.6a2.1 2.1 0 0 1 3 3L6.6 11.2a1 1 0 0 1-1.5-1.5l4.8-4.8"}));

// ---------------------------------------------------------------- the stage: the selected agent
const modeOf = a => a.signin ? "terminal" : S.modeFor[a.pid] || (a.tmux ? S.mode : "talk");      // a sign-in terminal has no conversation yet
let ST = null;
function buildStage() {
  ST = {
    title: el("h2", {onclick: e => { const a = current(); if (a && ST.renaming !== a.pid && !e.target.closest("input, button")) startRename(a); }}),
    meta: el("div", {class: "meta"}), body: el("div", {class: "stage-body"}),
    quick: el("div", {class: "quick"}), aside: el("div", {class: "aside"}),
    box: el("textarea", {rows: "1", onkeydown: e => {
      if (SLASH.node && !e.isComposing) {         // the / menu is up: arrows move, Tab or Enter picks, Esc closes
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); SLASH.at = (SLASH.at + (e.key === "ArrowDown" ? 1 : SLASH.items.length - 1)) % SLASH.items.length; return drawSlash(); }
        if (e.key === "Tab" || (e.key === "Enter" && !e.metaKey && !e.altKey)) { e.preventDefault(); return pickSlash(SLASH.at); }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); return closeSlash(); }
      }
      if (e.key !== "Enter" || e.isComposing) return;
      if (e.altKey) { e.preventDefault(); send(undefined, "aside"); }                                              // ⌥↵ ask on the side
      else if (e.metaKey || e.ctrlKey) { e.preventDefault(); send(undefined, e.shiftKey ? "interrupt" : "now"); }      // ⌘↵ send now, ⇧⌘↵ interrupt first
      else if (!e.shiftKey) { e.preventDefault(); send(); }
    }, oninput: () => { grow(); saveDraft(); SLASH.at = 0; drawSlash(); }, onblur: () => setTimeout(closeSlash, 150)}),
    send: el("button", {class: "btn primary", text: "Send", title: "Send (Enter)", onclick: () => send()}),
    sendMore: el("button", {class: "btn primary sendmore", type: "button", text: "▾", title: "Other ways to send this", "aria-label": "Other ways to send this", onclick: e => sendMenu(e.currentTarget)}),
    stop: el("button", {class: "btn warn", text: "Interrupt", title: "Stop what it is doing (like pressing Esc)", onclick: () => act("stop", {pid: S.sel})}),
    more: el("button", {class: "btn quiet more", text: "•••", title: "More", "aria-label": "More actions", onclick: e => agentMenu(e.currentTarget)}),
    modes: {},
  };
  ST.tabs = el("div", {class: "modes"},
    ST.modes.terminal = el("button", {role: "tab", text: "Terminal", onclick: () => setMode("terminal", true)}),
    ST.modes.talk = el("button", {role: "tab", text: "Conversation", onclick: () => setMode("talk", true)}),
    ST.custom = el("button", {class: "custom", type: "button", title: "Customize the conversation: what it shows of the agent's work, how it looks, how it behaves", "aria-label": "Customize the conversation", onclick: openConv},
      svg("svg", {viewBox: "0 0 16 16", "aria-hidden": "true"}, svg("path", {d: "M2 4h6M12 4h2M2 8h2M8 8h6M2 12h7M13 12h1"}),
        svg("circle", {cx: "10", cy: "4", r: "1.6"}), svg("circle", {cx: "6", cy: "8", r: "1.6"}), svg("circle", {cx: "11", cy: "12", r: "1.6"}))),
    el("span", {class: "grow"}), ST.quick, ST.aside);
  drawQuick();
  ST.sides = el("div", {class: "qlist sides", hidden: true});
  ST.ask = el("div", {class: "qlist asking", hidden: true});
  ST.ideas = el("div", {class: "qlist ideas", hidden: true});
  ST.qlist = el("div", {class: "qlist"});
  ST.atts = el("div", {class: "atts", hidden: true});
  ST.pick = el("input", {type: "file", multiple: true, hidden: true, onchange: e => { addFiles("a" + S.sel, [...e.target.files], drawAtts); e.target.value = ""; }});
  ST.clip = el("button", {class: "btn quiet clip", type: "button", title: "Attach pictures or files. You can also paste a screenshot or drop files here.", "aria-label": "Attach pictures or files",
    onclick: () => ST.pick.click()}, clipIcon());
  ST.box.addEventListener("paste", e => { const f = filesIn(e); if (f.length) { e.preventDefault(); addFiles("a" + S.sel, f, drawAtts); } });
  ST.reply = el("div", {class: "reply"}, ST.ask, ST.ideas, ST.qlist, ST.sides, ST.atts, el("div", {class: "composer"}, ST.clip, ST.box, el("div", {class: "sendgroup"}, ST.send, ST.sendMore)), ST.pick);
  // Dropping files anywhere on the agent (its terminal, its conversation, the box) attaches them.
  const stage = $("stage");
  if (!stage.dropWired) {
    stage.dropWired = true;
    stage.addEventListener("dragover", e => { const a = current(); if (a && a.type && [...e.dataTransfer.types].includes("Files")) { e.preventDefault(); stage.classList.add("dropping"); } });
    stage.addEventListener("dragleave", e => { if (!stage.contains(e.relatedTarget)) stage.classList.remove("dropping"); });
    stage.addEventListener("drop", e => { stage.classList.remove("dropping"); const a = current(), f = filesIn(e); if (a && a.type && f.length) { e.preventDefault(); addFiles("a" + a.pid, f, drawAtts); ST.box.focus(); } });
  }
  put($("stage"), 
    el("div", {class: "stage-head"}, el("div", {class: "stage-top"}, ST.title, el("div", {class: "stage-actions"}, ST.stop, ST.more)), ST.meta, ST.tabs),
    ST.body, ST.reply);
}
function grow() { ST.box.style.height = "auto"; ST.box.style.height = Math.min(ST.box.scrollHeight + 2, 180) + "px"; }
// What is typed in the box but not yet sent is kept per agent, so a reload (or switching agents) never loses it.
const DRAFTS = (() => { try { return JSON.parse(keep("vibe-drafts") || "{}"); } catch (e) { return {}; } })();
function saveDraft() {
  const a = current();
  if (!a || !ST) return;
  if (ST.box.value) DRAFTS[a.sid] = ST.box.value; else delete DRAFTS[a.sid];
  keep("vibe-drafts", JSON.stringify(DRAFTS));
}
function loadDraft(a) { ST.box.value = DRAFTS[a.sid] || ""; grow(); }
function setMode(mode, sticky) {      // sticky: chosen with the tabs, so it becomes the default for other agents too
  const a = current();
  if (!a) return;
  S.modeFor[a.pid] = mode;
  if (a.tmux && sticky) { S.mode = mode; keep("vibe-mode2", mode); }
  S.bodySig = "";
  renderStage(a);
}
function toggleInspector() {
  S.inspector = !S.inspector;
  keep("vibe-inspector", S.inspector ? "1" : "0");
  M.sig = "";
  renderInspector();
}

// One box for "say this now" and "do this next": if the agent is busy (or already has steps lined
// up), what you type is lined up and goes out by itself when it finishes; otherwise it is sent now.
function drawAtts() {
  if (!ST) return;
  const chips = attChips("a" + S.sel, drawAtts);
  ST.atts.hidden = !chips.length;
  put(ST.atts, ...chips);
}
// While an agent is busy there are three ways a message can go: lined up (the default: it waits for the
// agent to finish), now (typed in straight away; the agent reads it at its next step without stopping),
// or interrupt (stop what it is doing first, then send).
function drawQuick() {
  if (ST) put(ST.quick, PREF.quick.map(q => el("button", {text: q, title: `Send “${q}” to this agent`, onclick: () => send(q)})));
}
// Typing / in the message box lists every Claude Code command and skill, with what each does.
let CMDS = null;
const SLASH = {node: null, items: [], at: 0};
function closeSlash() { if (SLASH.node) { SLASH.node.remove(); SLASH.node = null; } }
function pickSlash(i) {
  const c = SLASH.items[i];
  if (!c) return;
  ST.box.value = c.name + " ";
  closeSlash(); grow(); saveDraft(); ST.box.focus();
}
function drawSlash() {
  const m = PREF.slash && ST && current() && has(current(), "slash") && /^\/([\w:-]*)$/.exec(ST.box.value);
  if (!m) return closeSlash();
  if (!CMDS) { CMDS = []; api("/api/commands").then(d => { CMDS = d.commands || []; drawSlash(); }, () => {}); }
  const q = m[1].toLowerCase(), first = c => c.name.slice(1).toLowerCase().startsWith(q);
  const items = CMDS.filter(first).concat(q ? CMDS.filter(c => !first(c) && (c.name + " " + c.about).toLowerCase().includes(q)) : []).slice(0, 60);
  if (!items.length) return closeSlash();
  SLASH.items = items; SLASH.at = Math.min(SLASH.at, items.length - 1);
  if (!SLASH.node) { SLASH.node = el("div", {class: "menu slash", role: "listbox"}); document.body.append(SLASH.node); }
  put(SLASH.node, items.map((c, i) => el("button", {type: "button", role: "option", "aria-selected": i === SLASH.at, title: c.about, onmousedown: e => { e.preventDefault(); pickSlash(i); }},
    el("b", {text: c.name}), el("small", {text: c.about}))));
  const r = ST.box.getBoundingClientRect();
  SLASH.node.style.left = r.left + "px";
  SLASH.node.style.width = Math.max(420, r.width) + "px";
  SLASH.node.style.top = Math.max(8, r.top - SLASH.node.offsetHeight - 6) + "px";
  const on = SLASH.node.querySelector('[aria-selected="true"]');
  if (on) on.scrollIntoView({block: "nearest"});
}
// A side question (Claude Code's /btw): the agent answers without stopping or changing what it is doing, and
// nothing is added to its conversation. The answer is shown here, above the message box, until put away.
const SIDE = {};      // agent -> the side question being answered right now
function aside(text) {
  const a = current();
  if (!a || !text) return;
  if (!a.tmux) return toast(`Side questions need the agent in this app. This one runs in ${a.where}.`, true);
  SIDE[a.pid] = text;
  ST.box.value = ""; grow(); saveDraft();
  renderSides(a);
  api("/api/aside", {pid: a.pid, text}).then(() => {}, e => toast(e.message, true)).finally(() => { delete SIDE[a.pid]; clearTimeout(timer); tick(); });
}
// When Claude Code shows a numbered choice in an agent's terminal (a question it is asking, the review of
// your answers, a permission prompt), the same choice is offered here as buttons. Picking one presses that
// number in its terminal; the next step, if there is one, then shows here in turn.
function renderAsk(a) {
  const ask = a.ask;
  const sig = JSON.stringify([a.pid, ask, ST.picking || ""]);
  if (sig === ST.asig) return;
  ST.asig = sig;
  ST.ask.hidden = !ask;
  if (!ask) return put(ST.ask);
  const busy = Boolean(ST.picking);
  const press = body => {
    ST.picking = ask.key; ST.asig = ""; renderAsk(a);
    act("pick", Object.assign({pid: a.pid, key: ask.key}, body)).then(() => { ST.picking = ""; ST.asig = ""; clearTimeout(timer); tick(); });
  };
  const real = ask.options.filter(o => o.kind === "option"), chat = ask.options.find(o => o.kind === "chat");
  const step = ask.tabs ? ask.tabs.filter(t => t.done).length + 1 : 0;
  put(ST.ask,
    el("div", {class: "qhead"}, el("span", {class: "kicker", text: ask.review ? "Check your answers" : ask.tabs ? `It is asking you · ${Math.min(step, ask.tabs.length)} of ${ask.tabs.length}` : "It is asking you"}),
      ask.tabs ? ask.tabs.map(t => el("span", {class: "chip" + (t.done ? " good" : ""), text: (t.done ? "✓ " : "") + t.label})) : null, el("span", {class: "grow"}),
      el("button", {class: "linkish", type: "button", text: "Answer in its terminal", title: "For an answer in your own words", onclick: () => setMode("terminal")})),
    el("div", {class: "ask-q"},
      el("div", {class: "ask-text"}, el("b", {text: ask.title}), ask.multi ? el("small", {text: "Pick any that apply, then Next"}) : null),
      ask.more.length ? el("div", {class: "ask-more"}, ask.more.map(l => el("div", {text: l}))) : null,
      el("div", {class: "ask-opts"}, real.map(o => el("button", {type: "button", class: "ask-opt", "aria-pressed": o.on === true, disabled: busy, title: o.about, onclick: () => press({n: o.n})},
        el("b", {text: o.label}), o.about && o.about !== o.label ? el("small", {text: o.about}) : null)))),
    el("div", {class: "ask-send"},
      ask.multi ? el("button", {class: "btn primary", type: "button", text: "Next", disabled: busy, title: "Done with this question", onclick: () => press({next: true})}) : null,
      chat ? el("button", {class: "btn quiet", type: "button", text: "Talk it over instead", disabled: busy, title: "Close the choices and discuss it", onclick: () => press({n: chat.n})}) : null,
      busy ? el("span", {class: "qhow", text: "Pressing it in its terminal…"}) : null));
}
// ---- the manager, and the messages it (or the watch) suggests for an agent. Nothing suggested is sent
// until you say so: Send it, Line it up, or Dismiss. The words can be changed first.
function ideaCard(i, withAgent) {
  const box = el("textarea", {class: "idea-text", rows: String(Math.min(9, Math.max(2, Math.ceil(i.text.length / 95) + i.text.split("\n").length - 1))), text: i.text, spellcheck: "false"});
  const go = how => act("idea", {id: i.id, do: how, text: box.value.trim()}).then(() => { clearTimeout(timer); tick(); });
  return el("div", {class: "idea"},
    el("div", {class: "idea-head"}, withAgent ? el("b", {text: i.agent}) : null, el("span", {class: "chip", text: i.from === "watch" ? "from the watch" : "from the manager"}),
      i.source ? el("span", {class: "idea-src", text: i.source}) : null, el("span", {class: "grow"}), el("span", {class: "idea-age", text: sinceWords(Date.now() - i.at * 1000)})),
    i.why ? el("div", {class: "idea-why", text: i.why}) : null, box,
    el("div", {class: "idea-acts"}, el("button", {class: "btn primary", type: "button", text: "Send it", onclick: () => go("send")}),
      el("button", {class: "btn quiet", type: "button", text: "Line it up", onclick: () => go("queue")}), el("button", {class: "btn quiet", type: "button", text: "Dismiss", onclick: () => go("dismiss")})));
}
function renderIdeas(a) {
  const mine = (S.ideas || []).filter(i => i.sid === a.sid);
  const sig = JSON.stringify([a.pid, mine.map(i => i.id)]);       // only when the list changes, so words being edited are kept
  if (sig === ST.isig) return;
  ST.isig = sig;
  ST.ideas.hidden = !mine.length;
  put(ST.ideas, el("div", {class: "qhead"}, el("span", {class: "kicker", text: mine.length === 1 ? "Suggested next message" : `Suggested next messages · ${mine.length}`}),
    el("span", {class: "qhow", text: "Not sent. Change the words if you like, then choose."})), mine.map(i => ideaCard(i)));
}
let ideasSig = "";
function drawIdeasButton() {
  const n = (S.ideas || []).length, b = $("ideas-open");
  b.hidden = !n;
  b.textContent = many(n, "suggestion");
  if ($("ideas").open) drawIdeas();
}
function drawIdeas(force) {
  const sig = JSON.stringify(S.ideas.map(i => i.id));
  if (sig === ideasSig && !force) return;
  ideasSig = sig;
  put($("ideas-body"), S.ideas.length ? S.ideas.slice().reverse().map(i => ideaCard(i, true)) : el("div", {class: "empty"}, el("strong", {text: "Nothing waiting"}), "Suggestions from the manager and the watch show up here."));
}
$("ideas-open").addEventListener("click", () => { if (document.querySelector("dialog[open]")) return; closeMenu(); $("ideas").showModal(); drawIdeas(true); });
$("ideas-done").addEventListener("click", () => $("ideas").close());
$("ideas").addEventListener("click", e => { if (e.target === $("ideas")) $("ideas").close(); });
$("mgr-open").addEventListener("click", () => {
  const m = (S.allAgents || S.agents).find(a => a.manager);
  if (m) { select(m.pid, true); return setView("focus"); }
  act("manager").then(r => { if (r && r.title) S.pending = {title: r.title}; setView("focus"); clearTimeout(timer); tick(); });
});
// ---------------------------------------------------------------- the Desk
// Only the agents waiting on you. For each, the manager has already read its last reply and laid out what
// it did, each decision it needs from you with ready answers, and the answer it would pick and why. Click
// answers, press Send. Nothing here asks you to type instructions for an agent.
const DESK = {sig: "", picks: {}, edited: {}, shell: null, seen: null, only: "", fullOpen: new Set(), unfold: new Set(), kb: null};
const openAsks = () => (S.thread || []).filter(m => m.kind === "ask" && m.state === "open");
function drawDeskCount() {         // the same number as the Dock badge and the Focus rail: agents that need your decision
  const b = document.querySelector('.views button[data-view="desk"]'), n = waitingList().length;
  if (b) { b.textContent = n ? `Manager · ${n}` : "Manager"; b.title = n ? `${n === 1 ? "1 agent needs" : n + " agents need"} your decision` : ""; }
}
const agentOf = m => (S.allAgents || S.agents).find(a => a.sid === m.sid);
function agentLink(m) {
  const a = agentOf(m);
  return el("button", {class: "th-agent", type: "button", disabled: !a, title: a ? "Open this agent" : "It is no longer running", onclick: () => { if (a) { select(a.pid, true); setView("focus"); } }}, m.agent || "An agent");
}
function lookLink(look, m) {
  if (!look) return null;
  if (/^https?:/.test(look)) return el("a", {class: "dk-look", href: look, target: "_blank", rel: "noopener noreferrer", text: look.replace(/^https?:\/\//, "").slice(0, 80) + " ↗"});
  return el("button", {class: "dk-look linkish", type: "button", text: look.split("/").pop(), onclick: () => { const a = agentOf(m); if (a) { select(a.pid, true); setView("focus"); openItem("f:" + look); } }});
}
// Attachments for something written in the Manager tab: a paperclip, pasted screenshots, dropped files.
function attachTo(key, box, dropOn) {
  const row = el("div", {class: "atts", hidden: true});
  const draw = () => { const chips = attChips(key, draw); row.hidden = !chips.length; put(row, ...chips); };
  const pick = el("input", {type: "file", multiple: true, hidden: true, onchange: e => { addFiles(key, [...e.target.files], draw); e.target.value = ""; }});
  const clip = el("button", {class: "btn quiet clip", type: "button", title: "Attach pictures or files. You can also paste a screenshot or drop files here.", "aria-label": "Attach pictures or files", onclick: () => pick.click()}, clipIcon(), pick);
  box.addEventListener("paste", e => { const f = filesIn(e); if (f.length) { e.preventDefault(); addFiles(key, f, draw); } });
  dropOn.addEventListener("dragover", e => { if ([...e.dataTransfer.types].includes("Files")) { e.preventDefault(); dropOn.classList.add("dropping"); } });
  dropOn.addEventListener("dragleave", e => { if (!dropOn.contains(e.relatedTarget)) dropOn.classList.remove("dropping"); });
  dropOn.addEventListener("drop", e => { dropOn.classList.remove("dropping"); const f = filesIn(e); if (f.length) { e.preventDefault(); addFiles(key, f, draw); box.focus(); } });
  draw();
  return {row, clip, paths: () => attOf(key).map(x => x.path), clear: () => { ATT[key] = []; draw(); }};
}
// A multiple-choice question an agent is showing right now: its real options, pressed for you in its terminal.
function liveAsk(m, a, head) {
  const ask = a && a.ask;
  if (!ask) {         // on its screen, but not as buttons this app can press (or it has gone): the question as it asked it, and a way to it
    const q = (a && a.question) || (m.card && m.card.question);
    if (!a || !q) return el("article", {class: "dk-card"}, head, el("div", {class: "dk-did", text: a ? "It asked you a question. Open it to answer." : "It is no longer running."}));
    return el("article", {class: "dk-card"}, head,
      el("div", {class: "dk-need"}, el("div", {class: "dk-q"}, el("span", {class: "dk-n", text: "?"}), el("b", {text: q.title})),
        (q.more || []).length ? el("div", {class: "dk-why", text: q.more.join(" ")}) : null,
        (q.options || []).length ? el("div", {class: "dk-opts tall"}, q.options.map(o => el("div", {class: "dk-opt still"}, el("b", {text: o.label}), o.about && o.about !== o.label ? el("small", {text: o.about}) : null))) : null,
        el("div", {class: "dk-why", text: "It is showing this on its screen in a way this app can't press for you. Open it to answer."})),
      el("div", {class: "dk-acts"}, el("button", {class: "btn primary", type: "button", text: "Open it to answer", onclick: () => { select(a.pid, true); setView("focus"); }}),
        el("button", {class: "btn quiet", type: "button", text: "Dismiss", title: "Clears this question here. It stops counting as needing you; the agent still waits for its answer.", onclick: () => act("thread-dismiss", {id: m.id}).then(() => { DESK.sig = ""; clearTimeout(timer); tick(); })})));
  }
  const busy = DESK.pressing === ask.key;
  const press = body => { DESK.pressing = ask.key; DESK.sig = ""; renderDesk();
    act("pick", Object.assign({pid: a.pid, key: ask.key}, body)).then(() => { DESK.pressing = ""; DESK.sig = ""; clearTimeout(timer); tick(); }); };
  const real = ask.options.filter(o => o.kind === "option"), chat = ask.options.find(o => o.kind === "chat");
  const step = ask.tabs ? Math.min(ask.tabs.filter(t => t.done).length + 1, ask.tabs.length) : 0;
  return el("article", {class: "dk-card"}, head,
    el("div", {class: "dk-need"},
      el("div", {class: "dk-q"}, el("span", {class: "dk-n", text: ask.tabs ? String(step) : "?"}), el("b", {text: ask.title}),
        ask.review ? el("small", {text: " Check your answers"}) : ask.tabs ? el("small", {text: ` question ${step} of ${ask.tabs.length}`}) : null),
      ask.more.length ? el("div", {class: "dk-why", text: ask.more.join(" ")}) : null,
      ask.multi ? el("div", {class: "dk-why", text: "Pick any that apply, then Next."}) : null,
      el("div", {class: "dk-opts tall"}, real.map(o => el("button", {type: "button", class: "dk-opt", "aria-pressed": o.on === true, disabled: busy, onclick: () => press({n: o.n})},
        el("b", {text: o.label}), o.about && o.about !== o.label ? el("small", {text: o.about}) : null)))),
    el("div", {class: "dk-acts"},
      ask.multi ? el("button", {class: "btn primary", type: "button", text: "Next", disabled: busy, onclick: () => press({next: true})}) : null,
      chat ? el("button", {class: "btn quiet", type: "button", text: "Talk it over instead", disabled: busy, onclick: () => press({n: chat.n})}) : null,
      el("button", {class: "btn quiet", type: "button", text: "Answer in my own words", title: "Opens the agent so you can type", onclick: () => { select(a.pid, true); setView("focus"); }}),
      el("button", {class: "btn quiet", type: "button", text: "Dismiss", title: "Clears this question here. It stops counting as needing you; the agent still waits for its answer.", onclick: () => act("thread-dismiss", {id: m.id}).then(() => { DESK.sig = ""; clearTimeout(timer); tick(); })}),
      busy ? el("span", {class: "qhow", text: "Pressing it in its terminal…"}) : null));
}
// Pictures the manager took of a page (the server only gives them to this page, so they are fetched, not linked).
const SHOT_URLS = new Map();
function shotImg(name) {
  const img = el("img", {alt: "Picture of the page", loading: "lazy"});
  if (!SHOT_URLS.has(name)) SHOT_URLS.set(name, fetch("/api/shot?name=" + encodeURIComponent(name), {headers: {"X-Vibe-Token": TOKEN}})
    .then(r => r.ok ? r.blob() : null).then(b => b ? URL.createObjectURL(b) : "").catch(() => ""));
  SHOT_URLS.get(name).then(url => { if (url) img.src = url; else { SHOT_URLS.delete(name); img.replaceWith(el("span", {class: "th-note", text: "The picture could not be loaded."})); } });
  return img;
}
// An agent reported, showed or claimed something: what it did in a sentence, the link, a picture of the page and what
// the picture shows, then a plain box for your own direction. No made-up questions.
function reportCard(m) {
  const a = agentOf(m), id = String(m.id), shot = m.shot;
  const head = el("div", {class: "dk-head"}, agentLink(m), el("span", {class: "chip", text: "reported"}), el("span", {class: "grow"}), el("span", {class: "dk-age", text: clock(m.at)}));
  const box = el("textarea", {class: "dk-reply", "data-id": id, rows: "2", spellcheck: "false", placeholder: "Tell it what to do next, or leave it…", text: DESK.edited[id] || "",
    oninput: e => { DESK.edited[id] = e.target.value; fit(); }});
  const fit = () => { box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight + 2, 220) + "px"; };
  requestAnimationFrame(fit);
  const card = el("article", {class: "dk-card rp-card"});
  const att = attachTo("m" + id, box, card);
  const cant = a && !a.type, vs = cant && a.where === "VS Code";
  const go = el("button", {class: "btn primary", type: "button", text: cant ? (vs ? "Continue it here and send" : "Move it here and send") : "Send", disabled: !a, onclick: () => {
    const text = box.value.trim(), files = att.paths();
    if (!text && !files.length) return box.focus();
    go.disabled = true; go.textContent = cant ? "Bringing it here…" : "Sending…";
    act("thread-answer", {id: m.id, text, files, here: cant}).then(r => { if (r) { delete DESK.edited[id]; att.clear(); } DESK.sig = ""; clearTimeout(timer); tick(); });
  }});
  const web = /^https?:/.test(m.look || "") || /\.html?$/i.test(m.look || "");
  let picture = null;
  if (shot && shot.ok && shot.top) {
    const facts = [shot.status === 404 ? "This address answers 404: the page is not there." : "", shot.login ? "It shows a sign-in page, so the content can't be seen from here." : "",
      shot.screens ? `The page is ${shot.screens} ${shot.screens === 1 ? "screen" : "screens"} tall${shot.capped ? " (the whole-page picture stops at 12,000 px)" : ""}.` : ""].filter(Boolean).join(" ");
    picture = [el("button", {class: "rp-shot", type: "button", title: "Open the whole-page picture", onclick: () => act("open-shot", {name: shot.full || shot.top})}, shotImg(shot.top)),
      facts ? el("div", {class: "dk-why rp-facts", text: facts}) : null,
      m.seen ? el("div", {class: "rp-seen"}, el("b", {text: "What the picture shows: "}), m.seen) : null];
  } else if (shot) picture = el("div", {class: "th-note", text: "I couldn't take a picture of that page: " + (shot.error || "it did not load") + "."});
  else if (web && Date.now() / 1000 - m.at < 100) picture = el("div", {class: "working-line th-think"}, el("span", {class: "dot working"}), "Taking a picture of the page…");
  put(card, head, el("div", {class: "dk-did", text: m.text}), lookLink(m.look, m), picture,
    cant ? el("div", {class: "th-note", text: vs ? "It runs in VS Code, which this app can't type into. “Continue it here” reopens the whole conversation in this app and sends your words there."
      : `It runs in ${a.where}. “Move it here” reopens it in this app with its full history, then sends your words.`}) : null,
    m.guess ? guessBlock(m, t => { box.value = DESK.edited[id] = t; fit(); box.focus(); }, t => { box.value = t; go.click(); }) :
    m.draft ? el("button", {class: "dk-opt rp-draft", type: "button", title: "Puts this in the box; nothing is sent until you press Send", onclick: () => { box.value = DESK.edited[id] = m.draft; fit(); box.focus(); }},
      el("i", {text: "My guess at your reply"}), " " + m.draft.slice(0, 140) + (m.draft.length > 140 ? "…" : "")) : null,
    el("div", {class: "dk-send"}, att.row, box, el("div", {class: "dk-acts"}, go, att.clip,
      a ? el("button", {class: "btn quiet", type: "button", text: "Open it", onclick: () => { select(a.pid, true); setView("focus"); }}) : null,
      el("button", {class: "btn quiet", type: "button", text: "Nothing to say", title: "Clears this report from the thread's open items", onclick: () => act("thread-dismiss", {id: m.id}).then(() => { DESK.sig = ""; clearTimeout(timer); tick(); })}))));
  return card;
}
// The manager has earned a kind of stop: it asks before taking it over.
function offerCard(m) {
  const set = on => act("auto-kind", {kind: m.offer_kind, on}).then(() => { DESK.sig = ""; clearTimeout(timer); tick(); });
  return el("article", {class: "dk-card"}, el("div", {class: "dk-head"}, el("b", {text: "Manager"}), el("span", {class: "chip warn", text: "asks you"}), el("span", {class: "grow"}), el("span", {class: "dk-age", text: clock(m.at)})),
    el("div", {class: "dk-did", text: m.text}),
    el("div", {class: "dk-acts"}, el("button", {class: "btn primary", type: "button", text: "Yes, answer those for me", onclick: () => set(true)}),
      el("button", {class: "btn quiet", type: "button", text: "No, keep asking me", onclick: () => set(false)})));
}
// One of the manager's questions to you: each decision with ready answers, its pick marked, and Send.
function askCard(m) {
  const c = m.card || {needs: []}, id = String(m.id), a = agentOf(m);
  const head = el("div", {class: "dk-head"}, agentLink(m), el("span", {class: "chip warn", text: "needs you"}), el("span", {class: "grow"}), el("span", {class: "dk-age", text: clock(m.at)}));
  if (c.picker) return liveAsk(m, a, head);
  const picks = DESK.picks[id] || (DESK.picks[id] = c.needs.map(n => n.pick));
  const compose = () => c.needs.map((n, i) => picks[i] >= 0 ? n.options[picks[i]].say : "").filter(Boolean).join("\n");
  const box = el("textarea", {class: "dk-reply", "data-id": id, rows: "2", spellcheck: "false", placeholder: "Pick answers above, or write your own…", text: DESK.edited[id] != null ? DESK.edited[id] : compose(),
    oninput: e => { DESK.edited[id] = e.target.value; fit(); }});
  const fit = () => { box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight + 2, 220) + "px"; };
  requestAnimationFrame(fit);
  const cant = a && !a.type, vs = cant && a.where === "VS Code";        // an agent this app cannot type into: bring it here first
  const sendText = cant ? (vs ? "Continue it here and send" : "Move it here and send") : "Send";
  const card = el("article", {class: "dk-card"});
  const att = attachTo("m" + id, box, card);
  const go = el("button", {class: "btn primary", type: "button", text: sendText, disabled: !a,
    title: vs ? "Reopens this whole conversation in this app and sends your answer there. The VS Code tab stays as it was." : "", onclick: () => {
    const text = box.value.trim(), files = att.paths();
    if (!text && !files.length) return box.focus();
    go.disabled = true; go.textContent = cant ? "Bringing it here…" : "Sending…";
    act("thread-answer", {id: m.id, text, files, here: cant}).then(r => { if (r) { delete DESK.edited[id]; delete DESK.picks[id]; att.clear(); } DESK.sig = ""; clearTimeout(timer); tick(); });
  }});
  const copyOut = vs ? el("button", {class: "btn quiet", type: "button", text: "Copy answer, open VS Code", title: "Copies your answer and brings VS Code to the front, so you can paste it there instead", onclick: () => {
    const done = () => { act("jump", {pid: a.pid}); toast("Copied. Paste it into this conversation in VS Code."); };
    navigator.clipboard.writeText(box.value).then(done, () => toast("Couldn't copy it. Select the answer and copy it yourself.", true));
  }}) : null;
  const needs = c.needs.map((n, i) => {
    const row = el("div", {class: "dk-opts"});
    const draw = () => put(row, n.options.map((o, k) => el("button", {type: "button", class: "dk-opt", "aria-pressed": picks[i] === k, title: o.say,
      onclick: () => {
        const was = picks[i] >= 0 ? n.options[picks[i]].say : "";
        picks[i] = picks[i] === k ? -1 : k;
        const now = picks[i] >= 0 ? n.options[picks[i]].say : "";
        if (DESK.edited[id] == null) box.value = compose();            // untouched: just the picked answers
        else {                                                          // he has written in it: his words stay
          let t = box.value;
          if (was && t.includes(was)) t = t.replace(was, now);          // this question's ready sentence is still there unchanged: swap only that
          else if (now && !t.includes(now)) t = (t.trim() ? t.replace(/\s+$/, "") + "\n" : "") + now;     // otherwise add the new one under his text
          box.value = DESK.edited[id] = t.replace(/\n{3,}/g, "\n\n").replace(/^\n+/, "");
        }
        fit(); draw(); }}, o.label, n.pick === k ? el("i", {text: "I'd pick"}) : null)));
    draw();
    return el("div", {class: "dk-need"}, el("div", {class: "dk-q"}, el("span", {class: "dk-n", text: String(i + 1)}), el("b", {text: n.q})), row, n.why ? el("div", {class: "dk-why", text: n.why}) : null,
      n.based ? el("div", {class: "dk-based", title: "An earlier answer of yours that this pick rests on"}, el("span", {text: n.based.decision ? `You decided, ${n.based.when}, on ${n.based.where}: ` : `You, ${n.based.when}, to ${n.based.where}: `}), el("q", {text: n.based.quote})) : null);
  });
  put(card, head, el("div", {class: "dk-did", text: m.text}), m.note ? el("div", {class: "th-note", text: m.note}) : null,
    cant ? el("div", {class: "th-note", text: vs ? "It runs in VS Code, which this app can't type into. “Continue it here” reopens the whole conversation in this app and sends your answer there. The VS Code tab stays as it was, so close it there afterwards."
      : `It runs in ${a.where}. “Move it here” closes it there and reopens it in this app with its full history, then sends your answer.`}) : null,
    lookLink(c.look, m), needs,
    guessBlock(m, t => { box.value = DESK.edited[id] = t; fit(); box.focus(); }, t => { box.value = t; go.click(); }),
    el("div", {class: "dk-send"}, att.row, box, el("div", {class: "dk-acts"}, go, att.clip, copyOut, a ? el("button", {class: "btn quiet", type: "button", text: "Open it", onclick: () => { select(a.pid, true); setView("focus"); }}) : null)));
  return card;
}
// A spending alert from the app (spend.py check()): the numbers, and a way into the agent(s) it names. Nothing destructive.
function spendNode(m) {
  const open = (m.agents || []).map(x => S.agents.find(a => a.sid === x.sid)).filter(Boolean);
  return el("div", {class: "th-line th-spend " + (m.level || "")}, el("span", {class: "th-mark", text: "$"}),
    el("div", {}, el("b", {class: "th-spend-what", text: m.level === "over" ? "Past your daily limit" : m.level === "pace" ? "Spend pace" : "One agent spending fast"}), " ", el("span", {text: m.text}),
      open.length ? el("div", {class: "th-spend-acts"}, open.map(a => el("button", {class: "btn quiet", type: "button", text: "Open " + a.title, onclick: () => { select(a.pid, true); setView("focus"); }}))) : null),
    el("i", {class: "th-when", text: clock(m.at)}));
}
function noticeSpend() {          // a new spending alert: say so here, and as a Mac notification when the app isn't in front
  const fresh = (S.thread || []).filter(m => m.kind === "spend" && m.at * 1000 > S.spendSeen);
  if (!S.spendSeen) { S.spendSeen = Date.now(); return; }      // what was already there when the page opened is not new
  for (const m of fresh) {
    S.spendSeen = Math.max(S.spendSeen, m.at * 1000);
    toast(m.push || "Spending alert", false, () => setView("desk"));
    if (APP && !PEEK && PREF.notify && (!here() || document.hidden)) APP.notify({title: "Agents: spending", body: m.text, pid: 0});
  }
}
// ---- Slack messages for you, as cards in the thread, and drafts your agents wrote for other people, in a tray beside it.
// The text of both is copied by the app (from Slack, or from the agent's own reply); nothing here sends anything outside this Mac.
const INBOX = {sig: "", sheet: null, open: null, editing: false, older: -1};
const PLACE = {slack: "Slack", email: "Email", jira: "Jira", github: "GitHub", other: "Elsewhere"};
const slackTargets = () => { const ok = new Set(((S.slackin || {}).targets) || []); return (S.allAgents || S.agents).filter(a => ok.has(a.sid)); };
const redrawDesk = () => { DESK.sig = ""; INBOX.sig = ""; clearTimeout(timer); tick(); };
function slackOpen(sl) {
  return sl.link ? el("a", {class: "dk-look sl-open", href: sl.link, target: "_blank", rel: "noopener noreferrer", text: "Open in Slack ↗"}) : null;
}
function slackCard(m) {
  const sl = m.slack || {}, id = String(m.id), key = "sl" + id, when = el("i", {class: "th-when", text: clock(m.at)});
  const where = sl.dm ? "direct message" : "in " + sl.where;
  if (m.state === "sent" || m.state === "dismissed") return el("div", {class: "th-line"}, el("span", {class: "th-mark" + (m.state === "sent" ? " done" : ""), text: m.state === "sent" ? "↗" : "·"}),
    el("div", {}, el("b", {text: "Slack from " + sl.who}), el("span", {text: ` (${where}) ` + (m.state === "sent" ? (m.started ? `started “${m.sent_to}” with the whole message.` : `went to ${m.sent_to} in full.`) : "put away.")}),
      m.state === "sent" ? el("div", {class: "th-said", text: "With your line: " + (m.line || "")}) : null, slackOpen(sl)), when);
  const targets = slackTargets(), sug = m.suggest && targets.find(a => a.sid === m.suggest.sid);
  const box = el("textarea", {class: "dk-reply", "data-id": key, rows: "1", spellcheck: "false", "aria-label": "What you want done with it",
    text: DESK.edited[key] != null ? DESK.edited[key] : (S.slackin || {}).line || "", oninput: e => { DESK.edited[key] = e.target.value; fit(); }});
  const fit = () => { box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight + 2, 160) + "px"; };
  requestAnimationFrame(fit);
  let busy = false;
  const done = r => { busy = false; if (r) delete DESK.edited[key]; redrawDesk(); };
  const sendTo = a => { if (busy) return; busy = true; go.disabled = true; go.textContent = "Sending…";
    act("slackin-send", {id: m.id, pid: a.pid, line: box.value.trim(), here: !a.type}).then(done); };
  const pick = anchor => chipMenu(anchor, targets.length ? targets.map(a => [a.title,
    !a.type ? `It runs in ${a.where}: it is reopened in this app first` : a.group === "working" ? "Working: it gets this when it finishes" : "Stopped: it gets this now", () => sendTo(a)])
    : [["No agents are open", "Start a new agent with it instead", () => {}]]);
  const go = el("button", {class: "btn primary", type: "button", text: sug ? "Send to " + sug.title : "Send to an agent…", title: "Passes the whole message to the agent, word for word, with your line on top",
    onclick: e => sug ? sendTo(sug) : pick(e.currentTarget)});
  const parent = sl.parent ? el("div", {class: "sl-parent"}, el("small", {text: `In reply to ${sl.parent.who || "a message"}:`}), el("div", {class: "sl-text", text: sl.parent.text})) : null;
  const check = {same: "Read twice from Slack, word for word the same.", differs: "The two reads from Slack did not match word for word. Open it in Slack before you rely on it.", once: "Read once from Slack; the second read did not come back."}[sl.checked] || "";
  const short = !sl.parent && (sl.text || "").length < 120 && !(sl.text || "").includes("\n");      // "nice", "lol": a small card, the line to the agent only if he wants it
  return el("article", {class: "dk-card sl-card" + (short ? " sl-short" : "")},
    el("div", {class: "dk-head"}, el("span", {class: "chip sl-chip", text: "Slack"}), el("b", {class: "sl-who", text: sl.who}), el("span", {class: "dk-where", text: where + (sl.thread ? " · a reply in a thread" : "")}),
      el("span", {class: "grow"}), slackOpen(sl), el("span", {class: "dk-age", text: clock(sl.at || m.at)})),
    parent,
    el("div", {class: "sl-msg", text: sl.text}),
    check ? el("div", {class: "sl-check" + (sl.checked === "differs" ? " warn" : ""), text: check}) : null,
    sug ? el("div", {class: "sl-sug"}, "Looks like it is for ", el("button", {class: "th-agent", type: "button", title: "Open " + sug.title, onclick: () => { select(sug.pid, true); setView("focus"); }}, sug.title),
      m.suggest.why ? el("span", {text: ": " + m.suggest.why + "."}) : null) : null,
    el("div", {class: "dk-send"}, el("label", {class: "sl-label", text: "What you want done with it"}), box,
      el("div", {class: "dk-acts"}, el("span", {class: "sendgroup sl-go"}, go, sug ? el("button", {class: "btn primary sl-more", type: "button", title: "Send it to a different agent", "aria-label": "Send it to a different agent", onclick: e => pick(e.currentTarget)}, svg("svg", {viewBox: "0 0 12 12", "aria-hidden": "true"}, svg("path", {d: "M3 4.5 6 7.5 9 4.5"}))) : null),
        el("button", {class: "btn quiet", type: "button", text: "Start a new agent with it", title: "Starts a new agent whose first instruction is your line and the whole message", onclick: e => { if (busy) return; busy = true; e.currentTarget.disabled = true; act("slackin-new", {id: m.id, line: box.value.trim()}).then(done); }}),
        el("button", {class: "btn quiet", type: "button", text: "Dismiss", onclick: () => act("slackin-dismiss", {id: m.id}).then(redrawDesk)}))));
}
// The Slack switch in the Manager header: off until you turn it on; what checks cost today beside it.
function inboxMount() {
  const top = DESK.shell.querySelector(".th-top"), rules = top.lastElementChild;
  INBOX.sw = el("input", {type: "checkbox", onchange: e => act("slackin-set", {on: e.target.checked}).then(redrawDesk)});
  INBOX.cost = el("i", {class: "sl-cost"});
  INBOX.now = el("button", {class: "linkish sl-now", type: "button", text: "Check now", onclick: e => { e.preventDefault(); act("slackin-now", {}).then(redrawDesk); }});
  INBOX.label = el("label", {class: "sw th-slack sl-switch"}, INBOX.sw, el("span", {}, el("b", {text: "Bring my Slack messages here"}), el("small", {class: "sl-sub"}, INBOX.cost, INBOX.now)));
  top.insertBefore(INBOX.label, rules);
  INBOX.count = el("span", {class: "dr-n"});
  INBOX.list = el("div", {class: "dr-list"});
  INBOX.tray = el("section", {class: "dr-tray", hidden: true}, el("h3", {}, "Drafts to send", INBOX.count), INBOX.list,
    el("p", {class: "who-hint dr-hint", text: "Your agents wrote these for other people. You copy and send them."}));
  // the drafts tray was removed 12/4 at his word; it is built but never placed
}
function inboxDraw() {
  const sl = S.slackin || {}, drafts = S.drafts || [];
  INBOX.label.hidden = !sl.can;
  INBOX.sw.checked = Boolean(sl.on); INBOX.sw.disabled = !sl.me;
  INBOX.now.hidden = !sl.on || !sl.can; INBOX.now.disabled = Boolean(sl.busy); INBOX.now.textContent = sl.busy ? "Checking Slack…" : "Check Slack now";
  INBOX.cost.textContent = !sl.on ? "Off: messages stay in Slack" : sl.n ? `${money(sl.cost || 0)} today` + (sl.checked ? `, checked ${clock(sl.checked)}` : "") : "Every " + (sl.every || 15) + " min on weekdays";
  INBOX.cost.classList.toggle("bad", Boolean(sl.on && /could not be reached|isn't set|is not set/.test(sl.note || "")));
  INBOX.label.title = !sl.me ? "Your Slack user id isn't set, so the manager can't tell which messages are for you." :
    `On: every ${sl.every || 15} minutes on weekdays, 7am to 7pm, new direct messages to you and mentions of you come into this thread in full, with a suggested agent. Your own messages, bots and announcements to everyone are left out. Nothing is ever posted to Slack.`
    + (sl.n ? ` Today: ${many(sl.n, "check run")}, ${money(sl.cost || 0)}.` : "") + (sl.checked ? ` Last check ${clock(sl.checked)}: ${sl.note}` : "");
  const sig = JSON.stringify(drafts.map(d => [d.id, d.edited ? 1 : 0, d.asked ? d.asked.at : 0]));
  if (sig !== INBOX.sig) {
    INBOX.sig = sig;
    INBOX.tray.hidden = !drafts.length;
    INBOX.count.textContent = drafts.length ? String(drafts.length) : "";
    put(INBOX.list, drafts.slice().reverse().map(d => el("button", {class: "dr-row", type: "button",
      title: `To ${d.for}${PLACE[d.where] ? " in " + PLACE[d.where] : ""}, written by ${d.agent} at ${clock(d.at)}${d.edited ? ", edited by you" : ""}. Click to read, copy or change it.`, onclick: () => openDraft(d.id)},
      el("div", {class: "dr-for"}, el("b", {text: d.for}), el("span", {class: "dr-at", text: clock(d.at)})),
      el("div", {class: "dr-first", text: (d.edited || d.text).replace(/\s+/g, " ").slice(0, 160)}))));
    if (INBOX.open && INBOX.sheet && INBOX.sheet.open && !INBOX.editing) drawDraft();
  }
  if (INBOX.open && !drafts.some(d => d.id === INBOX.open) && INBOX.sheet && INBOX.sheet.open) {      // replaced by a newer one from the same agent: show that
    const was = (S.drafts || []).find(d => (d.older || []).length && d.agent === INBOX.openAgent && d.for === INBOX.openFor);
    if (was) { INBOX.open = was.id; INBOX.older = -1; drawDraft(); } else INBOX.sheet.close();
  }
}
// A draft in a reading panel: its whole text as the agent wrote it, Copy, Edit, ask the agent to change it, Done, Dismiss.
function openDraft(id) {
  if (!INBOX.sheet) {
    INBOX.sheet = el("dialog", {class: "modal look dr-sheet", onclick: e => { if (e.target === INBOX.sheet) INBOX.sheet.close(); }});
    INBOX.sheet.addEventListener("close", () => { INBOX.open = null; INBOX.editing = false; });
    document.body.append(INBOX.sheet);
  }
  INBOX.open = id; INBOX.editing = false; INBOX.older = -1;
  drawDraft();
  if (!INBOX.sheet.open) INBOX.sheet.showModal();
}
function drawDraft() {
  const d = (S.drafts || []).find(x => x.id === INBOX.open);
  if (!d) return;
  INBOX.openAgent = d.agent; INBOX.openFor = d.for;
  const old = INBOX.older >= 0 ? (d.older || [])[INBOX.older] : null;
  const text = old ? old.text : d.edited || d.text;
  const copy = () => navigator.clipboard.writeText(text).then(() => toast("Copied. Paste it into " + (PLACE[d.where] || "the place it goes") + " and send it yourself."), () => toast("Couldn't copy it. Select the text and copy it yourself.", true));
  let body;
  if (INBOX.editing) {
    body = el("textarea", {class: "dr-edit idea-text", spellcheck: "true", rows: "14", text: d.edited || d.text});
    requestAnimationFrame(() => body.focus());
  } else body = el("div", {class: "dr-text" + (old ? " old" : ""), text});
  const ask = el("input", {type: "text", class: "dr-ask", placeholder: "What should it change? For example: shorter", "aria-label": "Ask " + d.agent + " to change it", onkeydown: e => { if (e.key === "Enter") askIt(); }});
  const askIt = () => { const line = ask.value.trim(); if (!line) return ask.focus(); act("draft-ask", {id: d.id, line}).then(r => { if (r) ask.value = ""; redrawDesk(); }); };
  const close = (what) => act(what, {id: d.id}).then(r => { if (r) INBOX.sheet.close(); redrawDesk(); });
  put(INBOX.sheet, el("div", {class: "look-in"},
    el("div", {class: "dr-top"}, el("div", {}, el("h2", {text: "Draft for " + d.for}),
      el("div", {class: "dk-sub", text: `${PLACE[d.where] || "Elsewhere"} · written by ${d.agent} at ${clock(d.at)}` + (d.edited && !old ? " · edited by you" : "")})),
      el("button", {class: "btn quiet", type: "button", text: "Close", onclick: () => INBOX.sheet.close()})),
    !d.exact && !old ? el("div", {class: "th-note", text: "I couldn't find exactly where the draft starts and ends, so this is the agent's whole reply, word for word."}) : null,
    old ? el("div", {class: "th-note", text: `An earlier version, from ${clock(old.at)}. The newer one replaced it.`}) : null,
    d.asked && !old ? el("div", {class: "dk-why dr-asked", text: `You asked ${d.agent} at ${clock(d.asked.at)}: “${d.asked.line}”. Its new version will replace this one here.`}) : null,
    body,
    INBOX.editing ? el("div", {class: "dk-acts"},
        el("button", {class: "btn primary", type: "button", text: "Keep my edits", onclick: () => { const t = INBOX.sheet.querySelector(".dr-edit").value; act("draft-edit", {id: d.id, text: t}).then(() => { INBOX.editing = false; redrawDesk(); setTimeout(drawDraft, 300); }); }}),
        el("button", {class: "btn quiet", type: "button", text: "Cancel", onclick: () => { INBOX.editing = false; drawDraft(); }}))
      : el("div", {class: "dk-acts"},
        el("button", {class: "btn primary", type: "button", text: "Copy", onclick: copy}),
        old ? null : el("button", {class: "btn quiet", type: "button", text: "Edit", title: "Change your own copy before you copy it. The agent's version stays as it was.", onclick: () => { INBOX.editing = true; drawDraft(); }}),
        d.edited && !old ? el("button", {class: "btn quiet", type: "button", text: "Back to the agent's version", onclick: () => act("draft-edit", {id: d.id, text: ""}).then(() => { redrawDesk(); setTimeout(drawDraft, 300); })}) : null,
        el("span", {class: "grow"}),
        old ? null : el("button", {class: "btn quiet", type: "button", text: "Done, I sent it", onclick: () => close("draft-done")}),
        old ? null : el("button", {class: "btn quiet", type: "button", text: "Dismiss", onclick: () => close("draft-dismiss")})),
    INBOX.editing || old ? null : el("div", {class: "dr-askrow"}, ask, el("button", {class: "btn quiet", type: "button", text: "Ask the agent", onclick: askIt})),
    (d.older || []).length ? el("div", {class: "dr-olders"}, el("span", {text: "Earlier versions:"}),
      old ? el("button", {class: "linkish", type: "button", text: "the newest", onclick: () => { INBOX.older = -1; drawDraft(); }}) : null,
      d.older.map((o, i) => i === INBOX.older ? el("b", {text: clock(o.at)}) : el("button", {class: "linkish", type: "button", text: clock(o.at), onclick: () => { INBOX.older = i; INBOX.editing = false; drawDraft(); }}))) : null));
}
// Rules & record: how often Slack is checked.
function slackSettings() {
  const sl = S.slackin || {};
  if (!sl.can) return null;
  return [el("h3", {text: "Slack messages"}),
    el("div", {class: "conv-row sl-every"}, el("span", {text: "Check for new messages to you every"}),
      el("select", {onchange: e => act("slackin-set", {every: Number(e.target.value)})}, [5, 10, 15, 30, 60].map(n => el("option", {value: String(n), selected: (sl.every || 15) === n, text: n + " minutes"})))),
    el("p", {class: "conv-hint", text: "Weekdays, 7am to 7pm, while “Bring my Slack messages here” is on. Direct messages to you and mentions of you, from June 2026 on, each once. Your own messages, bots and announcements to everyone are left out. Each check is a short read-only run that can't post anything" + (sl.n ? `; today: ${many(sl.n, "run")}, ${money(sl.cost || 0)}.` : ".")})];
}
// ---------------------------------------------------------------- "What I think you'd say"
// The manager's guess at the message you would type back, ready to send with one tap or to edit, with the earlier
// answer or decision of yours it rests on. What you then send is scored against it (Rules & record).
function guessBlock(m, toBox, sendNow) {
  const g = m.guess;
  if (!g || !g.text) return null;
  const b = g.based;
  return el("div", {class: "gs"},
    el("div", {class: "gs-head"}, el("b", {text: "What I think you'd say"}), g.from === "picks" ? el("small", {text: "the answers I picked above, together"}) : null),
    el("div", {class: "gs-text", text: g.text}),
    el("div", {class: "gs-acts"},
      el("button", {class: "btn primary", type: "button", text: "Send this", title: "Sends exactly these words to the agent", onclick: e => { e.currentTarget.disabled = true; sendNow(g.text); }}),
      el("button", {class: "btn quiet", type: "button", text: "Edit it first", title: "Puts it in the box below; nothing is sent until you press Send", onclick: () => toBox(g.text)}),
      el("span", {class: "gs-or", text: "or write your own below"})),
    el("div", {class: "gs-based"}, b
      ? [el("span", {text: b.decision ? `Based on what you decided${b.when ? ", " + b.when + "," : " (no date on record)"} on ${b.where}: ` : `Based on what you told ${b.where}${b.when ? ", " + b.when : ""}: `}), el("q", {text: b.quote})]
      : el("span", {text: "Based on: nothing similar on record, so this is my own reading of the reply."})));
}
const GS_PARTS = [["as written", "sent as written"], ["edited", "edited"], ["different", "different"]];
function guessBar(box) {
  return el("span", {class: "gs-bar", title: GS_PARTS.map(([k, w]) => `${box[k]} ${w}`).join(", ")},
    GS_PARTS.map(([k]) => box[k] ? el("i", {class: "gs-" + k.replace(" ", "-"), style: `flex:${box[k]}`}) : null));
}
function guessWords(box) {
  if (!box.n) return "no answers";
  return `sent as written ${box["as written"]} of ${box.n}; ${box.edited} edited; ${box.different} different`;
}
function drawGuessLine() {          // one short line in the Manager header: how close the guesses came, this week and last
  const g = S.guessScore;
  if (!DESK.guessLine) return;
  if (!g || !g.all.n) { DESK.guessLine.hidden = true; return; }
  const words = g.this.n ? `This week ${guessWords(g.this)}` : "No answers yet this week";
  DESK.guessLine.hidden = false;
  put(DESK.guessLine, el("b", {text: "My guesses at your answers: "}), words + (g.last.n ? ` · last week ${g.last["as written"]} of ${g.last.n} as written` : ""),
    guessBar(g.this.n ? g.this : g.all));
}
function guessScoreNode() {         // in Rules & record: the score by week and by kind of question
  const g = S.guessScore;
  if (!g || !g.all.n) return [el("h3", {text: "What I think you'd say: the score"}),
    el("p", {class: "conv-hint", text: "Each question and report shows my guess at what you would send. Once you answer some, this shows how often you sent it as written, edited it, or wrote something else, by week and by kind of question."})];
  const cell = box => box && box.n ? el("div", {class: "gs-cell"}, guessBar(box), el("small", {text: `${box["as written"]} of ${box.n}`})) : el("div", {class: "gs-cell none"}, el("small", {text: "none"}));
  const kinds = Object.entries(g.all.kinds).sort((x, y) => y[1].n - x[1].n);
  const earn = S.earn || [20, 0.9];
  return [el("h3", {text: "What I think you'd say: the score"}),
    el("p", {class: "conv-hint", text: `Every time you answer, your words are compared with my guess. This week: ${guessWords(g.this)}. Last week: ${guessWords(g.last)}. Since it started: ${guessWords(g.all)}. “Edited” means you kept at least half of it.`}),
    el("div", {class: "gs-legend"}, GS_PARTS.map(([k, w]) => el("span", {}, el("i", {class: "gs-" + k.replace(" ", "-")}), w))),
    el("div", {class: "gs-grid"},
      el("span", {class: "gs-h", text: "Kind of question"}), el("span", {class: "gs-h", text: "This week"}), el("span", {class: "gs-h", text: "Last week"}), el("span", {class: "gs-h", text: "All"}),
      el("b", {text: "All questions"}), cell(g.this), cell(g.last), cell(g.all),
      kinds.map(([k, box]) => {
        const right = box["as written"] / box.n, met = box.n >= earn[0] && right >= earn[1];
        return [el("span", {class: "gs-kind"}, k, met ? el("small", {text: " · right often enough for me to offer to answer these"}) : null),
          cell(g.this.kinds[k]), cell(g.last.kinds[k]), cell(box)];
      }))];
}
// ---------------------------------------------------------------- the daily checks, as a card
// The three things that moved most against their own history, a chart for each watched project, data problems in
// plain sight, and every other line folded underneath. Each line keeps its link. Checks from before this card
// existed (no data saved with them) still show as the text they always were.
const CHK = {data: new Map(), open: {}};
function checksData(name) {
  if (!CHK.data.has(name)) CHK.data.set(name, api("/api/checks?name=" + encodeURIComponent(name)).catch(() => null));
  return CHK.data.get(name);
}
const ckNum = (v, unit) => v == null ? "" : unit === "position" ? v.toFixed(1) : unit === "%" ? (+v).toFixed(1) + "%" : Math.abs(v) < 20 && v % 1 ? v.toFixed(1) : Math.round(v).toLocaleString();
const ckPct = d => d == null ? "" : (d > 0 ? "+" : d < 0 ? "−" : "") + Math.abs(d).toFixed(Math.abs(d) < 10 ? 1 : 0) + "%";
const ckDay = (s, long) => { const d = new Date(s + "T12:00:00"); return isNaN(d) ? s : d.toLocaleDateString("en-US", long ? {weekday: "short", month: "short", day: "numeric"} : {month: "short", day: "numeric"}); };
const ckUnit = (s, v) => s.unit === "%" || s.unit === "position" ? (s.unit === "position" ? "average position" : "") : (v === 1 ? s.unit.replace(/s$/, "") : s.unit);
function ckLink(l) {
  if (!l.link) return null;
  return el("a", {class: "ck-link", href: l.link, target: "_blank", rel: "noopener noreferrer", title: l.link}, (l.link_label || "open") + " ↗");
}
function ckText(text) {
  const n = el("span", {class: "ck-text"});
  n.innerHTML = inline(text || "");
  return n;
}
// A small line chart drawn here (no chart library): the value and date under the pointer, the newest value labelled.
function miniChart(s, o) {
  const pts = (s.points || []).filter(p => p[1] != null);
  if (pts.length < 2 || pts.every(p => !p[1])) return null;
  const W = o.w, H = o.h, L = 2, R = o.label ? 50 : 6, T = s.mark && o.marks ? 18 : 6, B = 4;
  const vals = pts.map(p => p[1]);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (o.zero) lo = Math.min(0, lo);
  if (hi === lo) hi = lo + 1;
  const x = i => L + i * (W - L - R) / (pts.length - 1);
  const y = v => H - B - (v - lo) / (hi - lo) * (H - T - B);
  const line = pts.map((p, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(p[1]).toFixed(1)).join(" ");
  const tone = o.tone || "flat";
  const g = svg("svg", {viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "ck-svg " + tone, role: "img", "aria-label": `${s.label}: ${pts.length} points, newest ${ckNum(vals[vals.length - 1], s.unit)} on ${ckDay(pts[pts.length - 1][0])}`});
  g.append(svg("path", {class: "ck-area", d: line + ` L${x(pts.length - 1).toFixed(1)} ${H - B} L${x(0).toFixed(1)} ${H - B} Z`}));
  const at = d => { let k = pts.findIndex(p => p[0] >= d); return k < 0 ? -1 : k; };
  if (o.marks && s.mark && s.mark.date) {
    const k = at(s.mark.date);
    if (k >= 0) {
      g.append(svg("line", {class: "ck-mark", x1: x(k), x2: x(k), y1: T - 4, y2: H - B}));
      g.append(svg("text", {class: "ck-mark-t", x: x(k) + 4, y: 11}, `${s.mark.label} ${ckDay(s.mark.date)}`));
      if (s.before_avg != null) {
        const k0 = Math.max(0, at(new Date(new Date(s.mark.date + "T12:00:00") - 28 * 864e5).toISOString().slice(0, 10)));
        g.append(svg("line", {class: "ck-avg", x1: x(k0), x2: x(Math.max(k0, k - 1)), y1: y(s.before_avg), y2: y(s.before_avg)}));
      }
      if (s.after_avg != null && k < pts.length - 1) g.append(svg("line", {class: "ck-avg after", x1: x(k + 1), x2: x(pts.length - 1), y1: y(s.after_avg), y2: y(s.after_avg)}));
    }
  }
  g.append(svg("path", {class: "ck-line", d: line}));
  const n = pts.length - 1;
  g.append(svg("circle", {class: "ck-dot", cx: x(n), cy: y(vals[n]), r: 3}));
  if (o.label) g.append(svg("text", {class: "ck-end", x: x(n) + 6, y: Math.min(H - B, Math.max(T + 8, y(vals[n]) + 4))}, ckNum(vals[n], s.unit)));
  const guide = svg("line", {class: "ck-guide", y1: T - 2, y2: H - B, x1: -9, x2: -9});
  const dot = svg("circle", {class: "ck-dot hover", r: 3.5, cx: -9, cy: -9});
  g.append(guide, dot);
  const tip = el("div", {class: "ck-tip", hidden: true});
  const box = el("div", {class: "ck-chart" + (o.cls ? " " + o.cls : "")}, g, tip);
  g.addEventListener("mousemove", e => {
    const r = g.getBoundingClientRect(), ix = (e.clientX - r.left) / r.width * W;
    const k = Math.max(0, Math.min(n, Math.round((ix - L) / ((W - L - R) / n))));
    guide.setAttribute("x1", x(k)); guide.setAttribute("x2", x(k));
    dot.setAttribute("cx", x(k)); dot.setAttribute("cy", y(vals[k]));
    tip.hidden = false;
    tip.textContent = `${ckDay(pts[k][0], true)} · ${ckNum(vals[k], s.unit)} ${ckUnit(s, vals[k])}`.trim();
    const px = x(k) / W * r.width;
    tip.style.left = Math.max(0, Math.min(r.width - tip.offsetWidth, px - tip.offsetWidth / 2)) + "px";
    tip.style.top = Math.max(-4, y(vals[k]) / H * r.height - 34) + "px";          // just above the point, clear of the row above
  });
  g.addEventListener("mouseleave", () => { tip.hidden = true; guide.setAttribute("x1", -9); guide.setAttribute("x2", -9); dot.setAttribute("cx", -9); });
  return box;
}
const ckTone = l => !l.material ? "flat" : l.good === "better" ? "up" : l.good === "worse" ? "down" : "flat";      // a move too small to matter is not coloured as news
function ckMove(l) {        // "▲ 26% worse" in words and colour
  if (l.delta_pct == null) return null;
  const arrow = l.direction === "up" ? "▲" : l.direction === "down" ? "▼" : "";
  return el("span", {class: "ck-move " + ckTone(l), title: l.material ? "" : "Too small a move, on too few clicks, to count as news"}, arrow ? arrow + " " : "", ckPct(l.delta_pct), l.good && l.material ? el("small", {text: " " + l.good}) : null);
}
const ckHeadless = t => (t || "").replace(/^\*\*[^*]+\*\*\s*\([^)]*\):\s*/, "").replace(/^./, c => c.toUpperCase());       // the watch's own line, without its name (shown above it)
function checksCard(m, c) {
  const id = String(m.id), lines = c.lines || [], series = c.series || {};
  const shown = new Set([...(c.top || []), ...(c.problems || [])]);
  (c.watches || []).forEach(w => { const h = lines.findIndex(l => l.key === "watch:" + w.id && l.head); if (h >= 0) shown.add(h); });
  const tiles = (c.top || []).map(i => lines[i]).filter(Boolean).map(l => {
    const s = series[l.series];
    return el("div", {class: "ck-tile"},
      el("div", {class: "ck-label", text: l.label}),
      el("div", {class: "ck-big"}, el("b", {text: ckNum(l.value, l.unit)}), ckMove(l)),
      el("div", {class: "ck-base", text: l.baseline != null ? `usual ${ckNum(l.baseline, l.unit)}` + (l.every && !/since|last 7/.test(l.every) ? ` (${l.every === "week" ? "the week before" : "middle of the last 4 " + l.every + "s"})` : "") : ""}),
      s ? miniChart(s, {w: 236, h: 40, tone: ckTone(l)}) : null,
      el("div", {class: "ck-why" + (l.outside ? " out" : ""), text: cap(l.words || "")}),
      ckLink(l));
  });
  const watches = (c.watches || []).map(w => {
    const s = series[w.series], head = lines.find(l => l.key === "watch:" + w.id && l.head) || {};
    const chart = s ? miniChart(s, {w: 780, h: 92, tone: ckTone(head), label: true, marks: true, zero: true, cls: "wide"}) : null;
    const state = w.ship_date ? `shipped ${ckDay(w.ship_date)}` : "not shipped yet";
    return el("div", {class: "ck-watch"},
      el("div", {class: "ck-wtop"}, el("b", {class: "ck-wname", text: w.name}), el("span", {class: "chip" + (w.ship_date ? "" : " warn"), text: state}),
        el("span", {class: "ck-wwhere", text: `pages with ${w.contains} in the address`}), el("span", {class: "grow"}),
        head.value != null ? el("span", {class: "ck-wnum"}, el("b", {text: ckNum(head.value, head.unit)}), " " + (head.unit || "")) : null, ckMove(head)),
      chart || el("div", {class: "ck-why", text: "No clicks yet for these pages, so there is nothing to draw."}),
      el("div", {class: "ck-wline"}, ckText(ckHeadless(head.text || w.headline || "")), " ", ckLink(head)));
  });
  const problems = (c.problems || []).map(i => lines[i]).filter(Boolean).map(l => el("div", {class: "ck-warn"}, el("b", {text: "Data problem: "}), ckText(l.text), " ", ckLink(l)));
  const rest = lines.map((l, i) => [l, i]).filter(([l, i]) => !shown.has(i) && l.text);
  const bySection = new Map();
  rest.forEach(([l]) => { if (!bySection.has(l.section)) bySection.set(l.section, []); bySection.get(l.section).push(l); });
  const more = el("details", {class: "ck-more", open: CHK.open[id] ? true : null, ontoggle: e => { CHK.open[id] = e.target.open; }},
    el("summary", {}, el("b", {text: "Everything else"}), ` ${many(rest.length, "more line")}, each with its link`),
    [...bySection].map(([sec, ls]) => el("div", {class: "ck-sec"}, el("div", {class: "kicker", text: sec}),
      ls.map(l => el("div", {class: "ck-row" + (l.kind === "break" ? " brk" : "")}, ckText(l.text), " ", ckLink(l))))));
  return el("article", {class: "dk-card ck-card"},
    el("div", {class: "dk-head"}, el("b", {class: "ck-title", text: "Daily checks"}), el("span", {class: "chip", text: ckDay(c.today, true)}),
      c.last_final_day ? el("span", {class: "dk-where", text: `Google's newest final day: ${ckDay(c.last_final_day, true)}`}) : null, el("span", {class: "grow"}), el("span", {class: "th-when", text: clock(m.at)})),
    problems,
    tiles.length ? [el("div", {class: "kicker ck-k", text: "What moved most against its own history"}), el("div", {class: "ck-tiles"}, tiles)] : null,
    watches.length ? [el("div", {class: "kicker ck-k", text: "Projects you watch"}), watches] : null,
    rest.length ? more : null);
}
function checksNode(m) {            // the card once its data is here; until then (or if it is gone) the text as it always was
  const plainNode = el("div", {class: "th-msg mgr"}, el("div", {class: "th-bubble"}, wordsNode(m.text)), el("i", {class: "th-when", text: clock(m.at)}));
  const got = CHK.data.get(m.checks);
  if (got && got.done) return got.done.lines ? checksCard(m, got.done) : plainNode;
  const holder = el("div", {class: "ck-hold"}, plainNode);
  checksData(m.checks).then(c => {
    CHK.data.get(m.checks).done = c || {};
    if (c && c.lines && holder.isConnected) holder.replaceWith(checksCard(m, c));
  });
  return holder;
}
// ---------------------------------------------------------------- answers from the record, with their sources
function recordReply(m) {
  const text = el("div", {class: "th-bubble ra-text"});
  text.innerHTML = esc(m.text).replace(/\[(\d+(?:, \d+)*)\]/g, (_, n) => `<sup class="ra-ref">${n}</sup>`);
  const src = (m.sources || []).map(s => {
    const whose = s.kind === "person" ? "Who is who" : s.mine ? (s.kind === "card" ? "Your project card" : "You") : `${s.who || "Someone else"}, not your decision`;
    const open = s.link ? el("a", {class: "ck-link", href: s.link, target: "_blank", rel: "noopener noreferrer", title: s.link}, host(s.link) + " ↗")
      : s.file ? el("button", {class: "linkish ra-open", type: "button", title: s.file, text: "open " + s.file_name, onclick: () => act("open-source", {path: s.file})}) : (s.source ? el("span", {class: "ra-plain", text: s.source}) : null);
    return el("li", {class: s.mine ? "mine" : ""},
      el("span", {class: "ra-n", text: String(s.n)}),
      el("div", {}, el("div", {class: "ra-meta"}, s.kind === "person" ? el("b", {text: "Who is who"}) : [el("b", {text: s.when}), " · " + whose + (s.area ? " · " + s.area : "")]),
        el("div", {class: "ra-what"}, s.quote ? [s.text + " ", el("q", {text: s.quote})] : s.text), open));
  });
  return el("div", {class: "th-msg mgr"}, el("div", {class: "ra-wrap"}, text,
    src.length ? el("div", {class: "ra-src"}, el("div", {class: "kicker", text: m.sources.length === 1 ? "Source" : "Sources"}), el("ol", {}, src)) : null), el("i", {class: "th-when", text: clock(m.at)}));
}
function recordStarters() {         // beside the message box: what you can ask the manager about the past
  const chip = text => el("button", {class: "th-starter", type: "button", title: "Ask about any project or decision since June 2026; the answer quotes the record and lists its sources",
    onclick: () => { DESK.box.value = text; DESK.box.focus(); DESK.box.setSelectionRange(text.length, text.length); DESK.box.dispatchEvent(new Event("input")); }}, text.trim() + "…");
  return el("div", {class: "th-starters"}, chip("Where did we land on "), chip("What did I decide about "), el("span", {class: "th-starter-hint", text: "answers from your record since June, with sources"}));
}
// One entry in the thread. Lines about one agent's stop (LINE_KINDS) fold together and open to the agent's own words.
// A new kind of card goes in threadBody, as one more `if (m.kind === …) return …` line; threadNode wraps any node.
const LINE_KINDS = new Set(["report", "note", "did", "ask"]);
function threadNode(m, earlier) {
  const node = threadBody(m);
  if (m.from !== "you" && LINE_KINDS.has(m.kind)) { node.dataset.mid = String(m.id); addFull(node, m); }
  return earlier && earlier.length ? foldWrap(node, m, earlier) : node;
}
function threadBody(m) {
  if (m.kind === "spend") return spendNode(m);
  const sentWith = m.files && m.files.length ? many(m.files.length, "attachment") + ": " + m.files.join(", ") : "";
  if (m.from === "you") return el("div", {class: "th-msg you"}, el("div", {class: "th-bubble"}, m.text, sentWith ? el("small", {class: "th-files", text: sentWith}) : null), el("i", {text: clock(m.at / 1)}));
  if (m.kind === "slack") return slackCard(m);
  if (m.kind === "ask" && m.state === "open") return askCard(m);
  if (m.kind === "report" && m.state === "open") return reportCard(m);
  if (m.kind === "offer" && m.state === "open") return offerCard(m);
  if (m.kind === "offer") return el("div", {class: "th-line"}, el("span", {class: "th-mark", text: "↩"}), el("div", {}, el("span", {text: m.text}), el("div", {class: "th-said", text: "You answered: " + (m.answer || "")})), el("i", {class: "th-when", text: clock(m.at)}));
  if (m.kind === "report") return el("div", {class: "th-line"}, el("span", {class: "th-mark", text: m.state === "answered" ? "↩" : "•"}), el("div", {}, agentLink(m), " ", el("span", {text: m.text}),
    m.state === "answered" ? el("div", {class: "th-said", text: "You told it: " + (m.answer || "") + (m.files && m.files.length ? "  ·  " + many(m.files.length, "attachment") : "")}) : null, lookLink(m.look, m)), el("i", {class: "th-when", text: clock(m.at)}));
  const when = el("i", {class: "th-when", text: clock(m.at)});
  if (m.kind === "ask") return el("div", {class: "th-line"}, el("span", {class: "th-mark", text: m.state === "answered" ? "↩" : "·"}), el("div", {}, agentLink(m), " ", el("span", {text: m.text}),
    el("div", {class: "th-said", text: m.state === "answered" ? "You answered: " + (m.answer || "") + (sentWith ? "  ·  " + sentWith : "") : m.state === "dismissed" ? "You cleared this question here." : "It moved on before this was answered."})), when);
  if (m.kind === "did") return el("div", {class: "th-line"}, el("span", {class: "th-mark done", text: "✓"}), el("div", {}, agentLink(m), " ", el("span", {text: m.text}),
    el("div", {class: "th-said", text: "I told it: “" + (m.said || "") + "”" + (m.why ? "  ·  " + m.why : "")}), lookLink(m.look, m)), when);
  if (m.kind === "note") return el("div", {class: "th-line"}, el("span", {class: "th-mark", text: "•"}), el("div", {}, agentLink(m), " ", el("span", {text: m.text}), lookLink(m.look, m)), when);
  if (m.kind === "checks" && m.checks) return checksNode(m);
  if (m.kind === "reply" && m.sources && m.sources.length) return recordReply(m);
  const signAcct = m.signin || (m.kind === "reply" && /Please run \/login|^Not logged in/.test(m.text || "") ? ((S.accounts || []).find(x => x.manager) || {id: "default"}).id : "");
  if (signAcct) return el("div", {class: "th-msg mgr"}, el("div", {class: "th-bubble"}, wordsNode(m.signin ? m.text : "I'm signed out of Claude, so I couldn't do that. Press Sign in: it opens a terminal here. If it doesn't ask you to sign in by itself, type /login in it and follow the steps. Then send your message again."),
    el("div", {class: "th-signin"}, el("button", {class: "btn primary", type: "button", text: "Sign in", title: "Opens a terminal on the manager's account, in this app, to sign in",
      onclick: () => accountAct("signin", {id: signAcct}).then(r => { if (r && r.title) { S.pending = {title: r.title}; const d = $("prefs"); if (d && d.open) d.close(); setView("focus"); } })}))), when);
  return el("div", {class: "th-msg mgr" + (m.kind === "brief" ? " brief" : "")}, el("div", {class: "th-bubble"}, m.kind === "brief" ? el("div", {class: "md plain", text: m.text}) : wordsNode(m.text)), when);
}
// What the agent actually wrote: its whole reply, copied by the server from its conversation when the line was
// written (never retyped by the manager), shown the way the Conversation view shows it, with Copy.
const FULL = new Map();
function addFull(node, m) {
  if (!m.full && !agentOf(m)) return;
  const id = String(m.id), open = DESK.fullOpen.has(id);
  const box = el("div", {class: "th-full", hidden: !open});
  const btn = el("button", {class: "th-more", type: "button", "aria-expanded": String(open), text: open ? "Hide what it wrote" : "What it wrote",
    title: "Its whole reply, exactly as it wrote it", onclick: e => {
      e.stopPropagation();
      const now = !DESK.fullOpen.has(id);
      if (now) DESK.fullOpen.add(id); else DESK.fullOpen.delete(id);
      box.hidden = !now; btn.textContent = now ? "Hide what it wrote" : "What it wrote"; btn.setAttribute("aria-expanded", String(now));
      if (now) { fillFull(m, box); if (m.sid) api("/api/seen", {sid: m.sid}).catch(() => {}); }
    }});
  if (open) fillFull(m, box);
  const did = node.querySelector(".dk-did") || node.querySelector(".dk-head");
  if (did) did.after(el("div", {class: "th-morerow"}, btn), box);
  else { const body = node.children[1] || node; body.append(" ", btn, box); }
}
function fillFull(m, box) {
  const id = String(m.id);
  if (!FULL.has(id)) FULL.set(id, api("/api/full?id=" + encodeURIComponent(m.id)).catch(e => ({error: e.message})));
  if (!box.firstChild) put(box, el("div", {class: "working-line"}, el("span", {class: "dot working"}), "Getting what it wrote…"));
  FULL.get(id).then(r => {
    if (!r || r.error) { FULL.delete(id); return put(box, el("div", {class: "th-note", text: (r && r.error) || "It couldn't be found."})); }
    const copy = el("button", {class: "btn quiet th-copy", type: "button", text: "Copy", title: "Copies its reply exactly as it wrote it",
      onclick: () => navigator.clipboard.writeText(r.text).then(() => { copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1600); }, () => toast("Couldn't copy it. Select the text and copy it yourself.", true))});
    put(box, el("div", {class: "th-full-head"}, el("b", {text: (m.agent || "It") + " wrote"}), r.at ? el("i", {text: clock(r.at)}) : null,
      r.kept === false ? el("i", {text: "· from its conversation"}) : null, el("span", {class: "grow"}), copy), el("div", {class: "th-full-text"}, wordsNode(r.text)));
  });
}
// Repeated lines from one agent fold into its newest one; the earlier ones are one click away. An open card never folds away.
function foldThread(msgs) {
  const out = [], last = new Map();
  for (const m of msgs) {
    const item = {m, earlier: []};
    if (m.from !== "you" && m.sid && LINE_KINDS.has(m.kind)) {
      const prev = last.get(m.sid);
      if (prev && prev.m.state !== "open") { prev.gone = true; item.earlier = prev.earlier.concat([prev.m]); }
      last.set(m.sid, item);
    }
    out.push(item);
  }
  return out.filter(x => !x.gone);
}
function foldWrap(node, m, earlier) {
  const id = String(m.id), open = DESK.unfold.has(id);
  const list = el("div", {class: "th-earlier", hidden: !open}, earlier.map(e => threadNode(e)));
  const words = o => (o ? "Hide the earlier " : "") + (o ? (earlier.length === 1 ? "one" : earlier.length) : many(earlier.length, "earlier line"));
  const btn = el("button", {class: "th-more th-fold", type: "button", "aria-expanded": String(open), text: words(open), title: "Earlier lines from this agent, folded into this one", onclick: e => {
    e.stopPropagation();
    const now = !DESK.unfold.has(id);
    if (now) DESK.unfold.add(id); else DESK.unfold.delete(id);
    list.hidden = !now; btn.textContent = words(now); btn.setAttribute("aria-expanded", String(now));
  }});
  const head = node.querySelector(".dk-head");
  if (head) head.querySelector(".th-agent").after(btn);
  else { const link = node.querySelector(".th-agent"); if (link) link.after(" ", btn); }
  return el("div", {class: "th-group"}, list, node);
}

// ---- the left column: every agent under its project, with what it wants from you. Click one to see only its lines.
const NEED_RANK = {decide: 0, look: 1, working: 2, idle: 3};
const deskAgents = () => (S.allAgents || S.agents).filter(a => !a.helper && !a.manager && !a.signin);
function lastLine(a) { return (S.thread || []).slice().reverse().find(m => m.sid === a.sid && m.from !== "you" && LINE_KINDS.has(m.kind)); }
// One short word and one colour per state, the same in every panel: ochre needs you, green finished or working, sand idle.
const PILL = {decide: "Needs you", look: "Finished", working: "Working", idle: "Idle", mute: "Muted"};
const pillKind = a => a.notify === "mute" ? "mute" : PILL[needOf(a)] ? needOf(a) : "idle";
// An agent's last hour as a small line (drawn only when it did something), and what it has cost today.
const agentSide = a => el("span", {class: "pj-side", title: "What it did over the last hour, and what it has cost today"},
  (a.pulse || []).some(Boolean) ? svg("svg", {class: "pj-spark", viewBox: "0 0 60 18"},
    svg("path", {class: "area", d: sparkPath(a.pulse, 60, 18) + " L59 18 L1 18 Z"}), svg("path", {class: "line", d: sparkPath(a.pulse, 60, 18)}),
    needOf(a) === "working" ? svg("circle", {class: "now", cx: 59, cy: (16 - (a.pulse[a.pulse.length - 1] / Math.max(4, ...a.pulse)) * 13).toFixed(1), r: 2}) : null) : null,
  a.today >= 1 ? el("span", {class: "pj-cost", text: "$" + Math.round(a.today)}) : null);
function stateLine(a) {
  const need = needOf(a);
  if (need === "decide") {
    const m = openAsks().find(x => x.sid === a.sid), c = (m && m.card) || {};
    const q = (c.question && c.question.title) || (c.needs && c.needs[0] && !c.picker && c.needs[0].q) || (a.question && a.question.title) || (c.needs && c.needs[0] && c.needs[0].q) || "";
    return ["ask", "Needs your decision" + (q ? ": " + q : "")];
  }
  if (need === "look") { const m = lastLine(a); return ["look", "Finished: " + (m ? m.text : plain(a.snippet).slice(0, 200) || "look when you can")]; }
  if (need === "working") return ["work", "Working" + (a.now ? ": " + a.now : "")];
  if (a.notify === "mute") return ["", "Muted"];
  if (a.hush === "timer") return ["", "Idle after a timer check"];
  return ["", "Idle, stopped " + sinceWords(live(a.age))];
}
function setOnly(sid) {
  DESK.only = DESK.only === sid ? "" : sid;
  DESK.sig = ""; DESK.leftSig = ""; closePops();
  renderDesk(true);
  requestAnimationFrame(() => { DESK.feed.scrollTop = DESK.feed.scrollHeight; });
}
function projectHead(slug, list) {
  const meta = slug ? (S.projects || {})[slug] : null;
  if (!meta) return el("div", {class: "pj-head"}, el("span", {class: "pj-name other", text: slug ? slug : "Other"}));
  const bits = [...(meta.tickets || []), ...(meta.prs || []).map(p => "PR " + p)];
  return el("div", {class: "pj-head"},
    el("button", {class: "pj-name", type: "button", title: "Open the project card: what was decided, when, in your words", onclick: () => openProject(slug)}, meta.title),
    bits.length || (meta.links || []).length ? el("div", {class: "pj-meta"}, bits.map(b => el("span", {text: b})),
      (meta.links || []).map(u => el("a", {href: u, target: "_blank", rel: "noopener noreferrer", text: host(u) + " ↗"}))) : null,
    meta.ship ? el("div", {class: "pj-num", title: meta.ship, text: meta.ship}) : null,
    meta.watch ? el("div", {class: "pj-num pj-watch " + (meta.watch.good === "better" ? "up" : meta.watch.good === "worse" ? "down" : ""), title: "The number you check daily for this project, from this morning's checks: " + meta.watch.name},
      el("b", {text: Math.round(meta.watch.value * 10) / 10 + " " + meta.watch.unit}), meta.watch.delta_pct != null && Math.abs(meta.watch.delta_pct) >= 1 ? " " + (meta.watch.delta_pct > 0 ? "▲ +" : "▼ ") + Math.round(meta.watch.delta_pct) + "%" : "",
      meta.watch.shipped ? " since it shipped" : " (not shipped yet)") : null);
}
function drawLeft() {
  // Your agents in four plain tiers, most pressing first. Only what needs you gets a second line (its question);
  // finished ones say when, working ones say what they are doing now, idle and muted ones sit small at the bottom.
  const all = deskAgents();
  const tierOf = a => a.notify === "mute" ? "rest" : ({decide: "decide", look: "look", working: "working"})[needOf(a)] || "rest";
  const sig = JSON.stringify([all.map(a => [a.sid, a.title, tierOf(a), stateLine(a)[1], a.notify, brief(live(a.age))]), DESK.only, DESK.restOpen, DESK.lookOpen, (S.aides || []).map(a => a.pid)]);
  if (sig === DESK.leftSig) return;
  DESK.leftSig = sig;
  const tiers = {decide: [], look: [], working: [], rest: []};
  for (const a of all) tiers[tierOf(a)].push(a);
  tiers.look.sort((x, y) => live(x.age) - live(y.age));
  tiers.decide.sort((x, y) => live(x.age) - live(y.age));
  tiers.working.sort((x, y) => x.title.localeCompare(y.title));
  tiers.rest.sort((x, y) => (x.notify === "mute") - (y.notify === "mute") || x.title.localeCompare(y.title));
  const ago = a => { const s = brief(live(a.age)); return s === "now" ? "now" : s; };
  const row = (a, tier) => {
    const on = DESK.only === a.sid, text = stateLine(a)[1].replace(/^(Needs your decision|Finished|Working|Muted)(: |$)/, "");
    const meta = (S.projects || {})[a.project];
    return el("div", {class: "ag " + tier + (on ? " on" : "") + (a.notify === "mute" ? " off" : ""), role: "button", tabindex: "0", "aria-pressed": String(on),
      title: (meta ? meta.title + ". " : "") + (on ? "Showing only this agent. Click to show everything again." : "Click to show only this agent in the thread."),
      onclick: () => setOnly(a.sid), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOnly(a.sid); } }},
      tier === "working" ? el("span", {class: "ag-dot"}) : null,
      el("button", {class: "th-agent", type: "button", title: "Open " + a.title + " in Focus", onclick: e => { e.stopPropagation(); select(a.pid, true); setView("focus"); }}, a.title),
      tier === "look" || tier === "decide" ? el("span", {class: "ag-when", text: ago(a)}) : tier === "rest" && a.notify === "mute" ? el("span", {class: "ag-when", text: "muted"}) : null,
      tier === "decide" && text ? el("p", {class: "ag-q", text: cap(text)}) : null,
      tier === "working" && text ? el("p", {class: "ag-now", text: cap(text)}) : null);
  };
  const HEADS = {decide: "Needs you", look: "Finished, to look at", working: "Working now", rest: "Idle"};
  const tier = k => {
    const list = tiers[k];
    if (!list.length) return null;
    const folded = k === "rest" && !DESK.restOpen;
    const SHOW = 5, cut = k === "look" && list.length > SHOW + 1 && !DESK.lookOpen;       // the newest few; older ones on request
    return el("section", {class: "tier " + k},
      k === "rest" ? el("button", {class: "tier-head fold", type: "button", "aria-expanded": String(!folded), onclick: () => { DESK.restOpen = !DESK.restOpen; DESK.leftSig = ""; drawLeft(); }},
          `${list.length} idle or muted`, el("span", {class: "chev", text: folded ? "Show" : "Hide"}))
        : el("h4", {class: "tier-head"}, HEADS[k], el("span", {class: "n", text: String(list.length)})),
      folded ? null : (cut ? list.slice(0, SHOW) : list).map(a => row(a, k)),
      k === "look" && list.length > SHOW + 1 ? el("button", {class: "tier-more", type: "button", onclick: () => { DESK.lookOpen = !DESK.lookOpen; DESK.leftSig = ""; drawLeft(); }},
        DESK.lookOpen ? "Show fewer" : `${list.length - SHOW} more, older`) : null);
  };
  DESK.leftCount.textContent = "";
  put(DESK.leftList, all.length ? ["decide", "look", "working", "rest"].map(tier) : el("p", {class: "who-hint", text: "No agents are open."}),
    (S.aides || []).length ? el("p", {class: "who-hint pj-aides"}, "Helpers, not counted: ", (S.aides || []).map((a, i) => [i ? ", " : "",
      el("button", {class: "linkish", type: "button", text: a.title, onclick: () => { select(a.pid, true); setView("focus"); }})])) : null);
}
// A project card, shown the way it is written, with what you decided first.
const CARD_ORDER = ["WHAT THE USER HAS DECIDED", "WHERE IT STANDS", "NUMBERS THAT MATTER", "STILL OPEN", "WHAT IT IS", "WHAT OTHERS HAVE ASKED OR SUGGESTED", "WHO IS INVOLVED"];
const CARD_NAMES = {"WHAT THE USER HAS DECIDED": "What you decided", "WHAT OTHERS HAVE ASKED OR SUGGESTED": "What others asked or suggested (not your decisions)"};
async function openProject(slug) {
  if (document.querySelector("dialog[open]")) return;
  closePops();
  let r;
  try { r = await api("/api/project?slug=" + encodeURIComponent(slug)); } catch (e) { return toast(e.message, true); }
  const secs = r.sections.filter(x => x.text).sort((x, y) => (CARD_ORDER.indexOf(x.head) + 99) % 99 - (CARD_ORDER.indexOf(y.head) + 99) % 99);
  const meta = r.meta || {}, here = deskAgents().filter(a => a.project === slug);
  const bits = [...(meta.tickets || []), ...(meta.prs || []).map(p => "PR " + p)];
  put($("proj-body"), el("h2", {text: meta.title || slug}),
    bits.length ? el("div", {class: "pj-meta big"}, bits.map(b => el("span", {text: b}))) : null,
    here.length ? el("p", {class: "conv-hint"}, many(here.length, "agent") + " on it now: ", here.map((a, i) => [i ? ", " : "", el("button", {class: "linkish", type: "button", text: a.title, onclick: () => { $("proj").close(); select(a.pid, true); setView("focus"); }})])) : null,
    secs.map(x => el("section", {class: "pj-sec"}, el("h3", {text: CARD_NAMES[x.head] || cap(x.head.toLowerCase())}), (() => { const md = el("article", {class: "md"}); md.innerHTML = markdown(x.text); return md; })())),
    el("p", {class: "conv-hint", text: "From the record of your Slack, meetings, tickets and files since June. Where it says “The user”, that is you."}));
  $("proj").showModal();
  $("proj-body").scrollTop = 0;
}
$("proj-done").addEventListener("click", () => $("proj").close());
$("proj").addEventListener("click", e => { if (e.target === $("proj")) $("proj").close(); });

// ---- the narrow window: the two side panels become buttons by the message box, each opening as a small panel
function closePops() { if (!DESK.bar) return; for (const p of DESK.bar.querySelectorAll(".th-pop")) p.hidden = true; for (const b of DESK.bar.querySelectorAll(".th-popbtn")) b.setAttribute("aria-expanded", "false"); }
function popButton(pop, label) {
  const b = el("button", {class: "btn quiet th-popbtn", type: "button", "aria-expanded": "false", onclick: e => {
    e.stopPropagation();
    const open = pop.hidden;
    closePops();
    pop.hidden = !open; b.setAttribute("aria-expanded", String(open));
  }}, label);
  return b;
}
document.addEventListener("click", e => { if (DESK.bar && !e.target.closest(".th-pop") && !e.target.closest(".th-popbtn")) closePops(); });

// ---- answering from the keyboard: ↑ ↓ (or j k) move between open questions, 1 2 3 pick, Enter sends, Esc leaves
const deskQs = () => DESK.feed ? [...DESK.feed.querySelectorAll(".dk-card .dk-need")].filter(n => n.querySelector("button.dk-opt")) : [];
function kbMark(n) {
  for (const x of DESK.feed.querySelectorAll(".dk-need.kb")) x.classList.remove("kb");
  DESK.kb = null;
  if (!n) return;
  n.classList.add("kb");
  const card = n.closest("[data-mid]");
  DESK.kb = card ? {mid: card.dataset.mid, i: [...card.querySelectorAll(".dk-need")].indexOf(n)} : null;
  n.scrollIntoView({block: "nearest", behavior: "smooth"});
}
function kbRestore() {
  if (!DESK.kb) return;
  const card = DESK.feed.querySelector(`[data-mid="${DESK.kb.mid}"]`), n = card && card.querySelectorAll(".dk-need")[DESK.kb.i];
  if (n && n.querySelector("button.dk-opt")) n.classList.add("kb"); else DESK.kb = null;
}
function deskKey(e) {
  if (S.view !== "desk" || !DESK.feed) return false;
  if (e.key === "Escape" && DESK.bar && [...DESK.bar.querySelectorAll(".th-pop")].some(p => !p.hidden)) { closePops(); return true; }
  const qs = deskQs();
  if (!qs.length) return false;
  let i = qs.findIndex(n => n.classList.contains("kb"));
  const k = e.key, down = k === "ArrowDown" || k === "j", up = k === "ArrowUp" || k === "k";
  if (down || up) {
    e.preventDefault();
    i = i < 0 ? (down ? 0 : qs.length - 1) : Math.max(0, Math.min(qs.length - 1, i + (down ? 1 : -1)));
    kbMark(qs[i]);
    return true;
  }
  if (k === "Escape") { if (i < 0) return false; kbMark(null); return true; }
  if (/^[1-9]$/.test(k)) {
    if (i < 0) { i = 0; kbMark(qs[0]); }
    const b = qs[i].querySelectorAll("button.dk-opt")[+k - 1];
    e.preventDefault();
    if (b && !b.disabled) b.click();
    return true;
  }
  if (k === "Enter" && i >= 0) {
    const card = qs[i].closest(".dk-card"), go = card && card.querySelector(".dk-acts .btn.primary");
    e.preventDefault();
    if (go && !go.disabled) go.click();
    return true;
  }
  return false;
}
const keyHint = () => el("span", {class: "th-keys", title: "Works when you are not typing in a box"},
  el("kbd", {text: "↑"}), el("kbd", {text: "↓"}), " questions  ", el("kbd", {text: "1"}), el("kbd", {text: "2"}), el("kbd", {text: "3"}), " pick  ", el("kbd", {text: "Enter"}), " send  ", el("kbd", {text: "Esc"}), " leave");

function renderDesk(force) {
  if (!DESK.shell) {
    DESK.box = el("textarea", {class: "th-box", rows: "1", placeholder: "Tell the manager anything: what you decided, what to chase, what to stop telling you about…",
      onkeydown: e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sayToManager(); } },
      oninput: () => { DESK.box.style.height = "auto"; DESK.box.style.height = Math.min(DESK.box.scrollHeight + 2, 160) + "px"; }});
    DESK.feed = el("div", {class: "th-feed"});
    DESK.sub = el("div", {class: "nd"});
    DESK.slack = el("input", {type: "checkbox", onchange: e => act("phone-reach", {on: e.target.checked})});
    DESK.shell = el("div", {class: "th-in"},
      el("header", {class: "th-top"}, el("div", {}, el("h2", {text: "Manager"}), DESK.sub, DESK.guessLine = el("button", {class: "gs-line", type: "button", hidden: true, title: "How close my guesses at your answers came. Opens Rules & record for the score by kind of question.", onclick: () => openOrders()})), el("span", {class: "grow"}),
        DESK.autoLabel = el("label", {class: "sw th-slack", title: "On: the manager sends routine answers to your agents by itself. Off: it drafts them with its pick marked and you press Send. Off by default since the Nov 30 backtest on your real answers: about 9 in 10 of the replies it would have sent by itself were not what you actually said."}, DESK.auto = el("input", {type: "checkbox", onchange: e => act("auto-answers", {on: e.target.checked})}), el("span", {}, el("b", {text: "Answer routine for me"}))),
        el("label", {class: "sw th-slack", title: "A question that sits unanswered for two minutes while you are away from this window goes to the “Agents manager” conversation in the Claude app on your phone (Code tab), with a notification. You can answer it there."}, DESK.slack, el("span", {}, el("b", {text: "Alert my phone"}))),
        el("button", {class: "btn quiet", type: "button", text: "Rules & record", title: "Your standing orders, the working rules new agents get, and how often you send the manager's drafts unchanged", onclick: openOrders})),
      DESK.feed);
    DESK.att = attachTo("mgr", DESK.box, DESK.shell);
    // Just above the message box, where your eyes are: the filter you set, the keys, and (on a narrow window) the two side panels as buttons.
    DESK.leftPop = el("div", {class: "th-pop left", hidden: true});
    DESK.sidePop = el("div", {class: "th-pop right", hidden: true});
    DESK.leftBtn = popButton(DESK.leftPop, DESK.leftBtnText = el("span"));
    DESK.sideBtn = popButton(DESK.sidePop, DESK.sideBtnText = el("span"));
    DESK.only_ = el("span", {class: "th-only", hidden: true});
    DESK.keys = el("span", {class: "th-keyhint", hidden: true}, keyHint());
    DESK.bar = el("div", {class: "th-bar"}, DESK.leftBtn, DESK.only_, el("span", {class: "grow"}), DESK.keys, DESK.sideBtn, DESK.leftPop, DESK.sidePop);
    DESK.shell.append(DESK.bar, DESK.att.row, recordStarters(), el("div", {class: "th-compose"}, DESK.att.clip, DESK.box, el("button", {class: "btn primary", type: "button", text: "Send", onclick: () => sayToManager()})));
    // Beside the thread, in the empty margins (the thread itself stays centred where it was): agents by project on the left, who may ping you on the right.
    DESK.leftList = el("div", {class: "pj-list"});
    DESK.left = el("aside", {class: "th-left"}, el("h3", {}, "Your agents", DESK.leftCount = el("span", {class: "cnt"})), DESK.leftList);
    DESK.side = el("aside", {class: "th-side"}, el("h3", {}, "Who may ping you", DESK.whoCount = el("span", {class: "cnt"})), DESK.who = el("div", {class: "who-list"}));
    DESK.wrap = el("div", {class: "th-wrap"}, DESK.shell);
    const narrow = window.matchMedia("(max-width: 1435px)");      // below this the margins are too thin for the panels
    const placeSide = () => {
      DESK.narrow = narrow.matches;
      closePops();
      for (const p of [DESK.side, DESK.left]) p.classList.toggle("popped", narrow.matches);
      if (narrow.matches) { DESK.leftPop.append(DESK.left); DESK.sidePop.append(DESK.side); } else DESK.wrap.append(DESK.left, DESK.side);
      DESK.barSig = "";
      drawBar();
    };
    narrow.addEventListener("change", placeSide);
    placeSide();
    put($("desk"), DESK.wrap);
    inboxMount();
  }
  const nd = S.needs || {}, ndn = k => Array.isArray(nd[k]) ? nd[k].length : nd[k] || 0;        // what needs you, as four counts in the state colours
  const ndSig = JSON.stringify([nd.decide, nd.look, nd.idle, nd.working]);
  if (ndSig !== DESK.ndSig) {
    DESK.ndSig = ndSig;
    const need = nd.decide || [], rest = [ndn("look") ? `${ndn("look")} finished to look at` : "", ndn("working") ? `${ndn("working")} working` : "", ndn("idle") ? `${ndn("idle")} idle` : ""].filter(Boolean).join(" · ");
    const who = t => el("button", {class: "nd-who", type: "button", title: "Show only this agent in the thread", onclick: () => { const a = deskAgents().find(x => x.title === t); if (a && DESK.only !== a.sid) setOnly(a.sid); }}, t);
    put(DESK.sub,       // the first thing you read: one large sentence saying whether anything needs you, then the rest in a quiet line
      el("p", {class: "nd-hero"}, need.length === 1 ? [who(need[0]), " needs your decision."] : need.length ? `${need.length} agents need your decision.` : "Nothing needs you right now."),
      need.length > 1 ? el("p", {class: "nd-names"}, need.map((t, i) => [i ? ", " : "", who(t)])) : null,
      rest ? el("p", {class: "nd-rest", text: rest}) : null);
  }
  DESK.sub.title = (S.score && S.score.n ? `${S.score.as_drafted} of ${S.score.n} answers sent as drafted. ` : "") + (S.reads ? `Manager reads today: ${S.reads.n}, ${money(S.reads.cost || 0)}.` : "");
  // Who may ping you: one row per agent name, with what it is doing and a three-way setting.
  const MODES = [["all", "Everything", "Notifies you when it stops or asks, and the manager shows what it reports."],
    ["decisions", "Decisions", "You hear from it only when it asks you to decide something."],
    ["mute", "Muted", "No notifications, not counted as waiting, and the manager does not read it."]];
  const rank = a => a.notify === "mute" ? 9 : NEED_RANK[needOf(a)] ?? 5;
  const names = [...new Map(deskAgents().map(a => [a.title, a])).values()].sort((x, y) => rank(x) - rank(y) || x.title.localeCompare(y.title));
  const whoSig = JSON.stringify([names.map(a => [a.title, a.notify, a.hush, needOf(a), a.plan]), DESK.whoOpen]);
  if (whoSig !== DESK.whoSig) {
    DESK.whoSig = whoSig;
    // Everyone may reach you unless you said otherwise, so only the exceptions are listed; the full list opens on request.
    const odd = names.filter(a => (a.notify || "all") !== "all");
    DESK.whoCount.textContent = odd.length ? "Everyone can, except:" : names.length ? "Everyone can reach you when they stop or ask." : "";
    const pickFor = a => {
      const mode = a.notify || "all";
      const pick = el("select", {class: "who-pick", "aria-label": "What " + a.title + " may notify you about", title: MODES.find(x => x[0] === mode)[2],
        onchange: e => act("notify", {title: a.title, mode: e.target.value}).then(() => { clearTimeout(timer); tick(); })},
        MODES.map(([m, label, what]) => el("option", {value: m, title: what, text: m === "all" ? "Everything" : m === "decisions" ? "Decisions only" : "Muted"})));
      pick.value = mode;
      const word = {all: "Everything", decisions: "Decisions only", mute: "Muted"}[mode];      // the word shows at its own width; the menu sits invisibly over it
      return el("div", {class: "who-row" + (mode === "all" ? "" : " " + mode)},
        el("button", {class: "th-agent", type: "button", title: "Open " + a.title, onclick: () => { select(a.pid, true); setView("focus"); }}, a.title),
        a.plan ? el("span", {class: "plan", text: a.plan, title: "Runs on the “" + a.plan + "” plan"}) : el("span"),
        el("span", {class: "who-set"}, el("span", {class: "who-word", text: word}), pick));
    };
    const rest = names.filter(a => (a.notify || "all") === "all");
    put(DESK.who, names.length ? [
      odd.length ? el("div", {class: "who-odd"}, odd.map(pickFor)) : null,
      rest.length ? el("button", {class: "who-more", type: "button", "aria-expanded": String(Boolean(DESK.whoOpen)), onclick: () => { DESK.whoOpen = !DESK.whoOpen; DESK.whoSig = ""; renderDesk(); }},
        DESK.whoOpen ? "Hide the others" : odd.length ? `Change one of the other ${rest.length}` : `Change one of the ${rest.length}`) : null,
      DESK.whoOpen ? el("div", {class: "who-all"}, rest.map(pickFor)) : null] : el("p", {class: "who-hint", text: "No agents are open."}));
  }
  inboxDraw();
  drawGuessLine();
  drawLeft();
  drawBar();
  DESK.slack.checked = S.phone !== false;
  DESK.auto.checked = Boolean(S.auto);
  const only = DESK.only && deskAgents().find(a => a.sid === DESK.only);
  if (DESK.only && !only && !(S.thread || []).some(m => m.sid === DESK.only)) DESK.only = "";
  const msgs = (S.thread || []).filter(m => m.kind !== "slack" && (!DESK.only || m.sid === DESK.only));      // Slack stays in Slack (removed 12/4)
  const sig = JSON.stringify([DESK.only, msgs.map(m => [m.id, m.state, m.card && m.card.picker ? [(agentOf(m) || {}).ask, (agentOf(m) || {}).question] : 0, m.shot ? m.shot.at : 0, m.seen ? 1 : 0, Boolean(agentOf(m))]), S.thinking, S.reading, DESK.pressing || ""]);
  if (sig === DESK.sig && !force) return;
  const atEnd = !DESK.sig || DESK.feed.scrollHeight - DESK.feed.scrollTop - DESK.feed.clientHeight < 160;
  DESK.sig = sig;
  const typing = document.activeElement && document.activeElement.classList.contains("dk-reply") && DESK.feed.contains(document.activeElement) ? document.activeElement : null;
  const keep = typing ? {id: typing.dataset.id, a: typing.selectionStart, b: typing.selectionEnd} : null, top = DESK.feed.scrollTop;
  if (typing) DESK.edited[keep.id] = typing.value;
  const items = DESK.only ? msgs.map(m => ({m, earlier: []})) : foldThread(msgs);       // one agent picked: all of its lines, unfolded
  put(DESK.feed, items.length ? items.map(x => threadNode(x.m, x.earlier))
      : DESK.only ? el("div", {class: "empty"}, el("strong", {text: "Nothing from this agent yet"}), "The manager writes here when it stops.")
      : el("div", {class: "empty"}, el("strong", {text: "Nothing yet"}), "As your agents stop, the manager reads what they did. Routine things it handles and notes here. Anything that is yours to decide shows up here with the answers ready."),
    (S.reading || []).filter(t => !only || t === only.title).map(t => el("div", {class: "working-line th-think"}, el("span", {class: "dot working"}), `Reading what ${t} just said…`)),
    S.thinking && !DESK.only ? el("div", {class: "working-line th-think"}, el("span", {class: "dot working"}), "Working on what you said…") : null);
  kbRestore();
  const again = keep && [...DESK.feed.querySelectorAll(".dk-reply")].find(b => b.dataset.id === keep.id);
  if (again) { again.focus({preventScroll: true}); again.setSelectionRange(keep.a, keep.b); DESK.feed.scrollTop = top; }
  else if (atEnd) requestAnimationFrame(() => { DESK.feed.scrollTop = DESK.feed.scrollHeight; });
  else DESK.feed.scrollTop = top;
}
// The row just above the message box. Each piece shows only when it has something to say.
function drawBar() {
  if (!DESK.bar) return;
  const names = [...new Map(deskAgents().map(a => [a.title, a])).values()];
  const muted = names.filter(a => a.notify === "mute").length, dec = names.filter(a => a.notify === "decisions").length;
  const need = deskAgents().filter(a => needOf(a) === "decide").length, look = deskAgents().filter(a => needOf(a) === "look").length;
  const only = DESK.only && deskAgents().find(a => a.sid === DESK.only);
  const asks = deskQs().length > 0 || openAsks().length > 0;
  const sig = JSON.stringify([DESK.narrow, muted, dec, need, look, only && only.title, DESK.only, asks]);
  if (sig === DESK.barSig) return;
  DESK.barSig = sig;
  DESK.leftBtn.hidden = DESK.sideBtn.hidden = !DESK.narrow;
  DESK.leftBtnText.textContent = "Your agents" + (need ? ` · ${need} need${need === 1 ? "s" : ""} you` : look ? ` · ${look} finished` : "");
  DESK.sideBtnText.textContent = "Who may ping you" + (muted || dec ? " · " + [muted ? `${muted} muted` : "", dec ? `${dec} decisions only` : ""].filter(Boolean).join(", ") : "");
  DESK.only_.hidden = !DESK.only;
  if (DESK.only) put(DESK.only_, "Showing only ", el("b", {text: only ? only.title : (S.thread.find(m => m.sid === DESK.only) || {}).agent || "one agent"}),
    el("button", {class: "linkish", type: "button", text: "Show everything", onclick: () => setOnly(DESK.only)}));
  DESK.keys.hidden = !asks;
  DESK.bar.hidden = !(DESK.narrow || DESK.only || asks);
}
function sayToManager() {
  const text = DESK.box.value.trim(), files = DESK.att.paths();
  if (!text && !files.length) return;
  act("thread-say", {text, files}).then(r => { if (r) { DESK.box.value = ""; DESK.box.style.height = "auto"; DESK.att.clear(); } clearTimeout(timer); tick(); });
}
function noticeThread() {         // a new question from the manager: say so, here and as a Mac notification
  const ids = new Set((S.thread || []).map(m => m.id));
  if (DESK.seen) for (const m of S.thread || []) if (!DESK.seen.has(m.id) && m.kind === "ask" && m.state === "open") {
    toast(`The manager needs you about ${m.agent}`, false, () => setView("desk"));
    if (APP && !PEEK && PREF.notify && (!here() || document.hidden)) APP.notify({title: `${m.agent} needs you`, body: (m.card.needs[0] || {}).q || m.text, pid: 0});
  }
  DESK.seen = ids;
}
function openOrders() {
  if (document.querySelector("dialog[open]")) return;
  $("orders-text").value = S.orders || "";
  const refresh = () => { clearTimeout(timer); tick().then(() => { if ($("orders").open) drawOrdersMore(); }); };
  window.drawOrdersMore = () => {
    const rows = Object.entries(S.kinds || {}).sort((x, y) => y[1].n - x[1].n).map(([kind, r]) => {
      const auto = (S.autoKinds || []).includes(kind), never = (S.neverAuto || []).includes(kind) || !/^[a-z]/.test(kind) || kind === "before kinds were tracked";
      const share = r.n ? r.as_drafted / r.n : 0;
      return el("div", {class: "rec-row"}, el("b", {text: kind}), el("span", {text: `${r.as_drafted} of ${r.n} sent as drafted`}),
        auto ? el("button", {class: "linkish", type: "button", text: "answered for you · take it back", onclick: () => act("auto-kind", {kind, on: false}).then(refresh)})
          : el("i", {text: never ? "always comes to you" : r.n >= S.earn[0] && share >= S.earn[1] ? "earned: the manager will ask to take it over" : `needs ${S.earn[0]} answers at ${Math.round(S.earn[1] * 100)}% unchanged`}));
    });
    put($("orders-more"),
      el("h3", {text: "Working rules for new agents"}),
      el("label", {class: "sw"}, el("input", {type: "checkbox", checked: S.rules, onchange: e => act("rules", {on: e.target.checked}).then(refresh)}),
        el("span", {}, el("b", {text: "Give every agent this app starts my working rules"}), el("small", {text: "How you want agents to report, what they decide themselves and what they bring to you, written from your own past answers. Added to each new agent's instructions."}))),
      el("label", {class: "sw"}, el("input", {type: "checkbox", checked: S.codeMode, onchange: e => act("code-mode", {on: e.target.checked}).then(refresh)}),
        el("span", {}, el("b", {text: "Start new agents in Code Mode"}), el("small", {text: "Experimental, Claude Code only. The agent writes short scripts that run several steps at once, instead of one step at a time. You can still pick for each agent when you start it. Agents already running keep the way they started: it can't be switched while one runs."}))),
      el("div", {class: "rec-links"}, el("button", {class: "linkish", type: "button", text: "Open the rules", onclick: () => act("open-rules", {})}), el("button", {class: "linkish", type: "button", text: "Open the playbook", onclick: () => act("open-playbook", {})})),
      guessScoreNode(),
      el("h3", {text: "Track record"}),
      el("p", {class: "conv-hint", text: `How often you sent the manager's draft unchanged, by kind of stop. It answers a kind by itself only after it asks and you say yes, and it asks only after ${S.earn[0]} of your answers with ${Math.round(S.earn[1] * 100)}% unchanged.`}),
      rows.length ? rows : el("p", {class: "conv-hint", text: "No answers recorded yet."}), slackSettings());
  };
  drawOrdersMore();
  $("orders").showModal();
}
$("orders-save").addEventListener("click", () => act("orders-save", {text: $("orders-text").value}).then(() => { $("orders").close(); DESK.sig = ""; clearTimeout(timer); tick(); }));
$("orders-cancel").addEventListener("click", () => $("orders").close());
$("orders").addEventListener("click", e => { if (e.target === $("orders")) $("orders").close(); });

// Windows: a named set of folders can have a window of its own, showing only the agents working there.
function inWindow(a) {
  const w = WS && (S.windows || []).find(x => x.id === WS);
  if (!w || a.manager) return true;
  const want = w.folders.split(",").map(x => x.trim()).filter(Boolean), where = (a.folder || "").toLowerCase() + "/";
  if (!want.length) return true;
  return want.some(f => {
    f = f.toLowerCase().replace(/^~(?=\/|$)/, (S.home || "").toLowerCase());
    return f.startsWith("/") ? where.startsWith(f.replace(/\/$/, "") + "/") || where.startsWith(f) : where.includes("/" + f);      // a path, or the start of a folder's name
  });
}
function nameWindow() {
  const w = WS && (S.windows || []).find(x => x.id === WS);
  const h = document.querySelector(".brand h1");
  if (h) h.textContent = w ? (w.name || "Window") : "Agents";
}
// Accounts: the plans agents run on (several Claude accounts today; other programs once their engine is added).
let ACCT_NEW = {name: "", copy: true, engine: "claude"};
function accountAct(what, body) {
  return act("account-" + what, body).then(r => { clearTimeout(timer); return tick().then(() => { drawPrefs(); return r; }); });
}
function signinWords(x) {
  if (!x.installed) return ["out", "This app doesn't have the " + x.engine + " engine installed"];
  if (!x.signin) return ["", "Checking whether it is signed in…"];
  if (!x.signin.in) return ["out", "Not signed in"];
  return ["in", "Signed in" + (x.signin.who ? " as " + x.signin.who : "") + (x.signin.plan ? " · " + x.signin.plan + " plan" : "")];
}
function planUse(x) {             // one account's use: today, the last 5 hours (what Claude plans meter on), the last 7 days
  const p = ((S.spend || {}).plans || []).find(q => q.id === x.id);
  if (!p) return null;
  return el("div", {class: "sp-grid in-acct"}, planLines(p).map(([k, n]) => el("span", {}, el("small", {text: k}), el("b", {text: n}))),
    S.spend.least === x.id ? el("span", {class: "chip", text: "least used right now"}) : null);
}
function accountsGroup(group, row) {
  const accs = S.accounts || [], mgrs = accs.filter(x => x.can_manage);
  const signInNow = x => accountAct("signin", {id: x.id}).then(r => { if (r && r.title) { S.pending = {title: r.title}; $("prefs").close(); setView("focus"); } });
  return group("Accounts: the plans your agents run on",
    el("p", {class: "conv-hint", text: "Each account has its own sign-in, its own settings and its own conversations. New agents can run on any of them, and the manager looks after all of them the same way."}),
    accs.map(x => {
      const [cls, words] = signinWords(x);
      return el("div", {class: "wrule"},
        el("div", {class: "acct"},
          el("input", {class: "acct-name", value: x.name, "aria-label": "Name of this account", spellcheck: "false",
            onchange: e => { const name = e.target.value.trim(); if (name && name !== x.name) accountAct("rename", {id: x.id, name}); else e.target.value = x.name; }}),
          el("span", {class: "acct-state " + cls, text: words}), el("span", {class: "grow"}),
          x.installed && x.signin && !x.signin.in ? el("button", {class: "btn primary", type: "button", text: x.signing ? "Finish signing in" : "Sign in", title: x.signing ? "Its sign-in terminal is open: go to it" : "Opens " + x.label + "'s own sign-in in a terminal in this app", onclick: () => signInNow(x)}) : null,
          x.default ? null : el("button", {class: "btn quiet", type: "button", text: "Remove", title: "Takes it off this list. Its folder and conversations stay on this Mac.",
            onclick: () => { if (confirm(`Remove “${x.name}” from the list?\n\nIts folder (${x.home}) and its conversations stay on this Mac. You can add it again later.`)) accountAct("remove", {id: x.id}); }})),
        el("div", {class: "wnote", text: [x.label, x.home, x.agents ? many(x.agents, "agent") + " running" : ""].filter(Boolean).join(" · ")}),
        planUse(x));
    }),
    (S.spend && (S.spend.plans || []).length) ? el("p", {class: "conv-hint", text: PLAN_NOTE}) : null,
    mgrs.length > 1 ? row("The manager runs on", el("select", {onchange: e => accountAct("manager", {id: e.target.value})},
      mgrs.map(x => el("option", {value: x.id, text: x.name, selected: x.id === S.managerAccount})))) : null,
    el("div", {class: "acct-add"},
      el("input", {type: "text", placeholder: "New account's name, e.g. Personal", value: ACCT_NEW.name, spellcheck: "false", oninput: e => { ACCT_NEW.name = e.target.value; },
        onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); e.target.parentNode.querySelector("button").click(); } }}),
      (S.engines || []).length > 1 ? el("select", {"aria-label": "Which program this account is for", onchange: e => { ACCT_NEW.engine = e.target.value; drawPrefs(); }},
        S.engines.map(g => el("option", {value: g.name, text: g.label, selected: g.name === ACCT_NEW.engine}))) : null,
      ((S.engines || []).find(g => g.name === ACCT_NEW.engine) || {copy: [""]}).copy.length === 0 ? null :       // nothing it can copy (Gemini): no switch
      el("label", {class: "sw"}, el("input", {type: "checkbox", checked: ACCT_NEW.copy, onchange: e => { ACCT_NEW.copy = e.target.checked; }}),
        el("span", {}, el("b", {text: "Same settings as " + ((accs.find(x => x.engine === ACCT_NEW.engine) || {}).name || "your " + ((S.engines || []).find(g => g.name === ACCT_NEW.engine) || {label: "first"}).label + " account")}),
          el("small", {text: "Copies its " + (((S.engines || []).find(g => g.name === ACCT_NEW.engine) || {copy: ["settings.json", "CLAUDE.md"]}).copy.join(" and "))}))),
      el("button", {class: "btn quiet", type: "button", text: "Add account", onclick: () => {
        if (!ACCT_NEW.name.trim()) return toast("Give the account a name first.", true);
        accountAct("add", {name: ACCT_NEW.name.trim(), copy: ACCT_NEW.copy, engine: ACCT_NEW.engine}).then(r => { if (r) ACCT_NEW = {name: "", copy: true, engine: "claude"}; drawPrefs(); });
      }})));
}
let WINS = null;
function saveWindows() { return api("/api/windows-save", {windows: WINS}).catch(e => toast(e.message, true)); }
function windowsGroup(group) {
  if (!WINS) WINS = JSON.parse(JSON.stringify(S.windows || []));
  const field = (w, k, label, ph) => el("label", {class: "wfield"}, el("span", {text: label}), el("input", {value: w[k] || "", placeholder: ph, spellcheck: "false", onchange: e => { w[k] = e.target.value.trim(); saveWindows(); }}));
  return group("Windows: one per set of projects",
    el("p", {class: "conv-hint", text: "Give a set of folders a name and it can have a window of its own, showing only the agents working there (the manager is in every window). The main window keeps showing everyone."}),
    WINS.map((w, n) => el("div", {class: "wrule"},
      field(w, "name", "Name", "e.g. My project"), field(w, "folders", "Folders", "folder names or paths, separated by commas"),
      el("div", {class: "wrow"}, el("span", {class: "wnote", text: `${(S.allAgents || []).filter(a => inSet(a, w)).length} agent(s) there now`}), el("span", {class: "grow"}),
        APP && APP.openWindow ? el("button", {class: "btn primary", type: "button", text: "Open its window", onclick: () => saveWindows().then(() => APP.openWindow(w.id))}) : el("span", {class: "wnote", text: "Windows open from the desktop app"}),
        el("button", {class: "btn quiet", type: "button", text: "Remove", onclick: () => { WINS.splice(n, 1); saveWindows(); drawPrefs(); }})))),
    el("button", {class: "btn quiet", type: "button", text: "Add a window", onclick: () => { WINS.push({id: "w" + Date.now().toString(36), name: "", folders: ""}); saveWindows(); drawPrefs(); }}));
}
function inSet(a, w) {       // is this agent in that set of folders (the same test a window uses)
  const want = (w.folders || "").split(",").map(x => x.trim()).filter(Boolean), where = (a.folder || "").toLowerCase() + "/";
  return want.some(f => { f = f.toLowerCase().replace(/^~(?=\/|$)/, (S.home || "").toLowerCase()); return f.startsWith("/") ? where.startsWith(f.replace(/\/$/, "") + "/") : where.includes("/" + f); });
}
// What to watch (Slack channels, meetings) so the right agents get suggestions as things are decided.
let WRULES = null;
function saveWatch() { api("/api/watch-save", {rules: WRULES}).catch(e => toast(e.message, true)); }
function watchGroup(group, row) {
  if (!WRULES) WRULES = JSON.parse(JSON.stringify((S.watch || {}).rules || []));
  const field = (r, k, label, ph) => el("label", {class: "wfield"}, el("span", {text: label}),
    el("input", {value: r[k] || "", placeholder: ph, spellcheck: "false", onchange: e => { r[k] = e.target.value.trim(); saveWatch(); }}));
  const live = id => ((S.watch || {}).rules || []).find(x => x.id === id) || {};
  return group("Watching: meetings and Slack that feed suggestions",
    el("p", {class: "conv-hint", text: "Each watch reads the Slack channels and meeting notes you name (Granola and Zoom) on a timer, during working hours, and files a suggested message for the agent it concerns. It never sends anything by itself."}),
    WRULES.map((r, n) => el("div", {class: "wrule"},
      field(r, "name", "Name", "e.g. Dealer score"), field(r, "slack", "Slack", "#channels or people, separated by commas"),
      field(r, "meetings", "Meetings", "people, titles or topics to look for"), field(r, "agents", "For which agents", "names, or empty for all"),
      el("div", {class: "wrow"},
        el("label", {class: "sw"}, el("input", {type: "checkbox", checked: r.on, onchange: e => { r.on = e.target.checked; saveWatch(); }}), el("span", {}, el("b", {text: "On"}))),
        el("select", {onchange: e => { r.every = +e.target.value; saveWatch(); }}, [5, 15, 30, 60].map(m => el("option", {value: String(m), text: `every ${m} min`, selected: (r.every || 15) === m}))),
        el("span", {class: "grow"}),
        el("button", {class: "btn quiet", type: "button", text: (S.watch || {}).running === r.id ? "Checking…" : "Check now", disabled: Boolean((S.watch || {}).running), onclick: () => act("watch-now", {id: r.id})}),
        el("button", {class: "btn quiet", type: "button", text: "Remove", onclick: () => { WRULES.splice(n, 1); saveWatch(); drawPrefs(); }})),
      live(r.id).note ? el("div", {class: "wnote", text: "Last check" + (live(r.id).checked ? " " + sinceWords(Date.now() - live(r.id).checked * 1000) : "") + ": " + live(r.id).note}) : null)),
    el("button", {class: "btn quiet", type: "button", text: "Add a watch", onclick: () => { WRULES.push({id: String(Date.now()), name: "", slack: "", meetings: "", agents: "", every: 15, on: true}); saveWatch(); drawPrefs(); }}),
    el("label", {class: "sw"}, el("input", {type: "checkbox", checked: (S.watch || {}).start, onchange: e => act("policy", {start: e.target.checked})}),
      el("span", {}, el("b", {text: "The manager may start new agents by itself"}), el("small", {text: "Off: it has to ask you first. Acting on an existing agent is switched per agent, from that agent's ••• menu."}))),
    el("p", {class: "conv-hint", text: "What the manager is told when it starts is in ~/.claude/vibe/manager-brief.md; change it and start a new manager."}));
}
function renderSides(a) {
  const items = a.asides || [], asking = SIDE[a.pid] || "";
  const sig = JSON.stringify([a.pid, items.map(x => x.id), asking]);
  if (sig === ST.ssig) return;
  ST.ssig = sig;
  ST.sides.hidden = !items.length && !asking;
  const again = () => { clearTimeout(timer); tick(); };
  put(ST.sides,
    el("div", {class: "qhead"}, el("span", {class: "kicker", text: "On the side"}), el("span", {class: "qhow", text: "Answered without stopping its work. Not part of its conversation."}), el("span", {class: "grow"}),
      items.length > 1 ? el("button", {class: "btn quiet", type: "button", text: "Put all away", onclick: () => act("aside-clear", {pid: a.pid}).then(again)}) : null),
    items.map(x => el("div", {class: "side"}, el("div", {class: "side-q", text: x.q}), wordsNode(x.a),
      el("div", {class: "side-acts"}, el("button", {class: "linkish", type: "button", text: "Copy", onclick: () => navigator.clipboard.writeText(x.a).then(() => toast("Copied."), () => toast("Couldn't copy.", true))}),
        el("button", {class: "linkish", type: "button", text: "Put away", onclick: () => act("aside-clear", {pid: a.pid, id: x.id}).then(again)})))),
    asking ? el("div", {class: "side"}, el("div", {class: "side-q", text: asking}), el("div", {class: "working-line"}, el("span", {class: "dot working"}), "Answering on the side…")) : null);
}
// The model and memory in an agent's header open the Claude Code controls that belong to them.
function chipMenu(anchor, items) {
  if (menuNode) return closeMenu();
  menuNode = el("div", {class: "menu ways"}, items.map(([title, sub, fn]) => el("button", {type: "button", onclick: () => { closeMenu(); fn(); }}, el("b", {text: title}), el("small", {text: sub}))));
  document.body.append(menuNode);
  const r = anchor.getBoundingClientRect();
  menuNode.style.top = r.bottom + 6 + "px";
  menuNode.style.left = Math.max(8, Math.min(r.left, innerWidth - menuNode.offsetWidth - 8)) + "px";
}
function runCommand(a, text, inTerminal) {      // run a Claude Code command on an agent; some open a picker in its terminal
  act(a.group === "working" && !inTerminal ? "queue" : "send", {pid: a.pid, text}).then(r => { if (r && (r.terminal || inTerminal) && a.tmux) { S.modeFor[a.pid] = "terminal"; S.bodySig = ""; renderStage(a); } clearTimeout(timer); tick(); });
}
const modelMenu = (anchor, a) => chipMenu(anchor, [
  ["Change model…", "Opens Claude's own picker in its terminal. Claude Code also makes your pick the default for new agents.", () => runCommand(a, "/model", true)],
  ...["low", "medium", "high", "xhigh", "max"].map(x => ["Effort: " + x, "For this agent, from its next step", () => runCommand(a, "/effort " + x)]),
  ["Fast mode on or off", "Quicker replies on the model that supports it", () => runCommand(a, "/fast")]]);
const memMenu = (anchor, a) => chipMenu(anchor, [
  ...(canFresh(a) ? [["Start fresh from a handoff note", "It writes down where things stand; a new agent carries on from that note. This one stays open.", () => startFresh(a)]] : []),
  ["Free up memory now", "Summarises the conversation so far, so it can keep going (/compact)", () => runCommand(a, "/compact")],
  ["Show what fills it", "Opens the breakdown in its terminal (/context)", () => runCommand(a, "/context", true)],
  ["Go back to an earlier point", "Opens Claude's rewind picker in its terminal: code, conversation or both", () => runCommand(a, "/rewind", true)]]);
function sendMenu(anchor) {
  if (menuNode) return closeMenu();
  const a = current();
  if (!a) return;
  const way = (title, sub, keys, how, off) => el("button", {disabled: off, onclick: () => { closeMenu(); send(undefined, how); ST.box.focus(); }},
    el("b", {text: title}), el("kbd", {text: keys}), el("small", {text: sub}));
  const busy = a.group === "working" || a.queue.length > 0, now = PREF.busyEnter === "now";
  menuNode = el("div", {class: "menu ways"},
    busy ? way("Line up", "Goes out by itself when it finishes what it is doing", now ? "" : "↵", "queue") : way("Send", "It is free, so this goes straight to it", "↵"),
    busy ? way("Send now", "It reads it at its next step, without stopping", now ? "↵" : "⌘↵", "now") : null,
    busy ? way("Interrupt and send", a.tmux ? "Stops what it is doing first, then sends this" : `Not for an agent that runs in ${a.where}`, "⇧⌘↵", "interrupt", !a.tmux) : null,
    has(a, "aside") ? way("Ask on the side", a.tmux ? "A quick question. It answers without stopping or changing its work (/btw)" : `Not for an agent that runs in ${a.where}`, "⌥↵", "aside", !a.tmux) : null);
  document.body.append(menuNode);
  const r = anchor.getBoundingClientRect();
  menuNode.style.top = Math.max(8, r.top - menuNode.offsetHeight - 6) + "px";
  menuNode.style.left = Math.max(8, r.right - menuNode.offsetWidth) + "px";
}
function send(text, how) {
  const quick = typeof text === "string", a = current();
  const body = quick ? text : ST.box.value.trim();
  if (!a || !a.type) return;
  const files = attOf("a" + a.pid).map(x => x.path);
  if (!body && !files.length) return;
  const later = a.group === "working" || a.queue.length > 0;
  if (how === "aside") return !has(a, "aside") ? toast("This agent's program has no side questions.", true) : files.length ? toast("A side question can't carry attachments.", true) : aside(body);
  const way = how || (later && PREF.busyEnter !== "now" ? "queue" : "now");
  const action = way === "interrupt" && a.tmux && later ? "interrupt" : way === "queue" && later ? "queue" : "send";
  act(action, {pid: a.pid, text: body, files}).then(r => {
    if (r) { if (!quick) { ST.box.value = ""; grow(); saveDraft(); } ATT["a" + a.pid] = []; drawAtts(); }
    if (r && r.terminal && a.tmux) { S.modeFor[a.pid] = "terminal"; S.bodySig = ""; renderStage(a); }      // it opened a picker: show it
    clearTimeout(timer); tick();
  });
}
function renderQueue(a) {
  const sig = JSON.stringify([a.pid, a.queue, a.queue_note, a.queue_mode, a.group, a.tmux]);
  if (sig === ST.qsig) return;
  ST.qsig = sig;
  ST.qlist.hidden = !a.queue.length;
  const n = a.queue.length, all = a.queue_mode === "all", working = a.group === "working";
  const again = () => { clearTimeout(timer); tick(); };
  const mode = (name, text, title) => el("button", {type: "button", text, title, "aria-pressed": (name === "all") === all, onclick: () => act("qmode", {pid: a.pid, mode: name}).then(again)});
  put(ST.qlist, 
    el("div", {class: "qhead"}, el("span", {class: "kicker", text: `Lined up · ${n}`}),
      n > 1 ? el("div", {class: "pills"}, mode("one", "One at a time", "Each goes out after the agent finishes the one before"),
                                          mode("all", "All together", "Everything lined up goes out as one message")) : null,
      el("span", {class: "grow"}),
      el("button", {class: "btn quiet", type: "button", text: n > 1 ? (all ? "Send all now" : "Send next now") : "Send now",
        title: working ? "Don't wait: it reads it at its next step, without stopping" : "Send it now", onclick: () => act("flush", {pid: a.pid}).then(again)}),
      working && a.tmux ? el("button", {class: "btn warn", type: "button", text: "Interrupt and send",
        title: "Stop what it is doing, then send " + (n > 1 && all ? "everything lined up" : n > 1 ? "the next one" : "this"), onclick: () => act("interrupt", {pid: a.pid}).then(again)}) : null),
    el("div", {class: "qhow", text: (n === 1 ? "Goes out" : all ? `All ${n} go out as one message` : "They go out one at a time: the next")
      + (working ? " when it finishes what it is doing" : " in a moment") + (n > 1 && !all ? ", then each after it finishes the one before." : ".")}),
    a.queue_note ? el("div", {class: "qnote", text: a.queue_note}) : null,
    a.queue.map((q, i) => el("div", {class: "qitem" + (q.held ? " held" : "")}, el("i", {text: q.held ? "!" : String(i + 1)}),
      el("span", {title: q.text}, q.files && q.files.length ? el("em", {text: many(q.files.length, "attachment") + (q.text ? " · " : "")}) : null, q.text),
      el("button", {title: "Remove", "aria-label": "Remove", text: "✕", onclick: () => act("unqueue", {pid: a.pid, id: q.id}).then(() => { clearTimeout(timer); tick(); })}))));
}
const runReady = () => act("send", {pid: S.sel, text: "/ready"});

function moveHere(a) {
  if (!confirm(`Move “${a.title}” into this app?\n\nIt will close in ${a.where} and reopen here with its full history.`)) return;
  act("move", {pid: a.pid}).then(r => { if (r && r.sid) S.pending = {sid: r.sid}; });
}
function continueHere(a) {
  if (!confirm(`Continue “${a.title}” in this app?\n\nThe whole conversation reopens here, so you can see it and type to it. The VS Code tab stays as it was; close it there afterwards so the two don't both carry on.`)) return;
  toast("Bringing it here…");
  act("continue-here", {pid: a.pid}).then(r => { if (r && r.sid) S.pending = {sid: r.sid}; clearTimeout(timer); tick(); });
}
function endAgent(a) {
  if (!confirm(`Close “${a.title}”?\n\nThe conversation is kept. You can reopen it any time from History.`)) return;
  act("end", {pid: a.pid});
}
// ---- short names: rename in place, with a short name suggested from the one it has (no model run)
const FILLER = new Set("we are is am i you please can could would help me us let's lets let to the a an our my and or of with on in at for about this that some new now just".split(" "));
function shortName(title) {
  const test = /^(zz(?:\s+w\d+)?)\s+/i.exec(String(title || ""));         // a test run's "zz" marker stays, so it stays a test run
  const words = String(title || "").slice(test ? test[0].length : 0).replace(/[“”"]/g, "").split(/\s+/).filter(Boolean);
  const ticket = w => /^[A-Z][A-Z0-9]+-\d+/.test(w);
  let i = 0;      // drop the lead-in: "We are creating and expanding the …", "Please look at …"
  while (i < words.length - 1 && !ticket(words[i]) && (FILLER.has(words[i].toLowerCase()) || /^[a-z]+ing$/i.test(words[i]) && !/^[A-Z]{2}/.test(words[i]))) i++;
  const out = [], rest = words.slice(i);
  if (rest.length <= 5 && rest.join(" ").length <= 42) out.push(...rest.map(w => w.replace(/[,;:.]+$/, "")));     // already short: keep it whole
  else for (const w of rest) {
    const low = w.toLowerCase().replace(/[^a-z0-9-]/g, "");
    if (out.length >= 3 && (FILLER.has(low) || low === "and")) break;     // "Agents app startup and terminal loading" -> "Agents app startup"
    out.push(w.replace(/[,;:.]+$/, ""));
    if (out.length >= 4 && !ticket(w)) break;
  }
  while (out.length > 1 && FILLER.has(out[out.length - 1].toLowerCase())) out.pop();
  const tickets = words.filter(ticket).map(w => w.replace(/[,;:.]+$/, "")).filter(w => !out.includes(w));      // a ticket number always stays
  let name = tickets.concat(out).join(" ");
  if (!name) return String(title || "");
  if (!tickets.length) name = name[0].toUpperCase() + name.slice(1);
  return (test ? test[1] + " " : "") + name;
}
function startRename(a) {
  if (!ST || a.manager || !a.sid) return;
  if (S.sel !== a.pid) select(a.pid, true);
  ST.renaming = a.pid;
  const suggest = shortName(a.title);
  const save = name => {
    name = name.trim();
    if (!name || name === a.title) return endRename(true);
    act("rename", {pid: a.pid, name}).then(r => { endRename(true); if (r) { clearTimeout(timer); tick(); } });
  };
  const box = el("input", {class: "rename", value: a.title, "aria-label": "New name for this agent", spellcheck: "false", maxlength: "80",
    onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); save(box.value); } else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); endRename(true); } }});
  ST.title.replaceChildren(box,
    el("div", {class: "rename-help"},
      suggest && suggest !== a.title ? [el("span", {text: "Suggested:"}), el("button", {class: "linkish", type: "button", text: suggest, title: "Use this name", onmousedown: e => e.preventDefault(), onclick: () => save(suggest)})] : null,
      el("span", {class: "grow"}), el("span", {class: "muted", text: "Enter saves · Esc cancels"})));
  ST.title.classList.add("editing");
  box.focus(); box.select();
  box.addEventListener("blur", () => setTimeout(() => { if (ST && ST.renaming === a.pid && document.activeElement !== box) endRename(true); }, 150));
}
function endRename(redraw) {
  if (!ST || !ST.renaming) return;
  ST.renaming = null;
  ST.title.classList.remove("editing");
  const a = current();
  if (redraw && a) { ST.title.textContent = a.title; ST.title.title = a.title + "\nClick to rename"; }
}
// ---- start fresh: a very long conversation writes a handoff note; a new agent carries on from it
const canFresh = a => Boolean(a && a.type && a.sid && !a.manager && !a.signin);
function startFresh(a) {
  if (!confirm(`Start fresh from “${a.title}”?\n\nIt is asked to write a handoff note (what the work is, what is done, what is open, the key files and links)` +
    (a.group === "working" ? " as soon as it finishes what it is doing" : "") +
    `. Then a new agent starts in the same folder, on the same account, with that note as its first message.\n\nThis one stays open, marked as handed off. Nothing is closed or deleted.`)) return;
  act("fresh", {pid: a.pid}).then(() => { clearTimeout(timer); tick(); });
}
let menuNode = null;
function closeMenu() { if (menuNode) { menuNode.remove(); menuNode = null; } }
function agentMenu(anchor) {
  if (menuNode) return closeMenu();
  const a = current(), d = S.detail && a && S.detail.pid === a.pid ? S.detail : null;
  if (!a) return;
  const item = (text, fn, opts) => el("button", Object.assign({text, onclick: () => { closeMenu(); fn(); }}, opts || {}));
  menuNode = el("div", {class: "menu"},
    a.type && d && d.workdir ? item("Run the ready check", runReady) : null,
    a.movable ? item("Move it into this app", () => moveHere(a), {disabled: a.group !== "waiting"}) : null,
    a.jump && !a.tmux ? item("Show its window", () => act("jump", {pid: a.pid})) : null,
    d && !madeOf(d).items.length && !M.force[a.pid] ? item("Show its files and links", () => { M.force[a.pid] = true; if (!S.inspector) toggleInspector(); else { M.sig = ""; renderInspector(); } }) : null,
    a.manager || !a.sid ? null : item("Rename…", () => startRename(a)),
    canFresh(a) ? item("Start fresh from a handoff note…", () => startFresh(a), {disabled: a.fresh && a.fresh.state === "asked"}) : null,
    item("Customize the conversation…", openConv),
    a.manager || !a.type ? null : item(a.off ? "Manager: handle this agent again" : "Manager: leave this agent to me", () => act("hands-off", {pid: a.pid, on: !a.off}).then(() => { clearTimeout(timer); tick(); })),
    item(S.inspector ? "Hide what it made" : "Show what it made", toggleInspector),
    a.where !== "VS Code" ? item("Close this agent…", () => endAgent(a), {class: "danger"}) : null);
  document.body.append(menuNode);
  const r = anchor.getBoundingClientRect();
  menuNode.style.top = r.bottom + 6 + "px";
  menuNode.style.left = Math.max(8, r.right - menuNode.offsetWidth) + "px";
}
document.addEventListener("mousedown", e => { if (menuNode && !menuNode.contains(e.target) && !e.target.closest(".stage-actions, .sendgroup, .meta")) closeMenu(); });

function renderStage(a) {
  if (!ST) buildStage();
  const d = S.detail && S.detail.pid === a.pid ? S.detail : null;
  if (ST.renaming !== a.pid) {
    if (ST.renaming) endRename();
    ST.title.textContent = a.title;
    ST.title.title = a.title + (a.manager || !a.sid ? "" : "\nClick to rename");
    ST.title.classList.toggle("renamable", !a.manager && Boolean(a.sid));
  }

  // One line says everything about its state; each fact appears only if it is known.
  const bits = [el("span", {class: "state " + (a.asking ? "waiting" : a.group)}, el("span", {class: "dot " + (a.asking ? "waiting" : a.group)}),
    a.asking ? "Asking you a question" : stateWords(a) + " for " + forWords(live(a.age))
      + (a.group === "working" && a.quiet >= 600 ? ` · quiet for ${ago(a.quiet * 1000)}` : ""))];
  if (a.bg) bits.push(el("span", {text: "a background command is still running", title: "It has finished its turn and can be answered. Something it started, such as a local server or a build, is still running."}));
  bits.push(el("span", {text: a.place}));
  if (d && d.change && d.change.branch) bits.push(el("span", {text: "branch " + d.change.branch}));
  if (!a.tmux) bits.push(el("span", {text: a.type ? "runs in " + a.where : `runs in ${a.where}, reply to it there`}));
  const can = a.type && (a.tmux || a.group !== "working") && has(a, "slash");       // its header can run Claude's own controls
  if (a.model) bits.push(can ? el("button", {class: "bit", type: "button", text: a.model, title: "Model, effort and fast mode", onclick: e => modelMenu(e.currentTarget, a)}) : el("span", {text: a.model}));
  if (a.code) bits.push(el("span", {class: "chip", text: "Code Mode", title: "Started in Code Mode (experimental): it writes short scripts that run several steps at once. It stays this way until it ends."}));
  if (a.ctx != null) {
    const bar = el("b"); bar.style.width = Math.min(100, a.ctx) + "%";
    bits.push(el("span", {class: "mem" + (can ? " bit" : "") + (a.ctx >= 80 ? " full" : a.ctx >= 60 ? " high" : ""), onclick: can ? e => memMenu(e.currentTarget, a) : null,
      title: "How much of its working memory this conversation has used" + (can ? ". Click to free some up." : "")},
      el("i", {}, bar), a.ctx + "% memory"));
  }
  if (a.cost != null) bits.push(el("span", {text: money(a.cost) + (a.today >= 0.01 && a.today < a.cost - 0.005 ? ", " + money(a.today) + " today" : ""),
    title: "What this conversation has cost so far" + (a.today >= 0.01 ? `; ${money(a.today)} of it today, helpers included` : "")}));
  else if (a.today >= 0.01) bits.push(el("span", {text: money(a.today) + " today", title: "What it and its helpers spent today, at list prices"}));
  const f = a.fresh;
  if (f && f.state === "asked") bits.push(el("span", {class: "chip warn", text: "Writing its handoff note…", title: "A new agent starts from the note as soon as it is written: " + f.path}));
  else if (f && f.state === "started") {
    const to = S.agents.find(x => x.title === f.to);
    bits.push(to ? el("button", {class: "chip good", type: "button", text: "Handed off to “" + f.to + "” →", title: "Go to the agent that carries on this work", onclick: () => select(to.pid, true)})
                 : el("span", {class: "chip", text: "Handed off to “" + f.to + "”", title: "The note: " + f.path}));
  } else if (f && f.state === "failed") bits.push(el("span", {class: "chip bad", text: "Hand-over didn't happen", title: f.error || ""}));
  else if (canFresh(a) && a.ctx != null && a.ctx >= 70) bits.push(el("button", {class: "bit fresh", type: "button", text: "Start fresh",
    title: "This conversation is very long, which makes it slower and dearer. It writes a handoff note and a new agent carries on from it; this one stays open.", onclick: () => startFresh(a)}));
  const nodes = [];
  bits.forEach((b, i) => { if (i) nodes.push(el("span", {class: "sep", text: "·"})); nodes.push(b); });
  put(ST.meta, ...nodes);

  // An agent with a terminal here gets the two tabs. One without is simply its conversation.
  const mode = a.tmux ? modeOf(a) : "talk";
  ST.modes.terminal.hidden = ST.modes.talk.hidden = !a.tmux || a.signin;
  ST.modes.terminal.setAttribute("aria-selected", mode === "terminal");
  ST.modes.talk.setAttribute("aria-selected", mode === "talk");
  ST.stop.hidden = !(a.tmux && a.group === "working");
  ST.quick.hidden = !a.type || !PREF.quick.length || a.signin;
  const canMove = !a.type && a.movable, canCopy = !a.type && !a.movable && a.where === "VS Code";
  ST.aside.hidden = !(canMove || canCopy);
  if (canCopy) put(ST.aside, el("span", {text: "It runs in VS Code. Continue it here to reply from this app."}),
    el("button", {class: "btn primary", text: "Continue it here", disabled: a.group !== "waiting",
      title: a.group !== "waiting" ? "Available once it has finished what it is doing" : "", onclick: () => continueHere(a)}));
  if (canMove) put(ST.aside, el("span", {text: "Move it here to see its terminal and reply from this app."}),
    el("button", {class: "btn primary", text: "Move it here", disabled: a.group !== "waiting",
      title: a.group !== "waiting" ? "Available once it has finished what it is doing" : "", onclick: () => moveHere(a)}));
  ST.custom.hidden = mode !== "talk";
  ST.tabs.hidden = Boolean(a.signin);      // a sign-in terminal has no tabs, quick replies or view settings
  // One box, always there for an agent you can reply to: type or dictate, Enter sends it (or lines it up
  // if the agent is busy). In the terminal you can also type straight into it.
  const later = a.group === "working" || a.queue.length > 0;
  ST.reply.hidden = !a.type;
  ST.send.textContent = later ? (PREF.busyEnter === "now" ? "Send now" : "Line up") : "Send";
  ST.send.title = later ? "Goes out when the agent finishes what it is doing (Enter). ⌘Enter sends it now; ⇧⌘Enter interrupts first." : "Send now (Enter)";
  ST.sendMore.hidden = false;
  renderSides(a);
  renderAsk(a);
  renderIdeas(a);
  ST.box.placeholder = later ? "Type or dictate what it should do next…" : "Type or dictate a message…";
  renderQueue(a);
  if (ST.attFor !== a.pid) { ST.attFor = a.pid; drawAtts(); loadDraft(a); }
  renderBody(a, d, mode);
}

function renderBody(a, d, mode) {
  const sig = a.pid + ":" + mode + ":" + (mode === "terminal" ? [a.tmux, a.where, a.movable, a.group === "waiting"].join("|") : "talk");
  if (mode === "terminal") {
    if (sig === S.bodySig) return;
    S.bodySig = sig;
    if (a.tmux) return put(ST.body, termNode(a));
    closeTerm();
    return put(ST.body, el("div", {class: "movecard"},
      el("div", {class: "big", text: "This agent runs in " + a.where}),
      el("p", {text: !a.movable ? "It runs inside VS Code, which this app can't type into. Continue it here and the whole conversation reopens in this app; the VS Code tab stays as it was."
        : a.group === "waiting" ? "Move it here and it reopens in this app with its full history, so you can see and type in its terminal."
        : "You can move it here once it has finished what it is doing."}),
      a.movable ? el("button", {class: "btn primary", text: "Move it here", disabled: a.group !== "waiting", onclick: () => moveHere(a)})
                : [a.where === "VS Code" ? el("button", {class: "btn primary", text: "Continue it here", disabled: a.group !== "waiting", onclick: () => continueHere(a)}) : null,
                   el("button", {class: "btn quiet", text: "Read the conversation", onclick: () => setMode("talk")})]));
  }
  if (sig !== S.bodySig) {
    S.bodySig = sig;
    if (T) T.ro.disconnect();
    // Redrawn for the same agent (the app sometimes rebuilds this view): go back to where he was, not the top.
    const was = TALK_AT.get(a.pid), back = was && !was.end ? was.top : null;
    TALK = {root: el("div", {class: "talk"}), nodes: new Map(), pid: a.pid, first: back == null, back};
    const root = TALK.root;
    root.addEventListener("scroll", () => { if (TALK && TALK.root === root && root.scrollHeight > root.clientHeight) TALK_AT.set(a.pid, {top: root.scrollTop, end: root.scrollHeight - root.scrollTop - root.clientHeight < 80}); }, {passive: true});
    root.addEventListener("toggle", e => { const w = e.target, turn = w.closest && w.closest("[data-turn]"); if (!turn) return;
      const i = [...turn.querySelectorAll("details")].indexOf(w), k = turn.dataset.turn + ":" + i; if (w.open) TALK_OPEN.add(k); else TALK_OPEN.delete(k); }, true);
    dressTalk(TALK.root);
    put(ST.body, TALK.root);
  }
  renderTalk(a, d);
}

// The conversation as something to read: what you asked, what it answered, and a one-line
// account of the work in between.
let TALK = null;
const TALK_AT = new Map();                         // agent pid -> where he was in its conversation, kept across redraws
const TALK_OPEN = new Set();                       // "turn id:n" of every steps section he opened
// ---------------------------------------------------------------- how a conversation reads
// Everything about the Conversation tab that can be chosen: how much of the agent's work shows between
// your message and its reply, how the page is dressed, and how it behaves. Kept on this Mac.
const CONV_DEFAULT = {notes: false, steps: false, cmd: false, out: false, lines: 6, took: false, think: false, made: true, summary: true, fold: true, now: true,
  you: "bubble", back: "app", font: "sans", spacing: "normal", width: "medium", density: "comfortable", labels: true, times: true,
  follow: true, foldLong: true, formatted: true, far: 30};
const CONV = Object.assign({}, CONV_DEFAULT, (() => { try { return JSON.parse(keep("vibe-conv") || "{}"); } catch (e) { return {}; } })());
let CONV_REV = 0;
const LEVELS = [
  ["Answers", {notes: false, steps: false, cmd: false, out: false, took: false, think: false, summary: false, fold: true}],
  ["Summary", {notes: false, steps: false, cmd: false, out: false, took: false, think: false, summary: true, fold: true}],
  ["Steps", {notes: true, steps: true, cmd: false, out: false, took: false, think: false, summary: true, fold: false}],
  ["Everything", {notes: true, steps: true, cmd: true, out: true, took: true, think: true, summary: true, fold: false}],
];
const STYLES = [
  ["Bubbles", {you: "bubble", back: "app", font: "sans", spacing: "normal", width: "medium", density: "comfortable"}],
  ["Document", {you: "bar", back: "paper", font: "serif", spacing: "roomy", width: "narrow", density: "roomy"}],
  ["Terminal", {you: "bar", back: "dark", font: "mono", spacing: "tight", width: "full", density: "compact"}],
];
const convIs = set => Object.keys(set).every(k => CONV[k] === set[k]);
const wantsSteps = () => CONV.notes || CONV.steps || CONV.think;      // only then are the steps fetched at all
function dressTalk(node) {
  for (const k of ["you", "back", "font", "spacing", "width", "density"]) node.dataset[k] = CONV[k];
  node.classList.toggle("nolabels", !CONV.labels);
  node.classList.toggle("notimes", !CONV.times);
}
function setConv(changes) {
  const asked = wantsSteps(), far = CONV.far;
  Object.assign(CONV, changes);
  keep("vibe-conv", JSON.stringify(CONV));
  CONV_REV++;
  if (TALK) dressTalk(TALK.root);
  drawConv();
  const a = current();
  if (!a) return;
  if (asked !== wantsSteps() || far !== CONV.far) loadDetail(a);      // needs more (or less) from the server
  else if (S.view === "focus") renderStage(a);
}
// A line that shows, second by second, that the agent is doing something: what it is on (from its last
// step), and what its terminal says right now, which is the only sign there is while it is thinking.
function liveText(a) {
  const sp = a.spin, bits = [];
  if (sp) {
    const thinking = sp.parts.find(p => /think/i.test(p));
    bits.push(thinking ? cap(thinking) : sp.verb + "…");
    bits.push(...sp.parts.filter(p => p !== thinking));
  } else if (a.quiet >= 20) bits.push("nothing new for " + span(a.quiet));
  return [a.now || (sp ? "" : "Working…"), ...bits].filter(Boolean).join("  ·  ");
}
function liveLine(a) {
  return el("div", {class: "working-line live-line"}, el("span", {class: "dot working"}), el("span", {class: "live-text", text: liveText(a)}));
}
function ghostTurn(a) {       // it has been given something and is thinking, but has not written a word yet
  return el("div", {class: "turn agent live ghost"}, el("div", {class: "who"}, "Agent"), liveLine(a));
}
function wordsNode(text) {
  if (!CONV.formatted) return el("div", {class: "md plain", text});
  const md = el("article", {class: "md"});
  md.innerHTML = markdown(text);
  return md;
}
const HELPER_TOOLS = new Set(["Agent", "Task", "Workflow"]);
const loudEvent = e => e.k === "say" || e.k === "you" || e.k === "done" || (e.k === "tool" && (HELPER_TOOLS.has(e.name) || e.name === "AskUserQuestion"));
// A question the agent put to you, shown in the conversation as a card: the question, its choices, and
// once answered, what you picked. While it is open, a choice here presses the same choice in the panel below.
function questionCard(e) {
  const qs = e.qs && e.qs.length ? e.qs : (e.cmd || "").split(" / ").filter(Boolean).map(q => ({question: q, options: []}));
  const got = {};
  for (const m of (e.out || "").matchAll(/"([^"]+)"="([^"]*)"/g)) got[m[1]] = m[2];
  const answered = "out" in e && !e.err, cancelled = e.err || ("out" in e && !Object.keys(got).length && /reject|declin|cancel|didn.t answer/i.test(e.out || ""));
  const a = current(), open = !("out" in e) && !e.fin;
  const panel = () => ST && ST.ask && !ST.ask.hidden ? ST.ask : null;
  const pressInPanel = label => {
    const p = panel(), b = p && [...p.querySelectorAll("button")].find(x => x.textContent.trim().startsWith(label));
    if (b) b.click();
    else if (a) { toast("Answer it in its terminal: the choice isn't on its screen right now."); setMode("terminal"); }
  };
  return el("div", {class: "aq-card " + (open ? "open" : cancelled ? "cancelled" : "answered")},
    el("div", {class: "kicker", text: open ? "It is asking you" : cancelled ? "It asked you (not answered)" : "It asked you"}),
    qs.map(q => {
      const pick = got[q.question];
      const picked = o => pick != null && (pick === o.label || pick.split(", ").includes(o.label));     // several picks come joined by ", "; a label can hold a comma itself
      return el("div", {class: "aq-one"},
        q.header ? el("span", {class: "chip", text: q.header}) : null,
        el("b", {class: "aq-qtext", text: q.question}),
        (q.options || []).length ? el("div", {class: "aq-opts"}, q.options.map(o => {
          const chosen = picked(o);
          return el(open ? "button" : "div", {class: "aq-opt" + (chosen ? " chosen" : ""), type: open ? "button" : null, onclick: open ? () => pressInPanel(o.label) : null},
            el("span", {class: "aq-mark", text: chosen ? "✓" : ""}), el("span", {}, el("span", {class: "aq-label", text: o.label}), o.about ? el("small", {text: o.about}) : null));
        })) : null,
        pick != null && !(q.options || []).some(picked) ? el("div", {class: "aq-own"}, el("span", {class: "muted", text: "You answered: "}), pick) : null);
    }),
    open ? el("div", {class: "aq-foot muted", text: panel() ? "Pick one here or in the panel under the conversation." : "Pick one, or answer in its terminal."}) : null);
}
// A helper the agent started, drawn as a card that shows, live, how it is doing.
function helperCard(e) {
  const h = e.h || {}, crew = e.crew || [];
  const running = h.state ? h.state === "running" : crew.length ? crew.some(x => x.state === "running") : (!("out" in e) && !e.fin) || e.bg;
  const stopped = h.state === "stopped";
  const name = e.desc || (e.what || "").replace(/^Briefing a helper: /, "") || "A helper";
  const took = h.for || e.took || 0;
  const state = stopped ? "Stopped" : running ? "Working" + (took >= 1 ? " · " + span(took) : "") : "Finished" + (took >= 1 ? " in " + span(took) : "");
  const sub = [e.name === "Workflow" ? "a team of " + many(crew.length || 0, "helper") : "helper", (h.type || e.kind) && (h.type || e.kind) !== "general-purpose" ? h.type || e.kind : "", h.model, e.bg ? "in the background" : ""].filter(Boolean).join(" · ");
  const card = el("div", {class: "helper-card " + (stopped ? "stopped" : running ? "running" : "done")},
    el("div", {class: "hc-top"},
      el("span", {class: "hc-ico", "aria-hidden": "true"}, running ? el("span", {class: "hc-spin"}) : stopped ? "■" : "✓"),
      el("div", {class: "hc-main"}, el("b", {text: name}), el("small", {text: sub})),
      el("span", {class: "hc-state", text: state})),
    running && h.doing ? el("div", {class: "hc-doing"}, el("span", {class: "dot working"}), el("span", {text: h.doing})) : null);
  if (crew.length) card.append(el("div", {class: "hc-crew"}, crew.map(x => el("div", {class: "hc-mate " + (x.state || "done")},
    el("span", {class: "hc-dot"}), el("span", {class: "hc-what", text: x.what || "A helper"}), el("i", {text: x.state === "running" ? (x.doing || "working") : x.state === "stopped" ? "stopped" : "done"})))));
  if (e.cmd && e.name !== "Workflow") card.append(el("details", {class: "hc-more"}, el("summary", {text: "What it was asked"}), el("div", {class: "md plain", text: e.cmd + (e.cmd.length >= 700 ? "…" : "")})));
  if (e.out && !running && !e.bg) card.append(el("details", {class: "hc-more"}, el("summary", {text: "What it reported"}), wordsNode(e.out + (e.more ? "\n\n…" : ""))));
  return card;
}
// With "keep its work folded" on, only the plain steps fold, a group at a time; what it says along the
// way, what you said while it worked and the helpers it started stay in view, in the order they happened.
function foldedEvents(evs) {
  const out = [];
  let run = [];
  const flush = () => {
    const tools = run.filter(e => e.k === "tool"), steps = run.map(eventNode).filter(Boolean);
    run = [];
    if (!tools.length) { out.push(...steps); return; }
    const n = {};
    tools.forEach(e => { n[e.group || "steps"] = (n[e.group || "steps"] || 0) + 1; });
    const cap = Object.entries(n).sort((x, y) => y[1] - x[1]).slice(0, 3).map(([k, c]) => c + " " + (c === 1 ? k.replace(/s(?=\b)/, "") : k)).join(" · ");
    const last = tools[tools.length - 1], busy = !("out" in last || "took" in last || last.fin);
    const line = () => [el("span", {class: "tick", text: busy ? "…" : "✓"}), el("span", {text: busy ? last.what : cap})];
    out.push(steps.length ? el("details", {class: "work steps-fold"}, el("summary", {}, line()), el("div", {class: "evs"}, steps)) : el("div", {class: "work steps-fold flat"}, line()));
  };
  for (const e of evs) {
    if (loudEvent(e)) { flush(); const node = eventNode(e); if (node) out.push(node); }
    else run.push(e);
  }
  flush();
  return out;
}
function eventNode(e) {
  if (e.k === "you") return el("div", {class: "ev you-mid"}, el("div", {class: "who"}, "You, while it worked", el("i", {class: "when", text: clock(e.at)})), e.text ? el("div", {class: "bubble open", text: e.text.replace(/\[Image #\d+\]\s*/g, "")}) : null, sentPics(current(), e));
  if (e.k === "done") return el("div", {class: "ev done-line" + (e.fail ? " err" : "")}, el("span", {class: "tick", text: e.fail ? "✕" : "✓"}), el("span", {text: e.text}));
  if (e.k === "tool" && HELPER_TOOLS.has(e.name)) return helperCard(e);
  if (e.k === "tool" && e.name === "AskUserQuestion") return questionCard(e);
  if (e.k === "say") return CONV.notes ? el("div", {class: "ev say"}, wordsNode(e.text)) : null;
  if (e.k === "think") return CONV.think ? el("div", {class: "ev think", text: "Thought for " + span(e.ms / 1000)}) : null;
  if (e.k !== "tool" || !CONV.steps) return null;
  const done = "out" in e || "took" in e || e.fin;
  const node = el("div", {class: "ev step" + (e.err ? " err" : "")},
    el("div", {class: "step-line"}, el("span", {class: "tick", text: e.err ? "✕" : done ? "✓" : "…"}), el("b", {text: e.what}),
      CONV.took && e.took >= 1 ? el("i", {text: span(e.took)}) : null,
      e.pics ? el("i", {text: many(e.pics, "picture")}) : null,
      CONV.made && e.path && TALK && TALK.made && TALK.made.has("f:" + e.path) ? el("button", {class: "linkish", type: "button", text: "Open it", onclick: () => openItem("f:" + e.path)}) : null));
  if (CONV.cmd && e.cmd) node.append(el("pre", {class: "cmd", text: e.cmd}));
  if (CONV.out && e.out) {
    const lines = e.out.split("\n");
    node.append(el("pre", {class: "out", text: lines.slice(0, CONV.lines).join("\n") + (lines.length > CONV.lines || e.more ? "\n… more, not shown" : "")}));
  }
  return node;
}
// The panel: every choice on the left, the selected agent's latest reply on the right, redrawn as you choose.
const SAMPLE = [{id: -1, role: "you", text: "Is the deals page ready to show?", at: Date.now() / 1000 - 400},
  {id: -2, role: "agent", at: Date.now() / 1000 - 390, end: Date.now() / 1000 - 300, steps: 3, tools: {commands: 2, edits: 1}, notes: ["Checking the page on the pod first."],
   text: "Yes. The page loads on the pod and the three deal types show real offers.\n\n- **Lease:** 14 offers\n- **Finance:** 9 offers\n- **Cash:** 6 offers",
   events: [{k: "think", ms: 4200}, {k: "say", text: "Checking the page on the pod first."},
     {k: "tool", what: "Loading the deals page on the pod", cmd: "curl -s -o /dev/null -w '%{http_code}' https://pod.example/deals/", out: "200", took: 2},
     {k: "tool", what: "Counting the offers of each type", cmd: "node count-offers.mjs", out: "lease 14\nfinance 9\ncash 6", took: 3},
     {k: "tool", what: "Editing DealsHero.tsx", cmd: "~/Front End/DealsHero.tsx", out: "The file has been updated.", took: 0},
     {k: "say", text: "Yes. The page loads on the pod and the three deal types show real offers."}]}];
function drawConvPreview() {
  const box = $("conv-preview"), d = S.detail, a = current();
  dressTalk(box);
  let turns = SAMPLE, real = false;
  if (d && a && d.pid === a.pid) {
    const agents = d.turns.filter(t => t.role === "agent" && t.text && (!wantsSteps() || (t.events && t.events.length)));
    // When steps are being shown, prefer a recent reply that actually has some, so the choices are visible.
    const last = (wantsSteps() && agents.slice(-6).reverse().find(t => t.events.some(e => e.k === "tool"))) || agents[agents.length - 1];
    if (last) {
      const before = d.turns[d.turns.indexOf(last) - 1];
      const evs = last.events || [];      // a long reply is cut to its last steps here, so the preview stays readable
      turns = [before && before.role === "you" ? before : null, Object.assign({}, last, {live: false, events: evs.length > 9 ? evs.slice(-9) : evs})].filter(Boolean);
      real = true;
    }
  }
  $("conv-preview-note").textContent = real ? "Preview: a recent reply from this agent" + ((turns[turns.length - 1].events || []).length === 9 ? " (its last steps)" : "") : "Preview: an example";
  put(box, turns.map(t => turnNode(t, a || {now: ""})));
}
function drawConv() {
  if (!$("conv").open) return;
  const pills = (opts, isOn, pick) => el("div", {class: "pills"}, opts.map(([text, v]) => el("button", {type: "button", text, "aria-pressed": isOn(v), onclick: () => pick(v)})));
  const choice = (k, opts) => pills(opts, v => CONV[k] === v, v => setConv({[k]: v}));
  const sw = (k, title, sub, off) => el("label", {class: "sw" + (off ? " off" : "")},
    el("input", {type: "checkbox", checked: CONV[k], disabled: off, onchange: e => setConv({[k]: e.target.checked})}), el("span", {}, el("b", {text: title}), sub ? el("small", {text: sub}) : null));
  const group = (title, ...kids) => el("section", {class: "conv-group"}, el("div", {class: "kicker", text: title}), kids);
  const row = (title, control) => el("div", {class: "conv-row"}, el("b", {text: title}), control);
  const any = CONV.notes || CONV.steps || CONV.think;
  put($("conv-body"),
    group("How much of its work to show",
      pills(LEVELS, convIs, setConv),
      sw("notes", "What it says along the way", "The short notes it writes between steps"),
      sw("steps", "Each step", "Every command, file, search and helper, one line each"),
      sw("cmd", "The command or file behind each step", "", !CONV.steps),
      sw("out", "What each step gave back", "", !CONV.steps),
      CONV.steps && CONV.out ? row("Lines of each result", choice("lines", [["3", 3], ["6", 6], ["15", 15], ["40", 40]])) : null,
      sw("took", "How long each step took", "", !CONV.steps),
      sw("made", "A link to open each file it wrote", "", !CONV.steps),
      sw("think", "When it stopped to think, and for how long"),
      sw("summary", "A one-line count of its steps", "For example: 12 commands · 3 edits"),
      sw("fold", "Keep its work folded until I open it", "", !any),
      sw("now", "What it is doing right now, while it works")),
    group("How it looks",
      pills(STYLES, convIs, setConv),
      row("Your messages", choice("you", [["Bubble", "bubble"], ["Bar", "bar"], ["Plain", "plain"]])),
      row("Background", choice("back", [["The app's", "app"], ["Paper", "paper"], ["Dark", "dark"]])),
      row("Font", choice("font", [["Sans", "sans"], ["Serif", "serif"], ["Mono", "mono"]])),
      row("Line spacing", choice("spacing", [["Tight", "tight"], ["Normal", "normal"], ["Roomy", "roomy"]])),
      row("Width", choice("width", [["Narrow", "narrow"], ["Medium", "medium"], ["Full", "full"]])),
      row("Space between messages", choice("density", [["Compact", "compact"], ["Comfortable", "comfortable"], ["Roomy", "roomy"]])),
      sw("labels", "Who is speaking", "The small “You” and “Agent” lines"),
      sw("times", "Times", "", !CONV.labels),
      el("p", {class: "conv-hint"}, "Text size is under ", el("button", {type: "button", class: "linkish", text: "Aa (Appearance)", onclick: () => { $("conv").close(); openLook(); }}), ".")),
    group("How it behaves",
      sw("follow", "Stay at the newest message as it arrives"),
      sw("foldLong", "Shorten my long messages until I open them"),
      sw("formatted", "Formatted text", "Headings, lists and tables, in place of the raw text"),
      row("How far back", choice("far", [["15", 15], ["30", 30], ["60", 60]]))));
  $("conv-reset").disabled = convIs(CONV_DEFAULT);
  drawConvPreview();
}
function openConv() {
  if (document.querySelector("dialog[open]")) return;
  closeMenu();
  $("conv").showModal();
  drawConv();
}
$("conv-reset").addEventListener("click", () => setConv(CONV_DEFAULT));
$("conv-done").addEventListener("click", () => $("conv").close());
$("conv").addEventListener("click", e => { if (e.target === $("conv")) $("conv").close(); });

// Pictures you sent with a message, drawn small under it; click one to see it full size. They live in the
// agent's conversation file, so they are fetched from the server (with the page's token) as they come into view.
const PIC_URLS = new Map();
function sentPics(a, x) {
  if (!x.images) return null;
  if (!a || !x.u) return el("div", {class: "sent-pics none", text: many(x.images, "picture") + " attached"});
  const row = el("div", {class: "sent-pics"});
  for (let i = 0; i < Math.min(x.images, 12); i++) {
    const key = a.pid + ":" + x.u + ":" + i, img = el("img", {alt: "Picture you sent", loading: "lazy"});
    const btn = el("button", {type: "button", class: "sent-pic", title: "Show full size", "aria-label": "Show the picture full size", onclick: () => bigPic(img.src)}, img);
    if (!PIC_URLS.has(key)) PIC_URLS.set(key, fetch(`/api/agent/${a.pid}/pic?u=${encodeURIComponent(x.u)}&i=${i}`, {headers: {"X-Vibe-Token": TOKEN}})
      .then(r => r.ok ? r.blob() : null).then(b => b ? URL.createObjectURL(b) : "").catch(() => ""));
    PIC_URLS.get(key).then(url => { if (url) img.src = url; else { PIC_URLS.delete(key); btn.replaceWith(el("span", {class: "sent-pic gone", text: "Picture not found"})); } });
    row.append(btn);
  }
  return row;
}
function bigPic(src) {
  if (!src) return;
  const d = el("dialog", {class: "pic-big", onclick: () => d.close(), onclose: () => d.remove()}, el("img", {src, alt: "Picture you sent, full size"}));
  document.body.append(d);
  d.showModal();
}

function turnNode(t, a) {
  if (t.role === "note") return el("div", {class: "note-line", text: t.text});
  if (t.role === "you") {
    const words = (t.text || "").replace(/\[Image #\d+\]\s*/g, ""), bubble = el("div", {class: "bubble" + (CONV.foldLong ? "" : " open"), text: words});
    const node = el("div", {class: "turn you"}, el("div", {class: "who"}, "You", el("i", {class: "when", text: clock(t.at)}),
      t.images && !(a && t.u) ? el("i", {text: "· " + many(t.images, "image") + " attached"}) : null), words ? bubble : null, a && t.u ? sentPics(a, t) : null);
    if (CONV.foldLong && (words.length > 900 || words.split("\n").length > 12))
      node.append(el("button", {class: "more", text: "Show all of it", onclick: e => { bubble.classList.toggle("open"); e.currentTarget.textContent = bubble.classList.contains("open") ? "Show less" : "Show all of it"; }}));
    return node;
  }
  const took = t.end && t.at ? t.end - t.at : 0;
  const head = el("div", {class: "who"}, "Agent", el("i", {class: "when", text: clock(t.end || t.at)}),
    t.steps && CONV.summary ? el("i", {text: `· ${many(t.steps, "step")}` + (took > 50 ? ` over ${span(took)}` : "")}) : null,
    t.stopped ? el("span", {class: "chip warn", text: "You interrupted this"}) : null);
  const node = el("div", {class: "turn agent" + (t.live ? " live" : "")}, head);
  const evs = t.events || [];
  // The reply is the last thing it said. While it is still working, what it last said can be followed by
  // more steps; then everything stays in the order it happened and there is no separate reply yet.
  const ended = t.loud || (evs.length && evs[evs.length - 1].k === "say");     // loud: only its questions, helpers and your mid-run words came, so the reply is its text
  const reply = evs.length && !t.loud ? (ended ? t.text : "") : t.text;
  const body = ended && !t.loud ? evs.slice(0, -1) : evs;
  const inline = CONV.fold ? foldedEvents(body) : body.map(eventNode).filter(Boolean);
  const kinds = Object.entries(t.tools || {}).sort((x, y) => y[1] - x[1]);
  const caption = kinds.slice(0, 4).map(([k, n]) => n + " " + k).join(" · ") + (kinds.length > 4 ? " · more" : "");
  const lost = t.cut ? el("div", {class: "ev think", text: "The earliest steps of this reply are no longer kept."}) : null;
  if (inline.length && !t.loud) {
    if (CONV.summary && caption && !CONV.fold) node.append(el("div", {class: "work-cap", text: caption}));
    node.append(el("div", {class: "evs"}, lost, inline));
  } else if (kinds.length && (CONV.summary || (inline.length && !t.loud))) {
    const work = el("details", {class: "work"}, el("summary", {text: caption}));
    if (inline.length && !t.loud) work.append(el("div", {class: "evs"}, lost, inline));
    else if (t.notes && t.notes.length) work.append(el("ul", {}, t.notes.map(n => el("li", {text: plain(n).slice(0, 300)}))));
    else work.append(el("p", {class: "muted", text: "No progress notes were written along the way."}));
    node.append(work);
  }
  if (t.loud && inline.length) node.append(el("div", {class: "evs"}, inline));
  if (t.live && CONV.now) node.append(liveLine(a));
  if (reply) node.append(wordsNode(reply));
  return node;
}
function renderTalk(a, d) {
  if (!TALK) return;
  const box = TALK.root;
  if (!d) { if (!TALK.nodes.size) put(box, el("p", {class: "muted", text: "Loading the conversation…"})); return; }
  if (!d.turns.length) { put(box, el("div", {class: "empty"}, el("strong", {text: "Nothing yet"}), "This agent hasn't been asked anything yet.")); return; }
  const atEnd = TALK.first || (CONV.follow && box.scrollHeight - box.scrollTop - box.clientHeight < 80);
  TALK.made = new Set(d.files.map(f => "f:" + f.path));
  const seen = new Set(), order = [];
  for (const t of d.turns) {
    seen.add(t.id);
    const sig = [t.text.length, t.steps || 0, t.stopped, t.live, t.live ? a.now : "", (t.events || []).length, (t.events || []).filter(e => "out" in e).length, (t.events || []).filter(e => e.h || e.crew).map(e => JSON.stringify([e.h, e.crew])).join(""), CONV_REV].join(":");
    let n = TALK.nodes.get(t.id);
    if (!n || n.sig !== sig) {
      // Keep every section he opened in this reply open when it is redrawn (by position: the redraw has the same ones).
      const was = n && n.node.querySelectorAll ? [...n.node.querySelectorAll("details")].map(x => x.open) : [];
      n = {sig, node: turnNode(t, a)};
      n.node.dataset.turn = t.id;
      [...n.node.querySelectorAll("details")].forEach((x, i) => { if (was[i] || TALK_OPEN.has(t.id + ":" + i)) x.open = true; });
      TALK.nodes.set(t.id, n);
    }
    order.push(n.node);
  }
  for (const id of [...TALK.nodes.keys()]) if (!seen.has(id)) TALK.nodes.delete(id);
  if (a.group === "working" && CONV.now && !d.turns.some(t => t.live)) order.push(TALK.ghost || (TALK.ghost = ghostTurn(a)));
  else TALK.ghost = null;
  // The question it is asking right now, read off its screen: Claude Code only writes a question into its
  // conversation file once it is answered, so until then this card is the only place it shows.
  const live = a.ask && !a.ask.review ? a.ask : null;
  if (live) {
    if (!TALK.asking || TALK.asking.key !== live.key) TALK.asking = {key: live.key, node: el("div", {class: "turn agent live"}, el("div", {class: "who"}, "Agent", el("i", {class: "when", text: "now"})),
      questionCard({name: "AskUserQuestion", qs: [{question: live.title + (live.more.length ? " " + live.more.join(" ") : ""), header: live.tabs ? "Question " + Math.min(live.tabs.filter(t => t.done).length + 1, live.tabs.length) + " of " + live.tabs.length : "",
        options: live.options.filter(o => o.kind === "option").map(o => ({label: o.label, about: o.about !== o.label ? o.about : ""}))}]}))};
    order.push(TALK.asking.node);
  } else TALK.asking = null;
  for (const n of order) { const line = n.querySelector && n.querySelector(".live-text"); if (line) line.textContent = liveText(a); }
  const changed = order.length !== box.children.length || order.some((n, i) => box.children[i] !== n);
  if (!changed) return;
  // Swap only the replies that changed, in place, so the ones above stay put and the page never jumps to the top.
  const top = box.scrollTop;
  if (box.children.length && order.length >= box.children.length) {
    order.forEach((n, i) => { const old = box.children[i]; if (!old) box.append(n); else if (old !== n) old.replaceWith(n); });
    while (box.children.length > order.length) box.lastElementChild.remove();
  } else put(box, ...order);
  const want = TALK.back != null ? TALK.back : atEnd ? null : top;
  TALK.back = null;
  const go = () => { if (want == null) box.scrollTop = box.scrollHeight; else box.scrollTop = want; };
  go();
  if (!box.scrollHeight || !box.isConnected) requestAnimationFrame(go);      // not laid out yet: set it once it is
  TALK.first = false;
}

// One live terminal at a time: the selected agent's. It is a view onto a session that keeps
// running on its own, so closing it (or this window) never stops the agent.
const TERM_THEME = {
  background: "#15130F", foreground: "#EFE8DA", cursor: "#8FD3A8", cursorAccent: "#15130F", selectionBackground: "rgba(205,191,167,.3)",
  black: "#3D382E", red: "#E58A76", green: "#93CFA2", yellow: "#E6C673", blue: "#93B8DB", magenta: "#CDA9D8", cyan: "#8ACDC3", white: "#D9D1C0",
  brightBlack: "#6E6756", brightRed: "#F0A190", brightGreen: "#AEE0BA", brightYellow: "#F2D88E", brightBlue: "#AECDEA",
  brightMagenta: "#DFC2E7", brightCyan: "#A6DED5", brightWhite: "#FFFDF7",
};
const utf8 = new TextEncoder();
let T = null;
function closeTerm() {
  if (!T) return;
  T.dead = true;
  T.ro.disconnect();
  try { T.ws && T.ws.close(); } catch (e) { /* already closed */ }
  T.term.dispose();
  T = null;
}
function connectTerm(t) {
  const ws = t.ws = new WebSocket(`ws://${location.host}/api/term?s=${encodeURIComponent(t.name)}&t=${encodeURIComponent(TOKEN)}&cols=${t.term.cols}&rows=${t.term.rows}`);
  ws.binaryType = "arraybuffer";
  ws.onmessage = e => t.term.write(new Uint8Array(e.data));
  ws.onclose = () => {            // server restarted or the agent ended; if it is still listed, reattach
    if (t.dead) return;
    setTimeout(() => { if (!t.dead && (S.allAgents || S.agents).some(a => a.tmux === t.name)) { t.term.reset(); connectTerm(t); } }, 2000);
  };
}
// Dictation into the terminal. macOS dictation types a first guess and then goes back and corrects
// earlier words, which a terminal can't take (it would get "saleSEO" for "sale" corrected to "SEO").
// So text that arrives without key presses is held in the terminal's hidden input, shown in a small
// bubble while it changes, and typed into the agent's prompt once it has settled.
function hearDictation(t, box, say) {
  const field = () => box.querySelector(".xterm-helper-textarea");
  const bubble = el("div", {class: "dictating", hidden: true});
  let lastKey = 0, timer = 0, on = false;
  t.root.append(bubble);
  const done = keep => {
    clearTimeout(timer);
    const f = field(), text = f ? f.value : "";
    if (f) f.value = "";
    bubble.hidden = true;
    if (on && keep && text) say(utf8.encode(text));
    on = false;
  };
  box.addEventListener("keydown", e => {
    lastKey = performance.now();
    if (!on) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); return done(false); }
    done(true);                 // any other key: put the words in first, then the key does what it does
  }, true);
  box.addEventListener("beforeinput", e => {      // a fresh start: nothing left over from earlier in the hidden input
    if (!on && e.target === field() && !e.isComposing && performance.now() - lastKey > 80) e.target.value = "";
  }, true);
  box.addEventListener("input", e => {
    if (e.target !== field() || e.isComposing || performance.now() - lastKey < 80) return;   // typing and input methods stay with the terminal
    e.stopPropagation();
    on = true;
    bubble.hidden = false;
    put(bubble, el("b", {text: "Dictating"}), el("span", {text: e.target.value || "…"}), el("i", {text: "Goes into the prompt when you pause · Esc discards"}));
    clearTimeout(timer);
    timer = setTimeout(() => done(true), 1400);
  }, true);
  box.addEventListener("focusout", () => { if (on) done(true); }, true);
}

function termNode(a) {
  if (T && T.name === a.tmux) {
    T.ro.observe(T.box);
    requestAnimationFrame(() => { if (T) { T.fit(); T.term.focus(); } });
    return T.root;
  }
  closeTerm();
  const box = el("div", {class: "term"}), root = el("div", {class: "screen"}, box);
  const term = new Terminal({fontFamily: termFamily(), fontSize: LOOK.term, lineHeight: 1.22, cursorBlink: true,
                             macOptionIsMeta: true, scrollback: 20000, theme: TERM_THEME, allowTransparency: true});
  const fitter = new FitAddon.FitAddon();
  term.loadAddon(fitter);
  term.loadAddon(new WebLinksAddon.WebLinksAddon());
  const t = T = {name: a.tmux, root, box, term, ws: null, dead: false};
  const say = data => { if (t.ws && t.ws.readyState === 1) t.ws.send(data); };
  t.fit = () => { if (box.isConnected && box.clientWidth > 60) { try { fitter.fit(); } catch (e) { /* not laid out yet */ } } };
  t.ro = new ResizeObserver(() => t.fit());
  // Shift+Enter is a new line in Claude; a browser terminal sends plain Enter for it unless told otherwise.
  // Keys this app owns (⌘K and friends) are left for the app.
  term.attachCustomKeyEventHandler(e => {
    if (ownsKey(e)) return false;
    if (e.key === "Enter" && e.shiftKey) { if (e.type === "keydown") say(utf8.encode("\x1b\r")); return false; }
    return true;
  });
  term.onData(d => say(utf8.encode(d)));
  term.onResize(({cols, rows}) => say(JSON.stringify({resize: [cols, rows]})));
  hearDictation(t, box, say);
  box.addEventListener("paste", e => {
    const f = filesIn(e);
    if (f.length && ST) { e.preventDefault(); e.stopPropagation(); addFiles("a" + S.sel, f, drawAtts); ST.box.focus(); }
  }, true);
  requestAnimationFrame(() => {     // it has to be in the page before it can measure itself
    if (t.dead) return;
    term.open(box);
    t.fit();
    t.ro.observe(box);
    connectTerm(t);
    term.focus();
  });
  return root;
}

// ---------------------------------------------------------------- what it made
// The right half of the window. First a gallery of everything this agent produced that is worth
// looking at (live pages, mockups, docs, images), as pictures. Pick one and it opens right there,
// beside the terminal. An agent that has made nothing to look at gets no pane at all.
let I = null, NOW = null;
const fileUrl = path => "/file/" + FTOKEN + path.split("/").map(encodeURIComponent).join("/");
const host = url => { try { return new URL(url).host.replace(/^www\./, ""); } catch (e) { return url; } };
const WEB = {local: "Local page", preview: "Pod page", artifact: "Published page", site: "Live site"};
const FILE = {page: "Mockup", image: "Image", markdown: "Doc", pdf: "PDF", table: "Table"};
const FILTERS = [["", "All"], ["web", "Pages"], ["page", "Mockups"], ["markdown", "Docs"], ["image", "Images"]];
const M = {pid: 0, sig: "", cards: new Map(), thumbs: new Map(), docs: new Map(), open: {}, force: {}, all: {}, det: {}, filter: "",
           pv: {url: "", sig: "", shown: false, failed: "", mark: "", status: null}, dragging: false};

function webTitle(l) {
  try {
    const u = new URL(l.url), h = u.host.replace(/^www\./, "");
    if (l.label && !l.label.startsWith(h) && !/^https?:/.test(l.label)) return l.label;
    return u.pathname === "/" ? h : decodeURIComponent(u.pathname);
  } catch (e) { return l.label; }
}
// A link to this app's own page (an agent working on the app prints it). Shown as a preview or opened,
// it would count as a newer Agents window and this one would stand down.
function ownLink(url) {
  try { const u = new URL(url); return ["127.0.0.1", "localhost", "0.0.0.0"].includes(u.hostname) && u.port === location.port && !u.pathname.startsWith("/file/"); } catch (e) { return false; }
}
function madeOf(d) {
  const items = [], also = [], refs = [], rest = [], seen = new Set();
  for (const l of d.links) {
    if (ownLink(l.url)) continue;
    if (WEB[l.kind] && l.kind !== "site") {         // a live-site page it only mentioned is a link, not something it is working on
      const same = l.url.replace(/[#?].*$/, "").replace(/\/$/, "");
      if (seen.has(same)) continue;
      seen.add(same);
      items.push({key: "u:" + l.url, type: "web", kind: l.kind, title: webTitle(l), sub: host(l.url), at: l.at || 0, url: l.url, up: l.up, mark: String(l.up)});
    } else (l.kind === "pr" || l.kind === "ticket" ? also : refs).push(l);
  }
  for (const f of d.files) {
    if (f.kind === "gone" || f.kind === "secret" || f.path.includes("/.claude/projects/")) continue;
    const it = {key: "f:" + f.path, type: FILE[f.kind] ? f.kind : "text", title: f.name, sub: f.dir || "top folder", at: f.stamp / 1000, file: f, mark: String(f.stamp)};
    (FILE[f.kind] ? items : rest).push(it);
  }
  items.sort((x, y) => y.at - x.at);
  return {items, also, refs, rest, newest: Math.max(0, ...d.files.map(f => f.stamp || 0))};
}

// ---- pictures for the gallery
function thumbOf(url) {
  if (!M.thumbs.has(url)) M.thumbs.set(url, APP.thumb(url).catch(() => null).then(data => {
    if (!data) setTimeout(() => { M.thumbs.delete(url); for (const [k, c] of M.cards) if (k === "u:" + url) M.cards.delete(k); }, 90000);   // try again later (VPN back, server up)
    return data;
  }));
  return M.thumbs.get(url);
}
function docLines(it) {
  const key = it.key + ":" + it.mark;
  if (!M.docs.has(key)) M.docs.set(key, fetch(fileUrl(it.file.path) + "?v=" + it.file.stamp).then(r => r.text()).then(t => t.slice(0, 1400).split("\n").filter(x => x.trim()).slice(0, 16), () => []));
  return M.docs.get(key);
}
function fillThumb(box, it) {
  const word = text => box.append(el("span", {class: "glyph", text}));
  if (it.type === "image") return box.append(el("img", {src: fileUrl(it.file.path) + "?v=" + it.file.stamp, alt: ""}));
  if (it.type === "markdown") return docLines(it).then(lines => box.append(el("div", {class: "paper"}, lines.length ? lines.map(x =>
    el("p", {class: /^#/.test(x) ? "h" : "", text: plain(x)})) : el("p", {text: "Empty document"}))));
  if (it.type === "pdf" || it.type === "table") return word(it.type === "pdf" ? "PDF" : "Table");
  if (it.type === "web" && it.kind === "local" && it.up === false) return word("Not running right now");
  if (!APP) return word(it.type === "web" ? host(it.url) : "HTML page");
  box.classList.add("loading");
  thumbOf(it.type === "web" ? it.url : location.origin + fileUrl(it.file.path) + "?v=" + it.file.stamp).then(data => {
    box.classList.remove("loading");
    if (data) box.append(el("img", {src: data, alt: ""})); else word(it.type === "web" ? "Couldn't picture this page" : "No picture");
  });
}
const watcher = new IntersectionObserver(entries => {      // only picture the cards that are on screen
  for (const e of entries) if (e.isIntersecting) { watcher.unobserve(e.target); if (e.target.fill) e.target.fill(); }
}, {rootMargin: "300px"});
function cardNode(it) {
  const old = M.cards.get(it.key);
  if (old && old.mark === it.mark) return old.node;
  const thumb = el("div", {class: "thumb " + it.type});
  const kind = it.type === "web" ? WEB[it.kind] : FILE[it.type];
  const node = el("button", {class: "card", title: it.url || it.file.path, onclick: () => openItem(it.key)}, thumb,
    el("span", {class: "cap"}, el("b", {text: it.title}), el("span", {text: kind + " · " + it.sub}), el("i", {text: it.at ? clock(it.at) : ""})));
  thumb.fill = () => fillThumb(thumb, it);
  watcher.observe(thumb);
  M.cards.set(it.key, {node, mark: it.mark});
  return node;
}

function openItem(key) { const a = current(); if (!a) return; M.open[a.pid] = key; M.pv.failed = ""; M.pv.slow = false; watchLoad(false); M.sig = ""; renderInspector(); }
function closeItem() {
  const a = current();
  if (!a) return;
  const key = M.open[a.pid] || "";
  delete M.open[a.pid];
  M.force[a.pid] = true;                 // you asked for the list, even if there is only one thing in it
  if (key.startsWith("u:") && APP) {     // you may have signed in or changed the page: take its picture again
    const url = key.slice(2);
    M.thumbs.set(url, APP.thumb(url, true).catch(() => null));
    M.cards.delete(key);
  }
  M.pv.url = ""; M.sig = "";
  renderInspector(); syncPreview();
}

function galleryNode(a, made) {
  const kinds = new Set(made.items.map(i => i.type));
  if (M.filter && !kinds.has(M.filter)) M.filter = "";
  const shown = made.items.filter(i => !M.filter || i.type === M.filter), cap = M.all[a.pid] ? shown.length : PREF.cards;
  const out = [el("div", {class: "made-head"}, el("h3", {text: "What it made"}),
    kinds.size > 1 ? el("div", {class: "pills"}, FILTERS.filter(([k]) => !k || kinds.has(k)).map(([k, label]) =>
      el("button", {text: label, "aria-pressed": M.filter === k, onclick: () => { M.filter = k; M.sig = ""; renderInspector(); }}))) : null)];
  if (shown.length) out.push(el("div", {class: "gallery"}, shown.slice(0, cap).map(cardNode)));
  if (shown.length > cap) out.push(el("button", {class: "linkish wide", text: `Show all ${shown.length}`, onclick: () => { M.all[a.pid] = true; M.sig = ""; renderInspector(); }}));
  const drawer = (name, title, rows) => rows.length ? el("details", {class: "drawer", open: M.det[name] || !made.items.length, ontoggle: e => { M.det[name] = e.currentTarget.open; }},
    el("summary", {text: `${title} · ${name === "ship" ? made.also.length : rows.length}`}), rows) : null;
  out.push(drawer("ship", "Pull requests and tickets", [el("div", {class: "also"}, made.also.map(l =>
    el("a", {class: "chip " + (l.kind === "pr" ? "warn" : ""), href: l.url, target: "_blank", rel: "noopener noreferrer", title: l.url, text: (l.kind === "pr" ? "PR " : "") + l.label.replace(/^PR /, "") + " ↗"})))].filter(() => made.also.length)));
  out.push(drawer("files", "Other files it wrote", made.rest.map(it => el("button", {class: "out", title: it.file.path, onclick: () => openItem(it.key)},
    el("span", {class: "k", text: it.title.includes(".") ? it.title.split(".").pop().slice(0, 5) : "file"}), el("span", {class: "t", text: it.title}),
    el("span", {class: "a", text: ago(it.file.age)}), el("span", {class: "s", text: it.sub})))));
  out.push(drawer("links", "Links it mentioned", made.refs.map(l => el("a", {class: "out", href: l.url, target: "_blank", rel: "noopener noreferrer", title: l.url},
    el("span", {class: "k", text: "web"}), el("span", {class: "t", text: l.label}), el("span", {class: "a", text: l.at ? clock(l.at) : ""}), el("span", {class: "s", text: host(l.url)})))));
  return el("div", {class: "made"}, out);
}

// ---- one thing, opened
function fitFrame(frame, body) {       // show a page at desktop width, shrunk to fit the pane
  const apply = () => {
    if (!frame.isConnected) return ro.disconnect();
    const k = S.fit === "desktop" ? Math.min(1, body.clientWidth / 1280) : 1;
    frame.style.width = S.fit === "desktop" ? "1280px" : "100%";
    frame.style.height = (body.clientHeight / k) + "px";
    frame.style.transform = k < 1 ? `scale(${k})` : "";
  };
  const ro = new ResizeObserver(apply);
  ro.observe(body);
  requestAnimationFrame(apply);
}
function viewerNode(a, it, alone) {
  const f = it.file, isPage = it.type === "web" || it.type === "page";
  const status = el("span", {class: "vstatus"});
  const bar = el("div", {class: "vbar"}, alone ? null : el("button", {class: "btn quiet", text: "← Everything", title: "Back to everything it made (Esc)", onclick: closeItem}),
    el("div", {class: "vtitle"}, el("b", {text: it.title}), el("span", {}, (it.type === "web" ? WEB[it.kind] : FILE[it.type] || "File") + " · " + it.sub + " ", status)),
    isPage ? el("button", {class: "btn quiet", text: S.fit === "desktop" ? "Actual size" : "Desktop view", title: "Switch between the whole desktop page shrunk to fit, and actual size",
      onclick: () => { S.fit = S.fit === "desktop" ? "actual" : "desktop"; keep("vibe-fit", S.fit); M.sig = ""; renderInspector(); syncPreview(); }}) : null,
    it.type === "web" ? el("button", {class: "btn quiet", text: "Reload", onclick: () => { if (APP) APP.preview({op: "reload"}); else { M.sig = ""; renderInspector(); } }}) : null,
    it.type === "web" ? el("a", {class: "btn quiet", href: it.url, target: "_blank", rel: "noopener noreferrer", text: "Open in browser"}) : null,
    f ? el("button", {class: "btn quiet", text: "Open", onclick: () => act("open", {path: f.path})}) : null,
    f ? el("button", {class: "btn quiet", text: "Show in Finder", onclick: () => act("reveal", {path: f.path})}) : null);
  const body = el("div", {class: "vbody"});
  M.pv.status = null;
  if (it.type === "web") {
    if (it.kind === "local" && it.up === false) body.append(el("div", {class: "empty"}, el("strong", {text: "This page isn't running right now"}), `Nothing is answering at ${host(it.url)}. Ask the agent to start it again.`));
    else if (M.pv.failed) body.append(el("div", {class: "empty"}, el("strong", {text: M.pv.slow ? "This page is taking too long" : "This page didn't load here"}),
      M.pv.failed + " It may need the VPN or a sign-in.",
      el("div", {class: "empty-acts"}, el("button", {class: "btn primary", type: "button", text: "Try again", onclick: () => {
        M.pv.failed = ""; M.pv.slow = false; M.sig = ""; renderInspector(); if (APP) setTimeout(() => APP.preview({op: "reload"}), 300); }}),
        el("a", {class: "btn quiet", href: it.url, target: "_blank", rel: "noopener noreferrer", text: "Open in browser"}))));
    else if (APP) { body.classList.add("webhole"); M.pv.url = it.url; M.pv.status = status; }   // the live page is drawn over this box by the app
    else { body.classList.add("flush"); const frame = el("iframe", {src: it.url, title: it.title}); body.append(frame); fitFrame(frame, body); }
  } else if (it.type === "page" || it.type === "pdf") {
    body.classList.add("flush");
    const frame = el("iframe", {src: fileUrl(f.path) + "?v=" + it.mark, title: it.title, sandbox: it.type === "page" ? "allow-scripts allow-popups" : null});
    body.append(frame);
    if (it.type === "page") fitFrame(frame, body); else { frame.style.width = "100%"; frame.style.height = "100%"; }
  } else if (it.type === "image") body.append(el("img", {src: fileUrl(f.path) + "?v=" + f.stamp, alt: it.title}));
  else if (f.size > 3000000) body.append(el("p", {class: "muted", text: "Too large to show here. Use Open to see it in its own app."}));
  else fetch(fileUrl(f.path) + "?v=" + f.stamp).then(r => r.text()).then(text => {
    if (it.type === "markdown") { const box = el("article", {class: "md"}); box.innerHTML = markdown(text); return put(body, box); }
    if (it.type === "table") {
      const rows = csv(text, f.name.toLowerCase().endsWith(".tsv") ? "\t" : ",");
      if (rows.length) return put(body, el("div", {class: "tablewrap"}, el("table", {class: "data"},
        el("thead", {}, el("tr", {}, rows[0].map(c => el("th", {text: c})))), el("tbody", {}, rows.slice(1, 201).map(r => el("tr", {}, r.map(c => el("td", {text: c}))))))));
    }
    put(body, el("pre", {class: "raw", text: text.length > 200000 ? text.slice(0, 200000) + "\n… (cut here; use Open to see the rest)" : text}));
  }, () => put(body, el("p", {class: "muted", text: "Couldn't load this file."})));
  if (it.type !== "web" || !body.classList.contains("webhole")) M.pv.url = "";
  return el("div", {class: "viewer"}, bar, body);
}

// The app draws live pages over the viewer's box. Keep it told where that box is, and get it
// out of the way whenever something of the page's own (a menu, the search, a dialog) must be on top.
function syncPreview() {
  if (!APP) return;
  const hole = document.querySelector(".vbody.webhole");
  const off = !hole || !M.pv.url || S.view !== "focus" || menuNode || SLASH.node || M.dragging || document.querySelector("dialog[open]") || !hole.offsetParent;
  if (off) { if (M.pv.shown) { APP.preview({op: "hide"}); M.pv.shown = false; M.pv.sig = ""; } M.pv.focused = false; return; }
  const r = hole.getBoundingClientRect();
  const msg = {op: "show", url: M.pv.url, x: r.left, y: r.top, w: r.width, h: r.height, zoom: S.fit === "desktop" ? Math.min(1, r.width / 1280) : 1};
  const sig = JSON.stringify(msg);
  if (sig !== M.pv.sig) { M.pv.sig = sig; M.pv.shown = true; APP.preview(msg); }
}
setInterval(syncPreview, 250);
const here = () => document.hasFocus() || Boolean(M.pv.focused);      // clicking into the preview takes the page's focus, but you are still here
function previewState(st) {
  if (st && "focused" in st) { M.pv.focused = Boolean(st.focused) && M.pv.shown; return; }
  if (!st || !M.pv.url) return;
  if (st.failed) { watchLoad(false); M.pv.failed = st.failed; M.pv.slow = false; M.pv.url = ""; M.sig = ""; renderInspector(); return syncPreview(); }
  if (M.pv.status) M.pv.status.textContent = st.loading ? "· loading…" : "";
  watchLoad(Boolean(st.loading));
}
// A page that is still loading after 20 seconds (a pod behind the VPN, a server that never answers) is not
// left on "loading…": the pane says so, with a way to try again.
const SLOW_PAGE = 20000;
function watchLoad(on) {
  if (!on) { clearTimeout(M.pv.timer); M.pv.timer = 0; return; }
  if (M.pv.timer) return;
  M.pv.timer = setTimeout(() => {
    M.pv.timer = 0;
    if (!M.pv.url) return;
    M.pv.failed = `It was still loading after ${SLOW_PAGE / 1000} seconds.`; M.pv.slow = true; M.pv.url = ""; M.sig = "";
    renderInspector(); syncPreview();
  }, SLOW_PAGE);
}

function renderInspector() {
  const a = current(), d = S.detail && a && S.detail.pid === a.pid ? S.detail : null, box = $("inspector"), focus = $("focus");
  const show = on => {
    if (focus.classList.contains("no-inspector") === on) { focus.classList.toggle("no-inspector", !on); if (T) requestAnimationFrame(() => T && T.fit()); }
  };
  if (!a) { box.replaceChildren(); M.sig = ""; M.pv.url = ""; return show(false); }
  if (M.pid !== a.pid) { M.pid = a.pid; M.cards.clear(); M.sig = ""; M.pv.url = ""; M.pv.failed = ""; M.pv.mark = ""; watchLoad(false); box.replaceChildren(); show(false); }
  if (!d) return;            // its own details are not in yet: the pane stays shut rather than show the last agent's
  const made = madeOf(d), extra = made.also.length + made.refs.length + made.rest.length;
  if (!S.inspector || !(made.items.length || (extra && M.force[a.pid]))) { box.replaceChildren(); M.sig = ""; M.pv.url = ""; return show(false); }
  show(true);
  const only = made.items.length === 1 && !M.force[a.pid] ? made.items[0] : null;      // one thing to look at: just show it
  const open = (M.open[a.pid] && made.items.concat(made.rest).find(i => i.key === M.open[a.pid])) || only;
  if (open) {
    // A page being worked on is reloaded when the agent changes a file or finishes a step.
    const mark = made.newest + ":" + a.group;
    if (open.type === "web" && (open.kind === "local" || open.kind === "preview") && M.pv.mark && mark !== M.pv.mark && APP && M.pv.shown) APP.preview({op: "reload"});
    M.pv.mark = mark;
    const sig = "v:" + [open.key, open.mark, open.type === "page" ? made.newest : "", S.fit, M.pv.failed].join("|");
    if (sig === M.sig) return;
    M.sig = sig;
    put(box, viewerNode(a, open, only && !M.open[a.pid] && !(made.rest.length + made.refs.length + made.also.length)));
  } else {
    const sig = "g:" + JSON.stringify([made.items.map(i => [i.key, i.mark]), made.also.length, made.refs.length, made.rest.map(i => i.key), M.filter, M.all[a.pid]]);
    if (sig === M.sig) return;
    const at = box.firstChild && M.sig.startsWith("g:") ? box.firstChild.scrollTop : 0;
    M.sig = sig; M.pv.url = "";
    const node = galleryNode(a, made);
    put(box, node);
    node.scrollTop = at;
  }
  syncPreview();
}

// ---- the divider between the terminal and what it made
function applySplit(f) {
  const frac = Math.min(0.72, Math.max(0.28, f || +keep("vibe-split") || 0.5));
  $("focus").style.setProperty("--made", frac.toFixed(3));
  return frac;
}
applySplit();
$("splitter").addEventListener("pointerdown", e => {
  const bar = e.currentTarget, focus = $("focus"), rail = focus.querySelector(".rail").offsetWidth;
  let frac = applySplit();                 // where it is now: a click without a drag changes nothing
  bar.setPointerCapture(e.pointerId);
  M.dragging = true; focus.classList.add("dragging"); syncPreview();
  const move = ev => { const r = focus.getBoundingClientRect(); frac = applySplit((r.right - ev.clientX) / (r.width - rail)); };
  const up = () => {
    bar.removeEventListener("pointermove", move); bar.removeEventListener("pointerup", up); bar.removeEventListener("pointercancel", up);
    M.dragging = false; focus.classList.remove("dragging"); keep("vibe-split", String(frac));
    if (T) T.fit();
    syncPreview();
  };
  bar.addEventListener("pointermove", move); bar.addEventListener("pointerup", up); bar.addEventListener("pointercancel", up);
});
$("splitter").addEventListener("dblclick", () => { keep("vibe-split", "0.5"); applySplit(0.5); if (T) T.fit(); });

// ---------------------------------------------------------------- file preview sheet
let SHEET = null;
function closeSheet() {
  if (!SHEET) return;
  SHEET = null;
  $("sheet").hidden = true;
  $("sheet").replaceChildren();
  S.ipaneSig = "";
  if (S.view === "focus") renderInspector();
}
function openSheet(f) {
  SHEET = {path: f.path, key: f.path + ":" + f.stamp};
  const body = el("div", {class: "sheet-body"});
  const dead = f.kind === "gone" || f.kind === "secret";
  put($("sheet"), el("div", {class: "sheet-bar"},
    el("div", {class: "pname"}, el("b", {text: f.name}), el("span", {text: f.dir || "top folder"})),
    el("button", {class: "btn quiet", text: "Open", disabled: dead, onclick: () => act("open", {path: f.path})}),
    el("button", {class: "btn quiet", text: "Show in Finder", disabled: dead, onclick: () => act("reveal", {path: f.path})}),
    el("button", {class: "btn quiet", text: "Close", title: "Close (Esc)", onclick: closeSheet})), body);
  $("sheet").hidden = false;
  S.ipaneSig = "";
  renderInspector();
  preview(f, body);
}
async function preview(f, body) {
  const note = text => put(body, el("p", {class: "muted", text}));
  if (f.kind === "gone") return note("This file has been deleted or moved since the agent wrote it.");
  if (f.kind === "secret") return note("Not shown here: by its name, this file may hold passwords or keys.");
  const url = fileUrl(f.path) + "?v=" + f.stamp;
  if (f.kind === "image") return put(body, el("img", {src: url, alt: f.name}));
  if (f.kind === "page" || f.kind === "pdf") {
    body.className = "sheet-body flush";
    return put(body, el("iframe", {src: url, title: f.name, sandbox: f.kind === "page" ? "allow-scripts allow-popups" : null}));
  }
  if (f.kind === "other" || f.size > 3000000)
    return note(f.kind === "other" ? "No preview for this kind of file. Use Open to see it in its own app." : "Too large to preview here. Use Open to see it in its own app.");
  try {
    const text = await (await fetch(url)).text();
    if (!SHEET || SHEET.path !== f.path) return;      // another file was picked meanwhile
    if (f.kind === "markdown") { const box = el("article", {class: "md"}); box.innerHTML = markdown(text); return put(body, box); }
    if (f.kind === "table") {
      const rows = csv(text, f.name.toLowerCase().endsWith(".tsv") ? "\t" : ",");
      if (rows.length) {
        const more = rows.length > 201 ? el("p", {class: "muted", text: "Showing the first 200 rows."}) : null;
        return put(body, el("div", {class: "tablewrap"}, el("table", {class: "data"},
          el("thead", {}, el("tr", {}, rows[0].map(c => el("th", {text: c})))),
          el("tbody", {}, rows.slice(1, 201).map(r => el("tr", {}, r.map(c => el("td", {text: c}))))))), more);
      }
    }
    put(body, el("pre", {class: "raw", text: text.length > 200000 ? text.slice(0, 200000) + "\n… (cut here; use Open to see the rest)" : text}));
  } catch (e) { note("Couldn't load a preview of this file."); }
}

// ---------------------------------------------------------------- selecting
function select(pid, byHand) {
  if (pid === S.sel) return;
  S.sel = pid; S.detail = null; S.detailRev = ""; S.bodySig = ""; S.more = {};
  closeTerm(); closeSheet(); closeMenu();
  const a = current();
  if (a) { renderRail(); renderTop(); renderStage(a); renderInspector(); loadDetail(a); }
}
function nextUp() {
  const a = S.agents.find(x => needOf(x) === "decide" && x.pid !== S.sel) || S.agents.find(x => needOf(x) === "look" && x.pid !== S.sel);
  if (!a) return toast("Nobody else is waiting on you.");
  if (S.view !== "focus") setView("focus");
  select(a.pid, true);
}

async function loadDetail(a) {
  const rev = a.rev;
  S.detailAt = Date.now();
  try {
    const d = await api("/api/agent/" + a.pid + "?turns=" + CONV.far + (wantsSteps() ? "&detail=1" : ""));
    if (S.sel !== a.pid) return;
    S.detail = d; S.detailRev = rev;
    if (S.view === "focus") { renderStage(current() || a); renderInspector(); }
    if ($("conv").open) drawConvPreview();
  } catch (e) { /* the next tick retries */ }
}

function renderBlank() {
  closeTerm();
  ST = null; I = null; NOW = null; TALK = null; S.bodySig = "";
  $("inspector").replaceChildren();
  put($("stage"), el("div", {class: "blank"}, el("strong", {text: "No agents running"}),
    "Start one here, reopen a past conversation from History, or run claude in a terminal and it will appear.",
    el("div", {}, el("button", {class: "btn primary", text: "New agent", onclick: () => openNew()}))));
}

// ---------------------------------------------------------------- the wall: every agent at a glance
// One small card per agent, the ones that need you first: its name, its state and for how long, what it is
// doing now, the end of its last reply in whole sentences, and a picture of the page it is working on when
// there is one (a picture the manager already took, or one the app takes itself: never a model run).
// Who needs you first. One small function, so the meaning of "needs you" can be changed in one place
// (it reads the server's one answer through needOf()).
function wallRank(a) {
  const n = needOf(a), needs = a.signin || a.asking || a.ask || n === "decide" ? "decision" : n === "look" ? "finished" : n === "working" ? "working" : "idle";
  const rank = {decision: 0, finished: 1, working: 2, idle: 3}[needs];
  return [rank == null ? 3 : rank, needs === "working" ? live(a.age) : -live(a.age)];
}
const wallOrderOf = list => list.slice().sort((x, y) => { const p = wallRank(x), q = wallRank(y); return p[0] - q[0] || p[1] - q[1]; });
const onWall = a => !(a.manager || a.test);         // the manager's own sessions and test runs sit behind "Show hidden"
// The end of what it said, in whole sentences: never cut mid-word or mid-sentence if a sentence fits.
function wholeLines(text, max) {
  const t = plain(text);
  if (t.length <= max) return t;
  const sentences = t.split(/(?<=[.!?])\s+(?=[A-Z0-9“"(])/);        // a full stop inside a web address or "e.g." is not the end of a sentence
  let out = "";
  for (const x of sentences) { if ((out + " " + x).length > max) break; out = out ? out + " " + x : x; }
  if (out.length >= max * 0.45) return out;
  const cut = t.slice(0, max);
  return cut.slice(0, Math.max(cut.lastIndexOf(" "), max * 0.6)).replace(/[\s,;:–—-]+$/, "") + "…";
}
const tiles = new Map();
let wallOrder = "", wallAll = false;
function wallThumb(t, a) {
  const l = a.look, key = l ? [l.kind, l.url || l.path, l.stamp || "", l.shot || ""].join("|") : "";
  if (key === t.lookKey) return;
  t.lookKey = key;
  t.thumb.replaceChildren();
  t.thumb.hidden = true;
  t.thumb.classList.remove("loading");
  if (!l) return;
  const show = src => { if (t.lookKey !== key) return; t.thumb.classList.remove("loading"); t.thumb.replaceChildren(el("img", {src, alt: "Picture of " + (l.title || "what it is working on")})); t.thumb.hidden = false; };
  const none = () => { if (t.lookKey !== key) return; t.thumb.replaceChildren(); t.thumb.hidden = true; };      // no picture: no box
  t.thumb.title = l.url || l.path || "";
  // The box appears only once there is a picture in it: a page that can't be pictured leaves no empty space.
  if (l.shot) {
    if (!SHOT_URLS.has(l.shot)) SHOT_URLS.set(l.shot, fetch("/api/shot?name=" + encodeURIComponent(l.shot), {headers: {"X-Vibe-Token": TOKEN}})
      .then(r => r.ok ? r.blob() : null).then(b => b ? URL.createObjectURL(b) : "").catch(() => ""));
    return SHOT_URLS.get(l.shot).then(u => u ? show(u) : none());
  }
  if (l.kind === "image") return show(fileUrl(l.path) + "?v=" + l.stamp);
  if (!APP) return none();          // pages are pictured by the desktop app only
  thumbOf(l.kind === "web" ? l.url : location.origin + fileUrl(l.path) + "?v=" + l.stamp).then(d => d ? show(d) : none());
}
function renderWall(fresh) {
  const wall = $("wall");
  const all = wallOrderOf(S.agents), shown = all.filter(a => wallAll || onWall(a)), hid = all.length - all.filter(onWall).length;
  if (!all.length) { wallOrder = ""; return put(wall, el("div", {class: "blank wall-empty"}, el("strong", {text: "No agents running"}), "Every agent shows here at a glance, the ones that need you first.")); }
  const seen = new Set();
  for (const a of all) {
    seen.add(a.pid);
    let t = tiles.get(a.pid);
    if (!t) {
      t = {dot: el("span", {class: "dot"}), title: el("b"), state: el("span", {class: "wstate"}), pill: el("span", {class: "pill"}),
           now: el("div", {class: "wnow"}), said: el("p", {class: "wsaid"}), thumb: el("div", {class: "wthumb", hidden: true}), lookKey: null,
           tag: el("span", {class: "chip"})};
      t.input = el("input", {class: "quickbox", placeholder: "Reply…", onclick: e => e.stopPropagation(), onkeydown: e => {
        e.stopPropagation();
        if (e.key === "Enter" && t.input.value.trim()) act("send", {pid: a.pid, text: t.input.value.trim()}).then(r => { if (r) t.input.value = ""; });
      }});
      const open = () => { select(a.pid, true); setView("focus"); };
      t.root = el("div", {class: "tile", tabindex: "0", role: "button", onclick: open, onkeydown: e => { if (e.key === "Enter" && e.target === t.root) open(); }},
        el("div", {class: "tile-head"}, t.dot, t.title, t.pill), el("div", {class: "wmeta"}, t.state, t.tag), t.thumb, t.now, t.said, t.input);
      tiles.set(a.pid, t);
    }
    const [rank] = wallRank(a), waitingish = rank <= 1 || a.group === "waiting";
    t.root.className = "tile " + (rank === 0 ? "decision" : rank === 1 ? "waiting" : rank === 2 ? "working" : "idle");
    t.dot.className = "dot " + (rank === 2 ? "working" : rank === 3 ? "idle" : "waiting");
    t.title.textContent = a.title;
    t.title.title = a.title;
    t.pill.textContent = brief(live(a.age));
    const how = stateWords(a);
    t.pill.title = how + " for " + forWords(live(a.age));
    t.state.textContent = how + " · " + forWords(live(a.age)) + (a.where && !a.tmux ? " · in " + a.where : "");
    const f = a.fresh;
    t.tag.hidden = !(f && (f.state === "asked" || f.state === "started"));
    t.tag.textContent = f && f.state === "started" ? "Handed off" : "Writing handoff note";
    t.now.hidden = !(a.group === "working" && a.now);
    t.now.textContent = a.now ? (a.quiet >= 600 ? `Quiet ${ago(a.quiet * 1000)} · ` : "") + a.now : "";
    const said = wholeLines(a.snippet, a.look ? 170 : 260);
    t.said.hidden = !said;
    t.said.textContent = said;
    t.root.classList.toggle("bare", !said && t.now.hidden);
    wallThumb(t, a);
    t.input.hidden = !(a.type && waitingish && a.group === "waiting");
    t.input.placeholder = `Reply to ${a.title}…`;
  }
  for (const [pid, t] of tiles) if (!seen.has(pid)) { t.root.remove(); tiles.delete(pid); }
  const order = shown.map(a => a.pid).join(",") + "|" + hid + "|" + wallAll;
  if (order !== wallOrder || fresh) {
    wallOrder = order;
    put(wall, shown.map(a => tiles.get(a.pid).root),
      hid ? el("div", {class: "wall-more"}, el("button", {class: "linkish", type: "button",
        text: wallAll ? "Hide the manager's sessions and test runs" : `Show ${many(hid, "hidden agent")} (the manager's own sessions and test runs)`,
        onclick: () => { wallAll = !wallAll; renderWall(true); }})) : null);
  }
}

// ---------------------------------------------------------------- history: find and reopen any past conversation
let H = null, historyTimer;
function openHistory() {
  if (!H) {
    H = {input: el("input", {class: "history-search", placeholder: "Search by anything you remember: a title, a ticket, words you typed", spellcheck: "false",
                             oninput: () => { clearTimeout(historyTimer); historyTimer = setTimeout(loadHistory, 160); }}),
         lede: el("p", {class: "lede"}), list: el("div", {class: "past-list"})};
    put($("history"), el("div", {class: "history-in"}, el("h2", {text: "Every conversation, one search away"}), H.lede, H.input, H.list));
  }
  H.input.focus();
  loadHistory();
}
function pastRow(p) {
  return el("div", {class: "past" + (p.hidden ? " hidden-run" : "")},
    el("div", {class: "t", text: p.title, title: p.title}),
    el("div", {class: "s"}, p.live ? el("span", {class: "chip good", text: "Open now"}) : null,
      p.hidden ? el("span", {class: "chip", text: p.hidden === "test" ? "Test run" : "Helper"}) : null,
      p.plan ? el("span", {class: "plan", text: p.plan}) : null,
      [p.place, "started in " + p.via, sinceWords(Date.now() - p.last * 1000), p.big ? "very long" : ""].filter(Boolean).join(" · ")),
    el("div", {class: "q", text: p.last_prompt && p.last_prompt !== p.first ? "Last asked: " + plain(p.last_prompt) : p.first ? "Started with: " + plain(p.first) : ""}),
    el("div", {class: "c", text: p.cost ? money(p.cost) : ""}),
    el("div", {class: "b"}, p.live
      ? el("button", {class: "btn quiet", text: "Go to it", onclick: () => { select(p.live, true); setView("focus"); }})
      : el("button", {class: "btn primary", text: "Reopen", disabled: !p.there, title: p.there ? "" : "The folder it ran in is gone", onclick: () => resume(p)})));
}
async function loadHistory() {
  let data;
  try { data = await api("/api/history?q=" + encodeURIComponent(H.input.value.trim())); } catch (e) { return; }
  H.lede.textContent = data.total ? `${data.total} conversations are kept on this Mac. Find one and reopen it here with everything it knew.`
                                  : "Still reading your past conversations. This takes a few seconds the first time.";
  const hidden = data.hidden || [], nHidden = data.n_hidden || 0;
  // Test runs and the app's own helper sessions are not his conversations: one quiet link at the end shows them.
  const more = nHidden ? el("div", {class: "past-more"}, el("button", {class: "linkish", type: "button",
      text: H.showHidden ? "Hide test runs and helper sessions" : `Show ${many(nHidden, "hidden test run")}` + (hidden.some(p => p.hidden === "helper") ? " and helper sessions" : ""),
      onclick: () => { H.showHidden = !H.showHidden; loadHistory(); }}),
    H.showHidden && nHidden > hidden.length ? el("span", {class: "muted", text: ` Showing the newest ${hidden.length}.`}) : null) : null;
  if (!data.shown.length && !(H.showHidden && hidden.length)) return put(H.list, el("div", {class: "empty"}, el("strong", {text: data.total ? "Nothing matches" : "One moment"}),
    data.total ? (nHidden ? "Only test runs match those words." : "Try fewer or different words.") : ""), more);
  put(H.list, data.shown.map(pastRow), more, H.showHidden ? hidden.map(pastRow) : null);
}
function resume(p) {
  act("resume", {sid: p.sid}).then(r => {
    if (!r) return;
    if (r.pid) { select(r.pid, true); return setView("focus"); }
    S.pending = {sid: p.sid};
    setView("focus");
  });
}

// ---------------------------------------------------------------- command palette
let PAL = {items: [], at: 0, past: [], folders: null, timer: 0, q: ""};
function paletteItems(q) {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean), hit = s => words.every(w => s.toLowerCase().includes(w));
  const out = [], a = current();
  const agents = S.agents.filter(x => hit(x.title + " " + x.place));
  if (agents.length) out.push({sect: "Agents"}, ...agents.map(x => ({title: x.title, sub: (x.group === "waiting" ? "Needs you · " : "Working · ") + brief(live(x.age)) + " · " + x.place,
    hint: "Go to", run: () => { select(x.pid, true); setView("focus"); }})));
  const actions = [
    ["Ticket build", "Start an agent on a Jira ticket", () => openNew("", "ticket")],
    ["Design mockup", "Start a design, shown in your preview", () => openNew("", "mockup")],
    ["Ready for review", "Ready check, PR, CI and pod for a finished change", () => openNew("", "review")],
    ["Blank agent", "Just a name and a folder", () => openNew("", "blank")],
    ["Catch me up", "What finished, who is asking, where the PRs stand", () => openBrief(S.awayFrom || Date.now() - 4 * 3600000, false)],
    ["Next agent that needs me", "The one that has waited longest", nextUp],
    ["Answer questions from the keyboard", "Manager tab: ↑ ↓ or j k move between questions, 1 2 3 pick an answer, Enter sends, Esc leaves", () => { setView("desk"); requestAnimationFrame(() => { const q = deskQs()[0]; if (q) kbMark(q); }); }, "keys keyboard shortcuts answer questions arrows manager"],
    ["Show the Wall", "Every agent's screen at once", () => setView("wall")],
    ["Show Focus", "One agent at a time", () => setView("focus")],
    ["Search History", "Find and reopen a past conversation", () => setView("history")],
    ["Customize the conversation", "What it shows of the agent's work, how it looks, how it behaves", openConv, "customize conversation view steps events style"],
    ["Manager", "One thread: what it handled for you, and what needs you, with answers ready", () => setView("desk"), "manager thread desk decisions waiting inbox"],
    ["Standing orders", "The rules the manager follows when it suggests or sends an answer", openOrders, "standing orders rules manager"],
    ["Settings", "Sending, quick replies, alerts, and how everything looks", openPrefs, "settings preferences options customize alerts quick replies"],
    ["Is everything working?", "Accounts signed in, phone alerts, daily checks, disk space", () => openPrefs("health"), "health status working broken check signed in disk phone"],
    ["Appearance", "Text size, terminal font, light or dark", openLook, "appearance text size font theme dark light look"],
    [S.inspector ? "Hide what it made" : "Show what it made", "The gallery beside the terminal", toggleInspector],
    [S.follow ? "Stop following my Ghostty tab" : "Follow my Ghostty tab", "Show the agent whose terminal tab you switch to", () => { S.follow = !S.follow; keep("vibe-follow", S.follow ? "1" : "0"); toast(S.follow ? "Following your Ghostty tab." : "No longer following."); }],
  ];
  if (a) {
    if (a.tmux && a.group === "working") actions.push([`Interrupt “${a.title}”`, "Stop what it is doing", () => act("stop", {pid: a.pid}), "interrupt stop"]);
    if (a.type) actions.push([`Run the ready check on “${a.title}”`, "Before opening a PR", runReady, "run ready check pr"]);
    if (a.movable && a.group === "waiting") actions.push([`Move “${a.title}” into this app`, "So you can see and type in its terminal", () => moveHere(a), "move into this app"]);
    if (a.where !== "VS Code") actions.push([`Close “${a.title}”`, "The conversation is kept in History", () => endAgent(a), "close end quit"]);
  }
  const acts = actions.filter(x => hit(x[3] || x[0] + " " + x[1]));
  if (acts.length) out.push({sect: "Actions"}, ...acts.map(x => ({title: x[0], sub: x[1], run: x[2]})));
  if (words.length && PAL.folders) {
    const fs = PAL.folders.filter(f => hit(f.name)).slice(0, 5);
    if (fs.length) out.push({sect: "Start an agent in"}, ...fs.map(f => ({title: f.name, sub: f.note || "folder", hint: "New agent", run: () => openNew(f.path)})));
  }
  if (PAL.past.length) out.push({sect: "Past conversations"}, ...PAL.past.map(p => ({title: p.title, sub: [p.place, sinceWords(Date.now() - p.last * 1000), p.cost ? money(p.cost) : ""].filter(Boolean).join(" · "),
    hint: p.live ? "Go to" : "Reopen", run: () => p.live ? (select(p.live, true), setView("focus")) : resume(p)})));
  return out;
}
function drawPalette(byKey) {
  const q = $("palette-input").value;
  PAL.items = paletteItems(q);
  const runnable = PAL.items.filter(i => !i.sect);
  PAL.at = Math.max(0, Math.min(PAL.at, runnable.length - 1));
  let n = -1;
  put($("palette-list"), ...(PAL.items.length ? PAL.items.map(i => {
    if (i.sect) return el("div", {class: "sect", text: i.sect});
    n++;
    const mine = n;
    return el("button", {class: "opt", role: "option", "aria-selected": mine === PAL.at, onmousemove: () => { if (PAL.at !== mine) { PAL.at = mine; drawPalette(); } },
      onclick: () => runPalette(mine)}, el("b", {text: i.title}), el("span", {text: i.sub || ""}), i.hint ? el("em", {text: i.hint}) : null);
  }) : [el("div", {class: "empty"}, el("strong", {text: "Nothing matches"}), "Try an agent's name, a folder, or words from a past conversation.")]));
  const on = $("palette-list").querySelector('[aria-selected="true"]');
  if (on && byKey) on.scrollIntoView({block: "nearest"});
}
function runPalette(i) {
  const item = PAL.items.filter(x => !x.sect)[i];
  if (!item) return;
  $("palette").close();
  item.run();
}
function openPalette() {
  if ($("palette").open) return $("palette").close();
  closeMenu();
  $("palette-input").value = ""; PAL.at = 0; PAL.past = [];
  $("palette").showModal();
  drawPalette();
  if (!PAL.folders) api("/api/folders").then(f => { PAL.folders = f; }, () => {});
  searchPast();
}
function searchPast() {
  const q = $("palette-input").value.trim();
  api("/api/history?q=" + encodeURIComponent(q)).then(d => {
    if ($("palette-input").value.trim() !== q) return;
    PAL.past = d.shown.filter(p => !p.live || q).slice(0, q ? 7 : 4);
    drawPalette();
  }, () => {});
}
$("palette-open").addEventListener("click", openPalette);
$("palette-input").addEventListener("input", () => { PAL.at = 0; drawPalette(); clearTimeout(PAL.timer); PAL.timer = setTimeout(searchPast, 140); });
$("palette-input").addEventListener("keydown", e => {
  const n = PAL.items.filter(x => !x.sect).length;
  if (e.key === "ArrowDown") { e.preventDefault(); PAL.at = (PAL.at + 1) % Math.max(1, n); drawPalette(true); }
  else if (e.key === "ArrowUp") { e.preventDefault(); PAL.at = (PAL.at - 1 + n) % Math.max(1, n); drawPalette(true); }
  else if (e.key === "Enter") { e.preventDefault(); runPalette(PAL.at); }
});
$("palette").addEventListener("click", e => { if (e.target === $("palette")) $("palette").close(); });

// ---------------------------------------------------------------- starting an agent
// The recurring jobs, each one form away, plus a blank agent. The wording each starter gives the
// agent lives in the server (dashboard.py, starter()).
const STARTS = [
  {id: "ticket", name: "Ticket build", blurb: "A Jira ticket, in its own copy of the repo", go: "Start the build",
   fields: [{k: "ticket", label: "Jira ticket", ph: "ABC-123"},
            {k: "side", label: "Where the work is", options: [["", "Let it work that out from the ticket"], ["frontend", "Front end"], ["backend", "Back end"]]},
            {k: "note", label: "Anything to add (optional)", area: true, ph: "Scope, links, what to leave alone…"}]},
  {id: "mockup", name: "Design mockup", blurb: "One screen, shown in your preview when ready", go: "Start the design",
   fields: [{k: "what", label: "What should it design?", area: true, ph: "The page, who it is for, and anything it must show"}]},
  {id: "review", name: "Ready for review", blurb: "Ready check, PR, CI and pod for a finished change", go: "Get it ready",
   fields: [{k: "pid", label: "Which agent's change?", agents: true}]},
  {id: "blank", name: "Blank agent", blurb: "Just a name and a folder", go: "Start agent", fields: []},
];
let folders = [], folderPick = "", startId = STARTS.some(x => x.id === keep("vibe-start")) ? keep("vibe-start") : "ticket";
function drawFolders() {
  const q = $("new-filter").value.trim().toLowerCase();
  const shown = folders.filter(f => !q || f.name.toLowerCase().includes(q)).slice(0, 60);
  if (!shown.some(f => f.path === folderPick)) folderPick = shown.length ? shown[0].path : "";
  put($("new-folders"), ...shown.map(f => el("button", {type: "button", class: "folder", role: "option", "aria-selected": f.path === folderPick,
    onclick: () => { folderPick = f.path; drawFolders(); }}, el("span", {text: f.name}), f.note ? el("small", {text: f.note}) : null)));
}
function drawStart() {
  const st = STARTS.find(x => x.id === startId);
  put($("start-list"), ...STARTS.map(x => el("button", {type: "button", class: "start", "aria-pressed": x.id === startId,
    onclick: () => { startId = x.id; keep("vibe-start", x.id); drawStart(); }}, el("b", {text: x.name}), el("span", {text: x.blurb}))));
  $("start-title").textContent = st.name;
  $("start-error").textContent = "";
  $("blank-fields").hidden = st.id !== "blank";
  // Every starter that begins a new agent lets you choose its folder; "Ready for review" goes to an agent that already has one.
  $("folder-fields").hidden = st.id === "review";
  $("folder-fields").classList.toggle("short", st.id !== "blank");
  drawAccountPick(st);
  $("new-start").textContent = st.go;
  const typable = S.agents.filter(a => a.type);
  put($("start-fields"), ...st.fields.flatMap(f => {
    const id = "sf-" + f.k;
    const control = f.agents ? el("select", {id}, typable.length ? typable.map(a => el("option", {value: a.pid, selected: a.pid === S.sel, text: a.title + " · " + a.place}))
                                                                     : el("option", {value: "", text: "No agent here can take it yet"}))
      : f.options ? el("select", {id}, f.options.map(([v, text]) => el("option", {value: v, text})))
      : f.area ? el("textarea", {id, rows: "4", placeholder: f.ph || "", onkeydown: e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); $("new-form").requestSubmit(); } }})
      : el("input", {id, placeholder: f.ph || "", autocomplete: "off"});
    if (f.area) control.addEventListener("paste", e => { const got = filesIn(e); if (got.length) { e.preventDefault(); addFiles("start", got, drawStartAtts); } });
    return [el("label", {for: id, text: f.label}), control];
  }), ...(st.fields.some(f => f.area) ? [el("div", {class: "start-att"},
    el("button", {type: "button", class: "btn quiet clip", title: "Attach pictures or files. You can also paste a screenshot into the box above.", onclick: () => $("start-pick").click()}, clipIcon(), "Attach"),
    el("div", {id: "start-atts", class: "atts"}))] : []));
  drawStartAtts();
  const first = $("start-fields").querySelector("input, textarea, select") || $("new-task");
  requestAnimationFrame(() => first.focus());
}
// Which plan a new agent runs on: shown only when there is more than one account.
function drawAccountPick(st) {
  const accs = (S.accounts || []).filter(x => x.installed);
  $("code-fields").hidden = st.id === "review";
  $("account-fields").hidden = st.id === "review" || accs.length < 2;
  if ($("account-fields").hidden) return;
  const want = accs.some(x => x.id === $("new-account").value) ? $("new-account").value : accs.some(x => x.id === keep("vibe-account")) ? keep("vibe-account") : "default";
  put($("new-account"), accs.map(x => el("option", {value: x.id, selected: x.id === want,
    text: x.name + (x.engine !== "claude" ? " · " + x.label : "") + (x.signin && !x.signin.in ? " (not signed in yet)" : "") + (S.spend && S.spend.least === x.id ? " · least used right now" : "")})));
  const least = accs.find(x => S.spend && S.spend.least === x.id);
  let hint = document.getElementById("account-least");
  if (!hint) { hint = el("small", {id: "account-least", class: "acct-least"}); $("new-account").after(hint); }
  hint.textContent = least ? `${least.name} is the least used right now (fewest tokens in the last 5 hours).` : "";
  hint.hidden = !least;
}
const accountPick = () => $("account-fields").hidden ? "" : $("new-account").value;
$("new-account").addEventListener("change", e => keep("vibe-account", e.target.value));
function drawStartAtts() {
  const box = $("start-atts");
  if (box) put(box, ...attChips("start", drawStartAtts));
}
$("start-pick").addEventListener("change", e => { addFiles("start", [...e.target.files], drawStartAtts); e.target.value = ""; });
async function openNew(folder, starter) {
  if ($("new-dialog").open) return;
  ATT.start = [];
  if (folder) startId = "blank"; else if (starter) startId = starter;
  $("new-task").value = ""; $("new-filter").value = "";
  $("new-code").checked = Boolean(S.codeMode);
  $("new-dialog").showModal();
  drawStart();
  try {
    folders = PAL.folders = await api("/api/folders");
    folderPick = folder && folders.some(f => f.path === folder) ? folder : folders.length ? folders[0].path : "";
    drawFolders();
    const on = $("new-folders").querySelector('[aria-selected="true"]');
    if (on) on.scrollIntoView({block: "nearest"});
  } catch (e) { $("start-error").textContent = e.message; }
}
$("new").addEventListener("click", () => openNew());
$("new-cancel").addEventListener("click", () => $("new-dialog").close());
$("new-filter").addEventListener("input", drawFolders);
$("new-filter").addEventListener("keydown", e => {        // up and down move the choice without leaving the box
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  e.preventDefault();
  const q = $("new-filter").value.trim().toLowerCase();
  const shown = folders.filter(f => !q || f.name.toLowerCase().includes(q)).slice(0, 60);
  if (!shown.length) return;
  const at = shown.findIndex(f => f.path === folderPick);
  folderPick = shown[Math.min(shown.length - 1, Math.max(0, at + (e.key === "ArrowDown" ? 1 : -1)))].path;
  drawFolders();
  const on = $("new-folders").querySelector('[aria-selected="true"]');
  if (on) on.scrollIntoView({block: "nearest"});
});
$("new-dialog").addEventListener("click", e => { if (e.target === $("new-dialog")) $("new-dialog").close(); });
let starting = false;
$("new-form").addEventListener("submit", async e => {
  e.preventDefault();
  if (starting) return;                    // a second Enter or click while the first is still going would start two
  const st = STARTS.find(x => x.id === startId), fail = text => { $("start-error").textContent = text; };
  const busy = on => { starting = on; $("new-start").disabled = on; $("new-start").textContent = on ? "Starting…" : st.go; };
  if (st.id === "blank" && !$("new-task").value.trim()) return $("new-task").focus();
  if (st.id === "review" && !+$("sf-pid").value) return fail("Move an agent into this app first, then it can be asked.");
  fail(""); busy(true);
  try {
    if (st.id === "blank") {
      const task = $("new-task").value.trim();
      if (!task) return $("new-task").focus();
      const r = await api("/api/new", {task, folder: folderPick, account: accountPick(), code: $("new-code").checked});
      S.pending = {title: task};
      toast(r.ok);
    } else if (st.id === "review") {
      const pid = +$("sf-pid").value;
      if (!pid) return fail("Move an agent into this app first, then it can be asked.");
      const r = await api("/api/starter", {id: "review", pid});
      toast(r.ok);
      select(pid, true);
    } else {
      const fields = {};
      for (const f of st.fields) fields[f.k] = $("sf-" + f.k).value;
      const r = await api("/api/starter", {id: st.id, fields, folder: folderPick, files: attOf("start").map(x => x.path), account: accountPick(), code: $("new-code").checked});
      ATT.start = [];
      S.pending = {title: r.title};
      toast(r.ok);
    }
  } catch (err) { return fail(err.message); }
  finally { busy(false); }
  $("new-dialog").close();
  setView("focus");
  clearTimeout(timer); tick();
});

// ---------------------------------------------------------------- catching up
// What happened while you were not looking: who finished (and what they said), who is asking,
// who is still going, and where the pull requests stand. It opens by itself when you come back
// after ten minutes or more and something did happen; the big number in the rail opens it any time.
async function openBrief(since, auto) {
  if (document.querySelector("dialog[open]")) return;
  let data;
  try { data = await api("/api/brief?since=" + (since / 1000).toFixed(0)); } catch (e) { return; }
  const done = data.agents.filter(a => a.finished && !a.asking).sort((x, y) => x.age - y.age), asking = data.agents.filter(a => a.asking);
  const going = data.agents.filter(a => a.group === "working" && !a.asking), prs = data.agents.filter(a => a.pr && a.pr !== "no PR yet");
  if (auto && !done.length && !asking.length) return;      // nothing happened that needs you: stay out of the way
  const go = (a, key) => () => { $("brief").close(); select(a.pid, true); setView("focus"); if (key) openItem(key); };
  const facts = a => [a.made_n ? el("span", {class: "chip good", text: a.made_n === 1 ? "made 1 new thing" : `made ${a.made_n} new things`}) : null,
    a.queue ? el("span", {class: "chip", text: a.queue + " lined up"}) : null];
  const made = a => a.made.length ? el("div", {class: "bmade"}, a.made.map(m => el("button", {class: "linkish", text: m.title, title: "Open it", onclick: e => { e.stopPropagation(); go(a, m.key)(); }}))) : null;
  const sect = (title, rows) => rows.length ? [el("div", {class: "kicker", text: `${title} · ${rows.length}`}), rows] : [];
  const row = (a, when, text) => el("div", {class: "brow", role: "button", tabindex: "0", onclick: go(a), onkeydown: e => { if (e.key === "Enter") go(a)(); }},
    el("div", {class: "bh"}, el("b", {text: a.title}), el("span", {text: when}), facts(a)), text ? el("p", {text}) : null, made(a));
  const away = Date.now() - since;
  put($("brief"), el("div", {class: "brief-in"},
    el("h2", {text: auto ? "While you were away" : "Catch-up"}),
    el("p", {class: "muted", text: `The last ${ago(away).replace("just now", "few moments")}.` + (!done.length && !asking.length ? " Nobody finished or asked for you in that time." : "")}),
    sect("Asking you a question", asking.map(a => row(a, "waiting " + forWords(a.age), ""))),
    sect("Finished and waiting on you", done.map(a => row(a, "finished " + sinceWords(a.age), plain(a.reply).slice(0, 260)))),
    sect("Still working", going.map(a => row(a, "for " + forWords(a.age), a.now))),
    sect("Pull requests", prs.map(a => el("div", {class: "brow flat"}, el("div", {class: "bh"}, el("b", {text: a.title}),
      a.pr_url ? el("a", {class: "chip " + (/failing|changes requested/.test(a.pr) ? "bad" : /approved|merged|passing/.test(a.pr) ? "good" : "warn"), href: a.pr_url, target: "_blank", rel: "noopener noreferrer", text: cap(a.pr) + " ↗"})
               : el("span", {class: "chip", text: cap(a.pr)}),
      a.ready === "ready" ? el("span", {class: "chip good", text: "Ready check passed"}) : a.ready === "notready" ? el("span", {class: "chip bad", text: "Ready check failed"}) : null)))),
    el("div", {class: "modal-actions"}, el("button", {class: "btn primary", text: "Done", autofocus: true, onclick: () => $("brief").close()}))));
  $("brief").showModal();
}
$("brief").addEventListener("click", e => { if (e.target === $("brief")) $("brief").close(); });
$("hero").addEventListener("click", () => openBrief(S.awayFrom || Date.now() - 4 * 3600000, false));

// ---------------------------------------------------------------- keys
// ⌘K palette, ⌘J next agent that needs you, ⌘1/2/3 views, ⌘I details. These work even while typing in a terminal.
function ownsKey(e) {
  if (!(e.metaKey || e.ctrlKey) || e.altKey) return false;
  const k = e.key.toLowerCase();
  return e.metaKey && (k === "k" || k === "j" || k === "i" || k === "1" || k === "2" || k === "3");
}
function command(name, arg) {
  if (name === "palette") openPalette();
  else if (name === "next") nextUp();
  else if (name === "details") toggleInspector();
  else if (name === "new") openNew();
  else if (name === "view") setView(arg);
  else if (name === "preview-state") previewState(arg);
  else if (name === "select") { const a = S.agents.find(x => x.pid === +arg); if (a) { select(a.pid, true); setView("focus"); } }
}
window.vibeCmd = command;
document.addEventListener("keydown", e => {
  if (ownsKey(e)) {
    e.preventDefault(); e.stopPropagation();
    const k = e.key.toLowerCase();
    return k === "k" ? command("palette") : k === "j" ? command("next") : k === "i" ? command("details") : command("view", ["focus", "wall", "history"][+k - 1]);
  }
  if (e.key === "Escape" && !document.querySelector("dialog[open]")) {
    if (menuNode) return closeMenu();
    if (S.view === "focus" && current() && M.open[current().pid] && !document.activeElement.closest(".xterm")) return closeItem();
  }
  if (e.metaKey || e.ctrlKey || e.altKey || document.querySelector("dialog[open]")) return;
  if (document.activeElement.closest(".xterm")) return;       // every other key belongs to the terminal
  const typing = /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName);
  if (typing) { if (e.key === "Escape") document.activeElement.blur(); return; }
  if (deskKey(e)) return;         // the Manager tab: move between its open questions and answer them
  if (/^[1-9]$/.test(e.key) && S.agents[+e.key - 1]) { select(S.agents[+e.key - 1].pid, true); setView("focus"); }
  else if (e.key === "/") { e.preventDefault(); openPalette(); }
  else if (e.key === "n") { e.preventDefault(); openNew(); }
  else if (e.key === "w") setView(S.view === "wall" ? "focus" : "wall");
  else if (e.key === "h") setView("history");
  else if (e.key === "j" || e.key === "k") {
    const i = S.agents.findIndex(a => a.pid === S.sel), next = S.agents[i + (e.key === "j" ? 1 : -1)];
    if (next) select(next.pid, true);
  }
  else if (e.key === "t" && current()) setMode(modeOf(current()) === "terminal" ? "talk" : "terminal", true);
  else if (e.key === "r" && ST && !ST.reply.hidden) { e.preventDefault(); ST.box.focus(); }
}, true);

// ---------------------------------------------------------------- noticing when an agent finishes
function alertYou(a, title, body) {
  toast(title, false, () => { select(a.pid, true); setView("focus"); });
  if (APP && !PEEK && PREF.notify && (!here() || document.hidden)) APP.notify({title, body, pid: a.pid});
}
function notice() {
  for (const a of S.agents) {
    const was = S.groups.get(a.pid), asked = S.asks.get(a.pid);
    S.groups.set(a.pid, a.group);
    S.asks.set(a.pid, a.asking);
    const looking = here() && !document.hidden && S.view === "focus" && a.pid === S.sel;
    // It has gone quiet: still marked as working, but nothing new from it for fifteen minutes.
    if (PREF.alertQuiet && !a.hush && a.notify !== "decisions" && a.group === "working" && a.quiet >= PREF.quietMin * 60) {
      if (!S.quiets.has(a.pid)) { S.quiets.add(a.pid); if (S.booted) alertYou(a, `${a.title} has been quiet for ${ago(a.quiet * 1000)}`, a.now ? "Last seen: " + a.now : "It may be stuck, or running something long."); }
    } else S.quiets.delete(a.pid);
    if (!S.booted || looking || a.hush) continue;
    if (a.asking && !asked) { if (PREF.alertAsk) alertYou(a, `${a.title} is asking you a question`, "It is waiting for your answer before it goes on."); }
    else if (PREF.alertDone && a.notify !== "decisions" && was === "working" && a.group === "waiting" && !a.asking) alertYou(a, `${a.title} is ready for you`, plain(a.snippet).slice(0, 160) || "It has finished and is waiting on you.");
  }
  for (const pid of [...S.groups.keys()]) if (!S.agents.some(a => a.pid === pid)) { S.groups.delete(pid); S.asks.delete(pid); S.quiets.delete(pid); }
  // Coming back after ten minutes or more: say what happened meanwhile.
  if (here() && !document.hidden) {
    const gone = Date.now() - S.seenAt;
    if (PREF.brief && gone > PREF.briefMin * 60000) { S.awayFrom = S.seenAt; openBrief(S.seenAt, true); }
    S.seenAt = Date.now();
    keep("vibe-seen", String(S.seenAt));
  }
}

// ---------------------------------------------------------------- the loop
// Each page keeps one connection open so the server knows it exists. The server
// names the newest page on it; an older page closes itself, so there is one window.
const PAGE = Math.random().toString(36).slice(2) + Date.now().toString(36), OPENED = Date.now();
let retired = false, timer;
function retire() {
  retired = true;
  clearTimeout(timer);
  if (!APP) window.close();      // a browser tab closes itself. In the app the window stays, and the app takes over again by itself.
  put(document.body, el("div", {class: "blank"}, el("strong", {text: "This page has moved"}),
    "A newer Agents window is open. You can close this one."));
}
async function hold() {
  try {
    const r = await fetch("/api/hold?id=" + PAGE + "&at=" + OPENED + "&ws=" + WS, {headers: {"X-Vibe-Token": TOKEN}});
    const reader = r.body.getReader(), dec = new TextDecoder();
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      const newest = dec.decode(value).trim().split("\n").pop();
      if (r.ok && newest && newest !== PAGE) return retire();
    }
  } catch (e) { /* server restarting: try again below */ }
  if (!retired) setTimeout(hold, 3000);
}
document.addEventListener("visibilitychange", () => {     // back in view: refresh now, not on the next slow timer
  if (!document.hidden && !retired) { clearTimeout(timer); tick(); }
});

async function tick() {
  if (retired) return;
  try {
    const mid = S.view === "focus" && ST && ST.box && ST.box.value.trim() && document.activeElement === ST.box ? current() : null;
    const q = [mid ? "typing=" + encodeURIComponent(mid.sid) : "", !PEEK && here() && !document.hidden ? "here=1" : ""].filter(Boolean).join("&");
    const st = await api("/api/state" + (q ? "?" + q : ""));
    S.ideas = st.ideas || []; S.watch = st.watch || {rules: []}; drawIdeasButton();
    S.windows = st.windows || []; S.home = st.home || ""; S.accounts = st.accounts || []; S.engines = st.engines || []; S.managerAccount = st.manager_account || "default";
    const acctSig = JSON.stringify([S.accounts, S.managerAccount]);      // Settings open: keep its Accounts list current (sign-in state), unless he is typing there
    if (acctSig !== S.acctSig) { S.acctSig = acctSig; if ($("prefs").open && !$("prefs").contains(document.activeElement && document.activeElement.matches("input[type=text], input:not([type]), textarea") ? document.activeElement : null)) drawPrefs(); }
    S.cards = st.cards || {}; S.handled = st.handled || []; S.orders = st.orders || "";
    S.thread = st.thread || []; S.thinking = Boolean(st.thinking); S.slack = st.slack; S.hook = Boolean(st.hook); S.phone = st.phone !== false; S.auto = Boolean(st.auto); S.kinds = st.kinds || {}; S.autoKinds = st.auto_kinds || []; S.neverAuto = st.never_auto || []; S.earn = st.earn || [20, 0.9]; S.rules = Boolean(st.rules); S.codeMode = Boolean(st.code_mode); S.score = st.score || null; S.reads = st.reads || null; S.reading = st.reading || []; S.slackin = st.slackin || {}; S.drafts = st.drafts || []; noticeThread(); noticeSpend();
    S.guessScore = st.guess_score || null;
    S.allAgents = st.agents = st.agents.filter(a => !a.left);     // an agent continued in this app from a copy: its old tab (in VS Code) is no longer the one to show
    S.aides = S.allAgents.filter(a => a.helper);                  // the phone helper and test runs: never listed, never counted
    S.needs = st.needs || null; S.projects = st.projects || {};
    st.agents = st.agents.filter(a => !a.helper).filter(inWindow);
    nameWindow();
    S.agents = st.agents; S.fetchedAt = Date.now(); S.spent = st.spent; S.helpers = st.helpers; S.spend = st.spend || null; S.spendCfg = st.spend_cfg || {};
    $("offline").hidden = true;
    if (st.ghostty_blocked && !S.toldGhostty) {
      S.toldGhostty = true;
      toast("Ghostty isn't answering. If macOS is asking whether Agents may control Ghostty, choose Allow to see Ghostty tabs here.", false, () => {});
    }
    notice();
    S.booted = true;
    for (const f of st.failed || []) {
      if (S.failedSeen.has(f.key)) continue;
      S.failedSeen.add(f.key);
      if (S.pending && S.pending.title === f.title) S.pending = null;
      toast(`“${f.title}” stopped before it got going. Its terminal said: ${f.text}`, true, () => {}, true);
      if (APP && !PEEK && (!here() || document.hidden)) APP.notify({title: `${f.title} didn't start`, body: f.text, pid: 0});
    }
    if (S.pending) {      // don't wait for ever for an agent that never appears: a later one with the same name would be picked instead
      if (!S.pending.since) S.pending.since = Date.now();
      else if (Date.now() - S.pending.since > 120000) S.pending = null;
    }
    if (S.pending) {
      const fresh = S.agents.find(a => S.pending.sid ? a.sid === S.pending.sid : a.tmux && a.title === S.pending.title);
      if (fresh) { S.pending = null; select(fresh.pid); }
    }
    const inTab = S.agents.find(a => a.here);
    if (S.follow && inTab && !here() && inTab.pid !== S.lastHere && inTab.pid !== S.sel) select(inTab.pid);
    if (inTab) S.lastHere = inTab.pid;
    if (!current() && S.agents.length) { S.sel = null; select(S.agents[0].pid); }
    renderTop(); renderRail();
    const a = current();
    if (!a) renderBlank();
    else if (S.view === "focus") {
      if (!PEEK && here() && !document.hidden && needOf(a) === "look" && S.seenSent !== a.sid + ":" + a.age) { S.seenSent = a.sid + ":" + a.age; api("/api/seen", {sid: a.sid}).catch(() => {}); }
      renderStage(a);
      renderInspector();
      if (a.rev !== S.detailRev && Date.now() - S.detailAt > 2500) loadDetail(a);
    }
    if (S.view === "wall") renderWall();
    if (S.view === "desk") renderDesk();
    drawDeskCount();
    loadHealth();
  } catch (e) { $("offline").hidden = false; }
  clearTimeout(timer);
  if (!retired) timer = setTimeout(tick, 2000);
}
if (APP) APP.onCommand((name, arg) => command(name, arg));
setView(S.view);
if (params.get("new")) openNew();
tick();
if (!params.get("peek")) hold();     // ?peek=1: look without counting as the open page (used for screenshots)
})();
