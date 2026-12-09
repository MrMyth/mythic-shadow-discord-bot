# scripts/autostart_bot.py
"""Точка входа ярлыка из «Автозагрузки» Windows.

При входе в систему ждёт AUTOSTART_DELAY_MINUTES минут, затем сбрасывает
флаг остановки и запускает bot_watchdog.py. Watchdog и бот работают
в одной консоли (два процесса в одном окне).
"""
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts_repeatable")))
from common_paths import (  # noqa: E402
    AUTOSTART_DELAY_MINUTES,
    AUTOSTART_DELAY_SECONDS,
    ROOT,
    STOP_FLAG_FILE,
    WATCHDOG_SCRIPT,
)
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402

# Под ярлыком автозапуска sys.stdout/stderr могут быть None (python без консоли):
# print() тогда падает с AttributeError
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    print(
        BotStrings.SCRIPT_AUTOSTART_WAIT.format(delay=AUTOSTART_DELAY_MINUTES),
        flush=True,
    )
    try:
        time.sleep(AUTOSTART_DELAY_SECONDS)
    except KeyboardInterrupt:
        return 0

    try:
        if os.path.exists(STOP_FLAG_FILE):
            os.remove(STOP_FLAG_FILE)
    except OSError:
        pass

    import subprocess
    try:
        # Тот же watchdog запускается start_bot.py: у «Автозагрузки» и
        # интерактивного старта разные точки входа, но общие пути берутся из
        # common_paths. От двух watchdog'ов защищают single-instance и
        # watchdog_stop.flag.
        result = subprocess.run([sys.executable, WATCHDOG_SCRIPT], cwd=ROOT)
        return result.returncode or 0
    except Exception as e:
        print(BotStrings.SCRIPT_AUTOSTART_SUPERVISOR_ERR.format(e=e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
