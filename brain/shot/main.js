// Takes two pictures of one web page for the Agents app and exits. Never shows a window.
// Started by shot.sh, which passes SHOT_URL, SHOT_OUT (output prefix), SHOT_RESULT (where to write the JSON)
// and SHOT_DATA (a throwaway profile folder for this one run).
"use strict";
const { app, BrowserWindow, session, nativeImage } = require("electron");
if (app.dock) app.dock.hide();                                   // first thing: no Dock icon
try { app.setActivationPolicy("accessory"); } catch { /* older Electron */ }

const fs = require("fs");
const path = require("path");
const os = require("os");
const { pathToFileURL } = require("url");

const W = 1440, H = 900, CAP = 12000;
const HARD_MS = 50000;          // whole run; shot.sh kills at 56 s if this somehow fails
const LOAD_MS = 25000;          // wait this long for the load event, then picture whatever rendered

if (process.env.SHOT_DATA) {
  app.setPath("userData", process.env.SHOT_DATA);
  app.setPath("sessionData", process.env.SHOT_DATA);
}
app.commandLine.appendSwitch("mute-audio");
app.commandLine.appendSwitch("disable-features", "MediaRouter,DialMediaRouteProvider");
app.disableHardwareAcceleration();

const result = { ok: false, title: "", final_url: "", http_status: null, page_height: 0, screens: 0, capped: false, top: "", full: "", login_wall: false, error: "" };
let finished = false;
function finish(error) {
  if (finished) return;
  finished = true;
  if (error) { result.ok = false; result.error = error; result.top = ""; result.full = ""; }
  try { fs.writeFileSync(process.env.SHOT_RESULT, JSON.stringify(result)); } catch { /* shot.sh reports the failure */ }
  app.exit(0);
}
setTimeout(() => finish("Gave up after 50 seconds: the page took too long to load or to picture."), HARD_MS);

const log = (...a) => { if (process.env.SHOT_DEBUG) console.error(new Date().toISOString().slice(17, 23), ...a); };
const wait = ms => new Promise(r => setTimeout(r, ms));
const within = (p, ms, what) => Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error(what)), ms))]);

function target(raw) {
  raw = String(raw || "").trim();
  if (!raw) throw new Error("No link was given.");
  if (/^https?:\/\//i.test(raw)) return new URL(raw).href;
  if (/^file:\/\//i.test(raw)) return new URL(raw).href;
  if (/^[a-z][a-z0-9+.-]*:/i.test(raw)) throw new Error("Only http, https and file links (or a local .html file) can be pictured.");
  const p = path.resolve(raw.replace(/^~(?=\/|$)/, os.homedir()));
  if (!fs.existsSync(p)) throw new Error(`There is no file at ${p}.`);
  if (!/\.x?html?$/i.test(p)) throw new Error("A local file must be an .html page.");
  return pathToFileURL(p).href;
}

// Self-signed certificates are fine only on the user's own dev hosts.
const devHost = h => h === "localhost" || h === "127.0.0.1" || h === "[::1]";
let certProblem = "";
app.on("certificate-error", (event, wc, url, error, cert, callback) => {
  let host = "";
  try { host = new URL(url).hostname; } catch { /* bad url */ }
  if (devHost(host)) { event.preventDefault(); callback(true); return; }
  certProblem = `${host} has a certificate the Mac does not trust (${error})`;
  callback(false);
});
app.on("select-client-certificate", (event, wc, url, list, callback) => { event.preventDefault(); callback(); });   // never present one of his certificates
app.on("login", (event, wc, details, authInfo, callback) => { event.preventDefault(); callback(); });                // never answer a password prompt
app.on("window-all-closed", () => { /* finish() decides when to quit */ });

const plain = {
  "-105": "the web address could not be found (DNS lookup failed); it may need the company network or VPN",
  "-102": "the connection was refused: nothing is running at that address",
  "-106": "the Mac is offline",
  "-109": "the address could not be reached",
  "-118": "the connection timed out",
  "-7": "the connection timed out",
  "-101": "the connection was reset",
  "-100": "the server closed the connection",
  "-6": "the file was not found",
  "-21": "the network changed while loading",
  "-137": "the web address could not be found (DNS lookup failed); it may need the company network or VPN",
  "-130": "a proxy refused the connection",
  "-310": "the page redirected too many times",
  "-324": "the server sent an empty response",
};
function failText(code, desc, url) {
  if (certProblem) return `The page did not load: ${certProblem}.`;
  if (code <= -200 && code > -300) return `The page did not load: its certificate was rejected (${desc}).`;
  return `The page did not load: ${plain[String(code)] || desc || "unknown network error"} (${desc || code}).`;
}

const COOKIE = `(() => { let n = 0; for (const b of document.querySelectorAll("button, [role=button], a[role=button]")) { const t = (b.textContent || "").trim();
  if (/^(let'?s go!?|accept( all)?( cookies)?|allow all( cookies)?|got it!?|i agree|agree|i understand|ok(ay)?|close)$/i.test(t) && b.offsetParent !== null) { b.click(); n++; if (n > 1) break; } } return n; })()`;
const SCROLL = `(async () => { const s = document.scrollingElement || document.documentElement;
  const max = Math.min(Math.max(s.scrollHeight, document.body ? document.body.scrollHeight : 0), ${CAP});
  for (let y = 0; y < max; y += 700) { window.scrollTo(0, y); await new Promise(r => setTimeout(r, 110)); }
  window.scrollTo(0, max); await new Promise(r => setTimeout(r, 350)); window.scrollTo(0, 0); return max; })()`;
const MEASURE = `(() => { const d = document.documentElement, b = document.body, s = document.scrollingElement || d;
  const h = Math.max(s.scrollHeight, d.scrollHeight, d.offsetHeight, b ? b.scrollHeight : 0, b ? b.offsetHeight : 0);
  const txt = (b && b.innerText) || "";
  return { h, title: document.title || "", len: txt.replace(/\\s+/g, " ").trim().length,
    pw: !!document.querySelector("input[type=password]"),
    email: !!document.querySelector("input[type=email], input[autocomplete=username], input[name*=email i], input[id*=email i]"),
    signin: /\\b(sign[ -]?in|log[ -]?in|continue with (google|email|sso)|single sign-on)\\b/i.test(txt.slice(0, 4000)) }; })()`;

function isLoginWall(finalUrl, m) {
  let u;
  try { u = new URL(finalUrl); } catch { return false; }
  const host = u.hostname, p = u.pathname.toLowerCase();
  if (/^(accounts\.google\.com|login\.microsoftonline\.com|login\.live\.com|appleid\.apple\.com|github\.com)$/.test(host) && /login|signin|session|servicelogin|oauth|authorize|^\/$|^\/v3\/signin/.test(p + u.search.toLowerCase())) return true;
  if (/(^|\.)okta\.com$|(^|\.)auth0\.com$|(^|\.)onelogin\.com$/.test(host)) return true;
  if (/(^|\/)(login|log-in|signin|sign-in|sso|auth|oauth|authorize)(\/|$)/.test(p)) return true;
  if (/^(sign[ -]?in|log[ -]?in|login)\b/i.test(m.title.trim())) return true;
  if ((m.pw || m.email) && m.signin && m.len < 2500) return true;
  return false;
}

async function run() {
  let url;
  try { url = target(process.env.SHOT_URL); } catch (e) { return finish(e.message); }
  const prefix = path.resolve(String(process.env.SHOT_OUT || "").replace(/^~(?=\/|$)/, os.homedir()));
  if (!process.env.SHOT_OUT) return finish("No output prefix was given.");
  try { fs.mkdirSync(path.dirname(prefix), { recursive: true }); } catch { return finish(`Cannot write pictures into ${path.dirname(prefix)}.`); }
  const topFile = prefix + "-top.png", fullFile = prefix + "-full.jpg";
  for (const f of [topFile, fullFile]) { try { fs.unlinkSync(f); } catch { /* none yet */ } }

  const ses = session.fromPartition(`shot-${process.pid}`, { cache: false });     // in memory only: no cookies kept
  ses.setUserAgent(ses.getUserAgent().replace(/ agents-shot\/\S+/i, "").replace(/ Electron\/\S+/, ""));
  ses.setPermissionRequestHandler((wc, perm, cb) => cb(false));
  ses.setPermissionCheckHandler(() => false);
  ses.on("will-download", e => e.preventDefault());

  const win = new BrowserWindow({
    show: false, frame: false, width: W, height: H, useContentSize: true, paintWhenInitiallyHidden: true, skipTaskbar: true, focusable: false,
    webPreferences: { offscreen: true, session: ses, sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false, spellcheck: false,
      preload: path.join(__dirname, "preload.js"), webviewTag: false, safeDialogs: true },
  });
  const wc = win.webContents;
  wc.setAudioMuted(true);
  wc.setFrameRate(30);
  wc.setWindowOpenHandler(() => ({ action: "deny" }));
  wc.on("will-prevent-unload", e => e.preventDefault());
  wc.on("render-process-gone", (e, d) => finish(`The page crashed while loading (${d.reason}).`));

  const dbg = wc.debugger;
  try {
    dbg.attach("1.3"); log("attached");
    dbg.sendCommand("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false }).then(() => log("emulated")).catch(e => log("emu fail", e.message));
  } catch (e) { return finish(`Could not set up the picture tool (${e.message}).`); }

  let committed = false, failure = null;
  wc.on("did-navigate", (e, u, code) => { committed = true; result.http_status = code || null; });
  const loaded = new Promise(resolve => {
    const t = setTimeout(() => resolve("slow"), LOAD_MS);
    wc.once("did-finish-load", () => { clearTimeout(t); resolve("load"); });
    wc.on("did-fail-load", (e, code, desc, u, isMain) => {
      if (!isMain || code === -3) return;               // -3 = superseded by a redirect
      failure = failText(code, desc, u);
      clearTimeout(t); resolve("fail");
    });
  });
  wc.loadURL(url).catch(() => { /* reported through did-fail-load */ });
  const how = await loaded; log("loaded", how, committed);
  if (how === "fail" || failure) return finish(failure);
  if (!committed) return finish(`The page did not start loading within ${LOAD_MS / 1000} seconds.`);

  try {
    await within(dbg.sendCommand("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false }), 4000, "emulation").catch(() => 0);
    await wait(1000);
    await within(wc.executeJavaScript(COOKIE), 3000, "cookie").catch(() => 0);
    await within(wc.executeJavaScript(SCROLL), 14000, "scroll").catch(() => 0);
    await wait(700);
    await within(wc.executeJavaScript(COOKIE), 3000, "cookie").catch(() => 0);
    await wait(500);

    log("settled"); const m = await within(wc.executeJavaScript(MEASURE), 5000, "measure");
    result.final_url = wc.getURL();
    result.title = m.title || wc.getTitle() || "";
    if (/^file:/i.test(result.final_url)) result.http_status = null;
    const height = Math.max(H, Math.ceil(m.h || 0));
    result.page_height = height;
    result.screens = Math.round((height / H) * 10) / 10;
    result.capped = height > CAP;
    result.login_wall = isLoginWall(result.final_url, m);

    log("measured", JSON.stringify(m)); const top = await within(dbg.sendCommand("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: false }), 15000, "top");
    const topImg = nativeImage.createFromBuffer(Buffer.from(top.data, "base64"));
    if (topImg.isEmpty()) return finish("The first-screen picture came out empty.");
    fs.writeFileSync(topFile, topImg.getSize().width === W ? Buffer.from(top.data, "base64") : topImg.resize({ width: W, height: H, quality: "best" }).toPNG());

    log("top done"); const clipH = Math.min(height, CAP);
    const full = await within(dbg.sendCommand("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: true, clip: { x: 0, y: 0, width: W, height: clipH, scale: 1 } }), 25000, "full");
    const fullImg = nativeImage.createFromBuffer(Buffer.from(full.data, "base64"));
    if (fullImg.isEmpty()) return finish("The whole-page picture came out empty.");
    fs.writeFileSync(fullFile, fullImg.resize({ width: 720, quality: "best" }).toJPEG(70));

    result.top = topFile;
    result.full = fullFile;
    result.ok = true;
    finish("");
  } catch (e) {
    finish(`Could not take the pictures (${e.message === "top" || e.message === "full" ? "the capture took too long" : e.message}).`);
  }
}

app.whenReady().then(run).catch(e => finish(`The picture tool failed to start (${e.message}).`));
