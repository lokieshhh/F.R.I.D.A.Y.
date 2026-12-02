const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("fridayUI", {
  onState: (handler) => {
    ipcRenderer.on("friday-state", (_event, payload) => handler(payload));
  },
  notifyReady: () => ipcRenderer.send("friday-ready"),
});
