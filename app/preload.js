// The small bridge between the Agents page and the desktop app around it:
// the page can ask for a native notification, and the app's menus can send the page a command.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("agentsApp", {
  notify: note => ipcRenderer.send("notify", { title: String(note.title || "").slice(0, 120), body: String(note.body || "").slice(0, 300), pid: Number(note.pid) || 0 }),
  onCommand: handler => ipcRenderer.on("command", (event, name, arg) => handler(String(name), arg)),
  // The preview pane: show a live page over a rectangle of the window, hide it, reload it, go back.
  preview: msg => ipcRenderer.send("preview", msg),
  // A small picture of a page, for the gallery (a data URL, or null if the page would not load).
  thumb: (url, again) => ipcRenderer.invoke("thumb", String(url), Boolean(again)),
  // Open (or bring forward) the window for one named set of folders.
  openWindow: ws => ipcRenderer.send("open-window", String(ws || "")),
});
