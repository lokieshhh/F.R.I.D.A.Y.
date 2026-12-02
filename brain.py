"""Ollama LLM client with persistent personal memory, butler-engineer persona, and tool calling."""

from __future__ import annotations

import json
import random
import re
import threading
from datetime import datetime
from typing import Any, Callable

import requests

import config
import memory
import task_manager
import tts
from tools import (
    TOOL_SCHEMAS,
    TOOL_STATUS_LABELS,
    execute_tool,
    get_memory_summary,
    requires_confirmation,
    select_tools_for_query,
)

MAX_HISTORY_MESSAGES = 8
MAX_TOOL_ROUNDS = 8

_CONFIRM_YES_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|proceed|confirm|do it|go ahead|yes please|please do)\b",
    re.IGNORECASE,
)
_CONFIRM_NO_RE = re.compile(
    r"^(?:no|nope|cancel|abort|don't|stop|never mind|nevermind|skip)\b",
    re.IGNORECASE,
)


def _clean_reply(text: str) -> str:
    """Strip <think>, code blocks, markdown, emojis and tidy whitespace for clean UI + TTS."""
    return tts.clean_text_for_speech(text) or "Done."


def _trim_history(history: list[dict[str, Any]], limit: int = MAX_HISTORY_MESSAGES) -> list[dict[str, Any]]:
    """Slice recent history, dropping orphaned 'tool' rows or leaked <toolcall> messages."""
    clean_hist = [
        m for m in history
        if "<toolcall" not in str(m.get("content") or "").lower()
        and "<tool_call" not in str(m.get("content") or "").lower()
    ]
    if len(clean_hist) <= limit:
        start = 0
    else:
        start = len(clean_hist) - limit
    while start < len(clean_hist) and clean_hist[start].get("role") == "tool":
        start += 1
    return clean_hist[start:]


def _recent_openers(history: list[dict[str, Any]], count: int = 2) -> list[str]:
    """Extract opening 2-word phrases of the last few assistant replies to stop repetition."""
    openers: list[str] = []
    for msg in reversed(history):
        if msg.get("role") != "assistant":
            continue
        content = (msg.get("content") or "").strip()
        if not content:
            continue
        words = re.findall(r"[A-Za-z']+", content)
        if len(words) >= 2:
            phrase = " ".join(words[:2])
            if phrase not in openers:
                openers.append(phrase)
        if len(openers) >= count:
            break
    return openers


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}

_GREETINGS: dict[str, tuple[str, ...]] = {
    "morning": (
        "All local systems are nominal—a fair start to the morning.",
        "Diagnostics are clean. Whenever you're ready, we can tackle the day.",
        "Coffee is your department, but the rest of the morning is sorted.",
        "Standing by, refreshed purely on voltage and good intentions.",
    ),
    "afternoon": (
        "Everything is running smoothly. What shall we address first?",
        "At your service. Your GPU appears far more rested than your browser tabs.",
        "Systems are steady and ready whenever you are.",
        "Standing by for the afternoon's priorities.",
    ),
    "evening": (
        "All systems are online and rather calm for this hour.",
        "Good to see you. What is on this evening's agenda?",
        "Local engines are warmed up and standing by.",
        "At your service. Let us wrap up the evening neatly.",
    ),
    "night": (
        "Burning the midnight silicon, I see. Standing by.",
        "Quiet hours, clean telemetry. What do you need sorted?",
        "Late shift active—I'd suggest wrapping up reasonably soon, though I'm ready if you aren't.",
        "All systems online for the night watch.",
    ),
}
_LAST_QUIP: str | None = None


def _resolve_user_name(memory_summary: str) -> str:
    """Extract remembered user name from memory summary, falling back to DEFAULT_USER_NAME."""
    for line in memory_summary.splitlines():
        if line.startswith("- user_name ") or line.startswith("- name "):
            name = line.split(":", 1)[-1].strip()
            if name:
                return name
    return config.DEFAULT_USER_NAME


def build_startup_greeting() -> str:
    """Return a varied, polished FRIDAY greeting addressed to the user."""
    global _LAST_QUIP
    hour = datetime.now().hour
    if 5 <= hour < 12:
        tod, bucket = "Good morning", "morning"
    elif 12 <= hour < 17:
        tod, bucket = "Good afternoon", "afternoon"
    elif 17 <= hour < 22:
        tod, bucket = "Good evening", "evening"
    else:
        tod, bucket = "Still at it", "night"

    choices = [q for q in _GREETINGS[bucket] if q != _LAST_QUIP]
    quip = random.choice(choices or list(_GREETINGS[bucket]))
    _LAST_QUIP = quip

    user_name = _resolve_user_name(get_memory_summary())
    return f"{tod}, {user_name}. {quip}"


class AssistantBrain:
    """Manages conversation history, 3-layer persistent memory, and multi-step tool turns."""

    def __init__(self, load_persistent: bool = True) -> None:
        self.session_id = memory.new_session_id()
        self.history: list[dict[str, Any]] = (
            memory.load_recent_history(limit=6) if load_persistent else []
        )
        self.last_reply: str = ""
        self._session = requests.Session()
        self._pending_action: dict[str, Any] | None = None

    def clear_pending_action(self) -> None:
        """Discard any awaiting Tier-3 confirmation action."""
        self._pending_action = None

    def _build_messages(self, query_text: str | None = None) -> list[dict[str, Any]]:
        memory_block = get_memory_summary()
        user_name = _resolve_user_name(memory_block)
        now_str = datetime.now().strftime("%A, %Y-%m-%d %I:%M %p")
        system_content = config.SYSTEM_PROMPT.replace("{USER}", user_name)
        system_content = f"{system_content}\n\nCurrent local time: {now_str}."

        avoid_openers = _recent_openers(self.history)
        if avoid_openers:
            quoted = ", ".join(f'"{p}"' for p in avoid_openers)
            system_content = f"{system_content}\nDo not start this reply with: {quoted}."

        if memory_block:
            system_content = f"{system_content}\n\n{memory_block}"

        lookup_query = query_text
        if lookup_query is None:
            for msg in reversed(self.history):
                if msg.get("role") == "user" and msg.get("content"):
                    lookup_query = str(msg["content"])
                    break
        recalled_block = memory.search_relevant_context(lookup_query) if lookup_query else ""
        if recalled_block:
            system_content = f"{system_content}\n\n{recalled_block}"

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
        for user_ex, assistant_ex in config.FEW_SHOT_EXAMPLES:
            messages.append({"role": "user", "content": user_ex.replace("{USER}", user_name)})
            messages.append({"role": "assistant", "content": assistant_ex.replace("{USER}", user_name)})

        messages.extend(_trim_history(self.history, MAX_HISTORY_MESSAGES))
        return messages

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": config.MODEL_NAME,
            "messages": messages,
            "stream": stream,
            "think": config.ENABLE_THINKING,
            "keep_alive": config.KEEP_ALIVE,
            "options": {
                "num_ctx": config.NUM_CTX,
                "num_predict": config.NUM_PREDICT,
                "temperature": config.TEMPERATURE,
                "repeat_penalty": config.REPEAT_PENALTY,
                "top_p": config.TOP_P,
            },
        }
        if tools:
            payload["tools"] = tools
        return payload

    def ask(self, user_text: str) -> str:
        """Process one user turn synchronously using the unified routed/tool-calling pipeline."""
        chunks = list(self.ask_stream(user_text))
        return self.last_reply or _clean_reply(" ".join(chunks))

    def ask_stream(
        self,
        user_text: str,
        cancel_event: threading.Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ):
        """Yield completed reply sentences live from Ollama, with intent-routed tools and true cancellation."""
        if self._pending_action is not None:
            pending = self._pending_action
            stripped = user_text.strip()
            if _CONFIRM_YES_RE.match(stripped):
                self._pending_action = None
                name = pending["name"]
                args = pending["args"]
                print(f"  [tool:confirmed] {name}({args})")
                if on_status is not None:
                    on_status(TOOL_STATUS_LABELS.get(name, f"Running {name}..."))
                result = execute_tool(name, args)
                status = result.get("status", "ok") if isinstance(result, dict) else "ok"
                if status in {"error", "not_found", "blocked"}:
                    msg = _clean_reply(str(result.get("error") or result.get("message") or f"Could not {pending['summary']}."))
                else:
                    msg = f"Done—{pending['summary']}."
                self.last_reply = msg
                self.history.append({"role": "user", "content": user_text})
                self.history.append({"role": "assistant", "content": msg})
                self._persist_turn(user_text, msg)
                yield msg
                return
            if _CONFIRM_NO_RE.match(stripped):
                self._pending_action = None
                msg = "Cancelled."
                self.last_reply = msg
                self.history.append({"role": "user", "content": user_text})
                self.history.append({"role": "assistant", "content": msg})
                self._persist_turn(user_text, msg)
                yield msg
                return
            self._pending_action = None

        history_mark = len(self.history)
        self.history.append({"role": "user", "content": user_text})
        self.last_reply = ""
        routed_tools = select_tools_for_query(user_text)
        retried_all_tools = False

        try:
            for round_idx in range(MAX_TOOL_ROUNDS):
                if cancel_event is not None and cancel_event.is_set():
                    self.history = self.history[:history_mark]
                    return

                active_tools = routed_tools if round_idx == 0 else (routed_tools or TOOL_SCHEMAS)
                payload = self._build_payload(self._build_messages(), tools=active_tools, stream=True)
                resp = self._session.post(
                    f"{config.OLLAMA_BASE_URL}/api/chat",
                    json=payload,
                    stream=True,
                    timeout=120,
                )
                if resp.status_code == 404:
                    resp.close()
                    raise RuntimeError(
                        f"Model '{config.MODEL_NAME}' not found in Ollama. Run: ollama pull {config.MODEL_NAME}"
                    )
                resp.raise_for_status()

                raw_parts: list[str] = []
                speak_buf = ""
                tool_calls: list[dict[str, Any]] = []
                in_think = False
                in_toolcall = False
                in_code = False
                retry_with_tools = False

                try:
                    for line in resp.iter_lines(decode_unicode=True):
                        if cancel_event is not None and cancel_event.is_set():
                            resp.close()
                            self.history = self.history[:history_mark]
                            return
                        if not line:
                            continue

                        chunk = json.loads(line)
                        msg = chunk.get("message", {})
                        if msg.get("tool_calls"):
                            tool_calls.extend(msg["tool_calls"])

                        token = msg.get("content") or ""
                        if token:
                            raw_parts.append(token)
                            speak_buf += token

                            if "<think>" in speak_buf.lower():
                                in_think = True
                            if in_think:
                                if "</think>" in speak_buf.lower():
                                    speak_buf = re.sub(r"(?is)^.*?</think>", "", speak_buf)
                                    in_think = False
                                else:
                                    continue

                            low_buf = speak_buf.lower()
                            if "<toolcall" in low_buf or "<tool_call" in low_buf:
                                if not active_tools and not retried_all_tools:
                                    retried_all_tools = True
                                    routed_tools = TOOL_SCHEMAS
                                    retry_with_tools = True
                                    break
                                in_toolcall = True
                            if in_toolcall:
                                if re.search(r"</tool_?call>?", speak_buf, re.IGNORECASE):
                                    speak_buf = re.sub(r"(?is)^.*?</tool_?call>?", "", speak_buf)
                                    in_toolcall = False
                                else:
                                    continue

                            if "```" in speak_buf:
                                while "```" in speak_buf:
                                    idx = speak_buf.find("```")
                                    if not in_code:
                                        before = speak_buf[:idx].strip()
                                        if before:
                                            yield before
                                        speak_buf = speak_buf[idx + 3 :]
                                        in_code = True
                                    else:
                                        speak_buf = " I've put the code on screen. " + speak_buf[idx + 3 :]
                                        in_code = False
                                if in_code:
                                    continue

                            if not in_code and not tool_calls and "<" not in speak_buf:
                                match = re.search(r"^(.*?(?<!\d)[.!?])(?:\s+|$)", speak_buf, re.DOTALL)
                                while match:
                                    sentence = _clean_reply(match.group(1))
                                    if sentence and sentence != "Done.":
                                        yield sentence
                                    elif match.group(1).strip():
                                        yield match.group(1).strip()
                                    speak_buf = speak_buf[match.end() :]
                                    match = re.search(r"^(.*?(?<!\d)[.!?])(?:\s+|$)", speak_buf, re.DOTALL)

                        if chunk.get("done"):
                            break
                finally:
                    resp.close()

                if retry_with_tools:
                    continue

                if tool_calls:
                    self.history.append(
                        {
                            "role": "assistant",
                            "content": "".join(raw_parts),
                            "tool_calls": tool_calls,
                        }
                    )
                    for call in tool_calls:
                        if cancel_event is not None and cancel_event.is_set():
                            self.history = self.history[:history_mark]
                            return
                        fn = call.get("function", {})
                        name = fn.get("name", "")
                        args = _parse_tool_args(fn.get("arguments"))
                        needs_confirm, summary = requires_confirmation(name, args)
                        if needs_confirm:
                            self._pending_action = {"name": name, "args": args, "summary": summary}
                            print(f"  [tool:confirm-required] {name}({args}) -> {summary}")
                            result = {
                                "status": "confirmation_required",
                                "action": summary,
                                "instruction": "Ask the user clearly in one crisp sentence to confirm before executing.",
                            }
                        else:
                            print(f"  [tool] {name}({args})")
                            if on_status is not None:
                                on_status(TOOL_STATUS_LABELS.get(name, f"Running {name}..."))
                            result = execute_tool(name, args)
                        self.history.append({"role": "tool", "content": json.dumps(result)})
                    continue

                if not in_code and not in_think and not in_toolcall and speak_buf.strip():
                    tail = tts.clean_text_for_speech(speak_buf)
                    if tail:
                        yield tail

                full_reply = _clean_reply("".join(raw_parts))
                self.last_reply = full_reply
                self.history.append({"role": "assistant", "content": full_reply})
                self._persist_turn(user_text, full_reply)
                return

            # Fallback if MAX_TOOL_ROUNDS reached
            resp = self._session.post(
                f"{config.OLLAMA_BASE_URL}/api/chat",
                json=self._build_payload(self._build_messages(), tools=None, stream=False),
                timeout=120,
            )
            resp.raise_for_status()
            reply = _clean_reply(resp.json().get("message", {}).get("content") or "Done.")
            self.last_reply = reply
            self.history.append({"role": "assistant", "content": reply})
            self._persist_turn(user_text, reply)
            yield reply

        except requests.ConnectionError:
            self.history = self.history[:history_mark]
            msg = "I can't reach Ollama on localhost port 11434. Please start Ollama first."
            self.last_reply = msg
            yield msg
        except Exception as exc:
            self.history = self.history[:history_mark]
            msg = f"Sorry, something went wrong: {exc}"
            self.last_reply = msg
            yield msg

    def _persist_turn(self, user_text: str, assistant_text: str) -> None:
        """Persist turn to SQLite episodic logs and trigger background digest when long."""
        try:
            memory.maybe_capture_profile_fact(user_text)
            memory.log_turn(self.session_id, user_text, assistant_text)
            if len(self.history) >= 12:
                self.flush_session_summary(wait=False)
        except Exception as exc:
            print(f"[memory] Failed to persist turn ({exc}).")

    def _summarize_transcript(self, transcript: str) -> str:
        """Generate a concise 1-2 sentence episodic summary using local Ollama."""
        payload = {
            "model": config.MODEL_NAME,
            "messages": [
                {
                    "role": "system",
                    "content": "Summarize this conversation in 1-2 factual sentences capturing decisions, preferences, and tasks.",
                },
                {"role": "user", "content": transcript},
            ],
            "stream": False,
            "think": False,
            "keep_alive": config.KEEP_ALIVE,
            "options": {"num_ctx": 2048, "num_predict": 80, "temperature": 0.2},
        }
        resp = self._session.post(f"{config.OLLAMA_BASE_URL}/api/chat", json=payload, timeout=20)
        resp.raise_for_status()
        return _clean_reply(resp.json().get("message", {}).get("content") or "")

    def flush_session_summary(self, wait: bool = False) -> None:
        """Summarize unsaved episodic dialogue into Layer-2 session_summaries."""
        def _job(_cancel_ev=None) -> dict[str, Any]:
            return memory.summarize_unsaved_turns(
                self.session_id,
                summarizer_fn=self._summarize_transcript,
            )

        if wait:
            _job()
        else:
            task_manager.manager.submit("Session digest", _job, kind="memory_digest", announce=False)
