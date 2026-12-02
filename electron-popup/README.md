# FRIDAY Electron Popup UI (Three.js Neural Brain)

A separate transparent, frameless, always-on-top Windows desktop popup built with **Electron + Three.js + WebSocket** that connects to your existing Python FRIDAY backend without modifying or rewriting it.

## Features
- **Transparent, Frameless, Always-on-Top:** Appears at the top-center of your primary display without stealing keyboard focus, with a full multi-line caption card beneath the orb.
- **Smooth Open/Close Transition:** Fades in and scales from `92% → 100%` over `250ms` (`cubic-bezier(0.16, 1, 0.3, 1)`), and reverses cleanly on `idle`. Respects Windows `prefers-reduced-motion`.
- **Three.js Glowing Neural Brain Orb (Soft Blue-Cyan):**
  - `listening` — Pulses dynamically with live microphone volume (via Web Audio `AnalyserNode` or `"volume"` sent over WebSocket).
  - `thinking` — Smooth rotational swirl across neural nodes and volumetric dust.
  - `speaking` — Outward radial ripples and expanding energy rings.
  - `idle` — Smooth fade/scale out and hides the window.
- **Global Hotkey:** Press **`Ctrl + Space`** anywhere on Windows to toggle show/hide.
- **Localhost WebSocket Server:** Listens on `ws://127.0.0.1:8765` (override port with `FRIDAY_WS_PORT`).

---

## Exact Steps to Run on Windows

1. **Open PowerShell and enter the popup folder:**
   ```powershell
   cd C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant\electron-popup
   ```

2. **Install Node dependencies (`electron`, `three`, `ws`):**
   ```powershell
   npm install
   ```
   *(If npm 12+ blocks `electron`'s postinstall script with an `allowScripts` warning, run `node node_modules\electron\install.js` once.)*

3. **Start the Electron popup UI:**
   ```powershell
   npm start
   ```
   The window starts hidden in the background. Press **`Ctrl + Space`** anywhere on Windows to toggle it on/off.

4. **Test all 4 states (`listening` → `thinking` → `speaking` → `idle`) in a second PowerShell window:**
   ```powershell
   cd C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant\electron-popup
   npm run test:ws
   ```

---

## Connecting Your Existing Python FRIDAY Backend

Your Python backend can push state updates to `ws://127.0.0.1:8765` using JSON:

```json
{"state": "listening"}
{"state": "listening", "volume": 0.45}
{"state": "thinking", "text": "Thinking..."}
{"state": "speaking", "text": "Right away, Sir."}
{"state": "idle"}
```

Optional tiny Python helper (`pip install websockets` or `websocket-client`) to send events from Python without rewriting FRIDAY:

```python
from websockets.sync.client import connect
import json

with connect("ws://127.0.0.1:8765") as ws:
    ws.send(json.dumps({"state": "listening"}))
```
