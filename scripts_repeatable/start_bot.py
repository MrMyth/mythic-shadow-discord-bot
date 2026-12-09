# scripts_repeatable/start_bot.py
"""Запуск бота под супервизором: сброс флага остановки + bot_watchdog.py.

Запускается ярлыком (make_shortcut.py в scripts/) или вручную: python start_bot.py.
Watchdog и бот работают в ОДНОЙ консоли — два процесса в одном окне
(бот наследует консоль супервизора). Закрытие окна останавливает всё.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common_paths import ROOT, STOP_FLAG_FILE, WATCHDOG_SCRIPT  # noqa: E402
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402


def main() -> int:
    # Сбрасываем флаг остановки от прошлого запуска stop_bot
    try:
        if os.path.exists(STOP_FLAG_FILE):
            os.remove(STOP_FLAG_FILE)
    except OSError as e:
        print(BotStrings.SCRIPT_START_FLAG_DEL_ERR.format(e=e))

    print(BotStrings.SCRIPT_START_SUPERVISOR)
    try:
        # Тот же watchdog запускается scripts/autostart_bot.py: это разные
        # точки входа (интерактивный старт и «Автозагрузка»), обе берут пути из
        # common_paths. От одновременного дубля защищают single-instance и
        # watchdog_stop.flag.
        result = subprocess.run([sys.executable, WATCHDOG_SCRIPT], cwd=ROOT)
        return result.returncode or 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        print(BotStrings.SCRIPT_START_SUPERVISOR_ERR.format(e=e))
        return 1


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        # Двойной клик по .py: окно не закрывается мгновенно
        from common_paths import interactive_pause
        interactive_pause()
    sys.exit(code)
