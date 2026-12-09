# bot_watchdog.py
# Внешний супервизор бота (только stdlib).
#
# Бот внутри процесса уже бессмертен (run_forever + os.execv), но если умирает
# сам процесс (жёсткий краш, kill) — бота больше никто не поднимает. Этот
# скрипт закрывает именно этот пробел: запускает бота, следит за ним и
# перезапускает при падении.
#
# Окно одно: бот наследует консоль супервизора — в одном окне живут
# два процесса. Отсюда следствия:
#   - Закрытие окна (крестик) убивает ОБА процесса — поднять бота в этом
#     случае некому. Это цена одного окна, обойти её в такой схеме нельзя.
#   - Ctrl+C консоль доставляет обоим процессам: супервизор перехватывает
#     KeyboardInterrupt и даёт боту завершиться штатно (KEYBOARD_INTERRUPT_MODE)
#     или перезапуститься, а сам выходит, только если бот не вернулся.
#
# Принципы:
#   - Штатные остановки (admin /shutdown, Ctrl+C-stop, критическая остановка)
#     оставляют system_configs/stop_reason.json — watchdog в этом случае НЕ
#     перезапускает бота и завершается.
#   - Внутренний перезапуск бота (os.execv) заменяет образ процесса, сохраняя
#     PID в том же окне. Watchdog дополнительно ищет процесс по командной
#     строке, поэтому не считает reexec падением.
#   - Защита от шторма падений: экспоненциальная задержка + длинная пауза
#     при частых падениях подряд.
#   - Остановка всей системы: scripts/stop_bot.py (создаёт watchdog_stop.flag).

import os
import re
import sys
import time
import subprocess
from collections import deque
from typing import Callable, Optional, List

# --- Константы (можно переопределить через env для тестов) ---
ROOT = os.path.dirname(os.path.abspath(__file__))
START_SCRIPT = os.path.join(ROOT, "start.py")
STOP_FLAG_FILE = os.path.join(ROOT, "watchdog_stop.flag")


def _data_path() -> str:
    try:
        from settings.data_files import Files
        return Files.DATA_PATH
    except Exception:
        return os.path.abspath(os.path.join(ROOT, os.environ.get("DATA_FOLDER", "data")))


LOG_FILE = os.path.join(_data_path(), "logs", "watchdog_log.txt")

POLL_INTERVAL = float(os.environ.get("WATCHDOG_POLL", "10"))    # период опроса, сек
RECHECK_DELAY = float(os.environ.get("WATCHDOG_RECHECK", "5"))  # перепроверка перед классификацией, сек
RESTART_MIN_DELAY = float(os.environ.get("WATCHDOG_MIN_DELAY", "10"))   # базовая задержка рестарта
RESTART_MAX_DELAY = float(os.environ.get("WATCHDOG_MAX_DELAY", "300"))  # потолок бэкоффа
STABLE_UPTIME = float(os.environ.get("WATCHDOG_STABLE_UPTIME", "600"))  # аптайм, после которого счётчик падений сбрасывается
STORM_THRESHOLD = int(os.environ.get("WATCHDOG_STORM_THRESHOLD", "5"))  # столько рестартов подряд → шторм
STORM_DELAY = float(os.environ.get("WATCHDOG_STORM_DELAY", "900"))      # пауза при шторме (15 мин)
INTENTIONAL_WAIT = float(os.environ.get("WATCHDOG_INTENTIONAL_WAIT", "60"))  # сколько ждать возможный reexec
STOP_REASON_FRESH = float(os.environ.get("WATCHDOG_REASON_FRESH", "300"))    # stop_reason.json свежее N сек = штатная остановка

LOG_MAX_BYTES = 512 * 1024


def _log(message: str) -> None:
    """Пишет строку в консоль и в data/logs/watchdog_log.txt (с ротацией по размеру)."""
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + message
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                tail = f.read()[-LOG_MAX_BYTES // 2:]
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.write(tail)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass  # логирование не должно ронять супервизор


def _tr(key: str, **kwargs) -> str:
    """Локализованное сообщение супервизора; при недоступности l10n — сам ключ."""
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from constants.strings import BotStrings
        return str(BotStrings.get(key, **kwargs))
    except Exception:
        return key


def _stop_reason_file() -> str:
    """Путь к stop_reason.json: берём из настроек проекта, при недоступности — стандартный путь."""
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from settings.data_files import Files  # noqa
        return Files.STOP_REASON_FILE
    except Exception:
        return os.path.join(_data_path(), "json", "system_configs", "stop_reason.json")


def _sleep_with_ctrl_c(seconds: float, on_interrupt: Callable[[], None]) -> bool:
    """Единая точка ожидания: True — ждали до конца, False — прервано Ctrl+C.

    Дробим сон на POLL_INTERVAL, чтобы CTRL+C не терялся в длинном backoff'е
    (300/900 сек) — в отличие от голого time.sleep(delay).
    """
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        try:
            time.sleep(min(remaining, POLL_INTERVAL, 5.0))
        except KeyboardInterrupt:
            on_interrupt()
            return False


def _script_argument(cmdline: list[str]) -> Optional[str]:
    if len(cmdline) < 2:
        return None
    index = 1
    while index < len(cmdline):
        argument = cmdline[index]
        if argument == "--":
            return cmdline[index + 1] if index + 1 < len(cmdline) else None
        if argument in ("-c", "-m"):
            return None
        if argument in ("-W", "-X", "--check-hash-based-pycs"):
            index += 2
            continue
        if re.match(r"^-[WX].+", argument) or re.match(r"^-[bBdEhiIOPqSsuvVx]+$", argument):
            index += 1
            continue
        if argument.startswith("-"):
            return None
        return argument
    return None


def _process_match(process) -> Optional[bool]:
    """True only for a verified start.py process; None means cwd is unavailable."""
    try:
        info = getattr(process, "info", None)
        if info is None:
            info = process.as_dict(["pid", "name", "cmdline", "cwd"])
        if info.get("pid") == os.getpid():
            return False
        name = (info.get("name") or "").lower()
        if os.name == "nt":
            if not re.fullmatch(r"pythonw?\d*(?:\.\d+)*\.exe", name):
                return False
        elif not re.fullmatch(r"pythonw?\d*(?:\.\d+)*", name):
            return False
        script_argument = _script_argument(info.get("cmdline") or [])
        if not script_argument:
            return False
        target = os.path.normcase(os.path.realpath(START_SCRIPT))
        if os.path.isabs(script_argument):
            return os.path.normcase(os.path.realpath(script_argument)) == target
        if os.path.basename(script_argument).lower() != "start.py":
            return False
        cwd = info.get("cwd")
        if not cwd:
            return None
        candidate = os.path.normcase(os.path.realpath(os.path.join(cwd, script_argument)))
        return candidate == target
    except (OSError, ValueError):
        return None


def _find_bot_pids() -> List[int]:
    try:
        import psutil
    except ImportError:
        return []

    pids: List[int] = []
    for process in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        if _process_match(process) is True:
            pids.append(process.info["pid"])
    return pids


class Watchdog:
    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._shutdown_requested = False
        self._handling_ctrl_c = False

    # --- Управление флагом остановки ---

    def stop_flag_present(self) -> bool:
        return os.path.exists(STOP_FLAG_FILE)

    def clear_stop_flag(self) -> None:
        try:
            if os.path.exists(STOP_FLAG_FILE):
                os.remove(STOP_FLAG_FILE)
        except Exception:
            pass

    # --- Единая обработка Ctrl+C ---

    def _on_ctrl_c(self) -> None:
        """Вызывается из любой точки ожидания после KeyboardInterrupt."""
        if self._handling_ctrl_c:
            _log(_tr("WATCHDOG_CTRL_C_REPEAT"))
            self._shutdown_requested = True
            return
        self._handling_ctrl_c = True
        try:
            _log(_tr("WATCHDOG_CTRL_C_RECEIVED"))
            if self._wait_for_exit(INTENTIONAL_WAIT):
                _log(_tr("WATCHDOG_BOT_STOPPED"))
                self._shutdown_requested = True
            else:
                _log(_tr("WATCHDOG_BOT_CONTINUES"))
        finally:
            self._handling_ctrl_c = False

    # --- Жизненный цикл бота ---

    def spawn_bot(self) -> bool:
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
        try:
            # Бот наследует консоль супервизора: одно окно, два процесса.
            self._proc = subprocess.Popen(
                [sys.executable, START_SCRIPT],
                cwd=ROOT,
            )
            _log(_tr("WATCHDOG_BOT_STARTED", pid=self._proc.pid))
            return True
        except Exception as exc:
            self._proc = None
            _log(_tr("WATCHDOG_BOT_START_ERROR", error=repr(exc)))
            return False

    def bot_alive(self) -> bool:
        # Быстрый путь: наш дочерний процесс ещё жив (обычный запуск).
        if self._proc is not None and self._proc.poll() is None:
            return True
        # Медленный путь: os.execv сохраняет PID, но хэндл мог устареть —
        # дополнительно ищем процесс по командной строке.
        if _find_bot_pids():
            # Усыновлённый внешний бот не связан с returncode завершившегося
            # дочернего дубликата: его падение нельзя считать штатной остановкой.
            self._proc = None
            return True
        return False

    def kill_bot(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.kill()
            except Exception:
                pass
        try:
            import psutil
        except ImportError:
            return
        for pid in _find_bot_pids():
            try:
                process = psutil.Process(pid)
                if _process_match(process) is True:
                    process.kill()
            except (OSError, psutil.Error):
                continue

    def _last_exit_code(self) -> Optional[int]:
        if self._proc is not None and self._proc.poll() is not None:
            return self._proc.returncode
        return None

    # --- Классификация выхода ---

    def _stop_reason_fresh(self) -> bool:
        path = _stop_reason_file()
        try:
            return (time.time() - os.path.getmtime(path)) < STOP_REASON_FRESH
        except OSError:
            return False

    def _looks_intentional(self) -> bool:
        """Штатная остановка: exit code 0 (graceful) и/или свежий stop_reason.json."""
        return self._last_exit_code() == 0 or self._stop_reason_fresh()

    def _wait_for_return(self, timeout: float) -> bool:
        """Ждёт, не вернётся ли бот (например, загрузка после os.execv)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._shutdown_requested:
            if self.bot_alive():
                return True
            remaining = max(0.0, deadline - time.monotonic())
            if not _sleep_with_ctrl_c(min(POLL_INTERVAL, 5.0, remaining), self._on_ctrl_c):
                return False
        return False

    def _wait_for_exit(self, timeout: float) -> bool:
        """Ждёт завершения бота; True — бот мёртв (штатная остановка)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._shutdown_requested:
            if not self.bot_alive():
                return True
            remaining = max(0.0, deadline - time.monotonic())
            if not _sleep_with_ctrl_c(min(0.5, remaining), self._on_ctrl_c):
                return not self.bot_alive()
        return not self.bot_alive()

    def _compute_restart_delay(self, uptime: float, restart_times: deque) -> float:
        if uptime > STABLE_UPTIME:
            restart_times.clear()
            return RESTART_MIN_DELAY
        restart_times.append(time.monotonic())
        while restart_times and (time.monotonic() - restart_times[0]) > STABLE_UPTIME:
            restart_times.popleft()
        if len(restart_times) >= STORM_THRESHOLD:
            _log(_tr("WATCHDOG_STORM", count=len(restart_times), window=f"{STABLE_UPTIME:.0f}"))
            return STORM_DELAY
        return min(RESTART_MIN_DELAY * (2 ** len(restart_times)), RESTART_MAX_DELAY)

    # --- Основной цикл ---

    def run(self) -> None:
        _log(_tr("WATCHDOG_STARTED"))
        _log(_tr("WATCHDOG_PROJECT", root=ROOT))
        _log(_tr("WATCHDOG_STOP_INSTRUCTIONS", flag=STOP_FLAG_FILE))

        if self.stop_flag_present():
            self.clear_stop_flag()
            _log(_tr("WATCHDOG_STOP_FLAG_FOUND"))
            return

        if not self.spawn_bot():
            _log(_tr("WATCHDOG_SPAWN_FAILED"))
            raise SystemExit(1)

        last_seen = time.monotonic()
        restart_times: deque = deque()

        while not self._shutdown_requested:
            # Ctrl+C в общем окне консоль доставляет обоим процессам: даём боту
            # завершиться штатно (KEYBOARD_INTERRUPT_MODE=stop) или перезапуститься
            # (restart/ignore), сами выходим, только если бот умер и не вернулся.
            if not _sleep_with_ctrl_c(POLL_INTERVAL, self._on_ctrl_c):
                continue

            if self.stop_flag_present():
                _log(_tr("WATCHDOG_STOP_FLAG_RECEIVED"))
                self.kill_bot()
                self.clear_stop_flag()
                return

            if self.bot_alive():
                last_seen = time.monotonic()
                continue

            # Бот не виден: короткая перепроверка (окно между execv-перезапусками).
            if not _sleep_with_ctrl_c(RECHECK_DELAY, self._on_ctrl_c):
                continue
            if self.stop_flag_present():
                self.kill_bot()
                self.clear_stop_flag()
                return
            if self.bot_alive():
                last_seen = time.monotonic()
                continue

            # Бот действительно мёртв: штатная остановка или падение?
            if self._looks_intentional():
                _log(_tr("WATCHDOG_INTENTIONAL_WAIT", wait=f"{INTENTIONAL_WAIT:.0f}"))
                if self._wait_for_return(INTENTIONAL_WAIT):
                    last_seen = time.monotonic()
                    _log(_tr("WATCHDOG_BOT_RETURNED"))
                    continue
                _log(_tr("WATCHDOG_INTENTIONAL_CONFIRMED"))
                return

            uptime = time.monotonic() - last_seen
            delay = self._compute_restart_delay(uptime, restart_times)
            rc = self._last_exit_code()
            rc_text = _tr("WATCHDOG_UNKNOWN_CODE") if rc is None else rc
            _log(_tr("WATCHDOG_MISSING", uptime=f"{uptime:.0f}", code=rc_text, delay=int(delay)))
            if not _sleep_with_ctrl_c(delay, self._on_ctrl_c):
                continue

            if self.stop_flag_present():
                # Бот мог вернуться за время backoff'а (например, ручной запуск):
                # останавливаем его так же, как в остальных ветках флага.
                self.kill_bot()
                self.clear_stop_flag()
                return
            if self.spawn_bot():
                last_seen = time.monotonic()
            else:
                # Неуспешный рестарт: следующая итерация поднимет счётчик и
                # применит экспоненциальную задержку.
                _log(_tr("WATCHDOG_RESTART_FAILED"))


if __name__ == "__main__":
    from startup.single_instance import ensure_single_instance, release_lock

    if not ensure_single_instance(ROOT, auto_exit=False, lock_namespace="watchdog"):
        raise SystemExit(0)
    try:
        try:
            Watchdog().run()
        except KeyboardInterrupt:
            # Повторный Ctrl+C во время ожидания (sleep вне основного цикла):
            # выходим, бот остановится сам по KEYBOARD_INTERRUPT_MODE.
            _log(_tr("WATCHDOG_CTRL_C_EXIT"))
    finally:
        release_lock()
