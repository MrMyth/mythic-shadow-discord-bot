import asyncio
import time
from typing import Dict, Callable, Coroutine, Optional
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception


class TaskScheduler:
    """Centralized task scheduler for monitors."""

    def __init__(self):
        self._restart_last_start: Dict[str, float] = {}
        self.tasks: Dict[str, asyncio.Task] = {}
        self._stopping_tasks: set = set()
        self._is_stopping: bool = False
        self._generation: int = 0
        self._done_callbacks: Dict[str, Callable] = {}
        self._restart_factories: Dict[str, Callable[[], Coroutine]] = {}
        self._restart_counts: Dict[str, int] = {}
        self._restart_tasks: Dict[str, asyncio.Task] = {}
        self._max_restarts: int = 5
        # NOTE: semaphore and lock are created lazily (see _get_semaphore/_get_add_lock),
        # as asyncio.Semaphore/Lock bind to the event loop on first use.
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._semaphore_loop: Optional[asyncio.AbstractEventLoop] = None
        self._add_lock: Optional[asyncio.Lock] = None
        self._add_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    def set_stopping(self, val: bool = True):
        """Globally marks scheduler as shutting down to prevent unexpected end warnings."""
        self._is_stopping = val

    async def prepare_for_start(self) -> None:
        """Allow new monitors without reviving work queued by a previous run."""
        async with self._get_add_lock():
            self._generation += 1
            self._is_stopping = False

    def mark_stopping(self, monitor_name: str):
        """Marks a specific monitor as intentionally stopping."""
        self._stopping_tasks.add(monitor_name)

    def _get_add_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._add_lock is None or self._add_lock_loop is not loop:
            self._add_lock = asyncio.Lock()
            self._add_lock_loop = loop
        return self._add_lock

    async def add_monitor(
        self,
        monitor_name: str,
        start_coro: Coroutine,
        restart_factory: Optional[Callable[[], Coroutine]] = None,
    ):
        """Adds a monitor and starts its task atomically."""
        scheduled = False
        generation = self._generation
        try:
            async with self._get_add_lock():
                if generation != self._generation or self._is_stopping:
                    return
                # Replacement uses the same cleanup path as explicit removal,
                # including cancellation of a pending delayed restart.
                await self._remove_monitor_locked(monitor_name)
                if self._is_stopping:
                    return
                if restart_factory is not None:
                    self._restart_factories[monitor_name] = restart_factory
                scheduled = self._install_monitor_locked(
                    monitor_name, start_coro, restart_factory
                )
        finally:
            # If acquisition was cancelled before a task took ownership, avoid
            # leaking the caller's unawaited coroutine.
            if not scheduled:
                start_coro.close()

    def _install_monitor_locked(
        self,
        monitor_name: str,
        start_coro: Coroutine,
        restart_factory: Optional[Callable[[], Coroutine]],
    ) -> bool:
        generation = self._generation
        task = safe_create_task(start_coro, name=monitor_name)
        if task is None:
            start_coro.close()
            return False

        self.tasks[monitor_name] = task

        def on_task_done(done_task):
            # A removed/replaced task must never restart its old incarnation.
            if self.tasks.get(monitor_name) is not done_task:
                if not done_task.cancelled():
                    done_task.exception()
                return
            if generation != self._generation:
                if not done_task.cancelled():
                    done_task.exception()
                return
            if self._is_stopping or monitor_name in self._stopping_tasks:
                if not done_task.cancelled():
                    done_task.exception()
                return
            if done_task.cancelled():
                return

            exc = done_task.exception()
            if exc is not None:
                safe_create_task(send_to_any_log(
                    "critical",
                    BotStrings.LOG_SCHEDULER_TASK_CRITICAL.format(name=monitor_name, error=exc),
                    emoji=LogEmojis.CRITICAL,
                ))
            else:
                # A monitor returning normally is still an unexpected end: it
                # will not make progress again unless its factory is invoked.
                safe_create_task(send_to_any_log(
                    "warning",
                    BotStrings.LOG_SCHEDULER_TASK_UNEXPECTED_END.format(name=monitor_name),
                    emoji=LogEmojis.WARNING,
                ))

            factory = self._restart_factories.get(monitor_name)
            if factory is not None:
                self._schedule_restart(monitor_name, done_task, factory, generation)

        self._done_callbacks[monitor_name] = on_task_done
        task.add_done_callback(on_task_done)
        return True

    def _schedule_restart(
        self,
        monitor_name: str,
        finished_task: asyncio.Task,
        factory: Callable[[], Coroutine],
        generation: int,
    ) -> None:
        pending = self._restart_tasks.get(monitor_name)
        if pending is not None and not pending.done():
            return

        restart_task = safe_create_task(
            self._restart_monitor(
                monitor_name,
                factory,
                _expected_task=finished_task,
                _generation=generation,
            ),
            name=f"{monitor_name}:restart",
        )
        if restart_task is None:
            return
        self._restart_tasks[monitor_name] = restart_task

        def on_restart_done(task):
            if self._restart_tasks.get(monitor_name) is task:
                self._restart_tasks.pop(monitor_name, None)
            # safe_create_task's registry callback consumes/logs exceptions.

        restart_task.add_done_callback(on_restart_done)

    async def _restart_monitor(
        self,
        monitor_name: str,
        factory: Callable[[], Coroutine],
        _expected_task: Optional[asyncio.Task] = None,
        _generation: Optional[int] = None,
    ):
        """Restarts an ended monitor with bounded backoff and one task per name."""
        generation = self._generation if _generation is None else _generation
        async with self._get_add_lock():
            if generation != self._generation:
                return
            if self._is_stopping or monitor_name in self._stopping_tasks:
                return
            expected_task = _expected_task or self.tasks.get(monitor_name)
            if expected_task is None or not expected_task.done():
                return
            if self.tasks.get(monitor_name) is not expected_task:
                return
            if self._restart_factories.get(monitor_name) is not factory:
                return

            # Reset the cap after a genuinely stable period.
            last_start = self._restart_last_start.get(monitor_name, 0.0)
            if last_start and (time.time() - last_start) > 3600:
                self._restart_counts.pop(monitor_name, None)
                self._restart_last_start.pop(monitor_name, None)
            self._restart_last_start[monitor_name] = time.time()

            count = self._restart_counts.get(monitor_name, 0) + 1
            if count > self._max_restarts:
                self.tasks.pop(monitor_name, None)
                callback = self._done_callbacks.pop(monitor_name, None)
                if callback is not None:
                    expected_task.remove_done_callback(callback)
                await send_to_any_log(
                    "critical",
                    BotStrings.LOG_SCHEDULER_RESTART_STOPPED.format(
                        name=monitor_name, count=count - 1
                    ),
                    emoji=LogEmojis.CRITICAL,
                )
                return
            self._restart_counts[monitor_name] = count
            delay = min(5 * (2 ** (count - 1)), 60)

        await send_to_any_log(
            "warning",
            BotStrings.LOG_SCHEDULER_RESTART_ATTEMPT.format(
                name=monitor_name, delay=delay, count=count,
                max_restarts=self._max_restarts,
            ),
            emoji=LogEmojis.WARNING,
        )
        await asyncio.sleep(delay)

        async with self._get_add_lock():
            if generation != self._generation:
                return
            if self._is_stopping or monitor_name in self._stopping_tasks:
                return
            # Removal or explicit replacement during backoff wins the race.
            if self.tasks.get(monitor_name) is not expected_task or not expected_task.done():
                return
            if self._restart_factories.get(monitor_name) is not factory:
                return

            callback = self._done_callbacks.pop(monitor_name, None)
            if callback is not None:
                expected_task.remove_done_callback(callback)
            self.tasks.pop(monitor_name, None)
            # Retrieve the old failure without re-raising it into recovery.
            await asyncio.gather(expected_task, return_exceptions=True)
            self._install_monitor_locked(monitor_name, factory(), factory)

    async def _remove_monitor_locked(self, monitor_name: str) -> None:
        """Remove one monitor. Caller must hold _add_lock."""
        self._stopping_tasks.add(monitor_name)
        self._restart_factories.pop(monitor_name, None)
        self._restart_counts.pop(monitor_name, None)
        self._restart_last_start.pop(monitor_name, None)

        restart_task = self._restart_tasks.pop(monitor_name, None)
        task = self.tasks.pop(monitor_name, None)
        callback = self._done_callbacks.pop(monitor_name, None)
        if callback is not None and task is not None:
            try:
                task.remove_done_callback(callback)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/system/task_scheduler.py:remove_monitor")

        current = asyncio.current_task()
        to_wait = []
        if restart_task is not None and restart_task is not current:
            restart_task.cancel()
            to_wait.append(restart_task)
        if task is not None and task is not current:
            task.cancel()
            to_wait.append(task)
        try:
            if to_wait:
                # return_exceptions consumes a failed task's old exception and
                # prevents it from aborting removal/recovery.
                await asyncio.gather(*to_wait, return_exceptions=True)
        finally:
            self._stopping_tasks.discard(monitor_name)

    async def remove_monitor(self, monitor_name: str):
        """Stops and removes a task by name."""
        async with self._get_add_lock():
            await self._remove_monitor_locked(monitor_name)

    def get_check_lock(self):
        """Gets semaphore to limit concurrent heavy operations (API requests)."""
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(15)  # Limit of concurrently active checks
            self._semaphore_loop = loop
        return self._semaphore

    async def stop_all(self):
        """Stops all running tasks and pending restart backoffs."""
        async with self._get_add_lock():
            self._generation += 1
            self._is_stopping = True
            current = asyncio.current_task()
            to_wait = []
            for name, task in list(self.tasks.items()):
                self._stopping_tasks.add(name)
                callback = self._done_callbacks.pop(name, None)
                if callback is not None:
                    try:
                        task.remove_done_callback(callback)
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/system/task_scheduler.py:stop_all")
                if task is not current:
                    task.cancel()
                    to_wait.append(task)
                try:
                    await send_to_any_log(
                        "info", BotStrings.LOG_SCHEDULER_TASK_STOPPING.format(name=name),
                        emoji=LogEmojis.INFO,
                    )
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/system/task_scheduler.py:stop_all:log")

            for restart_task in self._restart_tasks.values():
                if restart_task is not current:
                    restart_task.cancel()
                    to_wait.append(restart_task)
            if to_wait:
                await asyncio.gather(*to_wait, return_exceptions=True)

            self.tasks.clear()
            self._restart_tasks.clear()
            self._stopping_tasks.clear()
            self._restart_factories.clear()
            self._restart_counts.clear()
            self._restart_last_start.clear()
            # Флаг НЕ сбрасываем: bot.stop() выставляет его через set_stopping(True)
            # до вызова stop_all(). Сброс здесь открывал окно, в котором отложенный
            # _restart_monitor мог бы снова зарегистрировать монитор после остановки.
            # В том же процессе новая попытка вызывает prepare_for_start().

        try:
            await send_to_any_log(
                "info", BotStrings.LOG_SCHEDULER_ALL_STOPPED, emoji=LogEmojis.INFO
            )
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/task_scheduler.py:stop_all:log")


# Global scheduler instance
scheduler = TaskScheduler()
