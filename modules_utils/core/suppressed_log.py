# modules_utils/core/suppressed_log.py
"""Диагностика исключений, которые намеренно проглатываются в except-блоках.

Импорты внутри функций: модуль можно безопасно импортировать из любого слоя
(settings, log_system, startup) без риска циклических зависимостей.
"""
from __future__ import annotations

import asyncio


def log_from_thread(message: str, *, level: str = "WARNING", emoji: str = "") -> None:
    """Логирование из не-async контекста (executor-потоки / asyncio.to_thread).

    send_to_any_log — корутина, а safe_create_task в потоке без event loop молча
    закрывает её, из-за чего такие логи терялись. Синхронные логгеры пишут и в
    консоль, и в файл; если они ещё не готовы — fallback на потокобезопасный print.
    """
    try:
        from log_system.logger_helper import send_log_to_console, send_log_to_file
        send_log_to_console(level, message, emoji=emoji)
        send_log_to_file(level, message, emoji=emoji)
        return
    except Exception:
        pass
    try:
        from datetime import datetime
        from constants.strings import BotStrings
        print(BotStrings.LOG_LOGGER_MSG.format(
            v0=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            v1=level,
            msg=message,
            tb_str="",
        ), flush=True)
    except Exception:
        try:
            print(message, flush=True)
        except Exception:
            pass


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def log_suppressed_exception(exc: BaseException, where: str) -> None:
    """Пишет проглоченное исключение в консоль/файл при включённом LOG_SUPPRESSED_EXCEPTIONS."""
    try:
        from settings.config import Config

        if not getattr(Config, "LOG_SUPPRESSED_EXCEPTIONS", False):
            return

        if not _has_running_loop():
            # Мы в executor-потоке: safe_create_task там молча закрывает корутину
            # и лог терялся полностью.
            from constants.strings import BotStrings
            log_from_thread(str(BotStrings.LOG_SUPPRESSED_EXCEPTION).format(where=where, e=exc))
            return

        from constants.strings import BotStrings
        from log_system.logger_helper import send_to_any_log
        from modules_utils.core.async_utils import safe_create_task

        safe_create_task(send_to_any_log(
            "info",
            str(BotStrings.LOG_SUPPRESSED_EXCEPTION).format(where=where, e=exc),
            targets=["console", "file"],
        ))
    except Exception:
        pass
