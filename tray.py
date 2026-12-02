"""Windows System Tray icon and controls for FRIDAY."""

from __future__ import annotations

import threading
from typing import Callable

from PIL import Image, ImageDraw

import config


def _create_tray_image() -> Image.Image:
    """Draw a sleek Liquid-Glass circular 'F' icon for the Windows taskbar tray."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.ellipse((4, 4, size - 4, size - 4), fill="#0F172A", outline="#38BDF8", width=5)
    # Crisp "F" glyph
    draw.line([(23, 20), (23, 45)], fill="#F8FAFC", width=5)
    draw.line([(23, 20), (43, 20)], fill="#F8FAFC", width=5)
    draw.line([(23, 32), (38, 32)], fill="#38BDF8", width=5)
    return img


class FridayTray:
    """Manages FRIDAY's Windows notification-area tray icon."""

    def __init__(
        self,
        on_show: Callable[[], None],
        is_wake_enabled: Callable[[], bool],
        on_toggle_wake: Callable[[], None],
        on_unload_vram: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_show = on_show
        self._is_wake_enabled = is_wake_enabled
        self._on_toggle_wake = on_toggle_wake
        self._on_unload_vram = on_unload_vram
        self._on_quit = on_quit
        self._icon = None

    def start(self) -> bool:
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem(f"Show {config.ASSISTANT_NAME}", lambda _icon, _item: self._on_show(), default=True),
                pystray.MenuItem(
                    f'Wake Word ("{config.ASSISTANT_NAME}")',
                    lambda _icon, _item: self._on_toggle_wake(),
                    checked=lambda _item: self._is_wake_enabled(),
                ),
                pystray.MenuItem(
                    "Unload VRAM (Gaming Mode)",
                    lambda _icon, _item: threading.Thread(target=self._on_unload_vram, daemon=True).start(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda _icon, _item: self._on_quit()),
            )
            self._icon = pystray.Icon(
                config.ASSISTANT_NAME.lower(),
                _create_tray_image(),
                f"{config.ASSISTANT_NAME} — Say '{config.ASSISTANT_NAME}' or hold Space",
                menu,
            )
            self._icon.run_detached()
            return True
        except Exception as exc:
            print(f"[tray] System tray unavailable ({exc}).")
            return False

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
