"""Female British TTS module for FRIDAY: edge-tts primary, Kokoro offline fallback, streaming & interruptible."""

from __future__ import annotations

import asyncio
import io
import json
import queue
import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np

import ws_bridge

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "tts_config.json"

DEFAULT_TTS_CONFIG: dict[str, Any] = {
    "engine": "edge-tts",
    "speed": 1.07,
    "volume": 0.9,
    "edge_voice": "en-GB-SoniaNeural",
    "edge_alternatives": ["en-GB-LibbyNeural", "en-GB-MaisieNeural", "en-IE-EmilyNeural"],
    "kokoro_voice": "bf_emma",
    "kokoro_alternatives": ["bf_isabella", "bf_lily"],
    "kokoro_model_path": "models/kokoro-v1.0.onnx",
    "kokoro_voices_path": "models/voices-v1.0.bin",
    "fallback_to_kokoro": True,
    "sapi_fallback": True,
    "websocket_enabled": True,
}

_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.IGNORECASE | re.DOTALL)
_TOOLCALL_RE = re.compile(
    r"<tool_?call\b.*?(?:</tool_?call>?|$)",
    re.IGNORECASE | re.DOTALL,
)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```|```[\s\S]*$")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_FORMAT_RE = re.compile(r"[*_~>#]+")
_BULLET_RE = re.compile(r"(?m)^\s*(?:[-*+]|\d+\.)\s+")
_EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)(?<=[.!?])\s+(?=[A-Z0-9\"'(])|(?<=[.!?])\n+")

_kokoro_lock = threading.Lock()
_kokoro_instance = None
_active_interrupt = threading.Event()
_speaking_event = threading.Event()
_playing_audio_event = threading.Event()
_playback_lock = threading.Lock()
_state_lock = threading.Lock()
_generation_id = 0


def load_tts_config() -> dict[str, Any]:
    """Load tts_config.json fresh so changes take effect without touching code."""
    cfg = dict(DEFAULT_TTS_CONFIG)
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as exc:
            print(f"[tts] Failed to parse tts_config.json ({exc}); using defaults.")
    return cfg


def clean_text_for_speech(text: str) -> str:
    """Strip <think>/<toolcall> tags, code blocks, markdown, URLs, and emojis for natural spoken output."""
    if not text:
        return ""
    cleaned = _THINK_RE.sub(" ", text)
    cleaned = _TOOLCALL_RE.sub(" ", cleaned)

    had_code_block = bool(_CODE_BLOCK_RE.search(cleaned))
    if had_code_block:
        cleaned = _CODE_BLOCK_RE.sub(" I've put the code on screen. ", cleaned)

    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("link", cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BULLET_RE.sub("", cleaned)
    cleaned = _MD_FORMAT_RE.sub("", cleaned)
    cleaned = _EMOJI_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def split_sentences(text: str) -> list[str]:
    """Split cleaned text into speakable sentence chunks."""
    if not text.strip():
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text.strip()) if p.strip()]
    return parts


def _rate_percent_str(speed: float) -> str:
    pct = int(round((float(speed) - 1.0) * 100))
    return f"{pct:+d}%"


def _decode_mp3_bytes(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode edge-tts MP3 bytes to mono float32 PCM using PyAV (no external ffmpeg needed)."""
    import av

    with av.open(io.BytesIO(mp3_bytes), format="mp3") as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="flt", layout="mono", rate=24000)
        chunks: list[np.ndarray] = []
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                arr = out.to_ndarray()
                chunks.append(arr.reshape(-1).astype(np.float32))
        if not chunks:
            return np.zeros(0, dtype=np.float32), 24000
        return np.concatenate(chunks), 24000


def _synthesize_edge_tts(text: str, voice: str, speed: float) -> tuple[np.ndarray, int]:
    """Synthesize speech via Microsoft Edge Neural TTS (online)."""
    import edge_tts

    async def _run() -> bytes:
        comm = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=_rate_percent_str(speed),
            connect_timeout=3,
            receive_timeout=10,
            max_retries=0,
        )
        buf = bytearray()
        async for chunk in comm.stream():
            if _active_interrupt.is_set():
                break
            if chunk.get("type") == "audio":
                buf.extend(chunk["data"])
        return bytes(buf)

    mp3 = asyncio.run(asyncio.wait_for(_run(), timeout=8.0))
    if not mp3:
        return np.zeros(0, dtype=np.float32), 24000
    return _decode_mp3_bytes(mp3)


def _get_kokoro(cfg: dict[str, Any]):
    """Lazy-load Kokoro ONNX engine cleanly."""
    global _kokoro_instance
    with _kokoro_lock:
        if _kokoro_instance is not None:
            return _kokoro_instance
        from kokoro_onnx import Kokoro

        model_path = Path(cfg["kokoro_model_path"])
        voices_path = Path(cfg["kokoro_voices_path"])
        if not model_path.is_absolute():
            model_path = BASE_DIR / model_path
        if not voices_path.is_absolute():
            voices_path = BASE_DIR / voices_path
        if not model_path.exists() or not voices_path.exists():
            raise FileNotFoundError(
                f"Kokoro files missing: expected {model_path} and {voices_path}"
            )
        _kokoro_instance = Kokoro(str(model_path), str(voices_path))
        return _kokoro_instance


def _synthesize_kokoro(text: str, voice: str, speed: float, cfg: dict[str, Any]) -> tuple[np.ndarray, int]:
    """Synthesize speech locally via Kokoro ONNX (offline)."""
    kokoro = _get_kokoro(cfg)
    samples, sr = kokoro.create(text, voice=voice, speed=float(speed), lang="en-gb")
    return np.asarray(samples, dtype=np.float32).reshape(-1), int(sr)


def _speak_sapi_fallback(text: str, speed: float, volume: float) -> None:
    """Last-resort offline Windows SAPI5 female voice fallback if edge-tts and Kokoro are unavailable."""
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        for candidate in voice.GetVoices():
            desc = str(candidate.GetDescription()).lower()
            if "hazel" in desc or "zira" in desc or "sonia" in desc or "libby" in desc:
                voice.Voice = candidate
                break
        voice.Rate = max(-10, min(10, int(round((float(speed) - 1.0) * 15))))
        voice.Volume = max(0, min(100, int(round(float(volume) * 100))))
        voice.Speak(text, 0)
    except Exception as exc:
        print(f"[tts] All TTS backends unavailable ({exc}).")


def _synthesize_sentence(
    sentence: str,
    cfg: dict[str, Any],
    engine_override: str | None = None,
    voice_override: str | None = None,
) -> tuple[np.ndarray, int] | None:
    """Synthesize one sentence using configured engine with automatic offline Kokoro fallback."""
    engine = (engine_override or cfg.get("engine") or "edge-tts").strip().lower()
    speed = float(cfg.get("speed", 1.07))

    if engine == "edge-tts":
        voice = voice_override or cfg.get("edge_voice", "en-GB-SoniaNeural")
        try:
            return _synthesize_edge_tts(sentence, voice, speed)
        except Exception as exc:
            print(f"[tts] edge-tts unavailable ({exc}); falling back to Kokoro...")
            if cfg.get("fallback_to_kokoro", True):
                kokoro_voice = cfg.get("kokoro_voice", "bf_emma")
                try:
                    return _synthesize_kokoro(sentence, kokoro_voice, speed, cfg)
                except Exception as k_exc:
                    print(f"[tts] Kokoro fallback unavailable ({k_exc}).")
            return None

    if engine == "kokoro":
        voice = voice_override or cfg.get("kokoro_voice", "bf_emma")
        try:
            return _synthesize_kokoro(sentence, voice, speed, cfg)
        except Exception as exc:
            print(f"[tts] Kokoro unavailable ({exc}).")
            return None

    return None


def _play_pcm_interruptible(samples: np.ndarray, sample_rate: int, volume: float) -> None:
    """Play PCM audio in 40ms frames so stop() interrupts almost instantaneously."""
    if samples.size == 0 or _active_interrupt.is_set():
        return
    import sounddevice as sd

    scaled = np.clip(samples * float(volume), -1.0, 1.0).astype(np.float32)
    block = max(256, int(sample_rate * 0.04))

    _playing_audio_event.set()
    try:
        with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32") as stream:
            idx = 0
            total = scaled.shape[0]
            while idx < total and not _active_interrupt.is_set():
                chunk = scaled[idx : idx + block]
                stream.write(chunk.reshape(-1, 1))
                idx += block
    finally:
        _playing_audio_event.clear()


def is_speaking() -> bool:
    """Return True while FRIDAY is generating/speaking audio."""
    return _speaking_event.is_set()


def is_playing_audio() -> bool:
    """Return True only while PCM audio is actively playing to speakers/headphones."""
    return _playing_audio_event.is_set()


def stop() -> None:
    """Interrupt any ongoing or queued TTS playback immediately."""
    global _generation_id
    with _state_lock:
        _generation_id += 1
        _active_interrupt.set()


def _emit_ws(cfg: dict[str, Any], state: str, text: str | None = None) -> None:
    if cfg.get("websocket_enabled", True):
        ws_bridge.emit(state, text=text)


def speak_stream(
    sentences_iter: Iterable[str],
    wait: bool = True,
    engine_override: str | None = None,
    voice_override: str | None = None,
    emit_ws: bool = True,
    emit_idle_on_end: bool = True,
    display_text: str | None = None,
    on_done: Callable[[bool], None] | None = None,
) -> None:
    """Synthesize and play sentences as they arrive, prefetching the next sentence in parallel."""
    global _generation_id
    with _state_lock:
        _generation_id += 1
        my_gen = _generation_id
        _active_interrupt.clear()

    def _runner() -> None:
        cfg = load_tts_config()
        volume = float(cfg.get("volume", 0.9))
        speed = float(cfg.get("speed", 1.07))

        with _playback_lock:
            if _generation_id != my_gen or _active_interrupt.is_set():
                _speaking_event.clear()
                if on_done:
                    on_done(True)
                return

            _speaking_event.set()
            audio_q: queue.Queue[tuple[str, tuple[np.ndarray, int] | None] | None] = queue.Queue(maxsize=4)
            started_speaking = False

            def _synth_worker() -> None:
                try:
                    for raw_sentence in sentences_iter:
                        if _active_interrupt.is_set() or _generation_id != my_gen:
                            break
                        cleaned = clean_text_for_speech(raw_sentence)
                        if not cleaned:
                            continue
                        pcm = _synthesize_sentence(
                            cleaned, cfg, engine_override=engine_override, voice_override=voice_override
                        )
                        if _active_interrupt.is_set() or _generation_id != my_gen:
                            break
                        audio_q.put((cleaned, pcm))
                finally:
                    audio_q.put(None)

            synth_thread = threading.Thread(target=_synth_worker, daemon=True)
            synth_thread.start()

            try:
                while True:
                    item = audio_q.get()
                    if item is None:
                        break
                    if _active_interrupt.is_set() or _generation_id != my_gen:
                        continue
                    sentence_text, pcm = item
                    if not started_speaking:
                        started_speaking = True
                        if emit_ws:
                            _emit_ws(cfg, "speaking", text=display_text or sentence_text)

                    if pcm is not None and pcm[0].size > 0:
                        _play_pcm_interruptible(pcm[0], pcm[1], volume)
                    elif cfg.get("sapi_fallback", True) and not _active_interrupt.is_set() and _generation_id == my_gen:
                        _speak_sapi_fallback(sentence_text, speed, volume)
            finally:
                interrupted = _active_interrupt.is_set() or _generation_id != my_gen
                if _generation_id == my_gen:
                    _speaking_event.clear()
                if emit_ws and emit_idle_on_end and started_speaking and _generation_id == my_gen:
                    _emit_ws(cfg, "idle")
                if on_done:
                    on_done(interrupted)

    if wait:
        _runner()
    else:
        _speaking_event.set()
        threading.Thread(target=_runner, daemon=True).start()


def speak(
    text: str,
    wait: bool = True,
    engine_override: str | None = None,
    voice_override: str | None = None,
    emit_ws: bool = True,
    emit_idle_on_end: bool = True,
) -> None:
    """Clean text, split into sentences, and speak aloud in FRIDAY's female British voice."""
    cleaned = clean_text_for_speech(text)
    if not cleaned:
        return
    sentences = split_sentences(cleaned) or [cleaned]
    speak_stream(
        sentences,
        wait=wait,
        engine_override=engine_override,
        voice_override=voice_override,
        emit_ws=emit_ws,
        emit_idle_on_end=emit_idle_on_end,
        display_text=cleaned,
    )
