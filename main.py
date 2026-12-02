"""Entrypoint for FRIDAY: global wake-word, hold-Spacebar, continuous commands, tray icon & Electron 3D orb."""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import sys
import threading
import time
import traceback

import config
import task_manager
import tts
import ws_bridge
from brain import AssistantBrain, build_startup_greeting
from speech import SpeechPipeline
from tools import set_notify_callback, summarize_task_result, unload_model

_VK_MAP: dict[str, int] = {
    "space": 0x20,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "ralt": 0xA5,
}

_END_CONVERSATION_KEYWORDS = (
    "stop listening",
    "stop talking",
    "okay stop",
    "stand down",
    "that's all",
    "thats all",
    "that will be all",
    "nothing else",
    "talk to you later",
    "talk with you later",
    "close yourself",
    "go to sleep",
    "shut up",
    "never mind",
    "nevermind",
    "friday sleep",
)

_END_EXACT_PHRASES = {"done", "no", "no no", "no thanks", "thank you", "thanks", "bye", "okay bye", "ok bye"}
_QUIT_PHRASES = {"quit friday", "exit friday", "goodbye friday", "shut down friday"}


def _is_dismissal(text: str) -> bool:
    """Return True when the user indicates they are done talking to FRIDAY."""
    cleaned = re.sub(r"[^\w\s']", " ", text.lower())
    cleaned = " ".join(cleaned.split())
    if cleaned in _END_EXACT_PHRASES:
        return True
    return any(kw in cleaned for kw in _END_CONVERSATION_KEYWORDS)


def _ensure_stdio_for_pythonw() -> None:
    """Redirect stdout/stderr to friday.log when launched via pythonw.exe without a console."""
    if sys.stdout is None or sys.stderr is None:
        log_file = open(config.BASE_DIR / "friday.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


def _terminate_previous_instances() -> None:
    """Ensure only one FRIDAY voice instance runs at a time by closing any older ones."""
    try:
        import psutil

        my_pid = os.getpid()
        skip_pids = {my_pid, os.getppid()}
        project_marker = str(config.BASE_DIR).lower()
        for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
            pid = proc.info.get("pid")
            if not pid or pid in skip_pids or proc.info.get("ppid") in skip_pids:
                continue
            name = (proc.info.get("name") or "").lower()
            if name not in {"python.exe", "pythonw.exe"}:
                continue
            cmdline = " ".join(proc.info.get("cmdline") or []).lower()
            if "main.py" not in cmdline:
                continue
            try:
                cwd = str(proc.cwd()).lower()
            except Exception:
                cwd = ""
            if project_marker in cmdline or "local-assistant" in cwd:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
    except Exception:
        pass


class HoldKeyMonitor:
    """Global Windows key-hold detector using Win32 GetAsyncKeyState (works across all apps)."""

    def __init__(self, key_name: str, delay_sec: float, hold_event: threading.Event) -> None:
        self.key_name = key_name.strip().lower()
        self.delay_sec = delay_sec
        self.hold_event = hold_event
        self._down_since: float | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._vk_code = _VK_MAP.get(self.key_name)

    def update_key_state(self, is_down: bool, now: float) -> None:
        """Update hold_event based on whether the trigger key is currently held down."""
        if not is_down:
            self._down_since = None
            self.hold_event.clear()
            return

        if self._down_since is None:
            self._down_since = now
        elif (now - self._down_since) >= self.delay_sec:
            if not self.hold_event.is_set():
                tts.stop()
            self.hold_event.set()

    def _poll_win32(self) -> None:
        assert self._vk_code is not None
        user32 = ctypes.windll.user32
        while not self._stop_event.is_set():
            raw_down = bool(user32.GetAsyncKeyState(self._vk_code) & 0x8000)
            modifier_down = any(bool(user32.GetAsyncKeyState(vk) & 0x8000) for vk in (0x10, 0x11, 0x12))
            is_down = raw_down and not (self.key_name == "space" and modifier_down)
            self.update_key_state(is_down, time.monotonic())
            time.sleep(0.025)

    def start(self) -> bool:
        if sys.platform == "win32" and self._vk_code is not None:
            self._thread = threading.Thread(target=self._poll_win32, daemon=True)
            self._thread.start()
            return True
        return False

    def stop(self) -> None:
        self._stop_event.set()
        self.hold_event.clear()


def run_text_mode(brain: AssistantBrain, speech: SpeechPipeline, speak_replies: bool) -> None:
    """Interactive terminal chat loop for fast testing without a microphone."""
    greeting = build_startup_greeting()
    print(f"{config.ASSISTANT_NAME}: {greeting}")
    if speak_replies:
        tts.speak(greeting, wait=True, emit_ws=False)
    print("Type a message and press Enter (or 'exit' to quit).\n")

    while True:
        try:
            user_text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if not user_text:
            continue
        if user_text.lower() in {"exit", "quit"}:
            break

        reply = brain.ask(user_text)
        print(f"{config.ASSISTANT_NAME}: {reply}\n")
        if speak_replies:
            tts.speak(reply, wait=True, emit_ws=False)


def run_voice_mode(
    brain: AssistantBrain,
    speech: SpeechPipeline,
    wake_enabled: bool,
    use_tray: bool = True,
) -> None:
    """Global FRIDAY wake-word + hold-Spacebar + continuous commands with Electron 3D orb & tray."""
    _terminate_previous_instances()
    hold_event = threading.Event()
    stop_event = threading.Event()
    wake_state = {"enabled": wake_enabled}
    tray = None

    def _request_quit() -> None:
        ws_bridge.emit("shutdown")
        stop_event.set()
        if tray is not None:
            tray.stop()

    if use_tray:
        from tray import FridayTray

        def _toggle_wake() -> None:
            wake_state["enabled"] = not wake_state["enabled"]
            label = "On" if wake_state["enabled"] else "Off"
            ws_bridge.emit("speaking", text=f"Wake word {label}")

        def _unload_vram() -> None:
            res = unload_model()
            msg = "VRAM cleared. Try not to lose a frame." if res.get("status") == "unloaded" else str(res.get("error", "Failed"))
            ws_bridge.emit("speaking", text=msg)

        tray = FridayTray(
            on_show=lambda: ws_bridge.emit("listening", text="Standing by"),
            is_wake_enabled=lambda: wake_state["enabled"],
            on_toggle_wake=_toggle_wake,
            on_unload_vram=_unload_vram,
            on_quit=_request_quit,
        )
        tray.start()

    last_silent_warn = {"t": 0.0}
    active_cancel = {"ev": threading.Event()}

    def _cancel_active_turn() -> None:
        active_cancel["ev"].set()
        tts.stop()

    def _on_speech_event(kind: str, msg: str) -> None:
        if kind == "listening_hold":
            _cancel_active_turn()
            ws_bridge.emit("listening", text="Listening")
        elif kind == "listening_wake":
            ws_bridge.emit("listening", text="Listening")
        elif kind == "barge_in":
            _cancel_active_turn()
        elif kind == "mic_level":
            try:
                ws_bridge.emit("listening", volume=float(msg), keep_text=True)
            except ValueError:
                pass
        elif kind == "followup_ready":
            ws_bridge.emit("listening", keep_text=True)
        elif kind == "transcribing":
            ws_bridge.emit("thinking", text="Thinking")
        elif kind == "mic_silent":
            now = time.monotonic()
            if (now - last_silent_warn["t"]) >= 45.0:
                last_silent_warn["t"] = now
                tts.speak(
                    "I'm getting no microphone signal. Please check your mic mute key or headset jack.",
                    wait=False,
                    emit_ws=True,
                )
            else:
                ws_bridge.emit("idle")
        elif kind == "error":
            ws_bridge.emit("idle")

    def _on_timer_notify(msg: str) -> None:
        tts.speak(msg, wait=False, emit_ws=True)

    def _on_bg_task_event(event_name: str, task_snap: dict) -> None:
        if event_name not in {"task_completed", "task_failed"}:
            return
        if not task_snap.get("announce", True):
            return
        summary = summarize_task_result(task_snap)
        print(f"  [task] {summary}")
        tts.speak(summary, wait=False, emit_ws=True)

    set_notify_callback(_on_timer_notify)
    task_manager.manager.clear_listeners()
    task_manager.manager.subscribe(_on_bg_task_event)
    ws_bridge.set_interrupt_callback(_cancel_active_turn)

    monitor = HoldKeyMonitor(config.HOLD_TO_TALK_KEY, config.HOLD_ACTIVATION_DELAY, hold_event)
    monitor.start()

    def _voice_worker() -> None:
        try:
            _voice_worker_inner()
        except Exception:
            traceback.print_exc()
            ws_bridge.emit("idle")

    def _voice_worker_inner() -> None:
        ws_bridge.is_available()
        ws_bridge.emit("thinking", text="Booting...")
        speech.warmup(load_wake=wake_enabled)

        greeting = build_startup_greeting()
        print(f"\n{config.ASSISTANT_NAME}: {greeting}")
        tts.speak(greeting, wait=True, emit_ws=True)

        in_followup = False
        while not stop_event.is_set():
            user_text = speech.listen_next_command(
                hold_event=hold_event,
                stop_event=stop_event,
                wake_enabled=lambda: wake_state["enabled"],
                on_event=_on_speech_event,
                followup_timeout=config.FOLLOW_UP_WINDOW_SEC if in_followup else 0.0,
                activate_event=ws_bridge.activate_event,
                deactivate_event=ws_bridge.deactivate_event,
            )

            if user_text is None:
                if in_followup and not tts.is_speaking():
                    in_followup = False
                    ws_bridge.emit("idle")
                continue

            tts.stop()
            turn_ev = threading.Event()
            active_cancel["ev"] = turn_ev
            cleaned = user_text.strip().lower().rstrip(".!?")
            print(f"You: {user_text}")

            if cleaned in _QUIT_PHRASES:
                farewell = "Powering down. Don't miss me too much."
                print(f"{config.ASSISTANT_NAME}: {farewell}")
                brain.flush_session_summary(wait=False)
                tts.speak(farewell, wait=True, emit_ws=True)
                _request_quit()
                break

            if _is_dismissal(cleaned):
                in_followup = False
                brain.clear_pending_action()
                ack = "Standing by. Call when you need me."
                print(f"{config.ASSISTANT_NAME}: {ack}")
                brain.flush_session_summary(wait=False)
                tts.speak(ack, wait=True, emit_ws=True)
                continue

            ws_bridge.emit("thinking", text=f'You: "{user_text}"')
            streamed_parts: list[str] = []

            def _sentence_stream(ev: threading.Event = turn_ev):
                for sent in brain.ask_stream(
                    user_text,
                    cancel_event=ev,
                    on_status=lambda status_text: ws_bridge.emit("thinking", text=status_text),
                ):
                    streamed_parts.append(sent)
                    ws_bridge.emit("speaking", text=" ".join(streamed_parts))
                    yield sent
                if not ev.is_set():
                    final_text = brain.last_reply or " ".join(streamed_parts) or "Done."
                    print(f"{config.ASSISTANT_NAME}: {final_text}\n")

            def _on_tts_done(interrupted: bool, ev: threading.Event = turn_ev) -> None:
                if not interrupted and not stop_event.is_set() and not ev.is_set():
                    ws_bridge.emit("listening", keep_text=True)

            tts.speak_stream(
                _sentence_stream(),
                wait=False,
                emit_ws=True,
                emit_idle_on_end=False,
                on_done=_on_tts_done,
            )
            in_followup = True

    threading.Thread(target=_voice_worker, daemon=True).start()

    try:
        while not stop_event.is_set():
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\nExiting.")
    finally:
        stop_event.set()
        monitor.stop()
        task_manager.manager.shutdown(wait=False)
        if tray is not None:
            tray.stop()


def main() -> int:
    _ensure_stdio_for_pythonw()

    parser = argparse.ArgumentParser(description=f"{config.ASSISTANT_NAME} - Local Windows Desktop Assistant")
    parser.add_argument("--text", action="store_true", help="Run in text chat mode instead of voice mode.")
    parser.add_argument("--speak", action="store_true", help="Speak replies aloud even in --text mode.")
    parser.add_argument("--no-wake", action="store_true", help="Disable voice wake-word and use Spacebar hold only.")
    parser.add_argument("--no-gui", action="store_true", help="Run without system tray icon.")
    parser.add_argument("--test-mic", action="store_true", help="Record 3s to check mic levels and Whisper output.")
    args = parser.parse_args()

    speech = SpeechPipeline()
    if args.test_mic:
        speech.test_microphone()
        return 0

    brain = AssistantBrain()
    set_notify_callback(lambda msg: tts.speak(msg, wait=False, emit_ws=True))

    if args.text:
        run_text_mode(brain, speech, speak_replies=args.speak)
    else:
        run_voice_mode(
            brain,
            speech,
            wake_enabled=(config.WAKE_WORD_ENABLED and not args.no_wake),
            use_tray=not args.no_gui,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
