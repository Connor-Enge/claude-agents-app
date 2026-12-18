// Agents on Windows: everything the desktop app does differently there. main.js loads this file only when
// process.platform is "win32", so nothing here runs on a Mac.
//
// On Windows the server, the launcher, tmux and every agent run inside WSL 2 (Linux), set up by install.ps1.
// This app is a normal Windows program that shows the page the server in WSL serves at http://127.0.0.1:4777
// (WSL passes localhost through to Windows by default). It starts that server through wsl.exe.

const { app, Menu, Tray, nativeImage, shell } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const AUMID = "com.agentsapp.agents";      // Windows needs this (and a Start-menu shortcut carrying it) to show notifications

// ------------------------------------------------------------------ the server, inside WSL
// install.ps1 writes %APPDATA%\Agents\wsl.json with the Linux system it set up ({"distro": "Ubuntu"}).
// AGENTS_WSL_DISTRO wins; with neither, WSL's default system is used.
function distro() {
  if (process.env.AGENTS_WSL_DISTRO) return process.env.AGENTS_WSL_DISTRO;
  try {
    const d = JSON.parse(fs.readFileSync(path.join(app.getPath("userData"), "wsl.json"), "utf8")).distro;
    return typeof d === "string" && /^[\w.-]+$/.test(d) ? d : "";
  } catch { return ""; }
}

// `vibe serve` inside WSL, started through wsl.exe in a hidden window. That wsl.exe keeps running as long as the
// server does, which also keeps WSL itself from shutting down while idle; like on a Mac, it outlives this app,
// so your agents keep running when you quit. The script has no quotes in it on purpose: it passes through
// Windows' command-line quoting untouched.
function startServer(port) {
  const serve = "$HOME/.local/bin/vibe serve" + (port === 4777 ? "" : " " + Number(port));
  const script = `mkdir -p $HOME/.claude/vibe && exec ${serve} >> $HOME/.claude/vibe/ui-server.log 2>&1`;
  const d = distro();
  const args = [...(d ? ["-d", d] : []), "--cd", "~", "--exec", "bash", "-lc", script];
  try {
    const child = spawn("wsl.exe", args, { detached: true, windowsHide: true, stdio: "ignore" });
    child.on("error", () => {});
    child.unref();
  } catch { /* shown on the starting screen; tried again on the next check */ }
}

// ------------------------------------------------------------------ the window
// A normal Windows title bar with its own minimise / maximise / close buttons (the Mac's inset traffic lights don't exist here).
function windowOptions() {
  const icon = iconPath();
  return icon ? { icon, autoHideMenuBar: false } : { autoHideMenuBar: false };
}

// The page leaves room on the left of its top bar for the Mac's window buttons; Windows has none there.
function fixPage(wc) {
  wc.insertCSS("html.in-app:not(.vibe-fullscreen) .top { padding-left: 16px !important; } html.in-app .top { -webkit-app-region: no-drag !important; }").catch(() => {});
}

// ------------------------------------------------------------------ icon, tray and taskbar badge
function iconPath() {
  const p = path.join(__dirname, "win-icon.png");       // made by build-win.ps1 from build/icon.html
  return fs.existsSync(p) ? p : "";
}

// A plain filled circle, drawn by hand so no picture file is needed (BGRA pixels).
function dot(size, [r, g, b]) {
  const buf = Buffer.alloc(size * size * 4);
  const c = (size - 1) / 2, rad = size / 2 - 0.5;
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const d = Math.hypot(x - c, y - c), a = Math.max(0, Math.min(1, rad - d + 0.5));
    const i = (y * size + x) * 4;
    buf[i] = Math.round(b * a); buf[i + 1] = Math.round(g * a); buf[i + 2] = Math.round(r * a); buf[i + 3] = Math.round(255 * a);
  }
  return nativeImage.createFromBitmap(buf, { width: size, height: size });
}

let tray = null, lastCount = 0;
const badgeDot = () => dot(16, [214, 69, 65]);

function makeTray(actions) {
  if (tray) return;
  const file = iconPath();
  let image = file ? nativeImage.createFromPath(file) : nativeImage.createEmpty();
  image = image.isEmpty() ? dot(16, [106, 169, 255]) : image.resize({ width: 16, height: 16, quality: "best" });
  try { tray = new Tray(image); } catch { tray = null; return; }
  tray.setToolTip("Agents");
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: "Show Agents", click: actions.show },
    { label: "New Agent…", click: () => actions.tell("new") },
    { type: "separator" },
    { label: "Quit Agents (your agents keep running)", click: () => app.quit() },
  ]));
  tray.on("click", actions.show);
}

// Instead of the Mac's Dock badge: a red dot on the taskbar button, the count in the tray's tooltip,
// and the taskbar button flashes when the count goes up while you are in another program.
function setBadge(n, windows) {
  const live = windows.filter(w => w && !w.isDestroyed());
  for (const w of live) {
    try { w.setOverlayIcon(n ? badgeDot() : null, n ? `${n} waiting on you` : ""); } catch { /* not on this Windows */ }
  }
  if (tray) tray.setToolTip(n ? `Agents: ${n} waiting on you` : "Agents");
  if (n > lastCount && !live.some(w => w.isFocused())) for (const w of live) w.flashFrame(true);
  if (!n) for (const w of live) w.flashFrame(false);
  lastCount = n;
}

// ------------------------------------------------------------------ menus
// Windows uses Ctrl where a Mac uses Cmd, and Ctrl+K, Ctrl+J, Ctrl+N, Ctrl+W, Ctrl+R, Ctrl+I and Ctrl+C all mean
// something to the agent's terminal. So the app's own shortcuts are Ctrl+Shift+<key> (like Windows Terminal),
// and copy / paste are left to the page and the terminal (shown in the menu, not taken over).
function menu(a) {
  const keep = { registerAccelerator: false };
  return [
    {
      label: "&File",
      submenu: [
        { label: "New Agent…", accelerator: "Ctrl+Shift+N", click: () => a.tell("new") },
        { type: "separator" },
        { label: "Close Window", accelerator: "Ctrl+Shift+W", click: a.closeWindow },
        { label: "Quit Agents", click: () => app.quit() },
      ],
    },
    {
      label: "&Edit",
      submenu: [
        { role: "undo", ...keep }, { role: "redo", ...keep }, { type: "separator" },
        { role: "cut", ...keep }, { role: "copy", ...keep }, { role: "paste", ...keep }, { role: "selectAll", ...keep },
      ],
    },
    {
      label: "&Go",
      submenu: [
        { label: "Search and Commands…", accelerator: "Ctrl+Shift+K", click: () => a.tell("palette") },
        { label: "Next Agent That Needs Me", accelerator: "Ctrl+Shift+J", click: () => a.tell("next") },
        { type: "separator" },
        { label: "Focus", accelerator: "Ctrl+Shift+1", click: () => a.tell("view", "focus") },
        { label: "Wall", accelerator: "Ctrl+Shift+2", click: () => a.tell("view", "wall") },
        { label: "History", accelerator: "Ctrl+Shift+3", click: () => a.tell("view", "history") },
      ],
    },
    {
      label: "&View",
      submenu: [
        { label: "Show or Hide Details", accelerator: "Ctrl+Shift+I", click: () => a.tell("details") },
        { label: "Reload", accelerator: "Ctrl+Shift+R", click: a.reload },
        { type: "separator" },
        { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen", accelerator: "F11" },
        { type: "separator" },
        { role: "toggleDevTools", accelerator: "F12" },
      ],
    },
    { label: "&Window", submenu: [{ role: "minimize" }, { label: "Show Agents", click: a.show }] },
  ];
}

// ------------------------------------------------------------------ start
// Notifications on Windows need the app's id on a Start-menu shortcut. install.ps1 makes the shortcut;
// this adds the id to it (or makes it if it is missing), every start, so it stays right after an update.
function ready(actions) {
  app.setAppUserModelId(AUMID);
  if (app.isPackaged) {
    const lnk = path.join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs", "Agents.lnk");
    try {
      shell.writeShortcutLink(lnk, fs.existsSync(lnk) ? "update" : "create",
        { target: process.execPath, appUserModelId: AUMID, description: "Every Claude Code agent, in one window.", icon: process.execPath, iconIndex: 0 });
    } catch { /* notifications may not show; everything else works */ }
  }
  makeTray(actions);
}

module.exports = { startServer, windowOptions, fixPage, setBadge, menu, ready };
