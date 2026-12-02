# FRIDAY Speech-to-Text (faster-whisper + VAD + Custom Vocab & Corrections)

Speech recognition happens in `speech.py` (`SpeechPipeline`) using `faster-whisper` (`ctranslate2` + bundled Silero VAD).

## Configuration Files (Edit Without Touching Code)
- **`stt_config.json`**:
  - `"model"`: `"small.en"` (default—sharper on English commands with 0 GPU VRAM/lag on Ryzen 9), `"small"`, or `"large-v3-turbo"` (requires CUDA GPU setup below).
  - `"language"`: `"en"` (English default, or `null` for auto-detect).
  - `"device"`: `"cpu"` (default, leaves all 8 GB VRAM for `qwen3:8b` and games), `"auto"`, or `"cuda"`.
  - `"vad_filter"`: `true` (ignores silence & background noise).
- **`vocab.txt`**: Custom names, tech terms, and app names (one per line). Automatically reloaded and passed as `initial_prompt` + `hotwords`.
- **`corrections.json`**: JSON dictionary mapping common mishearings to the exact target word, with fuzzy matching (`fuzzy_cutoff`: `0.85`). Automatically reloaded on change.
- **`stt_debug.log`**: Logs every spoken command as `raw=... | corrected=...` so you can spot recurring mishearings and add them to `corrections.json`.

---

## Windows GPU Setup (Optional — RTX 5060)
`faster-whisper` and `ctranslate2` are already installed in `.venv` and detect your RTX 5060, **but Windows does not currently have `cublas64_12.dll` installed**, so `device: "auto"` safely runs on CPU right now.

If you want GPU Whisper (`large-v3-turbo` or `small` on CUDA), install the CUDA runtime libraries into `.venv` first (ask before running):
```powershell
cd C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant
.\.venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```
*(Note: Your RTX 5060 has 8 GB VRAM and `qwen3:8b` uses ~5.2 GB, so `"small"` on GPU fits comfortably alongside Ollama, whereas `"large-v3-turbo"` (~1.6 GB `int8_float16`) uses most of the remaining VRAM.)*

Test microphone & STT output anytime:
```powershell
.\.venv\Scripts\python.exe main.py --test-mic
```
