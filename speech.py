"""CPU-based mic capture, strict FRIDAY wake-word + continuous follow-up listening, STT, and TTS."""

from __future__ import annotations

import ctypes
import difflib
import json
import os
import queue
import re
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np

import config
import tts

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

STT_CONFIG_PATH = config.BASE_DIR / "stt_config.json"
VOCAB_PATH = config.BASE_DIR / "vocab.txt"
CORRECTIONS_PATH = config.BASE_DIR / "corrections.json"
STT_DEBUG_LOG = config.BASE_DIR / "stt_debug.log"

_vocab_cache: tuple[float, list[str]] = (-1.0, [])
_corr_cache: tuple[float, dict[str, str]] = (-1.0, {})


def load_stt_config() -> dict[str, Any]:
    """Load stt_config.json dynamically over config.py defaults."""
    cfg: dict[str, Any] = {
        "model": config.WHISPER_MODEL,
        "wake_model": config.WHISPER_WAKE_MODEL,
        "language": config.WHISPER_LANGUAGE,
        "device": config.WHISPER_DEVICE,
        "compute_type": config.WHISPER_COMPUTE_TYPE,
        "cpu_threads": config.WHISPER_CPU_THREADS,
        "vad_filter": True,
        "vad_min_silence_ms": 350,
        "vad_speech_pad_ms": 150,
        "fuzzy_cutoff": 0.82,
    }
    if STT_CONFIG_PATH.exists():
        try:
            loaded = json.loads(STT_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as exc:
            print(f"[speech] Failed to parse stt_config.json ({exc}); using defaults.")
    return cfg


def load_vocab(path: Path | None = None) -> list[str]:
    """Auto-load custom words/phrases from vocab.txt (reloads automatically on edit)."""
    global _vocab_cache
    target = path or VOCAB_PATH
    if not target.exists():
        return []
    try:
        mtime = target.stat().st_mtime
        if path is None and _vocab_cache[0] == mtime:
            return _vocab_cache[1]
        words: list[str] = []
        seen: set[str] = set()
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            low = line.lower()
            if low not in seen:
                seen.add(low)
                words.append(line)
        if path is None:
            _vocab_cache = (mtime, words)
        return words
    except Exception:
        return []


def load_corrections(path: Path | None = None) -> dict[str, str]:
    """Auto-load mishearing -> replacement dictionary from corrections.json."""
    global _corr_cache
    target = path or CORRECTIONS_PATH
    if not target.exists():
        return {}
    try:
        mtime = target.stat().st_mtime
        if path is None and _corr_cache[0] == mtime:
            return _corr_cache[1]
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        cleaned = {
            str(k).strip().lower(): str(v).strip()
            for k, v in raw.items()
            if str(k).strip() and str(v).strip()
        }
        if path is None:
            _corr_cache = (mtime, cleaned)
        return cleaned
    except Exception as exc:
        print(f"[speech] Failed to parse corrections.json ({exc}); skipping.")
        return {}


def apply_corrections(
    raw_text: str,
    corrections: dict[str, str] | None = None,
    vocab: list[str] | None = None,
    fuzzy_cutoff: float = 0.82,
) -> str:
    """Apply exact phrase replacements + safe fuzzy matching against corrections & custom vocab."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    corr_map = load_corrections() if corrections is None else {
        str(k).strip().lower(): str(v).strip() for k, v in corrections.items() if str(k).strip()
    }
    vocab_list = load_vocab() if vocab is None else vocab

    # 1. Exact case-insensitive phrase/word replacements (longest first)
    for bad in sorted(corr_map.keys(), key=len, reverse=True):
        right = corr_map[bad]
        pattern = re.compile(rf"(?<!\w){re.escape(bad)}(?!\w)", re.IGNORECASE)
        text = pattern.sub(lambda _m, r=right: r, text)

    # 2. Fuzzy single-word cleanup against single-word correction keys & capitalized/tech vocab terms
    fuzzy_targets: dict[str, str] = {}
    for k, v in corr_map.items():
        if " " not in k and len(k) >= 4:
            fuzzy_targets[k] = v
    for term in vocab_list:
        if " " not in term and len(term) >= 4 and (any(c.isupper() for c in term) or any(c.isdigit() for c in term)):
            fuzzy_targets.setdefault(term.lower(), term)

    if not fuzzy_targets:
        return text

    target_keys = list(fuzzy_targets.keys())

    def _replace_token(match: re.Match[str]) -> str:
        word = match.group(0)
        low = word.lower()
        if len(low) < 4 or low in {v.lower() for v in fuzzy_targets.values()}:
            return word
        if low in corr_map:
            return corr_map[low]
        best_key = ""
        best_ratio = 0.0
        for candidate in target_keys:
            if abs(len(candidate) - len(low)) > 2:
                continue
            ratio = difflib.SequenceMatcher(None, low, candidate).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_key = candidate
        if best_key and best_ratio >= fuzzy_cutoff:
            return fuzzy_targets[best_key]
        return word

    return re.sub(r"\b[A-Za-z0-9']+\b", _replace_token, text)


def log_stt_debug(
    raw_text: str,
    corrected_text: str,
    model_name: str = "",
    device: str = "",
    path: Path | None = None,
) -> None:
    """Append raw vs corrected transcripts to stt_debug.log for easy dictionary tuning."""
    if not raw_text:
        return
    target = path or STT_DEBUG_LOG
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tag = f"{model_name}/{device}".strip("/") or "stt"
    line = f"[{ts}] [{tag}] raw={raw_text!r} | corrected={corrected_text!r}\n"
    try:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


_HEADPHONE_HINTS = (
    "headphone",
    "headset",
    "earphone",
    "earbud",
    "airdopes",
    "airpods",
    "buds",
    "bluetooth",
    "neckband",
)


def _is_headphones_output() -> bool:
    """Return True if the active Windows playback device is headphones/Bluetooth neckband."""
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        comtypes.CoInitialize()
        out_dev = AudioUtilities.GetSpeakers()
        if out_dev is not None:
            name = str(getattr(out_dev, "FriendlyName", "") or "").lower()
            if name and any(h in name for h in _HEADPHONE_HINTS):
                return True
            if name:
                return False
    except Exception:
        pass
    try:
        import sounddevice as sd

        def_out = sd.default.device[1] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        if def_out is not None and int(def_out) >= 0:
            name = str(sd.query_devices(int(def_out)).get("name", "")).lower()
            return any(h in name for h in _HEADPHONE_HINTS)
    except Exception:
        pass
    return False


def _find_builtin_array_mic() -> int | None:
    """Locate MME 'Microphone Array' index so Bluetooth headsets stay in Stereo A2DP mode."""
    try:
        import sounddevice as sd

        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) <= 0:
                continue
            ha = sd.query_hostapis(dev["hostapi"])["name"]
            if ha != "MME":
                continue
            name = str(dev.get("name", "")).lower()
            if "microphone array" in name:
                return idx
    except Exception:
        pass
    return None


def _cuda_runtime_available() -> bool:
    """Return True only if CUDA GPU and cublas64_12.dll are loadable."""
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:
        return False

    # Check venv nvidia pip package bin folders if installed
    venv_nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if venv_nvidia.exists():
        for bin_dir in venv_nvidia.glob("*/bin"):
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(str(bin_dir))
                except OSError:
                    pass
    try:
        ctypes.WinDLL("cublas64_12.dll")
        return True
    except OSError:
        return False

_WAKE_START_PATTERN = re.compile(
    r"^(?:(?:hey|ok|okay|hi|yo)\s+)?friday\b[\s,.:;!?-]*(.*)$",
    re.IGNORECASE,
)
_WAKE_INLINE_PATTERN = re.compile(
    r"\b(?:(?:hey|ok|okay|hi|yo)\s+)?friday\b[\s,.:;!?-]*(.*)$",
    re.IGNORECASE,
)


def extract_wake_command(text: str) -> tuple[bool, str]:
    """Return (matched, remainder) strictly when 'FRIDAY' is spoken."""
    cleaned = text.strip()
    if not cleaned:
        return False, ""

    match = _WAKE_START_PATTERN.match(cleaned)
    if match:
        return True, match.group(1).strip()

    inline = _WAKE_INLINE_PATTERN.search(cleaned)
    if inline:
        return True, inline.group(1).strip()
    return False, ""


def _play_beep(freq: int = 587, duration_ms: int = 130) -> None:
    """Play a light, soft sine-wave glass chime at matching sample rate without blocking capture."""
    def _play() -> None:
        try:
            import sounddevice as sd

            sr = config.SAMPLE_RATE
            n = int(sr * (duration_ms / 1000.0))
            t = np.linspace(0.0, duration_ms / 1000.0, n, endpoint=False, dtype=np.float32)
            tone = 0.65 * np.sin(2.0 * np.pi * freq * t) + 0.35 * np.sin(2.0 * np.pi * (freq * 1.5) * t)
            fade_in = np.minimum(1.0, t / 0.015)
            fade_out = np.exp(-t * 18.0)
            wave = (tone * fade_in * fade_out * 0.11).astype(np.float32)
            sd.play(wave, samplerate=sr, blocking=False)
        except Exception:
            pass

    threading.Thread(target=_play, daemon=True).start()


def _prepare_audio(audio: np.ndarray) -> tuple[np.ndarray, float]:
    """Check mic signal amplitude and boost quiet laptop/headset mic audio for Whisper."""
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak < 1e-4:
        return audio, peak
    if peak < 0.25:
        gain = min(0.25 / peak, 80.0)
        audio = np.clip(audio * gain, -1.0, 1.0).astype(np.float32)
    return audio, peak


class SpeechPipeline:
    """Handles single-stream adaptive audio capture, FRIDAY wake-word, continuous commands, STT, and TTS."""

    def __init__(self) -> None:
        self._cmd_model = None
        self._wake_model = None
        self._vad_model = None
        self._cmd_model_key: tuple[str, str, str] | None = None
        self._cmd_device_used: str = "cpu"
        self._noise_floor = min(0.0003, config.MIN_SPEECH_RMS * 0.4)
        self._last_capture_rms = 0.0
        self._active_device = config.MIC_DEVICE
        self._reprobe_mic = False

    def _get_vad(self):
        """Lazy-load bundled Silero VAD ONNX model (~1ms CPU inference per burst)."""
        if self._vad_model is None:
            try:
                from faster_whisper.vad import get_vad_model

                self._vad_model = get_vad_model()
            except Exception as exc:
                print(f"[speech] Silero VAD unavailable ({exc}); falling back to RMS gate.")
                self._vad_model = False
        return self._vad_model or None

    def has_human_speech(
        self,
        audio: np.ndarray,
        threshold: float | None = None,
        min_speech_ms: int = 160,
    ) -> bool:
        """Verify audio contains real speech using Silero VAD before running Whisper."""
        if audio.size < int(config.SAMPLE_RATE * 0.15):
            return False
        vad = self._get_vad()
        if vad is None:
            return float(np.max(np.abs(audio))) >= 1e-4

        prob_thresh = threshold if threshold is not None else config.VAD_SPEECH_THRESHOLD
        window = 512
        prepared, _ = _prepare_audio(audio.astype(np.float32, copy=False))
        rem = prepared.shape[0] % window
        if rem:
            prepared = np.pad(prepared, (0, window - rem))
        try:
            probs = vad(prepared, num_samples=window).reshape(-1)
            voiced_ms = int(np.sum(probs >= prob_thresh)) * (window / config.SAMPLE_RATE) * 1000.0
            return voiced_ms >= min_speech_ms
        except Exception:
            return True

    def _speech_threshold(self) -> float:
        return max(config.MIN_SPEECH_RMS, self._noise_floor * config.NOISE_MULTIPLIER)

    def _update_noise_floor(self, rms: float) -> None:
        # Track ambient room noise slowly when below active speech threshold
        if rms < self._speech_threshold():
            updated = 0.92 * self._noise_floor + 0.08 * rms
            self._noise_floor = min(updated, 0.0018)

    def _load_whisper(self, model_name: str, device_pref: str = "auto", compute_pref: str = "auto", cpu_threads: int = 6):
        from faster_whisper import WhisperModel

        use_cuda = False
        if device_pref == "cuda":
            use_cuda = True
        elif device_pref == "auto":
            use_cuda = _cuda_runtime_available()

        if use_cuda:
            ctype = "int8_float16" if compute_pref == "auto" else compute_pref
            try:
                print(f"[speech] Loading Whisper '{model_name}' on CUDA GPU ({ctype})...")
                model = WhisperModel(model_name, device="cuda", compute_type=ctype)
                return model, "cuda"
            except Exception as exc:
                print(f"[speech] CUDA Whisper unavailable ({exc}); falling back to CPU int8.")

        ctype = "int8" if compute_pref in {"auto", "int8_float16", "float16"} else compute_pref
        print(f"[speech] Loading Whisper '{model_name}' on CPU ({ctype})...")
        return WhisperModel(
            model_name,
            device="cpu",
            compute_type=ctype,
            cpu_threads=cpu_threads,
        ), "cpu"

    def warmup(self, load_wake: bool = True) -> None:
        """Pre-load Whisper + Silero VAD models using live stt_config.json settings."""
        self._get_vad()
        cfg = load_stt_config()
        model_name = str(cfg.get("model") or config.WHISPER_MODEL)
        device_pref = str(cfg.get("device") or config.WHISPER_DEVICE).lower()
        compute_pref = str(cfg.get("compute_type") or config.WHISPER_COMPUTE_TYPE).lower()
        cpu_threads = int(cfg.get("cpu_threads") or config.WHISPER_CPU_THREADS)
        desired_key = (model_name, device_pref, compute_pref)

        if self._cmd_model is None or self._cmd_model_key != desired_key:
            self._cmd_model, self._cmd_device_used = self._load_whisper(
                model_name, device_pref=device_pref, compute_pref=compute_pref, cpu_threads=cpu_threads
            )
            self._cmd_model_key = desired_key

        wake_name = str(cfg.get("wake_model") or config.WHISPER_WAKE_MODEL)
        if load_wake and self._wake_model is None:
            if wake_name == model_name:
                self._wake_model = self._cmd_model
            else:
                # Keep tiny wake-word on CPU so RTX 5060 VRAM stays free for Ollama + command model
                self._wake_model, _ = self._load_whisper(
                    wake_name, device_pref="cpu", compute_pref="int8", cpu_threads=cpu_threads
                )

    def speak(self, text: str, wait: bool = True, emit_ws: bool = False) -> None:
        """Speak text aloud via tts.py (edge-tts primary, Kokoro offline fallback)."""
        tts.speak(text, wait=wait, emit_ws=emit_ws)

    def stop_speaking(self) -> None:
        """Interrupt active speech playback immediately."""
        tts.stop()

    def transcribe(self, audio: np.ndarray, wake_only: bool = False) -> str:
        """Transcribe 16 kHz audio via faster-whisper + VAD, hotwords, corrections & debug log."""
        prepared, peak = _prepare_audio(audio)
        if peak < 1e-4:
            print(
                f"  [mic] Audio is silent (peak={peak:.5f}). "
                "Check if your mic is muted or blocked in Windows Privacy Settings."
            )
            return ""
        if wake_only and peak < 0.005:
            return ""

        cfg = load_stt_config()
        lang = cfg.get("language") or None
        vad_enabled = bool(cfg.get("vad_filter", True))
        vad_params = {
            "min_silence_duration_ms": int(cfg.get("vad_min_silence_ms", 350)),
            "speech_pad_ms": int(cfg.get("vad_speech_pad_ms", 150)),
        }

        if wake_only:
            if self._wake_model is None:
                self.warmup(load_wake=True)
            model = self._wake_model
            segments, _ = model.transcribe(
                prepared,
                language=lang,
                beam_size=1,
                vad_filter=vad_enabled,
                vad_parameters={"min_silence_duration_ms": 250, "speech_pad_ms": 120},
                no_speech_threshold=0.55,
                condition_on_previous_text=False,
            )
            kept = [
                seg.text.strip()
                for seg in segments
                if getattr(seg, "no_speech_prob", 0.0) <= 0.55
                and getattr(seg, "avg_logprob", 0.0) >= -1.0
                and seg.text.strip()
            ]
            return " ".join(kept).strip()

        self.warmup(load_wake=False)
        model = self._cmd_model
        vocab = load_vocab()
        vocab_str = ", ".join(vocab)
        prompt = f"{config.WHISPER_COMMAND_PROMPT} Custom terms: {vocab_str}." if vocab_str else config.WHISPER_COMMAND_PROMPT

        kwargs: dict[str, Any] = {
            "language": lang,
            "beam_size": 1,
            "vad_filter": vad_enabled,
            "vad_parameters": vad_params,
            "initial_prompt": prompt,
            "no_speech_threshold": 0.55,
            "condition_on_previous_text": False,
        }
        if vocab:
            kwargs["hotwords"] = " ".join(vocab)

        segments, _ = model.transcribe(prepared, **kwargs)
        raw_text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        if not raw_text:
            return ""

        corrected = apply_corrections(
            raw_text,
            vocab=vocab,
            fuzzy_cutoff=float(cfg.get("fuzzy_cutoff", 0.85)),
        )
        log_stt_debug(
            raw_text,
            corrected,
            model_name=str(cfg.get("model") or config.WHISPER_MODEL),
            device=self._cmd_device_used,
        )
        if corrected != raw_text:
            print(f"  [stt] {raw_text!r} -> {corrected!r}")
        return corrected

    def test_microphone(self, seconds: float = 3.0) -> None:
        """Record a short clip and report signal levels + Whisper transcription."""
        import sounddevice as sd

        self.warmup(load_wake=False)
        print(f"[mic-test] Recording {seconds:.1f}s from device={config.MIC_DEVICE or 'default'}... Speak now!")
        _play_beep(587, 120)
        rec = sd.rec(
            int(seconds * config.SAMPLE_RATE),
            samplerate=config.SAMPLE_RATE,
            channels=1,
            dtype="float32",
            device=config.MIC_DEVICE,
        )
        sd.wait()
        audio = rec[:, 0]
        rms = float(np.sqrt(np.mean(audio * audio)))
        peak = float(np.max(np.abs(audio)))
        print(f"[mic-test] RMS={rms:.5f}, Peak={peak:.5f}")
        text = self.transcribe(audio, wake_only=False)
        print(f"[mic-test] Whisper heard: {text!r}")

    @staticmethod
    def _drain_queue(audio_q: queue.Queue[np.ndarray]) -> None:
        while not audio_q.empty():
            try:
                audio_q.get_nowait()
            except queue.Empty:
                break

    @staticmethod
    def _refresh_audio_devices() -> None:
        """Re-initialize PortAudio so Windows default-mic or jack changes take effect."""
        try:
            import sounddevice as sd

            sd._terminate()
            sd._initialize()
        except Exception:
            pass

    def _select_live_device(self) -> int | str | None:
        """Keep configured MIC_DEVICE, or probe active non-HFP MME inputs if current mic is dead."""
        if config.MIC_DEVICE is not None:
            self._active_device = config.MIC_DEVICE
            return self._active_device
        try:
            import sounddevice as sd

            self._refresh_audio_devices()
            default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
            best_idx = default_in
            best_rms = 0.0
            for idx, dev in enumerate(sd.query_devices()):
                if dev.get("max_input_channels", 0) <= 0:
                    continue
                ha_name = sd.query_hostapis(dev["hostapi"])["name"]
                dev_low = str(dev.get("name", "")).lower()
                if ha_name != "MME" or "sound mapper" in dev_low:
                    continue
                if config.MIC_PREFER_BUILTIN and ("hands-free" in dev_low or "headset" in dev_low):
                    continue
                try:
                    rec = sd.rec(
                        int(0.25 * config.SAMPLE_RATE),
                        samplerate=config.SAMPLE_RATE,
                        channels=1,
                        dtype="float32",
                        device=idx,
                    )
                    sd.wait()
                    rms = float(np.sqrt(np.mean(rec * rec)))
                except Exception:
                    continue
                if rms > best_rms:
                    best_rms = rms
                    best_idx = idx
            if best_idx != default_in and best_rms >= 0.0004:
                dev_name = sd.query_devices(best_idx)["name"]
                print(f"  [mic] Default input was silent; switching to active mic [{best_idx}] {dev_name} (rms={best_rms:.5f})")
                self._active_device = best_idx
            else:
                self._active_device = config.MIC_DEVICE
        except Exception:
            self._active_device = config.MIC_DEVICE
        return self._active_device

    def _capture_hold(
        self,
        audio_q: queue.Queue[np.ndarray],
        hold_event: threading.Event,
        pre_roll: list[np.ndarray] | None = None,
        on_level: Callable[[float], None] | None = None,
    ) -> np.ndarray | None:
        """Record audio while the hold-to-talk key stays pressed."""
        _play_beep(587, 130)
        print("  [mic] Hold-to-talk active... (release Space when done)")
        frames: list[np.ndarray] = list(pre_roll or [])
        start = time.monotonic()
        max_rms = 0.0

        while hold_event.is_set() and (time.monotonic() - start) < config.MAX_RECORD_SECONDS:
            try:
                chunk = audio_q.get(timeout=0.1)
            except queue.Empty:
                continue
            frames.append(chunk)
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            if rms > max_rms:
                max_rms = rms
            if on_level is not None:
                on_level(min(1.0, rms * 22.0))

        self._last_capture_rms = max_rms
        if len(frames) < 3:
            return None
        return np.concatenate(frames)

    def _capture_until_silence(
        self,
        audio_q: queue.Queue[np.ndarray],
        initial_frames: list[np.ndarray] | None = None,
        silence_sec: float | None = None,
        max_sec: float | None = None,
        wait_for_speech_sec: float = 5.0,
        threshold_cap: float | None = None,
        on_level: Callable[[float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> np.ndarray | None:
        """Record until speaker finishes talking (adaptive threshold + smart end-of-turn silence)."""
        base_silence = silence_sec if silence_sec is not None else config.SILENCE_DURATION_SEC
        short_silence = min(base_silence, config.SHORT_UTTERANCE_SILENCE_SEC)
        hard_limit = max_sec if max_sec is not None else config.MAX_RECORD_SECONDS
        frames: list[np.ndarray] = list(initial_frames or [])
        speech_chunks = len(frames) if initial_frames else 0
        speech_started = bool(initial_frames)
        silence_start: float | None = None
        max_rms = 0.0
        start = time.monotonic()

        while (time.monotonic() - start) < hard_limit:
            if cancel_event is not None and cancel_event.is_set():
                cancel_event.clear()
                self._last_capture_rms = max_rms
                return None

            try:
                chunk = audio_q.get(timeout=0.2)
            except queue.Empty:
                continue

            frames.append(chunk)
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            if rms > max_rms:
                max_rms = rms
            if on_level is not None:
                on_level(min(1.0, rms * 22.0))

            now = time.monotonic()
            threshold = self._speech_threshold()
            if threshold_cap is not None:
                threshold = min(threshold, threshold_cap)

            if rms >= threshold:
                speech_started = True
                speech_chunks += 1
                silence_start = None
            elif speech_started:
                effective_silence = short_silence if speech_chunks <= 10 else base_silence
                if silence_start is None:
                    silence_start = now
                elif (now - silence_start) >= effective_silence:
                    break
            else:
                self._update_noise_floor(rms)
                if (now - start) >= wait_for_speech_sec:
                    self._last_capture_rms = max_rms
                    print(f"  [mic] Timed out waiting for speech (max_rms={max_rms:.5f}, threshold={threshold:.5f})")
                    return None

        self._last_capture_rms = max_rms
        if not speech_started or speech_chunks < 2 or not frames:
            print(f"  [mic] Capture too short (chunks={speech_chunks}, max_rms={max_rms:.5f})")
            return None
        return np.concatenate(frames)

    def listen_next_command(
        self,
        hold_event: threading.Event,
        stop_event: threading.Event,
        wake_enabled: bool | Callable[[], bool] = True,
        on_event: Callable[[str, str], None] | None = None,
        followup_timeout: float = 0.0,
        activate_event: threading.Event | None = None,
        deactivate_event: threading.Event | None = None,
    ) -> str | None:
        """Listen for hold-Spacebar, strict 'FRIDAY' wake word, or continuous follow-up speech."""
        import sounddevice as sd

        def _notify(kind: str, message: str = "") -> None:
            if on_event is not None:
                on_event(kind, message)

        def _emit_level(level: float) -> None:
            _notify("mic_level", f"{level:.3f}")

        def _is_wake_on() -> bool:
            return wake_enabled() if callable(wake_enabled) else bool(wake_enabled)

        chunk_samples = int(config.SAMPLE_RATE * 0.1)
        audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=220)
        pre_roll: deque[np.ndarray] = deque(maxlen=6)
        followup_deadline = (time.monotonic() + followup_timeout) if followup_timeout > 0 else None
        barge_in_hits = 0

        def _callback(indata, frames, time_info, status) -> None:
            try:
                audio_q.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass

        was_speaking = tts.is_speaking()
        headphones_mode = _is_headphones_output()
        barge_buffer: deque[np.ndarray] = deque(maxlen=5)
        echo_ema = 0.0
        barge_max_rms = 0.0
        last_barge_thresh = 0.0

        cfg = load_stt_config()
        prefer_builtin = bool(cfg.get("prefer_builtin_mic", config.MIC_PREFER_BUILTIN))
        barge_enabled = bool(cfg.get("barge_in_enabled", config.BARGE_IN_ENABLED))

        if self._reprobe_mic:
            self._reprobe_mic = False
            self._select_live_device()
        elif self._active_device is None and config.MIC_DEVICE is None and prefer_builtin:
            builtin_idx = _find_builtin_array_mic()
            if builtin_idx is not None:
                self._active_device = builtin_idx

        stream_kwargs = dict(
            samplerate=config.SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=chunk_samples,
            callback=_callback,
        )
        try:
            stream = sd.InputStream(device=self._active_device, **stream_kwargs)
        except Exception:
            self._active_device = config.MIC_DEVICE
            stream = sd.InputStream(device=config.MIC_DEVICE, **stream_kwargs)

        try:
            dev_info = sd.query_devices(self._active_device if self._active_device is not None else sd.default.device[0])
            print(f"  [mic] Listening on: {dev_info['name']}")
        except Exception:
            pass

        with stream:
            while not stop_event.is_set():
                now_speaking = tts.is_speaking()
                if now_speaking and not was_speaking:
                    headphones_mode = _is_headphones_output()
                    barge_in_hits = 0
                    barge_buffer.clear()
                    echo_ema = 0.0
                    barge_max_rms = 0.0
                    last_barge_thresh = 0.0
                elif was_speaking and not now_speaking:
                    if barge_max_rms > 0.0:
                        mode_tag = "headphones" if headphones_mode else "speakers"
                        print(f"  [barge] Ended ({mode_tag}, max_mic_rms={barge_max_rms:.5f}, thresh={last_barge_thresh:.5f})")
                    barge_buffer.clear()
                    if followup_deadline is not None:
                        # TTS just finished: flush speaker echo tail and smoothly enter follow-up listening
                        self._drain_queue(audio_q)
                        pre_roll.clear()
                        followup_deadline = time.monotonic() + followup_timeout
                        _notify("followup_ready", "")
                was_speaking = now_speaking

                # Delay follow-up timeout countdown until FRIDAY finishes speaking
                if followup_deadline is not None and now_speaking:
                    followup_deadline = time.monotonic() + followup_timeout
                elif followup_deadline is not None and time.monotonic() >= followup_deadline:
                    return None

                if hold_event.is_set():
                    tts.stop()
                    _notify("listening_hold", "Listening (Space held)...")
                    audio = self._capture_hold(
                        audio_q, hold_event, pre_roll=list(pre_roll), on_level=_emit_level
                    )
                    pre_roll.clear()
                    self._drain_queue(audio_q)
                    if audio is None:
                        _notify("error", "Hold Space a bit longer while speaking.")
                        continue
                    _notify("transcribing", "Working on it...")
                    text = self.transcribe(audio, wake_only=False)
                    if text:
                        return text
                    print("  [mic] Hold capture transcribed empty.")
                    _notify("error", "Could not understand audio.")
                    continue

                if activate_event is not None and activate_event.is_set():
                    activate_event.clear()
                    if deactivate_event is not None:
                        deactivate_event.clear()
                    tts.stop()
                    _play_beep(587, 130)
                    print("  [friday] Activated via hotkey, listening...")
                    _notify("listening_wake", "Listening...")
                    self._drain_queue(audio_q)
                    hotkey_cap = max(0.0006, min(0.0016, self._noise_floor * 4.0))
                    cmd_audio = self._capture_until_silence(
                        audio_q,
                        wait_for_speech_sec=7.0,
                        threshold_cap=hotkey_cap,
                        on_level=_emit_level,
                        cancel_event=deactivate_event,
                    )
                    self._drain_queue(audio_q)
                    pre_roll.clear()
                    if cmd_audio is None:
                        if self._last_capture_rms < 0.00025:
                            self._reprobe_mic = True
                            _notify("mic_silent", "No mic audio detected")
                            return None
                        _notify("error", "Didn't catch a command.")
                        continue
                    if not self.has_human_speech(cmd_audio, min_speech_ms=140):
                        _notify("error", "Didn't catch speech.")
                        continue
                    _notify("transcribing", "Working on it...")
                    cmd_text = self.transcribe(cmd_audio, wake_only=False)
                    if cmd_text:
                        return cmd_text
                    print("  [mic] Hotkey capture transcribed empty.")
                    _notify("error", "Could not understand audio.")
                    continue

                try:
                    chunk = audio_q.get(timeout=0.1)
                except queue.Empty:
                    continue

                rms = float(np.sqrt(np.mean(chunk * chunk)))
                if tts.is_speaking():
                    if not barge_enabled:
                        continue
                    barge_buffer.append(chunk)
                    if rms > barge_max_rms:
                        barge_max_rms = rms

                    playing_now = tts.is_playing_audio()
                    if not playing_now:
                        # Thinking or synthesizing audio: speakers silent, fast interruption at normal voice
                        barge_threshold = max(0.0020, self._speech_threshold())
                    elif headphones_mode:
                        # Headphones / wireless neckband stereo: zero speaker bleed into built-in mic
                        barge_threshold = max(0.0022, self._speech_threshold() * 1.15)
                    else:
                        # Laptop speakers active: adapt smoothly to echo while staying reachable by normal speech
                        barge_threshold = min(
                            0.012,
                            max(0.0042, echo_ema * 1.85, self._speech_threshold() * 1.5),
                        )
                    last_barge_thresh = barge_threshold

                    if rms >= barge_threshold:
                        barge_in_hits += 1
                        if barge_in_hits >= 2:
                            candidate = np.concatenate(list(barge_buffer))
                            if not self.has_human_speech(candidate, threshold=0.35, min_speech_ms=64):
                                barge_in_hits = 1
                                continue

                            mode_tag = "headphones" if headphones_mode else "speakers"
                            print(
                                f"  [friday] Interrupted by user speech "
                                f"(barge-in, {mode_tag}, rms={rms:.5f}, thresh={barge_threshold:.5f})."
                            )
                            tts.stop()
                            _notify("barge_in", "")
                            _notify("listening_wake", "Listening...")
                            barge_in_hits = 0
                            captured_prefix = list(barge_buffer)
                            barge_buffer.clear()
                            cmd_audio = self._capture_until_silence(
                                audio_q,
                                initial_frames=captured_prefix,
                                silence_sec=config.SILENCE_DURATION_SEC,
                                max_sec=config.MAX_RECORD_SECONDS,
                                threshold_cap=barge_threshold,
                                on_level=_emit_level,
                                cancel_event=deactivate_event,
                            )
                            self._drain_queue(audio_q)
                            pre_roll.clear()
                            if cmd_audio is None:
                                continue
                            _notify("transcribing", "Working on it...")
                            cmd_text = self.transcribe(cmd_audio, wake_only=False)
                            if cmd_text:
                                _, stripped = extract_wake_command(cmd_text)
                                return stripped or cmd_text
                            continue
                    else:
                        barge_in_hits = 0
                        if playing_now and not headphones_mode:
                            echo_ema = rms if echo_ema == 0.0 else (0.85 * echo_ema + 0.15 * rms)
                    continue

                pre_roll.append(chunk)
                threshold = self._speech_threshold()

                if rms < threshold:
                    self._update_noise_floor(rms)
                    continue

                # In continuous follow-up mode, confirm human speech via Silero VAD before sending to Whisper
                if followup_deadline is not None:
                    _notify("listening_wake", "Listening for next command...")
                    cmd_audio = self._capture_until_silence(
                        audio_q,
                        initial_frames=list(pre_roll),
                        silence_sec=config.SILENCE_DURATION_SEC,
                        max_sec=config.MAX_RECORD_SECONDS,
                        on_level=_emit_level,
                        cancel_event=deactivate_event,
                    )
                    pre_roll.clear()
                    self._drain_queue(audio_q)
                    if cmd_audio is None or not self.has_human_speech(cmd_audio, min_speech_ms=160):
                        followup_deadline = time.monotonic() + 2.0
                        continue
                    _notify("transcribing", "Working on it...")
                    cmd_text = self.transcribe(cmd_audio, wake_only=False)
                    if cmd_text:
                        _, stripped = extract_wake_command(cmd_text)
                        return stripped or cmd_text
                    followup_deadline = time.monotonic() + 2.5
                    continue

                if not _is_wake_on():
                    continue

                # Passive wake mode: gate with Silero VAD (~1ms) before running Whisper tiny.en
                wake_audio = self._capture_until_silence(
                    audio_q,
                    initial_frames=list(pre_roll),
                    silence_sec=0.6,
                    max_sec=5.5,
                )
                pre_roll.clear()
                if wake_audio is None or not self.has_human_speech(wake_audio, min_speech_ms=160):
                    continue

                wake_text = self.transcribe(wake_audio, wake_only=True)
                if wake_text:
                    print(f"  [wake] Heard: {wake_text!r}")
                matched, remainder = extract_wake_command(wake_text)
                if not matched:
                    continue

                # Case A: User spoke "FRIDAY, <command>" in one breath
                if len(remainder) >= 3:
                    _play_beep(659, 130)
                    _notify("transcribing", "Working on it...")
                    accurate = self.transcribe(wake_audio, wake_only=False)
                    _, clean_cmd = extract_wake_command(accurate)
                    return clean_cmd or remainder

                # Case B: User said "FRIDAY" -> pop up Liquid Glass UI & listen until done
                _play_beep(587, 150)
                print("  [friday] Listening...")
                _notify("listening_wake", "Listening...")
                self._drain_queue(audio_q)
                cmd_audio = self._capture_until_silence(audio_q)
                self._drain_queue(audio_q)
                if cmd_audio is None:
                    print("  [friday] Didn't catch a command.")
                    _notify("error", "Didn't catch a command.")
                    continue
                _notify("transcribing", "Working on it...")
                cmd_text = self.transcribe(cmd_audio, wake_only=False)
                if cmd_text:
                    return cmd_text
                _notify("error", "Could not understand audio.")

        return None
