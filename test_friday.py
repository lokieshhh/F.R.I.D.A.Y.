"""Unit and smoke checks for FRIDAY: strict wake-word, Liquid Glass UI, memory, and screen vision."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np

import automation
import brain as friday_brain
import config
import main as friday_main
import memory
import speech
import task_manager
import tools
import tray as friday_tray
import tts
import ws_bridge


class TestFriday(unittest.TestCase):
    def test_strict_wake_word_matching(self) -> None:
        self.assertEqual(speech.extract_wake_command("FRIDAY"), (True, ""))
        self.assertEqual(speech.extract_wake_command("Hey Friday, open Spotify"), (True, "open Spotify"))
        self.assertEqual(speech.extract_wake_command("Okay Friday check my screen"), (True, "check my screen"))
        # Must NOT open on unrelated keywords or loose phrases
        self.assertEqual(speech.extract_wake_command("hello world"), (False, ""))
        self.assertEqual(speech.extract_wake_command("open chrome"), (False, ""))
        self.assertEqual(speech.extract_wake_command("zuko"), (False, ""))
        self.assertEqual(speech.extract_wake_command("today is great"), (False, ""))

    def test_notes_todos_and_personal_memory(self) -> None:
        original_db = config.DB_PATH
        with tempfile.TemporaryDirectory() as tmpdir:
            config.DB_PATH = Path(tmpdir) / "test.db"
            try:
                saved = tools.add_note("Shopping", "Buy coffee")
                self.assertEqual(saved["status"], "saved")
                self.assertEqual(len(tools.list_notes("coffee")["notes"]), 1)

                added = tools.add_todo("Test FRIDAY")
                self.assertEqual(added["status"], "added")
                self.assertEqual(tools.complete_todo(added["id"])["status"], "completed")

                # Personal memory upsert & recall
                tools.remember_fact("user_name", "Lokesh", category="personal")
                tools.remember_fact("favorite_drink", "Cold brew", category="preference")
                tools.remember_fact("favorite_drink", "Iced Americano", category="preference")
                facts = tools.recall_facts("drink")["facts"]
                self.assertEqual(len(facts), 1)
                self.assertEqual(facts[0]["value"], "Iced Americano")

                greeting1 = friday_brain.build_startup_greeting()
                greeting2 = friday_brain.build_startup_greeting()
                self.assertIn("Lokesh", greeting1)
                self.assertNotEqual(greeting1, greeting2)

                b = friday_brain.AssistantBrain()
                msgs = b._build_messages()
                self.assertNotIn("{USER}", msgs[0]["content"])
                self.assertIn("Lokesh", msgs[0]["content"])
                self.assertIn("sparingly", msgs[0]["content"])
                self.assertEqual(config.NUM_CTX, 4096)
                self.assertEqual(len(msgs), 1 + 2 * len(config.FEW_SHOT_EXAMPLES))

                self.assertEqual(tools.forget_fact("favorite_drink")["status"], "deleted")
                self.assertEqual(tools.recall_facts("drink")["facts"], [])
            finally:
                config.DB_PATH = original_db

    def test_datetime_system_and_cursor_capture(self) -> None:
        dt = tools.get_current_datetime()
        self.assertIn("date", dt)
        self.assertIn("time", dt)
        self.assertIn("cpu_percent", tools.get_system_status())

        images, cursor_note = tools._capture_screen_with_cursor()
        self.assertGreaterEqual(len(images), 1)
        self.assertIn("Mouse cursor", cursor_note)

    def test_calculator_and_local_file_search(self) -> None:
        self.assertEqual(tools.calculate("0.18 * 2450")["result"], 441)
        self.assertEqual(tools.calculate("sqrt(144) + 2**3")["result"], 20)
        self.assertEqual(tools.calculate("__import__('os')")["status"], "error")

        res = tools.search_local_files("README", folder=str(config.BASE_DIR))
        self.assertTrue(any("README.md" in m["path"] for m in res["matches"]))

        parser = tools._ReadableHTMLParser()
        parser.feed("<html><head><title>Test Page</title><style>body{}</style></head><body><script>x=1</script><p>Hello FRIDAY</p></body></html>")
        self.assertEqual("".join(parser.title_parts), "Test Page")
        self.assertEqual(" ".join(parser.text_parts), "Hello FRIDAY")
        self.assertEqual(tools.fetch_webpage("")["status"], "error")
        self.assertIn(0, tools._WMO_CODES)

    def test_hold_key_monitor_debounce(self) -> None:
        hold_event = threading.Event()
        monitor = friday_main.HoldKeyMonitor("space", 0.35, hold_event)

        monitor.update_key_state(True, 10.00)
        monitor.update_key_state(True, 10.10)
        self.assertFalse(hold_event.is_set())
        monitor.update_key_state(False, 10.12)
        self.assertFalse(hold_event.is_set())

        monitor.update_key_state(True, 20.00)
        monitor.update_key_state(True, 20.36)
        self.assertTrue(hold_event.is_set())
        monitor.update_key_state(False, 21.00)
        self.assertFalse(hold_event.is_set())

    def test_audio_normalization(self) -> None:
        silent = np.zeros(1600, dtype=np.float32)
        _, peak_silent = speech._prepare_audio(silent)
        self.assertEqual(peak_silent, 0.0)

        quiet = np.full(1600, 0.02, dtype=np.float32)
        boosted, peak_quiet = speech._prepare_audio(quiet)
        self.assertAlmostEqual(peak_quiet, 0.02, places=4)
        self.assertAlmostEqual(float(np.max(np.abs(boosted))), 0.25, places=3)

    def test_tray_icon_creation(self) -> None:
        img = friday_tray._create_tray_image()
        self.assertEqual(img.size, (64, 64))

    def test_ws_bridge_frame_encoding(self) -> None:
        frame = ws_bridge._encode_text_frame('{"state":"listening"}')
        self.assertEqual(frame[0], 0x81)
        self.assertTrue(frame[1] & 0x80)

        import io

        payload = b'{"event":"activate"}'
        raw = bytes([0x81, len(payload)]) + payload
        fake_sock = io.BytesIO(raw)
        fake_sock.recv = fake_sock.read  # type: ignore[attr-defined]
        self.assertEqual(ws_bridge._read_server_frame(fake_sock), '{"event":"activate"}')

    def test_dismissal_and_emoji_cleaning(self) -> None:
        self.assertTrue(friday_main._is_dismissal("Ok, close yourself."))
        self.assertTrue(friday_main._is_dismissal("I will talk with you later. Shut up."))
        self.assertTrue(friday_main._is_dismissal("No, no"))
        self.assertFalse(friday_main._is_dismissal("Open Spotify"))
        self.assertEqual(friday_brain._clean_reply("Right away, Sir. 🌙🚀"), "Right away, Sir.")

    def test_tts_cleaning_splitting_and_config(self) -> None:
        cfg = tts.load_tts_config()
        self.assertEqual(cfg["engine"], "edge-tts")
        self.assertEqual(cfg["edge_voice"], "en-GB-SoniaNeural")
        self.assertEqual(cfg["kokoro_voice"], "bf_emma")
        self.assertEqual(tts._rate_percent_str(1.07), "+7%")

        raw = (
            "<think>internal thoughts</think>"
            "Certainly, **Lokesh**. Check [docs](https://example.com)!\n"
            "```python\nprint('hi')\n```\n"
            "All systems are at 99.5% capacity. 🚀"
        )
        cleaned = tts.clean_text_for_speech(raw)
        self.assertNotIn("<think>", cleaned)
        self.assertNotIn("print('hi')", cleaned)
        self.assertIn("I've put the code on screen.", cleaned)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("🚀", cleaned)

        sentences = tts.split_sentences(cleaned)
        self.assertGreaterEqual(len(sentences), 3)
        self.assertTrue(any("99.5% capacity." in s for s in sentences))

    def test_edge_to_kokoro_offline_fallback(self) -> None:
        from unittest.mock import patch

        cfg = tts.load_tts_config()
        fake_pcm = (np.ones(2400, dtype=np.float32), 24000)
        with patch("tts._synthesize_edge_tts", side_effect=OSError("network down")), patch(
            "tts._synthesize_kokoro", return_value=fake_pcm
        ) as mock_kokoro:
            result = tts._synthesize_sentence("Hello Sir.", cfg)
            self.assertEqual(result, fake_pcm)
            mock_kokoro.assert_called_once()

    def test_intent_tool_routing_and_web_fallback(self) -> None:
        from unittest.mock import patch

        # Pure chat sends zero tool schemas
        self.assertEqual(tools.select_tools_for_query("How are you doing today?"), [])

        # Vision cues select inspect_screen
        vis_names = {s["function"]["name"] for s in tools.select_tools_for_query("Read this error under my cursor")}
        self.assertIn("inspect_screen", vis_names)

        # Multi-step utterance combines productivity + web tools
        multi_names = {
            s["function"]["name"]
            for s in tools.select_tools_for_query("Set a 5 minute timer and check the weather")
        }
        self.assertTrue({"set_timer", "get_weather"}.issubset(multi_names))

        # Website passed to open_app routes cleanly to open_url
        with patch("tools.open_url", return_value={"status": "opened", "url": "https://www.youtube.com"}) as mock_url:
            res = tools.open_app("YouTube")
            self.assertEqual(res["status"], "opened")
            mock_url.assert_called_once_with("https://www.youtube.com")

    def test_history_trimming_anti_repetition_and_cancellation(self) -> None:
        from unittest.mock import MagicMock, patch

        # Never orphan 'tool' messages when slicing history
        hist = [
            {"role": "user", "content": "1"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "a"}}]},
            {"role": "tool", "content": "{}"},
            {"role": "assistant", "content": "Sorted."},
            {"role": "user", "content": "2"},
        ]
        trimmed = friday_brain._trim_history(hist, limit=3)
        self.assertNotEqual(trimmed[0]["role"], "tool")
        self.assertEqual(trimmed[0]["role"], "assistant")

        # Cancelled stream aborts cleanly and rolls back the partial turn
        b = friday_brain.AssistantBrain(load_persistent=False)
        b.history = [
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Right away, checking now."},
        ]
        sys_msg = b._build_messages()[0]["content"]
        self.assertIn("Current local time:", sys_msg)
        self.assertIn("Right away", sys_msg)

        cancel_ev = threading.Event()
        fake_resp = MagicMock()
        fake_resp.status_code = 200

        def _fake_lines(decode_unicode=True):
            yield '{"message": {"content": "Hello"}, "done": false}'
            cancel_ev.set()
            yield '{"message": {"content": " world."}, "done": false}'

        fake_resp.iter_lines.side_effect = _fake_lines
        with patch.object(b._session, "post", return_value=fake_resp):
            out = list(b.ask_stream("Tell me a story", cancel_event=cancel_ev))
        self.assertEqual(out, [])
        self.assertEqual(len(b.history), 2)
        fake_resp.close.assert_called()

    def test_silero_vad_and_tts_generation_guard(self) -> None:
        from unittest.mock import patch

        sp = speech.SpeechPipeline()
        silence = np.zeros(4800, dtype=np.float32)
        self.assertFalse(sp.has_human_speech(silence))

        # Stopping right as stream yields prevents playback & marks interrupted=True
        done_flags: list[bool] = []

        def _cancel_while_iter():
            tts.stop()
            yield "Should not play."

        with patch("tts._synthesize_sentence") as mock_synth, patch("tts._play_pcm_interruptible") as mock_play:
            tts.speak_stream(
                _cancel_while_iter(),
                wait=True,
                emit_ws=False,
                on_done=lambda interrupted: done_flags.append(interrupted),
            )
            mock_synth.assert_not_called()
            mock_play.assert_not_called()
        self.assertEqual(done_flags, [True])

    def test_task_manager_and_background_tools(self) -> None:
        from unittest.mock import patch

        tm = task_manager.TaskManager(max_workers=2)
        events: list[tuple[str, str]] = []
        tm.subscribe(lambda ev, snap: events.append((ev, snap["status"])))

        snap = tm.submit("Sample job", lambda _ev: {"results": ["hello"]}, kind="web_search")
        self.assertTrue(tm.wait_for_idle(timeout=2.0))
        listed = tm.list_tasks()
        self.assertEqual(listed[0]["task_id"], snap["task_id"])
        self.assertEqual(listed[0]["status"], "completed")
        self.assertIn(("task_completed", "completed"), events)

        # Cancellation marks running task cancelled cleanly
        started = threading.Event()
        blocked = tm.submit(
            "Slow job",
            lambda cancel_ev: (started.set(), cancel_ev.wait(1.0)),
        )
        self.assertTrue(started.wait(timeout=1.0))
        cancel_res = tm.cancel(blocked["task_id"])
        self.assertEqual(cancel_res["status"], "cancelled")
        self.assertTrue(tm.wait_for_idle(timeout=2.0))
        tm.shutdown(wait=True)

        # Allowlist blocks unapproved tools in run_background_task
        bad = tools.run_background_task("open_app", {"app_name": "Notepad"})
        self.assertEqual(bad["status"], "error")

        with patch.object(
            task_manager.manager,
            "submit",
            return_value={"task_id": "t99", "label": "Find notes"},
        ) as mock_sub:
            ok = tools.run_background_task("search_local_files", {"query": "syllabus"}, label="Find notes")
            self.assertEqual(ok["status"], "started")
            self.assertEqual(ok["task_id"], "t99")
            mock_sub.assert_called_once()

    def test_multistep_progress_callbacks(self) -> None:
        from unittest.mock import MagicMock, patch

        original_db = config.DB_PATH
        with tempfile.TemporaryDirectory() as tmpdir:
            config.DB_PATH = Path(tmpdir) / "multistep.db"
            try:
                b = friday_brain.AssistantBrain(load_persistent=False)
                statuses: list[str] = []

                round1_lines = [
                    '{"message": {"tool_calls": [{"function": {"name": "get_system_status", "arguments": {}}}]}, "done": true}'
                ]
                round2_lines = [
                    '{"message": {"tool_calls": [{"function": {"name": "calculate", "arguments": {"expression": "2+2"}}}]}, "done": true}'
                ]
                round3_lines = [
                    '{"message": {"content": "All checked, 2 plus 2 is 4."}, "done": true}'
                ]

                responses = []
                for lines in (round1_lines, round2_lines, round3_lines):
                    r = MagicMock()
                    r.status_code = 200
                    r.iter_lines.return_value = iter(lines)
                    responses.append(r)

                with patch.object(b._session, "post", side_effect=responses), patch(
                    "brain.execute_tool",
                    side_effect=[{"cpu_percent": 5.0}, {"result": 4}],
                ):
                    out = list(
                        b.ask_stream(
                            "Check CPU usage and calculate 2+2",
                            on_status=lambda s: statuses.append(s),
                        )
                    )

                self.assertEqual(statuses, ["Checking system stats...", "Calculating..."])
                self.assertIn("All checked", " ".join(out))
            finally:
                config.DB_PATH = original_db

    def test_persistent_episodic_and_fts5_memory(self) -> None:
        original_db = config.DB_PATH
        with tempfile.TemporaryDirectory() as tmpdir:
            config.DB_PATH = Path(tmpdir) / "phase4.db"
            try:
                # 1. Profile capture + FTS5 indexing on notes
                memory.maybe_capture_profile_fact("I live in Pune.")
                facts = tools.recall_facts("Pune")["facts"]
                self.assertEqual(facts[0]["key"], "user_city")
                self.assertEqual(facts[0]["value"], "Pune")

                tools.add_note("Embedded AI", "Review STM32 timers and UART interrupts")
                mem_hits = tools.search_memory("STM32 UART?")["matches"]
                self.assertTrue(any(h["source_type"] == "note" for h in mem_hits))

                # 2. Episodic conversation logging & restart persistence
                sid = memory.new_session_id()
                memory.log_turn(sid, "What certifications should I do?", "Try embedded AI and PCB design.")
                memory.log_turn(sid, "Can you note down STM32?", "Saved STM32 note.")
                reloaded = friday_brain.AssistantBrain(load_persistent=True)
                self.assertEqual(len(reloaded.history), 4)
                self.assertIn("certifications", reloaded.history[0]["content"])

                # 3. Session summarization + automatic relevant context recall
                digest = memory.summarize_unsaved_turns(sid, min_messages=4)
                self.assertEqual(digest["status"], "summarized")
                recalled = memory.search_relevant_context("What about embedded certifications?")
                self.assertIn("Relevant recalled context:", recalled)
                msgs = reloaded._build_messages(query_text="embedded STM32")
                self.assertIn("Relevant recalled context:", msgs[0]["content"])
            finally:
                config.DB_PATH = original_db

    def test_windows_automation_and_safety_tiers(self) -> None:
        from unittest.mock import MagicMock, patch

        # Tool routing picks media_control for music & video play/pause
        for phrase in ("Pause the music", "Play the video", "Resume it"):
            media_tools = {s["function"]["name"] for s in tools.select_tools_for_query(phrase)}
            self.assertIn("media_control", media_tools, phrase)

        # Raw <toolcall> markup is stripped by TTS cleaner and never spoken/saved
        leaked = '<toolcall {"name": "mediacontrol", "arguments": {"action":"play"}} </toolcall'
        self.assertEqual(tts.clean_text_for_speech(leaked), "")
        self.assertEqual(
            tts.clean_text_for_speech(f"Sure. {leaked} Done now."),
            "Sure. Done now.",
        )

        # History trimmer drops leaked <toolcall> rows automatically
        cleaned_hist = friday_brain._trim_history(
            [
                {"role": "user", "content": "Play"},
                {"role": "assistant", "content": leaked},
                {"role": "user", "content": "Hello"},
            ],
            limit=8,
        )
        self.assertEqual([m["content"] for m in cleaned_hist], ["Play", "Hello"])

        # Tier-3 confirmation classification & safety guards
        self.assertEqual(tools.requires_confirmation("media_control", {"action": "play_pause"})[0], False)
        self.assertEqual(tools.requires_confirmation("control_window", {"title_query": "Notepad", "action": "focus"})[0], False)
        self.assertEqual(tools.requires_confirmation("control_window", {"title_query": "Notepad", "action": "close"})[0], True)
        self.assertEqual(tools.requires_confirmation("type_text", {"text": "hi"})[0], True)
        self.assertEqual(automation.press_hotkey(["ctrl", "alt", "delete"])["status"], "blocked")
        self.assertEqual(automation.media_control("invalid_action")["status"], "error")
        self.assertEqual(automation.type_text("")["status"], "error")

        wins = automation.list_windows(limit=5)
        self.assertIn("windows", wins)
        ui = automation.inspect_active_ui(max_elements=10)
        self.assertEqual(ui.get("status"), "ok")

        # Brain blocks Tier-3 execution until user explicitly says yes
        original_db = config.DB_PATH
        with tempfile.TemporaryDirectory() as tmpdir:
            config.DB_PATH = Path(tmpdir) / "phase5.db"
            try:
                b = friday_brain.AssistantBrain(load_persistent=False)
                r1 = MagicMock()
                r1.status_code = 200
                r1.iter_lines.return_value = iter(
                    ['{"message": {"tool_calls": [{"function": {"name": "control_window", "arguments": {"title_query": "Notepad", "action": "close"}}}]}, "done": true}']
                )
                r2 = MagicMock()
                r2.status_code = 200
                r2.iter_lines.return_value = iter(
                    ['{"message": {"content": "Want me to close Notepad?"}, "done": true}']
                )

                with patch.object(b._session, "post", side_effect=[r1, r2]), patch("brain.execute_tool") as mock_exec:
                    prompt_reply = list(b.ask_stream("Close Notepad"))
                    mock_exec.assert_not_called()
                    self.assertIn("Notepad", " ".join(prompt_reply))
                    self.assertIsNotNone(b._pending_action)

                with patch("brain.execute_tool", return_value={"status": "ok", "action": "close", "window": "Notepad"}) as mock_exec:
                    confirm_reply = list(b.ask_stream("Yes, go ahead"))
                    mock_exec.assert_called_once_with("control_window", {"title_query": "Notepad", "action": "close"})
                    self.assertIn("Done", " ".join(confirm_reply))
                    self.assertIsNone(b._pending_action)
            finally:
                config.DB_PATH = original_db

    def test_stt_vocab_corrections_fuzzy_and_debug_log(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        stt_cfg = speech.load_stt_config()
        self.assertEqual(stt_cfg["model"], "small.en")
        self.assertEqual(stt_cfg["language"], "en")
        self.assertTrue(stt_cfg["vad_filter"])
        self.assertIn("voice-transcribed", config.SYSTEM_PROMPT.lower())

        vocab = speech.load_vocab()
        self.assertIn("Lokesh", vocab)
        self.assertIn("YouTube", vocab)

        # Exact + phrase + fuzzy matching on close variants
        self.assertEqual(
            speech.apply_corrections("Hey Lokash paws the music in Valrant"),
            "Hey Lokesh pause the music in Valorant",
        )
        # Normal English words must not be corrupted
        self.assertEqual(
            speech.apply_corrections("What is the weather tomorrow?"),
            "What is the weather tomorrow?",
        )

        # Verify hotwords, initial_prompt, VAD, and raw/corrected debug log
        with tempfile.TemporaryDirectory() as tmpdir:
            dbg_path = Path(tmpdir) / "stt_debug.log"
            sp = speech.SpeechPipeline()
            fake_model = MagicMock()
            fake_model.transcribe.return_value = ([SimpleNamespace(text="Hi Lokash, open you tube")], None)
            sp._cmd_model = fake_model
            sp._cmd_model_key = ("small.en", "cpu", "int8")

            audio = np.full(3200, 0.05, dtype=np.float32)
            with patch.object(speech, "STT_DEBUG_LOG", dbg_path), patch.object(
                speech, "load_stt_config", return_value=stt_cfg
            ):
                out = sp.transcribe(audio, wake_only=False)

            self.assertEqual(out, "Hi Lokesh, open YouTube")
            call_kwargs = fake_model.transcribe.call_args.kwargs
            self.assertEqual(call_kwargs["language"], "en")
            self.assertTrue(call_kwargs["vad_filter"])
            self.assertIn("Lokesh", call_kwargs["initial_prompt"])
            self.assertIn("Lokesh", call_kwargs["hotwords"])

            logged = dbg_path.read_text(encoding="utf-8")
            self.assertIn("raw='Hi Lokash, open you tube'", logged)
            self.assertIn("corrected='Hi Lokesh, open YouTube'", logged)

    def test_option1_builtin_mic_and_voice_barge_in(self) -> None:
        from unittest.mock import patch

        stt_cfg = speech.load_stt_config()
        self.assertTrue(stt_cfg["prefer_builtin_mic"])
        self.assertTrue(stt_cfg["barge_in_enabled"])

        sp = speech.SpeechPipeline()
        hold_ev = threading.Event()
        stop_ev = threading.Event()
        events: list[str] = []

        class _FakeStream:
            def __init__(self, callback=None, **_kwargs):
                self.cb = callback

            def __enter__(self):
                def _feed():
                    voice = np.full((1600, 1), 0.02, dtype=np.float32)
                    silence = np.zeros((1600, 1), dtype=np.float32)
                    for chunk in (voice, voice, voice):
                        self.cb(chunk, 1600, None, None)
                        threading.Event().wait(0.05)
                    for _ in range(9):
                        self.cb(silence, 1600, None, None)
                        threading.Event().wait(0.10)

                threading.Thread(target=_feed, daemon=True).start()
                return self

            def __exit__(self, *_args):
                return False

        with patch("sounddevice.InputStream", _FakeStream), patch("tts.is_speaking", return_value=True), patch(
            "speech._is_headphones_output", return_value=True
        ), patch("tts.stop") as mock_tts_stop, patch.object(
            sp, "has_human_speech", return_value=True
        ), patch.object(
            sp, "transcribe", return_value="Friday, open Notepad"
        ):
            cmd = sp.listen_next_command(
                hold_event=hold_ev,
                stop_event=stop_ev,
                wake_enabled=True,
                on_event=lambda k, _m: events.append(k),
            )

        self.assertEqual(cmd, "open Notepad")
        self.assertIn("barge_in", events)
        mock_tts_stop.assert_called()

    def test_speaker_mode_adaptive_barge_in(self) -> None:
        from unittest.mock import patch

        sp = speech.SpeechPipeline()
        hold_ev = threading.Event()
        stop_ev = threading.Event()
        events: list[str] = []

        class _SpeakerEchoThenVoiceStream:
            def __init__(self, callback=None, **_kwargs):
                self.cb = callback

            def __enter__(self):
                def _feed():
                    echo = np.full((1600, 1), 0.002, dtype=np.float32)
                    voice = np.full((1600, 1), 0.006, dtype=np.float32)
                    silence = np.zeros((1600, 1), dtype=np.float32)
                    for _ in range(3):
                        self.cb(echo, 1600, None, None)
                        threading.Event().wait(0.04)
                    for _ in range(3):
                        self.cb(voice, 1600, None, None)
                        threading.Event().wait(0.05)
                    for _ in range(9):
                        self.cb(silence, 1600, None, None)
                        threading.Event().wait(0.10)

                threading.Thread(target=_feed, daemon=True).start()
                return self

            def __exit__(self, *_args):
                return False

        with patch("sounddevice.InputStream", _SpeakerEchoThenVoiceStream), patch(
            "tts.is_speaking", return_value=True
        ), patch("tts.is_playing_audio", return_value=True), patch(
            "speech._is_headphones_output", return_value=False
        ), patch("tts.stop") as mock_stop, patch.object(
            sp, "has_human_speech", return_value=True
        ), patch.object(
            sp, "transcribe", return_value="Stop talking"
        ):
            cmd = sp.listen_next_command(
                hold_event=hold_ev,
                stop_event=stop_ev,
                wake_enabled=True,
                on_event=lambda k, _m: events.append(k),
            )

        self.assertEqual(cmd, "Stop talking")
        self.assertIn("barge_in", events)
        mock_stop.assert_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
