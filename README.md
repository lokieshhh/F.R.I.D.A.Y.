# FRIDAY — Local Windows Assistant (`qwen3:8b` + `qwen3-vl:4b` + 3D Neural Orb)

A local Windows desktop assistant named **FRIDAY** with a **Three.js 3D neural-brain popup** (`electron-popup\`), female British voice (`en-GB-SoniaNeural` + offline **Kokoro** fallback), and Windows System Tray icon.

## Launch
Double-click **[Start FRIDAY 3D.vbs](Start%20FRIDAY%203D.vbs)** (starts both the Electron 3D orb and Python backend).
- **Say `"FRIDAY"`** or press **`Ctrl + Space`** or hold **`F8`** (`>= 0.45s`) anywhere on Windows.
- **Interrupt:** Press **`Ctrl + Space`**, hold **`F8`**, or speak clearly to stop playback & LLM generation immediately.
- **Tray icon (`F`):** Toggle wake word, clear GPU VRAM (Gaming Mode), or Quit both processes.

## Useful Commands
- `.\.venv\Scripts\python.exe main.py --text` — Terminal chat mode
- `.\.venv\Scripts\python.exe main.py --test-mic` — Microphone + Whisper level check
- `.\.venv\Scripts\python.exe test_voices.py` — Audition configured British voices
- `.\.venv\Scripts\python.exe test_friday.py` — Run unit tests
