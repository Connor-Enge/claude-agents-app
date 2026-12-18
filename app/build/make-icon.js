// Draws build/icon.html at 1024px and writes build/Agents.iconset (run with electron; build.sh turns it into .icns).
const { app, BrowserWindow } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
app.dock && app.dock.hide();
app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1024, height: 1024, show: false, frame: false, transparent: true,
    webPreferences: { offscreen: true } });
  await win.loadFile(path.join(__dirname, "icon.html"));
  await new Promise(r => setTimeout(r, 500));
  let img = await win.webContents.capturePage();
  if (img.getSize().width !== 1024) img = img.resize({ width: 1024, height: 1024, quality: "best" });
  const out = path.join(__dirname, "Agents.iconset");
  fs.rmSync(out, { recursive: true, force: true });
  fs.mkdirSync(out);
  fs.writeFileSync(path.join(__dirname, "icon-1024.png"), img.toPNG());
  for (const size of [16, 32, 128, 256, 512]) {
    fs.writeFileSync(path.join(out, `icon_${size}x${size}.png`), img.resize({ width: size, height: size, quality: "best" }).toPNG());
    fs.writeFileSync(path.join(out, `icon_${size}x${size}@2x.png`), img.resize({ width: size * 2, height: size * 2, quality: "best" }).toPNG());
  }
  app.quit();
});
