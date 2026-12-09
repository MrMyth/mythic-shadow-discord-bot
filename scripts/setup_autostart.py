# scripts/setup_autostart.py
"""Создаёт ярлык автозапуска бота в папке «Автозагрузка» Windows.

Ярлык запускает python.exe scripts/autostart_bot.py. Лаунчер ждёт
AUTOSTART_DELAY_MINUTES минут, затем запускает супервизор и бота.
Прав администратора не требует.

Удалить автозапуск: scripts/remove_autostart.py
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts_repeatable")))
from common_paths import (  # noqa: E402
    AUTOSTART_DELAY_MINUTES,
    ROOT,
    get_autostart_shortcut_path,
    get_shortcut_icon,
    interactive_pause,
)
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402

AUTOSTART_PY = os.path.join(ROOT, "scripts", "autostart_bot.py")
TARGET = sys.executable
TARGET_ARGS = f'"{AUTOSTART_PY}"'


def run_ps(command: str) -> tuple:
    cmd = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


def ps_quote(value: str) -> str:
    return value.replace("'", "''")


def main() -> int:
    if not os.path.isfile(AUTOSTART_PY):
        print(BotStrings.SCRIPT_AUTOSTART_ERR_FILE.format(file=AUTOSTART_PY))
        return 1

    shortcut_path = get_autostart_shortcut_path()
    icon_path = get_shortcut_icon()
    print(
        BotStrings.SCRIPT_AUTOSTART_CREATING.format(
            path=shortcut_path,
            delay=AUTOSTART_DELAY_MINUTES,
        )
    )

    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{ps_quote(shortcut_path)}'); "
        f"$sc.TargetPath = '{ps_quote(TARGET)}'; "
        f"$sc.Arguments = '{ps_quote(TARGET_ARGS)}'; "
        f"$sc.WorkingDirectory = '{ps_quote(ROOT)}'; "
        "$sc.Description = 'Mythic Shadow Discord Bot'; "
        f"$sc.IconLocation = '{ps_quote(icon_path)},0'; "
        "try { $sc.Save() } catch { Write-Output ('SAVE_ERROR: ' + $_.Exception.Message) }"
    )

    try:
        os.makedirs(os.path.dirname(shortcut_path), exist_ok=True)
        result = run_ps(ps)
        out = (result.stdout or "").strip()
        if "SAVE_ERROR" in out:
            err = out[out.index("SAVE_ERROR") + len("SAVE_ERROR: "):][:400]
            print(BotStrings.SCRIPT_AUTOSTART_ERR_CREATE.format(err=err))
            return 1
        if result.returncode != 0 or not os.path.isfile(shortcut_path):
            err = (result.stderr or result.stdout or "").strip()[:400]
            print(BotStrings.SCRIPT_AUTOSTART_ERR_CREATE.format(err=err))
            return 1
    except Exception as exc:
        print(BotStrings.SCRIPT_AUTOSTART_ERR_CREATE.format(err=exc))
        return 1

    print(BotStrings.SCRIPT_AUTOSTART_DONE.format(path=shortcut_path))
    print(BotStrings.SCRIPT_AUTOSTART_DONE_BOT.format(delay=AUTOSTART_DELAY_MINUTES))
    print(BotStrings.SCRIPT_AUTOSTART_DONE_WINDOW)
    print(BotStrings.SCRIPT_AUTOSTART_REMOVE_HINT)
    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        interactive_pause()
    sys.exit(code)
