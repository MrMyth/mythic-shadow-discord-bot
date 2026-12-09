# modules_utils/core/async_utils.py
from __future__ import annotations

import asyncio
import os
import shutil
from typing import Optional, Set
from constants.emojis import LogEmojis
from modules_utils.core.suppressed_log import log_suppressed_exception

# Глобальный реестр живых задач, созданных через safe_create_task.
# Задача добавляется при создании и автоматически удаляется через done-callback.
_live_tasks: Set[asyncio.Task] = set()

# Основной event loop бота. После переноса части синхронных конфигов в
# asyncio.to_thread корутины логирования стали создаваться в потоках без loop
# и молча закрывались. Сохраняем loop, чтобы планировать такие корутины оттуда.
_main_loop: Optional[asyncio.AbstractEventLoop] = None


def set_main_loop(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Фиксирует основной event loop для планирования корутин из потоков."""
    global _main_loop
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
    _main_loop = loop


def _on_task_done(task: asyncio.Task) -> None:
    """Убирает задачу из реестра и логирует её необработанное исключение."""
    _live_tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/async_utils.py:_on_task_done")
        return
    if exc is None:
        return
    try:
        from log_system.logger_helper import send_log_to_console
        from constants.strings import BotStrings
        send_log_to_console(
            "error",
            BotStrings.LOG_ASYNC_TASK_UNHANDLED.format(name=task.get_name(), error=exc),
            emoji=LogEmojis.ERROR,
        )
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/async_utils.py:_on_task_done:log")


def safe_create_task(coro, *, name: Optional[str] = None) -> Optional[asyncio.Task]:
    """
    Безопасно создаёт asyncio задачу и регистрирует её в глобальном реестре.
    Если event loop не запущен, возвращает None.

    :param name: необязательное имя задачи (для отладки через asyncio.all_tasks()).
    """
    global _main_loop
    try:
        try:
            loop = asyncio.get_running_loop()
            _main_loop = loop
        except RuntimeError:
            # Вызов из executor-потока: планируем корутину на основной loop,
            # если он ещё жив. Иначе закрываем, чтобы не было "never awaited".
            target = _main_loop
            if target is not None and not target.is_closed() and target.is_running():
                def _schedule_from_thread():
                    try:
                        task = target.create_task(coro, name=name)
                        _live_tasks.add(task)
                        task.add_done_callback(_on_task_done)
                    except Exception:
                        coro.close()

                try:
                    target.call_soon_threadsafe(_schedule_from_thread)
                    return None
                except Exception:
                    pass
            coro.close()  # избегаем RuntimeWarning: coroutine was never awaited
            return None

        create_task_method = getattr(loop, 'create_task', None)
        if create_task_method and callable(create_task_method):
            task = loop.create_task(coro, name=name)
            _live_tasks.add(task)
            task.add_done_callback(_on_task_done)
            return task
        coro.close()
    except Exception as e:
        # Не поднимаем исключение выше (вызывающий код может быть sync-контекстом),
        # но оставляем минимальный след в логгере для диагностики.
        from log_system.logger_helper import send_log_to_console
        from constants.strings import BotStrings
        send_log_to_console("error", BotStrings.LOG_SAFE_CREATE_TASK_FAIL.format(e=e), emoji=LogEmojis.ERROR)
        try:
            coro.close()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/core/async_utils.py:safe_create_task")
    return None


async def cancel_all_tracked_tasks() -> int:
    """
    Отменяет все активные задачи реестра и ожидает их завершения.
    Предназначен для вызова при плановом останове бота (bot.stop()).
    Текущая задача (вызвавшая эту функцию) намеренно исключается:
    её отмена привела бы к self-cancellation deadlock внутри asyncio.gather.
    Возвращает количество отменённых задач.
    """
    current = asyncio.current_task()
    tasks = [t for t in list(_live_tasks) if not t.done() and t is not current]
    if not tasks:
        return 0
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)


def cleanup_pycache(root_dir: str = ".") -> None:
    """Рекурсивно удаляет все папки __pycache__ в указанной директории."""
    for root, dirs, _ in os.walk(root_dir):
        if "__pycache__" in dirs:
            pycache_path = os.path.join(root, "__pycache__")
            try:
                shutil.rmtree(pycache_path, ignore_errors=True)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/core/async_utils.py:cleanup_pycache")


__all__ = [
    "safe_create_task",
    "cancel_all_tracked_tasks",
    "cleanup_pycache",
]
