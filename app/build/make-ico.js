// Turns build/icon-1024.png (drawn by make-icon.js) into the Windows icon build/Agents.ico, and writes
// win-icon.png beside main.js for the window and the tray. Run with electron (build-win.ps1 does).
// An .ico file is a small header plus the same picture at several sizes; each size is stored as a PNG.
const { app, nativeImage } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

app.dock && app.dock.hide();
app.whenReady().then(() => {
  const src = nativeImage.createFromPath(path.join(__dirname, "icon-1024.png"));
  if (src.isEmpty()) {
    console.error("build/icon-1024.png is missing or unreadable; run make-icon.js first.");
    app.exit(1);
    return;
  }
  const sizes = [16, 24, 32, 48, 64, 128, 256];
  const pngs = sizes.map(s => src.resize({ width: s, height: s, quality: "best" }).toPNG());
  const head = Buffer.alloc(6 + 16 * sizes.length);
  head.writeUInt16LE(0, 0);               // reserved
  head.writeUInt16LE(1, 2);               // 1 = icon
  head.writeUInt16LE(sizes.length, 4);
  let offset = head.length;
  sizes.forEach((s, i) => {
    const e = 6 + 16 * i;
    head.writeUInt8(s >= 256 ? 0 : s, e);       // width (0 means 256)
    head.writeUInt8(s >= 256 ? 0 : s, e + 1);   // height
    head.writeUInt8(0, e + 2);                  // colours in palette: none
    head.writeUInt8(0, e + 3);                  // reserved
    head.writeUInt16LE(1, e + 4);               // colour planes
    head.writeUInt16LE(32, e + 6);              // bits per pixel
    head.writeUInt32LE(pngs[i].length, e + 8);
    head.writeUInt32LE(offset, e + 12);
    offset += pngs[i].length;
  });
  fs.writeFileSync(path.join(__dirname, "Agents.ico"), Buffer.concat([head, ...pngs]));
  fs.writeFileSync(path.join(__dirname, "..", "win-icon.png"), pngs[sizes.indexOf(256)]);
  console.log("Wrote build/Agents.ico and win-icon.png");
  app.quit();
});
