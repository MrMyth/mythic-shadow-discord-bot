# modules_utils/system/restart_helper.py

import os
import sys
import time
import json
from datetime import datetime
from typing import Optional

from settings.data_files import Files
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.cache_utils import _atomic_write

class RestartHelper:
    """Хелпер для управления автоматическим перезапуском бота."""

    # Явный маркер внутреннего reexec: os.execv наследует окружение, поэтому
    # следующий процесс может отличить перезапуск от ручного старта. Раньше для
    # этого использовался факт существования stop_reason.json, из-за чего ручной
    # старт после штатной остановки ошибочно пропускал BOT_START_DELAY_SECONDS,
    # а watchdog мог принять stale-файл за признак штатной остановки после краха.
    REEXEC_ENV_VAR = "MYTHIC_SHADOW_REEXEC"

    _delay_before_start = 0.0
    # Причина, прочитанная и удалённая с диска на самом раннем этапе старта.
    # send_startup_notification() забирает её отсюда, а не из уже удалённого файла.
    _pending_stop_reason: Optional[str] = None

    # Флаги, читаемые run_forever() после завершения asyncio.run(main()).
    # _restart_requested=True  → немедленно перезапустить (continue в while-цикле).
    # _shutdown_requested=True → выйти из while-цикла (break).
    _restart_requested: bool = False
    _shutdown_requested: bool = False

    @classmethod
    def reset_attempts(cls):
        """Сбрасывает задержку старта после успешного запуска."""
        cls._delay_before_start = 0.0

    @classmethod
    def save_stop_reason(cls, reason: str):
        """Сохраняет причину остановки в файл."""
        if not reason:
            return
            
        try:
            _atomic_write(Files.STOP_REASON_FILE, {
                "reason": reason,
                "timestamp": datetime.now().isoformat()
            })
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_RESTART_RESTARTHELPER.format(e=e), emoji=LogEmojis.ERROR))

    @classmethod
    def _read_and_remove_stop_reason_file(cls) -> Optional[str]:
        if not os.path.exists(Files.STOP_REASON_FILE):
            return None
        try:
            with open(Files.STOP_REASON_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                reason = data.get("reason")
            os.remove(Files.STOP_REASON_FILE)
            return reason
        except Exception:
            return None

    @classmethod
    def consume_stop_reason_at_startup(cls) -> Optional[str]:
        """Сразу забирает причину прошлой остановки с диска и удаляет файл.

        Вызывается в run_forever() ДО запуска event loop: иначе файл висит до
        send_startup_notification() (после wait_until_ready), и за это время
        watchdog может решить, что свежий файл означает штатную остановку.
        """
        if cls._pending_stop_reason is None:
            cls._pending_stop_reason = cls._read_and_remove_stop_reason_file()
        return cls._pending_stop_reason

    @classmethod
    def consume_reexec_marker(cls) -> bool:
        """Возвращает и снимает маркер внутреннего reexec (только для runner)."""
        marker = os.environ.pop(cls.REEXEC_ENV_VAR, "")
        return marker == "1"

    @classmethod
    def load_stop_reason(cls) -> Optional[str]:
        """Возвращает причину остановки, забранную на старте (или из файла)."""
        if cls._pending_stop_reason is not None:
            reason = cls._pending_stop_reason
            cls._pending_stop_reason = None
            return reason
        return cls._read_and_remove_stop_reason_file()

    @classmethod
    def reexec_process(cls) -> None:
        """Полный перезапуск процесса: тот же интерпретатор и argv, как при ручном старте."""
        delay = float(getattr(cls, "_delay_before_start", 0.0) or 0.0)
        cls._delay_before_start = 0.0
        if delay > 0:
            time.sleep(delay)
        try:
            from startup.single_instance import release_lock
            release_lock()
        except Exception as _exc:
            print(BotStrings.LOG_RESTART_RESTARTHELPER.format(e=_exc))
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception as _exc:
            print(BotStrings.LOG_RESTART_RESTARTHELPER.format(e=_exc))
        python = sys.executable
        try:
            # os.execv сохраняет PID и наследует окружение — передаём явный
            # маркер, чтобы новый процесс не путал reexec с ручным стартом.
            os.environ[cls.REEXEC_ENV_VAR] = "1"
            os.execv(python, [python] + sys.argv)
        except Exception as e:
            print(BotStrings.LOG_RESTART_RESTARTHELPER.format(e=e))
            os._exit(1)
