# scripts/make_shortcut.py
"""Создаёт ярлык "Mythic Shadow Bot" на рабочем столе:

  - запускает scripts_repeatable/start_bot.py (супервизор + бот);
  - рабочая папка — корень проекта;
  - иконка — первый найденный *.ico в корне проекта (Logo.ico).

Прав администратора не требует.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts_repeatable")))
from common_paths import ROOT, get_shortcut_icon  # noqa: E402
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402

SHORTCUT_NAME = "Mythic Shadow Bot.lnk"
# Ярлык запускает python.exe + start_bot.py напрямую: работоспособность не
# зависит от файловой ассоциации .py (которая может указывать на редактор)
TARGET = sys.executable
TARGET_ARGS = f'"{os.path.join(ROOT, "scripts_repeatable", "start_bot.py")}"'


def run_ps(command: str) -> tuple:
    """Запуск PowerShell с UTF-8 выводом (иначе cp866 → UnicodeDecodeError в reader-потоке)."""
    cmd = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


def get_desktop() -> str:
    out = run_ps("[Environment]::GetFolderPath('Desktop')")
    desktop = (out.stdout or "").strip()
    if not desktop or not os.path.isdir(desktop):
        # Fallback: профиль пользователя
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    return desktop


def ps_quote(s: str) -> str:
    """Экранирование одинарных кавычек для PowerShell-строк."""
    return s.replace("'", "''")


def main() -> int:
    if not os.path.isfile(TARGET):
        print(BotStrings.SCRIPT_SHORTCUT_ERR_NO_INTERPRETER.format(target=TARGET))
        return 1

    icon = get_shortcut_icon()
    print(BotStrings.SCRIPT_SHORTCUT_ICON.format(icon=icon))

    desktop = get_desktop()
    lnk = os.path.join(desktop, SHORTCUT_NAME)

    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{ps_quote(lnk)}'); "
        f"$sc.TargetPath = '{ps_quote(TARGET)}'; "
        f"$sc.Arguments = '{ps_quote(TARGET_ARGS)}'; "
        f"$sc.WorkingDirectory = '{ps_quote(ROOT)}'; "
        "$sc.Description = 'Mythic Shadow Discord Bot'; "
    )
    ps += f"$sc.IconLocation = '{ps_quote(icon)},0'; "
    ps += ("try { $sc.Save() } catch { Write-Output ('SAVE_ERROR: ' + $_.Exception.Message) }")

    try:
        result = run_ps(ps)
        out = (result.stdout or "").strip()
        if "SAVE_ERROR" in out:
            print(BotStrings.SCRIPT_SHORTCUT_ERR_SAVE.format(out=out[out.index('SAVE_ERROR') + len('SAVE_ERROR: '):][:300]))
            return 1
        if result.returncode != 0 or not os.path.isfile(lnk):
            err = (result.stderr or "").strip()[:300]
            print(BotStrings.SCRIPT_SHORTCUT_ERR_CREATE.format(err=err))
            return 1
        print(BotStrings.SCRIPT_SHORTCUT_CREATED.format(lnk=lnk))
        return 0
    except Exception as e:
        print(BotStrings.SCRIPT_SHORTCUT_ERR_EXC.format(e=e))
        return 1


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        from common_paths import interactive_pause
        interactive_pause()
    sys.exit(code)
