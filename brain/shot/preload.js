// Runs before the page: silence alert/confirm/prompt/print so no dialog can ever appear.
"use strict";
const { contextBridge } = require("electron");
try {
  contextBridge.executeInMainWorld({
    func: () => {
      window.alert = () => {};
      window.confirm = () => false;
      window.prompt = () => null;
      window.print = () => {};
    },
  });
} catch { /* nothing to silence */ }
