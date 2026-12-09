# modules_utils/system/config_watcher.py
import os
import asyncio
import time
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_from_thread

class ConfigHandler(FileSystemEventHandler):
    def __init__(self, reload_callback, loop, allowed_extensions=('.json',), target_files=None):
        self.reload_callback = reload_callback
        self.loop = loop
        self.allowed_extensions = allowed_extensions
        self.target_files = set(target_files) if target_files else None
        self.last_reload_times = {}

    def _should_trigger(self, path: str) -> bool:
        """Проверяет кулдаун в 1 секунду для предотвращения множественного срабатывания на одно сохранение."""
        if self.target_files is not None:
            filename = os.path.basename(path)
            if filename not in self.target_files:
                return False
        now = time.time()
        # Подчистка старых отметок: иначе словарь кулдаунов растёт бесконечно.
        for old_path in [p for p, ts in self.last_reload_times.items() if now - ts > 60.0]:
            self.last_reload_times.pop(old_path, None)
        last_time = self.last_reload_times.get(path, 0.0)
        if now - last_time < 1.0:
            return False
        self.last_reload_times[path] = now
        return True

    @staticmethod
    def _log_reload_error(exc: BaseException) -> None:
        msg = "ConfigWatcher: " + str(BotStrings.CMD_RELOAD_ERROR).format(error=exc)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            log_from_thread(msg)
            return
        safe_create_task(send_to_any_log("error", msg, emoji=LogEmojis.ERROR, targets=["console", "file"]))

    def _schedule_reload(self, path: str) -> None:
        if not self._should_trigger(path):
            return
        coro = None
        try:
            if self.loop.is_closed():
                raise RuntimeError("event loop is closed")
            coro = self.reload_callback()
            future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        except Exception as e:
            if coro is not None:
                coro.close()
            self.last_reload_times.pop(path, None)
            self._log_reload_error(e)
            return

        def _on_done(fut):
            try:
                exc = fut.exception()
            except asyncio.CancelledError:
                return
            except Exception as e:
                self._log_reload_error(e)
                return
            if exc is not None:
                self._log_reload_error(exc)

        future.add_done_callback(_on_done)

    def on_modified(self, event):
        if not event.is_directory and any(event.src_path.endswith(ext) for ext in self.allowed_extensions):
            if event.src_path.endswith('.tmp'):
                return
            self._schedule_reload(event.src_path)

    def on_created(self, event):
        if not event.is_directory and any(event.src_path.endswith(ext) for ext in self.allowed_extensions):
            if event.src_path.endswith('.tmp'):
                return
            self._schedule_reload(event.src_path)

    def on_deleted(self, event):
        if not event.is_directory and any(event.src_path.endswith(ext) for ext in self.allowed_extensions):
            if event.src_path.endswith('.tmp'):
                return
            self._schedule_reload(event.src_path)

    def on_moved(self, event):
        dest_path = getattr(event, 'dest_path', '')
        if not event.is_directory and any(dest_path.endswith(ext) for ext in self.allowed_extensions):
            if dest_path.endswith('.tmp'):
                return
            self._schedule_reload(dest_path)

class ConfigWatcher:
    def __init__(self):
        self.observer = Observer()
        self._started = False
        self._has_watchers = False

    def watch_directory(self, path, reload_callback, allowed_extensions=('.json',), target_files=None):
        if not os.path.exists(path):
            os.makedirs(path, exist_ok=True)
        
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as e:
            # run_coroutine_threadsafe без запущенного loop всё равно не заработает:
            # логируем отказ и не оставляем observer с мёртвым loop.
            log_from_thread("ConfigWatcher: watch_directory требует запущенный event loop: " + str(e))
            return

        handler = ConfigHandler(reload_callback, loop, allowed_extensions, target_files=target_files)
        self.observer.schedule(handler, path, recursive=False)
        self._has_watchers = True
        safe_create_task(send_to_any_log("info", BotStrings.LOG_CONFIG_WATCH_CONFIGWATCHER.format(path=path, allowed_extensions=allowed_extensions), emoji=LogEmojis.INFO))

    def start(self):
        # Без запланированных handler'ов Observer всё равно нечего отслеживать —
        # не поднимаем лишний поток-наблюдатель.
        if not self._started and self._has_watchers:
            self.observer.start()
            self._started = True

    def stop(self):
        if self._started:
            try:
                self.observer.stop()
                if self.observer.is_alive():
                    self.observer.join(timeout=2)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_CONFIG_WATCH_CONFIGWATCHER_2F3D.format(e=e), emoji=LogEmojis.ERROR))
            self._started = False
