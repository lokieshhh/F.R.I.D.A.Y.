const path = require("path");
const { app, BrowserWindow, globalShortcut, ipcMain, screen } = require("electron");
const { WebSocketServer } = require("ws");

const WINDOW_WIDTH = 560;
const WINDOW_HEIGHT = 440;
const TOP_MARGIN = 10;
const WS_HOST = "127.0.0.1";
const WS_PORT = Number(process.env.FRIDAY_WS_PORT || 8765);
const HOTKEY = "CommandOrControl+Space";
const VALID_STATES = new Set(["listening", "thinking", "speaking", "idle", "shutdown"]);

let mainWindow = null;
let wss = null;
let hideTimer = null;
let isPopupVisible = false;
let currentState = "idle";
let manualHideUntil = 0;

function getTopCenterBounds() {
  const { workArea } = screen.getPrimaryDisplay();
  const x = workArea.x + Math.round((workArea.width - WINDOW_WIDTH) / 2);
  const y = workArea.y + TOP_MARGIN;
  return { x, y, width: WINDOW_WIDTH, height: WINDOW_HEIGHT };
}

function createWindow() {
  const bounds = getTopCenterBounds();
  mainWindow = new BrowserWindow({
    ...bounds,
    transparent: true,
    frame: false,
    alwaysOnTop: true,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    skipTaskbar: true,
    hasShadow: false,
    focusable: false,
    show: false,
    backgroundColor: "#00000000",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });

  mainWindow.setAlwaysOnTop(true, "screen-saver");
  mainWindow.setIgnoreMouseEvents(true, { forward: true });
  mainWindow.loadFile(path.join(__dirname, "index.html"));

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

function showPopup(state = "listening", extra = {}) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (hideTimer) {
    clearTimeout(hideTimer);
    hideTimer = null;
  }

  const bounds = getTopCenterBounds();
  mainWindow.setBounds(bounds);
  mainWindow.setAlwaysOnTop(true, "screen-saver");

  if (!isPopupVisible) {
    isPopupVisible = true;
    mainWindow.showInactive();
  }
  currentState = state;
  mainWindow.webContents.send("friday-state", { state, visible: true, ...extra });
}

function hidePopup() {
  if (!mainWindow || mainWindow.isDestroyed() || !isPopupVisible) return;
  currentState = "idle";
  mainWindow.webContents.send("friday-state", { state: "idle", visible: false });

  if (hideTimer) clearTimeout(hideTimer);
  hideTimer = setTimeout(() => {
    isPopupVisible = false;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.hide();
    }
  }, 270);
}

function broadcastEvent(payload) {
  if (!wss) return;
  const msg = JSON.stringify(payload);
  for (const client of wss.clients) {
    if (client.readyState === 1) {
      client.send(msg);
    }
  }
}

function togglePopup() {
  if (isPopupVisible) {
    manualHideUntil = Date.now() + 1200;
    hidePopup();
    broadcastEvent({ event: "deactivate" });
  } else {
    manualHideUntil = 0;
    showPopup("listening", { text: "Listening..." });
    broadcastEvent({ event: "activate" });
  }
}

function startWebSocketServer() {
  wss = new WebSocketServer({ host: WS_HOST, port: WS_PORT });
  wss.on("listening", () => {
    console.log(`[friday-ui] WebSocket listening on ws://${WS_HOST}:${WS_PORT}`);
  });

  wss.on("connection", (socket) => {
    socket.send(JSON.stringify({ type: "hello", state: currentState, port: WS_PORT }));

    socket.on("message", (raw) => {
      let msg;
      try {
        msg = JSON.parse(raw.toString("utf8"));
      } catch {
        return;
      }
      const nextState = typeof msg.state === "string" ? msg.state.toLowerCase() : "";
      if (!VALID_STATES.has(nextState)) return;

      if (nextState === "shutdown") {
        app.quit();
        return;
      }
      if (nextState === "idle") {
        hidePopup();
      } else {
        if (Date.now() < manualHideUntil) return;
        showPopup(nextState, {
          volume: typeof msg.volume === "number" ? msg.volume : undefined,
          text: typeof msg.text === "string" ? msg.text : undefined,
          keepText: Boolean(msg.keepText),
        });
      }
    });
  });

  wss.on("error", (err) => {
    console.error("[friday-ui] WebSocket error:", err.message);
  });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.whenReady().then(() => {
    createWindow();
    startWebSocketServer();

    const ok = globalShortcut.register(HOTKEY, togglePopup);
    if (!ok) {
      console.warn(`[friday-ui] Could not register hotkey ${HOTKEY}`);
    } else {
      console.log(`[friday-ui] Hotkey ${HOTKEY} registered (toggle show/hide).`);
    }

    ipcMain.on("friday-ready", () => {});

    screen.on("display-metrics-changed", () => {
      if (mainWindow && !mainWindow.isDestroyed() && isPopupVisible) {
        mainWindow.setBounds(getTopCenterBounds());
      }
    });
  });

  app.on("will-quit", () => {
    globalShortcut.unregisterAll();
    if (wss) {
      try {
        wss.close();
      } catch {
        // ignore
      }
    }
  });

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
}
