// Agents: the desktop app for the vibe agents page.
//
// The page itself is still served by vibe's local server (~/.claude/vibe/dashboard.py,
// started with `vibe serve`). This app is the window around it: its own Dock icon and
// badge, native menus, and it starts the server by itself when it isn't running.
// After changing this file, run ./build.sh to rebuild and reinstall the app.

const { app, BrowserWindow, Menu, Notification, WebContentsView, ipcMain, shell, nativeTheme, screen, session } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const PORT = Number(process.env.VIBE_UI_PORT) || 4777;          // VIBE_UI_PORT: point at a test server
const ORIGIN = `http://127.0.0.1:${PORT}`;
const QUERY = process.env.VIBE_UI_QUERY || "";                   // e.g. "?peek=1" when testing
const HOME = os.homedir();
const VIBE = path.join(HOME, ".local/bin/vibe");
const SERVER_LOG = path.join(HOME, ".claude/vibe/ui-server.log");
const BACKGROUND = process.argv.includes("--background");        // opened by a hook: don't take the keyboard
// --select=<agent's process id>: open on that agent (first load only; after that the page decides).
let selectFirst = (process.argv.find(a => a.startsWith("--select=")) || "").slice(9).replace(/\D/g, "");
const DRY_LINKS = !!process.env.VIBE_UI_TEST;                    // testing: log links instead of opening the browser
const HIDDEN = !!process.env.VIBE_UI_HIDDEN;                     // testing: never show the window (it looks exactly like the real app)
// Windows: the server runs inside WSL and a few things work differently (win.js). Nothing in win.js runs on a Mac.
const WIN = process.platform === "win32" ? require("./win") : null;
// The window's look: the Mac's inset traffic lights, or a normal Windows title bar.
const frameOptions = () => (WIN ? WIN.windowOptions() : { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 18, y: 19 } });

let win = null;
let quitting = false;
let pageLoaded = false;      // the real page (not the "starting" screen) is showing
let offlineTicks = 0;
let failedStarts = 0;        // server starts in a row that did not bring the server up
let pageLoadAt = 0;          // when the page was last asked to load
let lastServerStart = 0;
const startedAt = Date.now();

// ------------------------------------------------------------------ the server
function ping() {
  return new Promise(resolve => {
    const req = http.get(`${ORIGIN}/api/ping`, { timeout: 1000 }, res => {
      let body = "";
      res.on("data", d => (body += d));
      res.on("end", () => {
        try { resolve(JSON.parse(body).vibe === true); } catch { resolve(false); }
      });
    });
    req.on("error", () => resolve(false));
    req.on("timeout", () => { req.destroy(); resolve(false); });
  });
}

// Started detached with a clean login-style environment, so it outlives this app and
// nothing from whoever launched the app leaks into the agents it starts.
function startServer() {
  if (process.env.VIBE_UI_TEST || PORT !== 4777) return;   // a test window never starts a server: only the real app on the real port does
  if (Date.now() - lastServerStart < 15000) return;
  lastServerStart = Date.now();
  if (WIN) return WIN.startServer(PORT);
  const env = { LANG: "en_US.UTF-8" };
  for (const k of ["HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SSH_AUTH_SOCK", "__CF_USER_TEXT_ENCODING"]) {
    if (process.env[k]) env[k] = process.env[k];
  }
  env.PATH = `${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`;
  if (process.env.VIBE_DASHBOARD_DIR) env.VIBE_DASHBOARD_DIR = process.env.VIBE_DASHBOARD_DIR;   // testing a new version of the page
  try {
    const log = fs.openSync(SERVER_LOG, "a");
    const child = spawn(VIBE, PORT === 4777 ? ["serve"] : ["serve", String(PORT)],
      { detached: true, stdio: ["ignore", log, log], env, cwd: HOME });
    child.on("error", () => {});
    child.unref();
    fs.closeSync(log);
  } catch { /* shown on the starting screen; tried again on the next check */ }
}

function openOutside(url) {
  if (DRY_LINKS) console.log("open-outside " + url);
  else shell.openExternal(url);
}

// ------------------------------------------------------------------ the window
const stateFile = () => path.join(app.getPath("userData"), "window.json");

function savedBounds() {
  const area = screen.getPrimaryDisplay().workAreaSize;
  const fallback = { width: Math.min(1500, Math.round(area.width * 0.9)), height: Math.min(960, Math.round(area.height * 0.9)) };
  try {
    const b = JSON.parse(fs.readFileSync(stateFile(), "utf8"));
    const onScreen = screen.getAllDisplays().some(d => {
      const a = d.workArea;
      return b.x < a.x + a.width - 80 && b.x + b.width > a.x + 80 && b.y >= a.y - 10 && b.y < a.y + a.height - 80;
    });
    return onScreen && b.width >= 720 && b.height >= 480 ? b : fallback;
  } catch { return fallback; }
}

let saveTimer;
function saveBounds() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    if (!win || win.isDestroyed() || win.isFullScreen() || win.isMinimized()) return;
    try { fs.writeFileSync(stateFile(), JSON.stringify(win.getNormalBounds())); } catch { /* not worth failing over */ }
  }, 400);
}

const bg = () => (nativeTheme.shouldUseDarkColors ? "#0c0e13" : "#f4f5f8");

function startingScreen(note) {
  const dark = nativeTheme.shouldUseDarkColors;
  const html = `<!doctype html><meta charset="utf-8"><title>Agents</title><style>
    html,body{height:100%;margin:0}
    body{display:grid;place-items:center;background:${bg()};color:${dark ? "#e9ebf1" : "#151821"};
      font:14px/1.55 -apple-system,BlinkMacSystemFont,system-ui,sans-serif;-webkit-app-region:drag;user-select:none}
    .box{text-align:center}
    .mark{width:44px;height:44px;border-radius:14px;margin:0 auto 18px;
      background:conic-gradient(from 210deg,#9482ff,#6aa9ff,#46cf8b,#f3b443,#9482ff);animation:spin 2.4s linear infinite}
    h1{font-size:17px;margin:0 0 4px;font-weight:700}
    p{margin:0;color:${dark ? "#9ea6b7" : "#566074"}}
    @keyframes spin{to{transform:rotate(360deg)}}
  </style><div class="box"><div class="mark"></div><h1>Starting Agents</h1><p>${note}</p></div>`;
  return "data:text/html;charset=utf-8," + encodeURIComponent(html);
}

function loadPage() {
  if (!win || win.isDestroyed()) return;
  offlineTicks = 0;
  pageLoadAt = Date.now();
  let query = QUERY;
  if (selectFirst) {
    query += (query ? "&" : "?") + "sel=" + selectFirst;
    selectFirst = "";
  }
  win.loadURL(ORIGIN + "/" + query).catch(() => {});
}

function createWindow() {
  win = new BrowserWindow({
    ...savedBounds(),
    minWidth: 900,
    minHeight: 600,
    title: "Agents",
    show: false,
    backgroundColor: bg(),
    ...frameOptions(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),   // notifications and menu commands; nothing else crosses over
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
      backgroundThrottling: false,   // keep the Dock badge current while the window is hidden
    },
  });
  const wc = win.webContents;

  wc.on("dom-ready", setFullscreenClass);
  if (WIN) wc.on("dom-ready", () => WIN.fixPage(wc));
  wc.on("render-process-gone", () => { pageLoaded = false; hidePreview(); setTimeout(loadPage, 500); });   // the page crashed: bring it back
  wc.on("did-finish-load", () => { pageLoaded = wc.getURL().startsWith(ORIGIN + "/"); });
  wc.on("did-fail-load", (e, code, desc, url, isMainFrame) => {
    if (!isMainFrame || code === -3) return;   // -3: a load we replaced ourselves
    pageLoaded = false;
    win.loadURL(startingScreen("Waiting for the agents server…")).catch(() => {});
  });

  // "(3) Agents" in the page title means three agents are waiting on you: show it on the Dock icon.
  win.on("page-title-updated", (e, title) => {
    e.preventDefault();
    const m = /^\((\d+)\)/.exec(title);
    counts.set("main", m ? Number(m[1]) : 0);
    setBadge();
  });

  // Links leave for the real browser; nothing else may open a window or take this one elsewhere.
  const external = url => /^https?:\/\//i.test(url) && !url.startsWith(ORIGIN + "/") && url !== ORIGIN;
  wc.setWindowOpenHandler(({ url }) => {
    if (external(url)) { openOutside(url); return { action: "deny" }; }
    // The terminal opens a blank window first and then points it at the link.
    if (!url || url === "about:blank") {
      return { action: "allow", overrideBrowserWindowOptions: { show: false, webPreferences: { sandbox: true, contextIsolation: true } } };
    }
    return { action: "deny" };
  });
  wc.on("did-create-window", child => {
    let finished = false;
    const done = url => {
      if (finished) return;
      finished = true;
      if (url && external(url)) openOutside(url);
      clearTimeout(timer);
      if (!child.isDestroyed()) child.destroy();
    };
    const timer = setTimeout(() => done(""), 4000);
    child.webContents.on("will-navigate", (e, url) => { e.preventDefault(); done(url); });
    child.webContents.on("did-start-navigation", (e, url, inPlace, isMainFrame) => {
      if (isMainFrame && url !== "about:blank") done(url);
    });
  });
  wc.on("will-navigate", (e, url) => {
    if (url.startsWith(ORIGIN + "/") || url.startsWith("data:text/html")) return;
    e.preventDefault();
    if (external(url)) openOutside(url);
  });

  // Closing the window only hides it: the app, its badge and every agent keep running.
  win.on("close", e => {
    if (quitting) return;
    e.preventDefault();
    if (win.isFullScreen()) {
      win.once("leave-full-screen", () => win.hide());
      win.setFullScreen(false);
    } else {
      win.hide();
    }
  });
  const mainId = win.id;
  win.on("closed", () => { dropPreview(mainId); counts.delete("main"); win = null; });
  wc.on("did-start-navigation", (event, url, inPlace, mainFrame) => { if (mainFrame && !inPlace) hidePreview(); });
  win.on("resize", saveBounds);
  win.on("move", saveBounds);
  win.on("enter-full-screen", setFullscreenClass);
  win.on("leave-full-screen", setFullscreenClass);

  win.once("ready-to-show", () => { if (!HIDDEN) (BACKGROUND ? win.showInactive() : win.show()); });
  win.loadURL(startingScreen("Connecting…")).catch(() => {});
  check();
}

function setFullscreenClass() {
  if (!win || win.isDestroyed()) return;
  win.webContents.executeJavaScript(
    `document.documentElement.classList.toggle("vibe-fullscreen", ${win.isFullScreen()})`).catch(() => {});
}

function showWindow() {
  if (!win || win.isDestroyed()) return createWindow();
  if (HIDDEN) return check();
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  check();
}

// What the page is doing: "live", "offline" (it lost its server, e.g. the server restarted and
// the page's key is stale), or "retired" (a newer Agents page opened somewhere else and this
// one stood down).
async function pageState() {
  try {
    return await Promise.race([win.webContents.executeJavaScript(`(() => {
      if (!document.getElementById("rail")) return "retired";
      const off = document.getElementById("offline");
      return off && !off.hidden ? "offline" : "live";
    })()`), new Promise(resolve => setTimeout(() => resolve("unknown"), 3000))]);
  } catch { return "unknown"; }
}

const notes = new Set();
let lastNote = { words: "", at: 0 };
let checking = false;
async function check() {
  if (checking || !win || win.isDestroyed()) return;
  checking = true;
  try {
    if (!(await ping())) {
      const before = lastServerStart;
      startServer();
      if (lastServerStart !== before && ++failedStarts === 3 && !pageLoaded && win && !win.isDestroyed())
        win.loadURL(startingScreen("The agents server is not starting. Something else may be using its port. Details are in ~/.claude/vibe/ui-server.log" + (WIN ? " inside WSL (Ubuntu)." : ""))).catch(() => {});
      return;
    }
    failedStarts = 0;
    if (!win || win.isDestroyed()) return;
    if (!pageLoaded) {
      // A load already under way is left alone (asking again would start it over), unless it has taken far too long.
      if (!win.webContents.isLoadingMainFrame() || Date.now() - pageLoadAt > 20000) loadPage();
      return;
    }
    const state = await pageState();
    if (state === "offline") {
      if (++offlineTicks >= 2) loadPage();          // server came back with a new key: reload to pick it up
    } else {
      offlineTicks = 0;
      if (state === "retired") {
        if (win.isVisible()) loadPage();            // you're looking at it: take over again
        else if (app.dock) app.dock.setBadge("");
      }
    }
  } finally {
    checking = false;
  }
}

// ------------------------------------------------------------------ showing what agents made
// The page's preview pane shows live pages (a local server, a pod, a published page). Those are real
// web pages, so they are drawn by a browser view laid exactly over the pane, in a session of its own
// that shares nothing with the Agents page. The same session takes small pictures of pages for the gallery.
const PREVIEW = "persist:preview";
const fromPage = event => Boolean(event.senderFrame) && String(event.senderFrame.url).startsWith(ORIGIN + "/");
const isWeb = url => /^https?:\/\//i.test(String(url || ""));
// This app's own page must never be previewed or pictured: a second copy of it counts as the newest
// window, so this one would stand down and hide. Files it serves (/file/…) are fine.
const ownPage = url => { try { const u = new URL(url); return ["127.0.0.1", "localhost", "0.0.0.0"].includes(u.hostname) && Number(u.port) === PORT && !u.pathname.startsWith("/file/"); } catch { return false; } };
const hostOf = url => { try { return new URL(url).hostname; } catch { return ""; } };
// Each window has its own preview: {view, url, on, zoom}, kept by the window's id.
const previews = new Map();
const pvOf = host => { let p = previews.get(host.id); if (!p) { p = { view: null, url: "", on: false, zoom: 1 }; previews.set(host.id, p); } return p; };


function previewSession() {
  const ses = session.fromPartition(PREVIEW);
  if (!ses.vibeReady) {
    ses.vibeReady = true;
    ses.setPermissionRequestHandler((wc, permission, done) => done(false));
    ses.on("will-download", event => event.preventDefault());
  }
  return ses;
}
function tellPreview(host, state) {
  if (host && !host.isDestroyed()) host.webContents.send("command", "preview-state", state);
}
function previewView(host) {
  const p = pvOf(host);
  if (p.view) return p.view;
  p.view = new WebContentsView({ webPreferences: { session: previewSession(), sandbox: true, contextIsolation: true, nodeIntegration: false } });
  const wc = p.view.webContents;
  wc.setWindowOpenHandler(({ url }) => { if (isWeb(url)) openOutside(url); return { action: "deny" }; });
  const report = () => tellPreview(host, { url: wc.getURL(), title: wc.getTitle(), loading: wc.isLoading(), back: wc.navigationHistory.canGoBack() });
  for (const name of ["did-start-loading", "did-stop-loading", "page-title-updated", "did-navigate", "did-navigate-in-page"]) wc.on(name, report);
  wc.on("dom-ready", () => wc.setZoomFactor(p.zoom));
  wc.on("did-fail-load", (event, code, text, url, mainFrame) => { if (mainFrame && code !== -3) { p.url = ""; tellPreview(host, { url, failed: text || "It did not load." }); } });
  // Clicking into the preview takes the keyboard from the page; tell the page so it does not think you have left.
  wc.on("focus", () => tellPreview(host, { focused: true }));
  wc.on("blur", () => tellPreview(host, { focused: false }));
  return p.view;
}
function hidePreview(host = win) {
  const p = host && !host.isDestroyed() && previews.get(host.id);
  if (!p) return;
  if (p.view && p.on) {
    const had = p.view.webContents.isFocused();
    host.contentView.removeChildView(p.view);
    if (had) host.webContents.focus();          // give the keyboard back to the page (its search box, a dialog)
  }
  p.on = false;
}
function dropPreview(id) {                       // by id: the window itself is already gone
  const p = previews.get(id);
  if (p && p.view) { try { p.view.webContents.close(); } catch { /* already gone */ } }
  previews.delete(id);
}

// Small pictures of pages for the gallery, taken one at a time by a window that is never shown.
const thumbs = new Map();
let thumbLine = Promise.resolve();
function takeThumb(url) {
  return new Promise(resolve => {
    let shot = null, over = false;
    try {
      shot = new BrowserWindow({ show: false, width: 1280, height: 800, webPreferences: { offscreen: true, session: previewSession(), sandbox: true, contextIsolation: true } });
    } catch { return resolve(null); }
    const finish = async ok => {
      if (over) return;
      over = true;
      clearTimeout(timer);
      let out = null;
      try {
        if (ok) {
          const image = await Promise.race([shot.webContents.capturePage(), new Promise((_, reject) => setTimeout(() => reject(new Error("slow")), 6000))]);
          if (!image.isEmpty()) out = "data:image/jpeg;base64," + image.resize({ width: 640, quality: "good" }).toJPEG(74).toString("base64");
        }
      } catch { /* no picture */ }
      if (!shot.isDestroyed()) shot.destroy();
      resolve(out);
    };
    const timer = setTimeout(() => finish(false), 14000);
    const wc = shot.webContents;
    wc.setAudioMuted(true);
    wc.on("dom-ready", () => { if (![...previews.values()].some(p => p.on && hostOf(p.url) === hostOf(url))) wc.setZoomFactor(1); });   // not while the preview is showing that site shrunk
    wc.setWindowOpenHandler(() => ({ action: "deny" }));
    // Agree to a cookie notice first, the way a person would, so the picture shows the page and not the notice.
    const tidy = `(() => { for (const b of document.querySelectorAll("button, [role=button]")) { const t = (b.textContent || "").trim();
      if (/^(let'?s go!?|accept( all)?( cookies)?|got it|i agree|agree|ok(ay)?)$/i.test(t)) { b.click(); return true; } } return false; })()`;
    wc.once("did-finish-load", () => setTimeout(() => wc.executeJavaScript(tidy).catch(() => false).then(() => setTimeout(() => finish(true), 500)), 900));
    wc.once("did-fail-load", (event, code, text, failedUrl, mainFrame) => { if (mainFrame && code !== -3) finish(false); });
    wc.loadURL(url).catch(() => {});
  });
}

// ------------------------------------------------------------------ more windows
// The main window shows every agent. A named set of folders (made in Settings) can have a window of its
// own; the page in it shows only the agents working there. They are remembered and reopen with the app.
const extras = new Map();      // set id -> its window
const counts = new Map();      // window -> how many agents in it are waiting on you
const extrasFile = () => path.join(app.getPath("userData"), "windows.json");
function saveExtras() {
  try { fs.writeFileSync(extrasFile(), JSON.stringify([...extras.keys()])); } catch { /* not worth failing over */ }
}
function setBadge() {          // the Dock shows the main window's count; with only set windows open, their total
  const n = counts.has("main") ? counts.get("main") : [...counts.values()].reduce((a, b) => a + b, 0);
  if (WIN) return WIN.setBadge(n, [win, ...extras.values()]);      // Windows: taskbar dot and tray tooltip
  if (!app.dock) return;
  app.dock.setBadge(n ? String(n) : "");
}
function openExtra(ws) {
  ws = String(ws || "").replace(/[^\w-]/g, "").slice(0, 40);
  if (!ws) return showWindow();
  const have = extras.get(ws);
  if (have && !have.isDestroyed()) { if (!HIDDEN) { have.show(); have.focus(); } return; }
  const file = path.join(app.getPath("userData"), `window-${ws}.json`);
  let bounds = {};
  try { const b = JSON.parse(fs.readFileSync(file, "utf8")); if (b.width >= 720 && b.height >= 480) bounds = b; } catch { /* first time */ }
  if (!bounds.width) { const b = savedBounds(); bounds = { width: b.width, height: b.height }; }
  const w = new BrowserWindow({
    ...bounds, minWidth: 900, minHeight: 600, title: "Agents", show: false, backgroundColor: bg(), ...frameOptions(),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false, backgroundThrottling: false },
  });
  extras.set(ws, w);
  saveExtras();
  const id = w.id, wc = w.webContents, url = `${ORIGIN}/?ws=${ws}`;
  const load = () => { if (!w.isDestroyed()) w.loadURL(url).catch(() => {}); };
  const external = u => /^https?:\/\//i.test(u) && !u.startsWith(ORIGIN + "/") && u !== ORIGIN;
  wc.on("dom-ready", () => wc.executeJavaScript(`document.documentElement.classList.toggle("vibe-fullscreen", ${w.isFullScreen()})`).catch(() => {}));
  if (WIN) wc.on("dom-ready", () => WIN.fixPage(wc));
  wc.on("did-fail-load", (e, code, desc, u, mainFrame) => { if (mainFrame && code !== -3) setTimeout(load, 4000); });      // server restarting: try again
  wc.on("render-process-gone", () => { hidePreview(w); setTimeout(load, 500); });
  wc.setWindowOpenHandler(({ url: u }) => {
    if (external(u)) { openOutside(u); return { action: "deny" }; }
    if (!u || u === "about:blank") return { action: "allow", overrideBrowserWindowOptions: { show: false, webPreferences: { sandbox: true, contextIsolation: true } } };
    return { action: "deny" };
  });
  wc.on("did-create-window", child => {         // the terminal opens a blank window first and then points it at the link
    let finished = false;
    const done = u => { if (finished) return; finished = true; if (u && external(u)) openOutside(u); clearTimeout(timer); if (!child.isDestroyed()) child.destroy(); };
    const timer = setTimeout(() => done(""), 4000);
    child.webContents.on("will-navigate", (e, u) => { e.preventDefault(); done(u); });
    child.webContents.on("did-start-navigation", (e, u, inPlace, isMainFrame) => { if (isMainFrame && u !== "about:blank") done(u); });
  });
  wc.on("will-navigate", (e, u) => { if (u.startsWith(ORIGIN + "/")) return; e.preventDefault(); if (external(u)) openOutside(u); });
  wc.on("did-start-navigation", (event, u, inPlace, mainFrame) => { if (mainFrame && !inPlace) hidePreview(w); });
  w.on("page-title-updated", (e, title) => { e.preventDefault(); const m = /^\((\d+)\)/.exec(title); counts.set(id, m ? Number(m[1]) : 0); setBadge(); });
  let saveT;
  const save = () => { clearTimeout(saveT); saveT = setTimeout(() => {
    if (w.isDestroyed() || w.isFullScreen() || w.isMinimized()) return;
    try { fs.writeFileSync(file, JSON.stringify(w.getNormalBounds())); } catch { /* not worth failing over */ }
  }, 400); };
  w.on("resize", save);
  w.on("move", save);
  w.on("closed", () => { dropPreview(id); counts.delete(id); setBadge(); if (!quitting) { extras.delete(ws); saveExtras(); } });      // closing it forgets it; quitting keeps it for next time
  w.once("ready-to-show", () => { if (!HIDDEN) w.show(); });
  load();
}

// ------------------------------------------------------------------ menus
function tell(name, arg) {
  const front = BrowserWindow.getFocusedWindow();      // a menu command goes to the window you are in
  if (front && front !== win && [...extras.values()].includes(front)) return front.webContents.send("command", name, arg);
  showWindow();
  if (win && pageLoaded) win.webContents.send("command", name, arg);
}

function buildMenu() {
  if (WIN) return Menu.setApplicationMenu(Menu.buildFromTemplate(WIN.menu({
    tell, show: showWindow, reload: () => { showWindow(); loadPage(); }, closeWindow: () => { const w = BrowserWindow.getFocusedWindow() || win; if (w) w.close(); } })));
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {
      label: "Agents",
      submenu: [
        { role: "about", label: "About Agents" },
        { type: "separator" },
        { role: "hide", label: "Hide Agents" },
        { role: "hideOthers" },
        { role: "unhide" },
        { type: "separator" },
        { role: "quit", label: "Quit Agents" },
      ],
    },
    {
      label: "File",
      submenu: [
        { label: "New Agent…", accelerator: "CmdOrCtrl+N", click: () => tell("new") },
        { type: "separator" },
        { label: "Close Window", accelerator: "CmdOrCtrl+W", click: () => win && win.close() },
      ],
    },
    { role: "editMenu" },
    {
      label: "Go",
      submenu: [
        { label: "Search and Commands…", accelerator: "CmdOrCtrl+K", click: () => tell("palette") },
        { label: "Next Agent That Needs Me", accelerator: "CmdOrCtrl+J", click: () => tell("next") },
        { type: "separator" },
        { label: "Focus", accelerator: "CmdOrCtrl+1", click: () => tell("view", "focus") },
        { label: "Wall", accelerator: "CmdOrCtrl+2", click: () => tell("view", "wall") },
        { label: "History", accelerator: "CmdOrCtrl+3", click: () => tell("view", "history") },
      ],
    },
    {
      label: "View",
      submenu: [
        { label: "Show or Hide Details", accelerator: "CmdOrCtrl+I", click: () => tell("details") },
        { label: "Reload", accelerator: "CmdOrCtrl+R", click: () => { showWindow(); loadPage(); } },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
        { type: "separator" },
        { role: "toggleDevTools" },
      ],
    },
    { role: "windowMenu" },
  ]));
}

// ------------------------------------------------------------------ start
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.setName("Agents");
  app.on("second-instance", () => { if (app.isReady()) showWindow(); });
  app.on("before-quit", () => { quitting = true; });
  app.on("activate", () => {                       // Dock icon clicked, or `vibe ui`
    if (!app.isReady()) return;
    if (BACKGROUND && Date.now() - startedAt < 3000) return;   // launch itself counts as an activation
    showWindow();
  });
  app.on("window-all-closed", () => {});           // stay in the Dock
  nativeTheme.on("updated", () => { if (win && !win.isDestroyed()) win.setBackgroundColor(bg()); });

  app.whenReady().then(() => {
    app.setAboutPanelOptions({
      applicationName: "Agents",
      applicationVersion: app.getVersion(),
      credits: "Every Claude Code agent on this Mac, in one window.",
    });
    // The page needs the clipboard for the terminal; nothing else is granted.
    session.defaultSession.setPermissionRequestHandler((wc, permission, done) => {
      const own = wc.getURL().startsWith(ORIGIN + "/");
      done(own && (permission === "clipboard-read" || permission === "clipboard-sanitized-write"));
    });
    // An agent finished while you were elsewhere: a native notification that brings you straight to it.
    ipcMain.on("notify", (event, note) => {
      if (!event.senderFrame || !String(event.senderFrame.url).startsWith(ORIGIN + "/") || !Notification.isSupported()) return;
      const words = String(note.title || "") + "|" + String(note.body || "");      // every window reports the same event: show it once
      if (lastNote.words === words && Date.now() - lastNote.at < 8000) return;
      lastNote = { words, at: Date.now() };
      const n = new Notification({ title: String(note.title || "An agent needs you"), body: String(note.body || "") });
      notes.add(n);                               // held until it is clicked or goes away, or the click is lost
      if (notes.size > 40) notes.delete(notes.values().next().value);
      n.on("click", () => { notes.delete(n); tell("select", note.pid); });
      n.on("close", () => notes.delete(n));
      n.show();
    });
    ipcMain.on("preview", (event, msg) => {
      const host = BrowserWindow.fromWebContents(event.sender);
      if (!fromPage(event) || !host || host.isDestroyed() || !msg) return;
      const p = pvOf(host);
      if (msg.op === "hide") return hidePreview(host);
      if (msg.op === "reload") return p.view && p.view.webContents.reload();
      if (msg.op === "back") return p.view && p.view.webContents.navigationHistory.canGoBack() && p.view.webContents.navigationHistory.goBack();
      if (msg.op !== "show" || !isWeb(msg.url) || ownPage(msg.url)) return;
      const view = previewView(host);
      if (!p.on) { host.contentView.addChildView(view); p.on = true; }
      const z = host.webContents.getZoomFactor() || 1;      // the page measures in its own pixels; zoomed in or out, those are not the window's
      view.setBounds({ x: Math.round(msg.x * z), y: Math.round(msg.y * z), width: Math.max(1, Math.round(msg.w * z)), height: Math.max(1, Math.round(msg.h * z)) });
      p.zoom = Math.min(1, Math.max(0.25, (Number(msg.zoom) || 1) * z));
      view.webContents.setZoomFactor(p.zoom);
      if (msg.url !== p.url) { p.url = msg.url; view.webContents.loadURL(msg.url).catch(() => {}); }
    });
    ipcMain.on("open-window", (event, ws) => { if (fromPage(event)) openExtra(ws); });
    ipcMain.handle("thumb", (event, url, again) => {
      if (!fromPage(event) || !isWeb(url) || ownPage(url)) return null;
      if (again) thumbs.delete(url);
      if (!thumbs.has(url)) {
        const job = thumbLine.then(() => takeThumb(url)).catch(() => null);
        thumbLine = job;
        thumbs.set(url, job);
        job.then(out => { if (!out) setTimeout(() => thumbs.delete(url), 90000); });   // a failed page can be tried again later
        if (thumbs.size > 400) thumbs.delete(thumbs.keys().next().value);
      }
      return thumbs.get(url);
    });
    if (WIN) WIN.ready({ show: showWindow, tell });
    buildMenu();
    createWindow();
    try { for (const ws of JSON.parse(fs.readFileSync(extrasFile(), "utf8"))) openExtra(ws); } catch { /* none were open */ }
    setInterval(check, 4000);
  });
}
