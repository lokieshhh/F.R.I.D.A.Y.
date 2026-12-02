# FRIDAY Female British TTS Setup (`edge-tts` + `kokoro-onnx`)

FRIDAY uses `tts.py` + `tts_config.json` to stream replies sentence-by-sentence in a calm, warm, slightly crisp British female voice (`+7%` speed by default), with automatic offline fallback to **Kokoro**, instant interruption on hotkey/speech, and `{"state":"speaking"}` / `{"state":"idle"}` WebSocket events.

## Config (`tts_config.json`)
Edit `tts_config.json` without touching any code:
- **`engine`:** `"edge-tts"` (online default) or `"kokoro"` (100% offline)
- **`edge_voice`:** `"en-GB-SoniaNeural"` *(alternatives: `"en-GB-LibbyNeural"`, `"en-GB-MaisieNeural"`, `"en-IE-EmilyNeural"`)*
- **`kokoro_voice`:** `"bf_emma"` *(alternatives: `"bf_isabella"`, `"bf_lily"`)*
- **`speed`:** `1.07` (`+7%` faster; use `1.05`–`1.10`)
- **`volume`:** `0.9` (`0.0` to `1.0`)

---

## Exact Windows Install Steps

1. **Install Python TTS packages into `.venv`:**
   ```powershell
   cd C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant
   .\.venv\Scripts\python.exe -m pip install edge-tts kokoro-onnx
   ```
   *(PyAV `av`, `onnxruntime`, `sounddevice`, and `numpy` are already installed in `.venv`.)*

2. **Download Kokoro offline model files (~350 MB total) into `models\`:**
   ```powershell
   mkdir models -Force
   Invoke-WebRequest -Uri "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx" -OutFile "models\kokoro-v1.0.onnx"
   Invoke-WebRequest -Uri "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin" -OutFile "models\voices-v1.0.bin"
   ```

3. **Compare all British voices side-by-side:**
   ```powershell
   .\.venv\Scripts\python.exe test_voices.py
   ```
   *(Or filter by engine: `test_voices.py --engine edge-tts` or `test_voices.py --engine kokoro`.)*
