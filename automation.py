"""Safe Windows desktop automation: media keys, window management, clipboard, UIA, and input."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Any

_MEDIA_VKS: dict[str, int] = {
    "play": 0xB3,
    "pause": 0xB3,
    "play_pause": 0xB3,
    "toggle": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "prev": 0xB1,
    "stop": 0xB2,
}

_KEY_VKS: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "windows": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
for _i, _ch in enumerate("abcdefghijklmnopqrstuvwxyz", start=0x41):
    _KEY_VKS[_ch] = _i
for _i, _d in enumerate("0123456789", start=0x30):
    _KEY_VKS[_d] = _i
for _f in range(1, 13):
    _KEY_VKS[f"f{_f}"] = 0x6F + _f

_BLOCKED_HOTKEYS: set[frozenset[str]] = {
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "alt", "del"}),
}

_SKIP_WINDOW_TITLES = {"", "FRIDAY", "Program Manager", "Windows Input Experience"}


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def media_control(action: str) -> dict[str, Any]:
    """Send a hardware media key event (play_pause, next, previous, stop) without muting volume."""
    key = (action or "").strip().lower().replace(" ", "_")
    vk = _MEDIA_VKS.get(key)
    if vk is None:
        return {
            "status": "error",
            "error": f"Unknown media action '{action}'. Use play_pause, next, previous, or stop.",
        }
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(vk, 0, 2, 0)
        return {"status": "ok", "action": key}
    except Exception as exc:
        return {"status": "error", "error": f"Media key failed: {exc}"}


def list_windows(limit: int = 15) -> dict[str, Any]:
    """Enumerate visible top-level desktop windows and identify the active window."""
    try:
        import win32gui

        fg = win32gui.GetForegroundWindow()
        fg_title = (win32gui.GetWindowText(fg) or "").strip() if fg else ""
        windows: list[dict[str, Any]] = []

        def _enum_cb(hwnd: int, _extra: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if title in _SKIP_WINDOW_TITLES or len(title) < 2:
                return True
            windows.append(
                {
                    "hwnd": hwnd,
                    "title": title[:120],
                    "is_active": hwnd == fg,
                    "minimized": bool(win32gui.IsIconic(hwnd)),
                }
            )
            return True

        win32gui.EnumWindows(_enum_cb, None)
        return {"active_window": fg_title, "windows": windows[: max(1, int(limit))]}
    except Exception as exc:
        return {"status": "error", "error": f"Could not list windows: {exc}"}


def _resolve_window_hwnd(title_query: str) -> tuple[int | None, str]:
    import win32gui

    q = (title_query or "").strip().lower()
    if not q or q in {"active", "current", "this", "foreground"}:
        fg = win32gui.GetForegroundWindow()
        return (fg, (win32gui.GetWindowText(fg) or "").strip()) if fg else (None, "")

    candidates: list[tuple[int, str]] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        if win32gui.IsWindowVisible(hwnd):
            t = (win32gui.GetWindowText(hwnd) or "").strip()
            if t and t not in _SKIP_WINDOW_TITLES:
                candidates.append((hwnd, t))
        return True

    win32gui.EnumWindows(_cb, None)
    for hwnd, title in candidates:
        if q == title.lower():
            return hwnd, title
    for hwnd, title in candidates:
        if q in title.lower():
            return hwnd, title
    return None, ""


def control_window(title_query: str = "", action: str = "focus") -> dict[str, Any]:
    """Focus, minimize, maximize, restore, snap_left, snap_right, or close a desktop window."""
    act = (action or "focus").strip().lower().replace(" ", "_")
    valid = {"focus", "minimize", "maximize", "restore", "snap_left", "snap_right", "close"}
    if act not in valid:
        return {"status": "error", "error": f"Unknown window action '{action}'. Use one of {sorted(valid)}."}

    try:
        import win32api
        import win32con
        import win32gui

        hwnd, resolved_title = _resolve_window_hwnd(title_query)
        if not hwnd:
            return {"status": "not_found", "message": f"No open window matching '{title_query}'."}

        if act == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif act == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif act == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif act == "focus":
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
        elif act in {"snap_left", "snap_right"}:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Work"]
            mid_x = left + (right - left) // 2
            x = left if act == "snap_left" else mid_x
            w = (mid_x - left) if act == "snap_left" else (right - mid_x)
            win32gui.MoveWindow(hwnd, x, top, w, bottom - top, True)
            win32gui.SetForegroundWindow(hwnd)
        elif act == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)

        return {"status": "ok", "action": act, "window": resolved_title or "(active window)"}
    except Exception as exc:
        return {"status": "error", "error": f"Window action failed: {exc}"}


def get_clipboard(max_chars: int = 2000) -> dict[str, Any]:
    """Read current text from the Windows clipboard."""
    import win32clipboard
    import win32con

    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    data = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
                    if len(data) > max_chars:
                        data = data[:max_chars] + "..."
                    return {"status": "ok", "text": data}
                return {"status": "empty", "text": ""}
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.05)
    return {"status": "error", "error": "Clipboard is currently locked by another app."}


def set_clipboard(text: str) -> dict[str, Any]:
    """Write text to the Windows clipboard."""
    import win32clipboard
    import win32con

    clean = str(text)
    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, clean)
                return {"status": "copied", "length": len(clean)}
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.05)
    return {"status": "error", "error": "Clipboard is currently locked by another app."}


def press_hotkey(keys: list[str]) -> dict[str, Any]:
    """Send a keyboard shortcut (e.g. ['ctrl', 'c'], ['alt', 'tab'])."""
    if not keys:
        return {"status": "error", "error": "Provide one or more keys to press."}

    normalized = [k.strip().lower() for k in keys if str(k).strip()]
    if frozenset(normalized) in _BLOCKED_HOTKEYS:
        return {"status": "blocked", "error": "System security hotkey is blocked."}

    vks: list[int] = []
    for k in normalized:
        vk = _KEY_VKS.get(k)
        if vk is None:
            return {"status": "error", "error": f"Unsupported key '{k}'."}
        vks.append(vk)

    user32 = ctypes.windll.user32
    pressed: list[int] = []
    try:
        for vk in vks:
            user32.keybd_event(vk, 0, 0, 0)
            pressed.append(vk)
            time.sleep(0.015)
        time.sleep(0.025)
    finally:
        for vk in reversed(pressed):
            user32.keybd_event(vk, 0, 2, 0)
    return {"status": "ok", "keys": normalized}


def type_text(text: str, press_enter: bool = False) -> dict[str, Any]:
    """Type Unicode text into the currently active window via Win32 SendInput."""
    content = str(text)
    if not content:
        return {"status": "error", "error": "Text to type cannot be empty."}
    if len(content) > 500:
        return {"status": "error", "error": "Text exceeds 500 character safety limit."}

    user32 = ctypes.windll.user32
    INPUT_KEYBOARD = 1
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002

    events: list[_INPUT] = []
    for ch in content:
        code = ord(ch)
        down = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)))
        up = _INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)),
        )
        events.extend((down, up))

    arr = (_INPUT * len(events))(*events)
    user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(_INPUT))
    if press_enter:
        press_hotkey(["enter"])
    return {"status": "typed", "length": len(content), "pressed_enter": bool(press_enter)}


def click_at(x: int | None = None, y: int | None = None, button: str = "left", double: bool = False) -> dict[str, Any]:
    """Click the mouse at (x, y) physical pixels, or at the current cursor position if omitted."""
    import win32api
    import win32con

    btn = (button or "left").strip().lower()
    if btn not in {"left", "right", "middle"}:
        return {"status": "error", "error": f"Invalid mouse button '{button}'."}

    try:
        if x is not None and y is not None:
            win32api.SetCursorPos((int(x), int(y)))
        cur_x, cur_y = win32api.GetCursorPos()

        down_up = {
            "left": (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
            "right": (win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP),
            "middle": (win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP),
        }[btn]

        clicks = 2 if double else 1
        for idx in range(clicks):
            win32api.mouse_event(down_up[0], cur_x, cur_y, 0, 0)
            time.sleep(0.015)
            win32api.mouse_event(down_up[1], cur_x, cur_y, 0, 0)
            if idx + 1 < clicks:
                time.sleep(0.05)

        return {"status": "clicked", "x": cur_x, "y": cur_y, "button": btn, "double": bool(double)}
    except Exception as exc:
        return {"status": "error", "error": f"Mouse click failed: {exc}"}


def inspect_active_ui(max_elements: int = 25) -> dict[str, Any]:
    """Read active window title, focused control, and visible UI controls via Windows UIA (<50ms, 0 VRAM)."""
    try:
        import comtypes
        import comtypes.client as cc
        import win32gui

        comtypes.CoInitialize()
        uia = cc.GetModule("UIAutomationCore.dll")
        from comtypes.gen.UIAutomationClient import CUIAutomation

        auto = cc.CreateObject(CUIAutomation._reg_clsid_, interface=uia.IUIAutomation)
        hwnd = win32gui.GetForegroundWindow()
        title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""

        focused_info = ""
        try:
            focused = auto.GetFocusedElement()
            if focused:
                fname = (focused.CurrentName or "").strip()
                fcls = (focused.CurrentClassName or "").strip()
                focused_info = f"{fname} [{fcls}]".strip()
        except Exception:
            pass

        elements: list[str] = []
        if hwnd:
            try:
                root = auto.ElementFromHandle(hwnd)
                if root:
                    walker = auto.ControlViewWalker
                    seen: set[str] = set()
                    queue: list[tuple[Any, int]] = [(root, 0)]
                    visited = 0
                    max_items = max(1, int(max_elements))
                    while queue and len(elements) < max_items and visited < 80:
                        node, depth = queue.pop(0)
                        visited += 1
                        if depth > 0:
                            try:
                                name = (node.CurrentName or "").strip()
                            except Exception:
                                name = ""
                            if name and name not in seen:
                                seen.add(name)
                                elements.append(name[:80])
                        if depth < 3:
                            try:
                                child = walker.GetFirstChildElement(node)
                                child_count = 0
                                while child and child_count < 25:
                                    queue.append((child, depth + 1))
                                    child = walker.GetNextSiblingElement(child)
                                    child_count += 1
                            except Exception:
                                pass
            except Exception:
                # Protected/elevated UIPI windows still safely return active_window + focused_element
                pass

        return {
            "status": "ok",
            "active_window": title,
            "focused_element": focused_info,
            "visible_controls": elements,
        }
    except Exception as exc:
        return {"status": "error", "error": f"UI inspection unavailable: {exc}"}
