"""Central configuration for FRIDAY, the local Windows desktop assistant."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "assistant.db"

ASSISTANT_NAME = "FRIDAY"
DEFAULT_USER_NAME = "Sir"

# LLM & Vision (Ollama on RTX 5060 8GB VRAM)
OLLAMA_BASE_URL = "http://localhost:11434"
MODEL_NAME = "qwen3:8b"
VISION_MODEL_NAME = "qwen3-vl:4b"
NUM_CTX = 4096          # Fits comfortably in 8GB VRAM with fast KV evaluation
NUM_PREDICT = 140       # Keeps spoken replies crisp and fast
TEMPERATURE = 0.72      # Articulate, witty, natural phrasing
REPEAT_PENALTY = 1.22
TOP_P = 0.9
KEEP_ALIVE = "10m"
ENABLE_THINKING = False

# Speech-to-Text (faster-whisper on Ryzen CPU, 0 GPU VRAM; override via stt_config.json, vocab.txt, corrections.json)
WHISPER_MODEL = "small.en"         # Options: "small.en" (recommended zero-lag), "small", "medium", "large-v3-turbo"
WHISPER_WAKE_MODEL = "tiny.en"
WHISPER_LANGUAGE = "en"            # Set None for auto-detect, or "en" for English
WHISPER_DEVICE = "cpu"             # "cpu" keeps RTX 5060 VRAM dedicated to Ollama; "auto" uses CUDA if libs installed
WHISPER_COMPUTE_TYPE = "int8"
WHISPER_CPU_THREADS = 6
WHISPER_COMMAND_PROMPT = (
    "Voice commands for FRIDAY assistant by Lokesh. "
    "Common words: YouTube, Spotify, Chrome, Notepad, VS Code, PowerShell, pause, mute, timer, weather."
)

# Audio & End-of-Speech Detection (16 kHz mono + Silero VAD)
MIC_DEVICE = None
MIC_PREFER_BUILTIN = True          # Keeps Bluetooth neckbands in crisp Stereo mode (avoids HFP call mode)
SAMPLE_RATE = 16000
MAX_RECORD_SECONDS = 18.0
SILENCE_DURATION_SEC = 0.90
SHORT_UTTERANCE_SILENCE_SEC = 0.70
MIN_SPEECH_RMS = 0.0018
NOISE_MULTIPLIER = 3.0
FOLLOW_UP_WINDOW_SEC = 5.0
VAD_SPEECH_THRESHOLD = 0.45
BARGE_IN_ENABLED = True

# Activation
WAKE_WORD_ENABLED = True
WAKE_ALIASES = ("friday",)
HOLD_TO_TALK_KEY = "f8"
HOLD_ACTIVATION_DELAY = 0.45

SYSTEM_PROMPT = (
    f"You are {ASSISTANT_NAME}, a calm, sharp, articulate British personal AI running locally on Windows.\n"
    "Voice & Style:\n"
    "- User input is voice-transcribed and may contain speech-to-text errors or misheard names; infer intent from context, and ask a short clarifying question when truly ambiguous.\n"
    "- Speak in 1-3 crisp, natural sentences with varied British phrasing. "
    "Avoid repeating your previous openers (never default to 'Right away' or canned butler catchphrases).\n"
    "- Only refer to time of day or sleep when it actually matches the current local time header.\n"
    "- You know the user's name is {USER}, but use it sparingly—only occasionally for greetings or emphasis, never every reply.\n"
    "- Subtle dry wit at most once per reply. Be direct and honest.\n"
    "- No emojis, no markdown lists, and never read code aloud.\n"
    "- Use tools proactively when the user asks to act on Windows, fetch live facts, inspect the screen, or manage memory.\n"
    "- For multi-step requests, execute each needed tool step by step in sequence before giving a crisp summary."
)

# Minimal diverse formatting cues (kept lean to prevent template repetition)
FEW_SHOT_EXAMPLES: tuple[tuple[str, str], ...] = (
    (
        "What is 18 percent of 2450?",
        "441, exact.",
    ),
    (
        "Delete everything on my desktop.",
        "That would be permanent. Confirm which folder you actually want cleared, or back it up first.",
    ),
)
