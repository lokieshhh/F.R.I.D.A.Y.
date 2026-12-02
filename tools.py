"""Windows desktop tools, cursor-aware screen vision, and SQLite memory for FRIDAY."""

from __future__ import annotations

import ast
import base64
import ctypes
import io
import math
import operator
import os
import re
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from difflib import get_close_matches
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

import requests

import automation
import config
import memory
import task_manager

_notify_callback: Callable[[str], None] | None = None
_active_timers: list[threading.Timer] = []
_db = memory.db

WEB_APP_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp": "https://web.whatsapp.com",
    "reddit": "https://www.reddit.com",
}

APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "paint": "mspaint.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "spotify": "spotify",
    "discord": "discord",
    "steam": "steam",
}


def set_notify_callback(callback: Callable[[str], None]) -> None:
    """Register a callback (such as TTS + overlay) for asynchronous timer alerts."""
    global _notify_callback
    _notify_callback = callback


def _show_toast(title: str, message: str) -> None:
    """Display a Windows toast notification if winotify is installed."""
    try:
        from winotify import Notification

        toast = Notification(app_id=config.ASSISTANT_NAME, title=title, msg=message)
        toast.show()
    except Exception:
        print(f"\n[ALERT] {title}: {message}")


def _find_start_menu_shortcut(query: str) -> Path | None:
    """Find the closest matching Start Menu shortcut (.lnk) on Windows."""
    roots = [
        Path(os.environ.get("ProgramData", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    shortcuts: dict[str, Path] = {}
    for root in roots:
        if root.exists():
            for lnk in root.rglob("*.lnk"):
                shortcuts.setdefault(lnk.stem.lower(), lnk)

    q = query.strip().lower()
    if q in shortcuts:
        return shortcuts[q]
    for name, path in shortcuts.items():
        if q in name:
            return path
    matches = get_close_matches(q, list(shortcuts.keys()), n=1, cutoff=0.65)
    return shortcuts[matches[0]] if matches else None


def _get_volume_endpoint():
    """Return Windows Core Audio endpoint volume interface via pycaw."""
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    devices = AudioUtilities.GetSpeakers()
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return interface.QueryInterface(IAudioEndpointVolume)


def _get_cursor_pos() -> tuple[int, int] | None:
    """Return current Windows desktop mouse cursor (x, y) coordinates in physical pixels."""
    if sys.platform != "win32":
        return None
    try:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        pt = POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def _encode_jpeg_b64(img) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _capture_screen_with_cursor() -> tuple[list[str], str]:
    """Capture full screen (annotated at cursor) plus a zoomed crop around the cursor."""
    from PIL import ImageDraw, ImageGrab

    screen = ImageGrab.grab()
    w, h = screen.size
    cursor = _get_cursor_pos()

    full_annotated = screen.copy()
    images: list[str] = []
    cursor_note = "Cursor position unavailable."

    if cursor is not None and 0 <= cursor[0] < w and 0 <= cursor[1] < h:
        cx, cy = cursor
        cursor_note = f"Mouse cursor is pointing at pixel ({cx}, {cy}) out of {w}x{h}."

        # Draw high-contrast target ring around pointer on full-screen overview
        draw = ImageDraw.Draw(full_annotated)
        r = max(22, int(min(w, h) * 0.025))
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline="#FF2D55", width=5)
        draw.ellipse((cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3), outline="#FFFFFF", width=2)

        # Zoomed 460x460 close-up around the cursor so small UI/text is unmistakable
        half = 230
        left = max(0, min(w - 2 * half, cx - half))
        top = max(0, min(h - 2 * half, cy - half))
        crop = screen.crop((left, top, min(w, left + 2 * half), min(h, top + 2 * half))).copy()
        cdraw = ImageDraw.Draw(crop)
        rel_x, rel_y = cx - left, cy - top
        cdraw.ellipse((rel_x - 10, rel_y - 10, rel_x + 10, rel_y + 10), outline="#FF2D55", width=3)
    else:
        crop = None

    # Keep full screenshot <= 1280px wide so vision tokens stay crisp & fast in 8GB VRAM
    if w > 1280:
        new_h = int(h * (1280 / w))
        full_annotated = full_annotated.resize((1280, new_h))

    images.append(_encode_jpeg_b64(full_annotated))
    if crop is not None:
        images.append(_encode_jpeg_b64(crop))
    return images, cursor_note


get_memory_summary = memory.get_memory_summary


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------


def get_current_datetime() -> dict[str, Any]:
    """Return the current local date, day of week, and time."""
    now = datetime.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "day": now.strftime("%A"),
        "time": now.strftime("%I:%M %p").lstrip("0"),
    }


def open_app(app_name: str) -> dict[str, Any]:
    """Launch a Windows application by alias, Start Menu shortcut, or known web app fallback."""
    key = app_name.strip().lower()
    if key in WEB_APP_URLS:
        return open_url(WEB_APP_URLS[key])

    target = APP_ALIASES.get(key)
    if target:
        try:
            if target.startswith("ms-"):
                os.startfile(target)  # type: ignore[attr-defined]
            elif target.endswith(".exe"):
                subprocess.Popen([target])
            else:
                subprocess.Popen(["cmd", "/c", "start", "", target])
            return {"status": "opened", "app": app_name, "target": target}
        except OSError as exc:
            return {"status": "error", "error": str(exc)}

    shortcut = _find_start_menu_shortcut(key)
    if shortcut:
        try:
            os.startfile(str(shortcut))  # type: ignore[attr-defined]
            return {"status": "opened", "app": shortcut.stem, "shortcut": str(shortcut)}
        except OSError as exc:
            return {"status": "error", "error": str(exc)}

    return {"status": "not_found", "message": f"Could not find an installed app matching '{app_name}'."}


def open_url(url: str) -> dict[str, Any]:
    """Open an http/https URL in the default Windows browser."""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    webbrowser.open(cleaned)
    return {"status": "opened", "url": cleaned}


def set_timer(seconds: int, label: str = "Timer") -> dict[str, Any]:
    """Schedule a non-blocking countdown timer with toast + voice alert."""
    if seconds <= 0 or seconds > 86400:
        return {"status": "error", "error": "Timer must be between 1 and 86400 seconds."}

    def _fire() -> None:
        msg = f"{label} is done!"
        _show_toast("Timer Complete", msg)
        if _notify_callback:
            _notify_callback(msg)

    timer = threading.Timer(seconds, _fire)
    timer.daemon = True
    timer.start()
    _active_timers.append(timer)
    return {"status": "scheduled", "seconds": seconds, "label": label}


def add_note(title: str, content: str) -> dict[str, Any]:
    """Save a quick note to the local SQLite database and index it for FTS5 recall."""
    now = datetime.now().isoformat(timespec="seconds")
    clean_title = title.strip()
    clean_body = content.strip()
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO notes (title, content, created_at) VALUES (?, ?, ?)",
            (clean_title, clean_body, now),
        )
        note_id = cur.lastrowid
        memory.upsert_fts_entry(conn, "note", str(note_id), clean_title, clean_body, now)
    return {"status": "saved", "id": note_id, "title": clean_title}


def list_notes(query: str = "") -> dict[str, Any]:
    """Retrieve recent notes, optionally filtered by keyword."""
    with _db() as conn:
        if query.strip():
            like = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT id, title, content, created_at FROM notes "
                "WHERE title LIKE ? OR content LIKE ? ORDER BY id DESC LIMIT 10",
                (like, like),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, content, created_at FROM notes ORDER BY id DESC LIMIT 10"
            ).fetchall()
    return {"notes": [dict(r) for r in rows]}


def add_todo(task: str) -> dict[str, Any]:
    """Add an item to the local to-do list."""
    now = datetime.now().isoformat(timespec="seconds")
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO todos (task, done, created_at) VALUES (?, 0, ?)",
            (task.strip(), now),
        )
        todo_id = cur.lastrowid
    return {"status": "added", "id": todo_id, "task": task.strip()}


def list_todos(include_done: bool = False) -> dict[str, Any]:
    """List pending (or all) to-do items."""
    with _db() as conn:
        sql = "SELECT id, task, done, created_at FROM todos"
        if not include_done:
            sql += " WHERE done = 0"
        sql += " ORDER BY id DESC LIMIT 20"
        rows = conn.execute(sql).fetchall()
    return {"todos": [dict(r) for r in rows]}


def complete_todo(todo_id: int) -> dict[str, Any]:
    """Mark a to-do item as completed by its ID."""
    with _db() as conn:
        cur = conn.execute("UPDATE todos SET done = 1 WHERE id = ?", (todo_id,))
        updated = cur.rowcount
    return {"status": "completed" if updated else "not_found", "id": todo_id}


def remember_fact(key: str, value: str, category: str = "personal") -> dict[str, Any]:
    """Store or update a personal fact, preference, or detail for future recall."""
    norm_key = key.strip().lower().replace(" ", "_")
    norm_cat = category.strip().lower()
    clean_val = value.strip()
    now = datetime.now().isoformat(timespec="seconds")
    with _db() as conn:
        conn.execute(
            """
            INSERT INTO memories (key, category, value, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                category = excluded.category,
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (norm_key, norm_cat, clean_val, now),
        )
        memory.upsert_fts_entry(conn, "fact", norm_key, f"{norm_key} ({norm_cat})", clean_val, now)
    return {"status": "remembered", "key": norm_key, "value": clean_val}


def recall_facts(query: str = "") -> dict[str, Any]:
    """Search stored personal facts and preferences."""
    with _db() as conn:
        if query.strip():
            like = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT key, category, value, updated_at FROM memories "
                "WHERE key LIKE ? OR category LIKE ? OR value LIKE ? ORDER BY updated_at DESC LIMIT 20",
                (like, like, like),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT key, category, value, updated_at FROM memories ORDER BY updated_at DESC LIMIT 25"
            ).fetchall()
    return {"facts": [dict(r) for r in rows]}


def forget_fact(key: str) -> dict[str, Any]:
    """Delete a remembered personal fact by key."""
    norm_key = key.strip().lower().replace(" ", "_")
    with _db() as conn:
        cur = conn.execute("DELETE FROM memories WHERE key = ?", (norm_key,))
        deleted = cur.rowcount
        if deleted:
            memory.delete_fts_entry(conn, "fact", norm_key)
    return {"status": "deleted" if deleted else "not_found", "key": norm_key}


def search_memory(query: str) -> dict[str, Any]:
    """Search across personal facts, saved notes, session summaries, and past conversations via FTS5."""
    q = query.strip()
    if not q:
        return {"status": "error", "error": "Provide a keyword or topic to search memory."}
    matches = memory.search_fts(q, limit=6)
    return {"query": q, "matches": matches}


def inspect_screen(
    question: str = "Describe what is on the screen and identify what the mouse cursor is pointing at.",
) -> dict[str, Any]:
    """Capture the Windows screen with a cursor highlight and analyze it via local vision model."""
    try:
        images, cursor_note = _capture_screen_with_cursor()
    except Exception as exc:
        return {"status": "error", "error": f"Screen capture failed: {exc}"}

    # Unload text model briefly so 8GB VRAM stays dedicated to vision analysis without spillover
    unload_model()

    prompt = (
        "Image 1 is the user's full Windows desktop screenshot with a red/white target ring around their mouse cursor. "
        "Image 2 (if provided) is a zoomed close-up centered on the mouse cursor. "
        f"{cursor_note}\n"
        f"User request: {question}\n"
        "Be specific and accurate about UI elements, text, errors, or objects on screen and under the cursor."
    )

    try:
        resp = requests.post(
            f"{config.OLLAMA_BASE_URL}/api/chat",
            json={
                "model": config.VISION_MODEL_NAME,
                "messages": [{"role": "user", "content": prompt, "images": images}],
                "stream": False,
                "think": False,
                "keep_alive": "1m",
                "options": {"num_ctx": 4096, "temperature": 0.2},
            },
            timeout=120,
        )
        if resp.status_code == 404:
            return {
                "status": "error",
                "error": f"Vision model '{config.VISION_MODEL_NAME}' not found. Run: ollama pull {config.VISION_MODEL_NAME}",
            }
        resp.raise_for_status()
        analysis = (resp.json().get("message", {}).get("content") or "").strip()
        return {"status": "ok", "cursor": cursor_note, "screen_analysis": analysis}
    except Exception as exc:
        return {"status": "error", "error": f"Vision analysis failed: {exc}"}


def set_volume(level_percent: int) -> dict[str, Any]:
    """Set Windows master speaker volume (0 to 100)."""
    clamped = max(0, min(100, int(level_percent)))
    try:
        endpoint = _get_volume_endpoint()
        endpoint.SetMasterVolumeLevelScalar(clamped / 100.0, None)
        return {"status": "updated", "volume_percent": clamped}
    except Exception as exc:
        return {"status": "error", "error": f"Volume control unavailable: {exc}"}


def mute_volume(muted: bool = True) -> dict[str, Any]:
    """Mute or unmute Windows master speaker volume."""
    try:
        endpoint = _get_volume_endpoint()
        endpoint.SetMute(int(bool(muted)), None)
        return {"status": "updated", "muted": bool(muted)}
    except Exception as exc:
        return {"status": "error", "error": f"Mute control unavailable: {exc}"}


def get_system_status() -> dict[str, Any]:
    """Return CPU, memory, and battery status on Windows."""
    try:
        import psutil

        mem = psutil.virtual_memory()
        battery = psutil.sensors_battery()
        info: dict[str, Any] = {
            "cpu_percent": psutil.cpu_percent(interval=0.2),
            "ram_used_gb": round(mem.used / (1024**3), 1),
            "ram_total_gb": round(mem.total / (1024**3), 1),
            "ram_percent": mem.percent,
        }
        if battery:
            info["battery_percent"] = round(battery.percent)
            info["plugged_in"] = battery.power_plugged
        return info
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def unload_model() -> dict[str, Any]:
    """Unload the active LLM from RTX 5060 VRAM immediately (for gaming/GPU work)."""
    try:
        resp = requests.post(
            f"{config.OLLAMA_BASE_URL}/api/chat",
            json={"model": config.MODEL_NAME, "messages": [], "keep_alive": 0},
            timeout=10,
        )
        resp.raise_for_status()
        return {"status": "unloaded", "model": config.MODEL_NAME}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


_SAFE_BINOPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_FUNCS: dict[str, Any] = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "abs": abs,
    "round": round,
    "pi": math.pi,
    "e": math.e,
}


def _eval_math_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_math_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in _SAFE_FUNCS and isinstance(_SAFE_FUNCS[node.id], float):
        return _SAFE_FUNCS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        return _SAFE_BINOPS[type(node.op)](_eval_math_node(node.left), _eval_math_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY:
        return _SAFE_UNARY[type(node.op)](_eval_math_node(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
        fn = _SAFE_FUNCS[node.func.id]
        if callable(fn):
            args = [_eval_math_node(a) for a in node.args]
            return float(fn(*args))
    raise ValueError("Unsupported math expression")


def calculate(expression: str) -> dict[str, Any]:
    """Safely evaluate an arithmetic or scientific math expression."""
    cleaned = expression.strip().replace("^", "**")
    try:
        tree = ast.parse(cleaned, mode="eval")
        val = _eval_math_node(tree)
        if val.is_integer():
            return {"expression": expression, "result": int(val)}
        return {"expression": expression, "result": round(val, 6)}
    except Exception as exc:
        return {"status": "error", "error": f"Could not evaluate '{expression}': {exc}"}


class _DDGLiteParser(HTMLParser):
    """Extract clean result snippets from DuckDuckGo Lite HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.snippets: list[str] = []
        self._in_td = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        attr_map = dict(attrs)
        if tag == "td" and attr_map.get("class") == "result-snippet":
            self._in_td = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._in_td:
            text = " ".join("".join(self._buf).split())
            if text:
                self.snippets.append(text)
            self._in_td = False

    def handle_data(self, data: str) -> None:
        if self._in_td:
            self._buf.append(data)


def web_search(query: str) -> dict[str, Any]:
    """Search the web via DuckDuckGo and return concise snippets."""
    q = query.strip()
    if not q:
        return {"status": "error", "error": "Query cannot be empty."}
    try:
        ia = requests.get(
            "https://api.duckduckgo.com/",
            params={"q": q, "format": "json", "no_html": 1, "skip_disambig": 1},
            timeout=8,
        ).json()
        abstract = (ia.get("AbstractText") or "").strip()
        answer = (ia.get("Answer") or "").strip()
        results: list[str] = []
        if answer:
            results.append(answer)
        if abstract:
            results.append(abstract)

        if not results:
            lite = requests.get(
                "https://lite.duckduckgo.com/lite/",
                params={"q": q},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=8,
            )
            parser = _DDGLiteParser()
            parser.feed(lite.text)
            results.extend(parser.snippets[:4])

        if not results:
            return {"query": q, "results": [], "message": "No quick web summary found."}
        return {"query": q, "results": results[:4]}
    except Exception as exc:
        return {"status": "error", "error": f"Web search failed: {exc}"}


_WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


class _ReadableHTMLParser(HTMLParser):
    """Extract clean visible text and title from an HTML webpage."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = True
        elif t in self._SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            cleaned = data.strip()
            if cleaned:
                self.text_parts.append(cleaned)


def fetch_webpage(url: str, max_chars: int = 3500) -> dict[str, Any]:
    """Download and extract readable text from a webpage URL."""
    cleaned = url.strip()
    if not cleaned:
        return {"status": "error", "error": "URL cannot be empty."}
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"

    try:
        resp = requests.get(
            cleaned,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        resp.raise_for_status()
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "html" not in content_type and "text" not in content_type:
            return {"status": "error", "error": f"Unsupported content type: {content_type}"}

        parser = _ReadableHTMLParser()
        parser.feed(resp.text)
        title = " ".join("".join(parser.title_parts).split())
        body = " ".join(parser.text_parts)
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) > max_chars:
            body = body[:max_chars].rstrip() + "..."
        return {"url": resp.url, "title": title, "content": body}
    except Exception as exc:
        return {"status": "error", "error": f"Could not fetch webpage: {exc}"}


def _saved_city_from_memory() -> str:
    with _db() as conn:
        for key in ("user_city", "city", "location", "hometown"):
            row = conn.execute("SELECT value FROM memories WHERE key = ?", (key,)).fetchone()
            if row and row["value"]:
                return str(row["value"]).strip()
    return ""


def get_weather(city: str = "") -> dict[str, Any]:
    """Fetch live weather and today's high/low forecast via Open-Meteo (no API key required)."""
    target_city = city.strip() or _saved_city_from_memory()
    if not target_city:
        try:
            ip_info = requests.get("https://ipinfo.io/json", timeout=4).json()
            target_city = (ip_info.get("city") or "").strip()
        except Exception:
            target_city = ""

    if not target_city:
        return {"status": "error", "error": "Please tell me which city you want the weather for."}

    try:
        geo = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": target_city, "count": 1, "language": "en", "format": "json"},
            timeout=8,
        ).json()
        results = geo.get("results") or []
        if not results:
            return {"status": "not_found", "message": f"Could not find location '{target_city}'."}

        loc = results[0]
        fc = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": loc["latitude"],
                "longitude": loc["longitude"],
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 1,
            },
            timeout=8,
        ).json()

        curr = fc.get("current", {})
        daily = fc.get("daily", {})
        code = int(curr.get("weather_code", -1))
        return {
            "location": f"{loc.get('name')}, {loc.get('country', '')}".strip(", "),
            "condition": _WMO_CODES.get(code, f"Weather code {code}"),
            "temperature_c": curr.get("temperature_2m"),
            "feels_like_c": curr.get("apparent_temperature"),
            "humidity_percent": curr.get("relative_humidity_2m"),
            "wind_kmh": curr.get("wind_speed_10m"),
            "high_c": (daily.get("temperature_2m_max") or [None])[0],
            "low_c": (daily.get("temperature_2m_min") or [None])[0],
            "rain_chance_percent": (daily.get("precipitation_probability_max") or [None])[0],
        }
    except Exception as exc:
        return {"status": "error", "error": f"Weather lookup failed: {exc}"}


def search_local_files(query: str, folder: str = "") -> dict[str, Any]:
    """Search user Documents/Desktop/Downloads (or a specific folder) by filename or text content."""
    terms = [t.lower() for t in re.split(r"\s+", query.strip()) if t]
    if not terms:
        return {"status": "error", "error": "Provide a keyword to search for."}

    home = Path.home()
    roots = [Path(folder)] if folder.strip() else [home / "Documents", home / "Desktop", home / "Downloads"]
    text_exts = {".txt", ".md", ".py", ".json", ".csv", ".log", ".yaml", ".yml"}
    skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__"}

    matches: list[dict[str, str]] = []
    scanned = 0
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
            for fname in filenames:
                scanned += 1
                if scanned > 4000:
                    break
                fpath = Path(dirpath) / fname
                low_name = fname.lower()
                if all(t in low_name for t in terms):
                    matches.append({"path": str(fpath), "match": "filename"})
                elif fpath.suffix.lower() in text_exts and fpath.stat().st_size <= 512_000:
                    try:
                        content = fpath.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    low_content = content.lower()
                    if all(t in low_content for t in terms):
                        idx = low_content.find(terms[0])
                        snippet = content[max(0, idx - 60): idx + 160].replace("\n", " ").strip()
                        matches.append({"path": str(fpath), "match": "content", "snippet": snippet})
                if len(matches) >= 8:
                    return {"query": query, "matches": matches}
    return {"query": query, "matches": matches}


BACKGROUNDABLE_TOOLS: tuple[str, ...] = (
    "web_search",
    "fetch_webpage",
    "get_weather",
    "search_local_files",
    "get_system_status",
)


def summarize_task_result(task_snapshot: dict[str, Any]) -> str:
    """Turn a completed/failed background task snapshot into a crisp spoken update."""
    label = task_snapshot.get("label") or "Background task"
    status = task_snapshot.get("status")
    if status == "failed":
        err = task_snapshot.get("error") or "unknown error"
        return f"{label} failed: {err}"

    res = task_snapshot.get("result")
    if isinstance(res, dict):
        if "matches" in res:
            matches = res.get("matches") or []
            if not matches:
                return f"{label} finished with no matching files."
            first = Path(matches[0]["path"]).name
            return f"{label} finished: found {len(matches)} matches, starting with {first}."
        if "results" in res:
            results = res.get("results") or []
            if results:
                return f"{label} finished. {results[0][:160]}"
            return f"{label} finished with no quick results."
        if "temperature_c" in res:
            loc = res.get("location") or "your location"
            temp = res.get("temperature_c")
            cond = res.get("condition") or ""
            return f"{label} finished: {loc} is {temp} degrees, {cond}."
        if "title" in res and "content" in res:
            return f"{label} finished loading {res.get('title') or 'the page'}."
        if res.get("status") == "error":
            return f"{label} hit an error: {res.get('error', 'unknown')}."
    return f"{label} is complete."


def run_background_task(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    label: str = "",
) -> dict[str, Any]:
    """Run an approved slow read/search tool in the background and notify when done."""
    name = tool_name.strip()
    if name not in BACKGROUNDABLE_TOOLS:
        allowed = ", ".join(BACKGROUNDABLE_TOOLS)
        return {
            "status": "error",
            "error": f"Tool '{name}' cannot run in background. Allowed: {allowed}",
        }
    func = TOOL_MAP.get(name)
    if func is None:
        return {"status": "error", "error": f"Unknown tool: {name}"}
    args = dict(arguments or {})
    task_label = label.strip() or f"{name.replace('_', ' ').title()}"

    def _job(_cancel_ev: threading.Event) -> dict[str, Any]:
        return func(**args)

    snap = task_manager.manager.submit(task_label, _job, kind=name, announce=True)
    return {
        "status": "started",
        "task_id": snap["task_id"],
        "label": snap["label"],
        "message": f"Running '{snap['label']}' in the background (ID {snap['task_id']}).",
    }


def list_background_tasks(include_done: bool = True) -> dict[str, Any]:
    """List currently running or recently completed background tasks."""
    return {"tasks": task_manager.manager.list_tasks(include_done=include_done)}


def cancel_background_task(task_id: str) -> dict[str, Any]:
    """Cancel a queued/running background task by ID, or 'all' active tasks."""
    return task_manager.manager.cancel(task_id)


TOOL_STATUS_LABELS: dict[str, str] = {
    "open_app": "Opening app...",
    "open_url": "Opening link...",
    "set_timer": "Setting timer...",
    "add_note": "Saving note...",
    "list_notes": "Checking notes...",
    "add_todo": "Updating tasks...",
    "list_todos": "Checking tasks...",
    "complete_todo": "Completing task...",
    "remember_fact": "Saving memory...",
    "recall_facts": "Checking memory...",
    "forget_fact": "Updating memory...",
    "search_memory": "Searching past memory...",
    "inspect_screen": "Checking your screen...",
    "set_volume": "Adjusting volume...",
    "mute_volume": "Adjusting audio...",
    "get_system_status": "Checking system stats...",
    "unload_model": "Freeing GPU VRAM...",
    "calculate": "Calculating...",
    "web_search": "Searching the web...",
    "fetch_webpage": "Reading webpage...",
    "get_weather": "Checking weather...",
    "search_local_files": "Searching files...",
    "run_background_task": "Starting background task...",
    "list_background_tasks": "Checking background tasks...",
    "cancel_background_task": "Cancelling task...",
    "media_control": "Controlling media playback...",
    "list_windows": "Checking open windows...",
    "control_window": "Managing window...",
    "get_clipboard": "Reading clipboard...",
    "set_clipboard": "Updating clipboard...",
    "press_hotkey": "Sending shortcut...",
    "type_text": "Typing text...",
    "click_at": "Clicking...",
    "inspect_active_ui": "Inspecting active window UI...",
}

_CONFIRM_ALWAYS = {"forget_fact", "type_text", "press_hotkey", "click_at"}


def requires_confirmation(name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """Return (True, summary) for Tier-3 actions that require explicit user confirmation."""
    if name == "control_window" and str(arguments.get("action", "")).strip().lower() == "close":
        target = str(arguments.get("title_query") or "the active window")
        return True, f"close window '{target}'"
    if name not in _CONFIRM_ALWAYS:
        return False, ""
    if name == "forget_fact":
        return True, f"delete remembered fact '{arguments.get('key', '')}'"
    if name == "type_text":
        preview = str(arguments.get("text", ""))[:40]
        return True, f"type '{preview}' into the active window"
    if name == "press_hotkey":
        keys = "+".join(str(k) for k in (arguments.get("keys") or []))
        return True, f"press keyboard shortcut {keys or '(none)'}"
    if name == "click_at":
        x, y = arguments.get("x"), arguments.get("y")
        pos = f"({x}, {y})" if x is not None and y is not None else "the current cursor position"
        return True, f"{arguments.get('button', 'left')}-click at {pos}"
    return True, name


# ---------------------------------------------------------------------------
# Tool registry & Ollama schemas
# ---------------------------------------------------------------------------

TOOL_MAP: dict[str, Callable[..., dict[str, Any]]] = {
    "get_current_datetime": get_current_datetime,
    "open_app": open_app,
    "open_url": open_url,
    "set_timer": set_timer,
    "add_note": add_note,
    "list_notes": list_notes,
    "add_todo": add_todo,
    "list_todos": list_todos,
    "complete_todo": complete_todo,
    "remember_fact": remember_fact,
    "recall_facts": recall_facts,
    "forget_fact": forget_fact,
    "search_memory": search_memory,
    "inspect_screen": inspect_screen,
    "set_volume": set_volume,
    "mute_volume": mute_volume,
    "get_system_status": get_system_status,
    "unload_model": unload_model,
    "calculate": calculate,
    "web_search": web_search,
    "fetch_webpage": fetch_webpage,
    "get_weather": get_weather,
    "search_local_files": search_local_files,
    "run_background_task": run_background_task,
    "list_background_tasks": list_background_tasks,
    "cancel_background_task": cancel_background_task,
    "media_control": automation.media_control,
    "list_windows": automation.list_windows,
    "control_window": automation.control_window,
    "get_clipboard": automation.get_clipboard,
    "set_clipboard": automation.set_clipboard,
    "press_hotkey": automation.press_hotkey,
    "type_text": automation.type_text,
    "click_at": automation.click_at,
    "inspect_active_ui": automation.inspect_active_ui,
}


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    _schema("get_current_datetime", "Get current local date, weekday, and time.", {}),
    _schema(
        "open_app",
        "Launch an installed Windows desktop app if it is not yet running (e.g. Notepad, Spotify, Chrome, VS Code). If an app/browser is already open and the user wants to bring it up, use control_window(action='focus') instead. For websites like YouTube or Gmail, use open_url.",
        {"app_name": {"type": "string", "description": "App display name or executable alias."}},
        ["app_name"],
    ),
    _schema(
        "open_url",
        "Open a website or URL in the browser (e.g. YouTube, Gmail, Google, or https://...).",
        {"url": {"type": "string", "description": "Full URL or domain name."}},
        ["url"],
    ),
    _schema(
        "set_timer",
        "Set a non-blocking countdown timer in seconds with toast and voice alert.",
        {
            "seconds": {"type": "integer", "description": "Duration in seconds (1 to 86400)."},
            "label": {"type": "string", "description": "Short label for the timer."},
        },
        ["seconds"],
    ),
    _schema(
        "add_note",
        "Save a persistent note to local SQLite storage.",
        {"title": {"type": "string"}, "content": {"type": "string"}},
        ["title", "content"],
    ),
    _schema("list_notes", "Search or list saved notes.", {"query": {"type": "string"}}),
    _schema("add_todo", "Add a task to the local to-do list.", {"task": {"type": "string"}}, ["task"]),
    _schema("list_todos", "List pending or completed to-do items.", {"include_done": {"type": "boolean"}}),
    _schema("complete_todo", "Mark a to-do item done by numeric ID.", {"todo_id": {"type": "integer"}}, ["todo_id"]),
    _schema(
        "remember_fact",
        "Store or update a persistent personal fact or preference about the user (e.g. city, name, favorite, job).",
        {
            "key": {"type": "string", "description": "Short snake_case key such as user_city or favorite_drink."},
            "value": {"type": "string"},
            "category": {"type": "string", "enum": ["personal", "preference", "work", "general"]},
        },
        ["key", "value"],
    ),
    _schema("recall_facts", "Search stored personal facts about the user.", {"query": {"type": "string"}}),
    _schema("forget_fact", "Delete a stored personal fact by key.", {"key": {"type": "string"}}, ["key"]),
    _schema(
        "search_memory",
        "Search past conversations, session summaries, saved notes, and personal facts by topic or keyword.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    _schema(
        "inspect_screen",
        "Capture the Windows desktop and zoomed mouse cursor area via vision model. Use when user asks what is on screen, under their cursor, to read UI/errors, or explain what they are looking at.",
        {"question": {"type": "string", "description": "Specific question to answer from the screenshot."}},
    ),
    _schema(
        "set_volume",
        "Set Windows master speaker volume percentage (0 to 100).",
        {"level_percent": {"type": "integer"}},
        ["level_percent"],
    ),
    _schema("mute_volume", "Mute or unmute Windows master speaker audio.", {"muted": {"type": "boolean"}}, ["muted"]),
    _schema("get_system_status", "Get current Windows CPU, RAM usage, and battery status.", {}),
    _schema("unload_model", "Unload LLM from GPU VRAM immediately (gaming/VRAM free mode).", {}),
    _schema(
        "calculate",
        "Evaluate an exact arithmetic or scientific math expression (e.g. '0.18 * 2450', 'sqrt(144)').",
        {"expression": {"type": "string"}},
        ["expression"],
    ),
    _schema(
        "web_search",
        "Search the live web via DuckDuckGo for current facts, news, or answers.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    _schema(
        "fetch_webpage",
        "Download and extract readable text from a specific webpage URL.",
        {"url": {"type": "string"}, "max_chars": {"type": "integer"}},
        ["url"],
    ),
    _schema(
        "get_weather",
        "Get live weather conditions and today's high/low forecast for a city.",
        {"city": {"type": "string", "description": "City name; leave empty to use saved city or IP location."}},
    ),
    _schema(
        "search_local_files",
        "Search local Documents, Desktop, or Downloads folders by filename or text content.",
        {"query": {"type": "string"}, "folder": {"type": "string"}},
        ["query"],
    ),
    _schema(
        "run_background_task",
        "Start a slow search/fetch tool asynchronously in the background when the user asks to do it in the background or report back later. Allowed tool_name values: web_search, fetch_webpage, get_weather, search_local_files, get_system_status.",
        {
            "tool_name": {
                "type": "string",
                "enum": ["web_search", "fetch_webpage", "get_weather", "search_local_files", "get_system_status"],
            },
            "arguments": {"type": "object", "description": "Keyword arguments for tool_name."},
            "label": {"type": "string", "description": "Short human-readable task description."},
        },
        ["tool_name"],
    ),
    _schema(
        "list_background_tasks",
        "Check status and results of running or recently completed background tasks.",
        {"include_done": {"type": "boolean"}},
    ),
    _schema(
        "cancel_background_task",
        "Cancel a running/queued background task by task_id (e.g. 't1') or 'all'.",
        {"task_id": {"type": "string"}},
        ["task_id"],
    ),
    _schema(
        "media_control",
        "Control media playback (pause/play music or video, next track, previous track, stop playback) WITHOUT muting system volume.",
        {"action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop"]}},
        ["action"],
    ),
    _schema(
        "list_windows",
        "List visible open Windows applications and see which window is currently active.",
        {"limit": {"type": "integer"}},
    ),
    _schema(
        "control_window",
        "Focus, minimize, maximize, restore, snap_left, snap_right, or close an open Windows window (leave title_query empty for active window; 'close' requires user confirmation).",
        {
            "title_query": {"type": "string", "description": "Window title keyword or empty for active window."},
            "action": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "snap_left", "snap_right", "close"]},
        },
        ["action"],
    ),
    _schema("get_clipboard", "Read current text from the Windows clipboard.", {"max_chars": {"type": "integer"}}),
    _schema("set_clipboard", "Copy text onto the Windows clipboard.", {"text": {"type": "string"}}, ["text"]),
    _schema(
        "inspect_active_ui",
        "Fast 0-VRAM Windows UI Automation inspection of the active window title, focused element, and visible buttons/tabs/controls. Prefer this before inspect_screen for app/UI questions.",
        {"max_elements": {"type": "integer"}},
    ),
    _schema(
        "press_hotkey",
        "Send a keyboard shortcut (e.g. ['ctrl', 'c'], ['alt', 'tab']). Requires confirmation before executing.",
        {"keys": {"type": "array", "items": {"type": "string"}}},
        ["keys"],
    ),
    _schema(
        "type_text",
        "Type text into the currently active window. Requires confirmation before executing.",
        {"text": {"type": "string"}, "press_enter": {"type": "boolean"}},
        ["text"],
    ),
    _schema(
        "click_at",
        "Click mouse at (x, y) or current cursor position. Requires confirmation before executing.",
        {
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
            "double": {"type": "boolean"},
        },
    ),
]

_SCHEMA_BY_NAME: dict[str, dict[str, Any]] = {
    s["function"]["name"]: s for s in TOOL_SCHEMAS
}

TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "system": (
        "open_app",
        "open_url",
        "set_volume",
        "mute_volume",
        "get_system_status",
        "unload_model",
        "get_current_datetime",
        "calculate",
    ),
    "vision": ("inspect_active_ui", "inspect_screen", "list_windows", "open_app", "web_search"),
    "web": ("web_search", "fetch_webpage", "get_weather", "open_url", "calculate", "get_current_datetime"),
    "productivity": (
        "set_timer",
        "add_note",
        "list_notes",
        "add_todo",
        "list_todos",
        "complete_todo",
        "search_local_files",
        "run_background_task",
        "list_background_tasks",
        "cancel_background_task",
        "get_current_datetime",
    ),
    "memory": ("remember_fact", "recall_facts", "forget_fact", "search_memory"),
    "automation": (
        "media_control",
        "list_windows",
        "control_window",
        "get_clipboard",
        "set_clipboard",
        "inspect_active_ui",
        "press_hotkey",
        "type_text",
        "click_at",
    ),
}

_GROUP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "system",
        re.compile(
            r"\b(?:open|launch|start|run|volume|mute|unmute|louder|quieter|sound|"
            r"cpu|ram|memory usage|battery|vram|unload|gaming|"
            r"what time|current time|the time|what date|today's date|todays date|what day is|"
            r"calculate|percent|sum|multiply|divide|sqrt|math|\d+\s*[-+*/^%]\s*\d+)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "vision",
        re.compile(
            r"\b(?:screen|cursor|mouse|pointer|looking at|on display|this window|"
            r"read (?:this|the)|screenshot|what is this|what error|explain this|"
            r"buttons?|tabs?|controls?|active window|focused)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "web",
        re.compile(
            r"\b(?:weather|forecast|temperature|rain|search|google|look up|online|"
            r"news|price|score|youtube|http|https|\.com|\.org|webpage|website|link)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "productivity",
        re.compile(
            r"\b(?:timer|alarm|countdown|remind|minute|minutes|second|seconds|"
            r"note|notes|todo|to-do|task|tasks|done|complete|file|files|folder|"
            r"document|documents|desktop|downloads|find .* file|"
            r"background|cancel|running|progress|let me know when)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "memory",
        re.compile(
            r"\b(?:remember|forget|recall|my name|call me|i live|i am from|i'm from|"
            r"my favorite|my favourite|i prefer|i like|save that|about me|"
            r"discussed|talked about|earlier|yesterday|last time|conversation|did we)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "automation",
        re.compile(
            r"\b(?:play|pause|unpause|resume|skip|video|track|song|music|media|"
            r"window|windows|browser|tab|tabs|switch to|focus|minimize|maximize|restore|snap|close|"
            r"clipboard|copied|copy|paste|type |press |hotkey|shortcut|click)\b",
            re.IGNORECASE,
        ),
    ),
)

_AMBIGUOUS_ACTION_RE = re.compile(
    r"\b(?:check|show|find|get|do|help|fix|tell me my|what's my|whats my)\b",
    re.IGNORECASE,
)


def select_tools_for_query(user_text: str) -> list[dict[str, Any]]:
    """Route a user utterance to only the relevant subset of tools (0 tools for pure chat)."""
    text = (user_text or "").strip()
    if not text:
        return []

    matched_groups: list[str] = []
    for group_name, pattern in _GROUP_PATTERNS:
        if pattern.search(text):
            matched_groups.append(group_name)

    if not matched_groups:
        # Pure conversational chatter receives 0 tools (faster prefill & zero accidental tool calls)
        if not _AMBIGUOUS_ACTION_RE.search(text):
            return []
        matched_groups = ["system", "productivity", "memory"]

    selected_names: list[str] = []
    seen: set[str] = set()
    for group_name in matched_groups:
        for tool_name in TOOL_GROUPS[group_name]:
            if tool_name not in seen and tool_name in _SCHEMA_BY_NAME:
                seen.add(tool_name)
                selected_names.append(tool_name)

    return [_SCHEMA_BY_NAME[name] for name in selected_names]


def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a registered tool safely and return JSON-serializable output."""
    func = TOOL_MAP.get(name)
    if func is None:
        return {"status": "error", "error": f"Unknown tool: {name}"}
    try:
        return func(**arguments)
    except TypeError as exc:
        return {"status": "error", "error": f"Invalid arguments for {name}: {exc}"}
    except Exception as exc:
        return {"status": "error", "error": f"Tool {name} failed: {exc}"}
