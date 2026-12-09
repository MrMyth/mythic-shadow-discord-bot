# scripts_repeatable/common_paths.py
"""Единый источник путей для многоразовых скриптов в scripts_repeatable/,
а также для одноразовых в scripts/.

ROOT вычисляется от расположения ЭТОГО файла: scripts_repeatable/ -> корень проекта.
Путь ярлыка автозапуска берётся из APPDATA текущего пользователя Windows.
"""
from __future__ import annotations

import glob
import os
import subprocess
import sys
from typing import Optional

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPTS_DIR)
START_SCRIPT = os.path.join(ROOT, "start.py")
WATCHDOG_SCRIPT = os.path.join(ROOT, "bot_watchdog.py")
STOP_FLAG_FILE = os.path.join(ROOT, "watchdog_stop.flag")

AUTOSTART_SHORTCUT_NAME = "Mythic Shadow Bot.lnk"
AUTOSTART_DELAY_MINUTES = 5
AUTOSTART_DELAY_SECONDS = AUTOSTART_DELAY_MINUTES * 60


def get_shortcut_icon() -> str:
    preferred = os.path.join(ROOT, "Logo.ico")
    if os.path.isfile(preferred):
        return preferred
    icons = sorted(glob.glob(os.path.join(ROOT, "*.ico")))
    return icons[0] if icons else sys.executable


def get_autostart_shortcut_path() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(
        appdata,
        "Microsoft",
        "Windows",
        "Start Menu",
        "Programs",
        "Startup",
        AUTOSTART_SHORTCUT_NAME,
    )


def interactive_pause(message: Optional[str] = None) -> None:
    """Пауза при интерактивном запуске (двойной клик по .py): окно не закрывается
    мгновенно, результат и ошибки можно прочитать.

    - при неинтерактивном запуске (stdin не tty) — молча пропускается;
    - при ошибках ввода — молча пропускается.
    """
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            if message is None:
                from constants.strings import BotStrings
                message = str(BotStrings.LOG_ERROR_HANDLER_PRESS_ENTER)
            input(message)
    except Exception:
        pass
