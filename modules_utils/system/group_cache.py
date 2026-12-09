# modules_utils/system/group_cache.py
from constants.strings import BotStrings
import asyncio
import time
from typing import Optional, Any, Dict
from modules_utils.system.group_database import GroupCacheDatabase
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.async_utils import safe_create_task

# Глобальный экземпляр менеджера БД
_db = GroupCacheDatabase()

# Глобальный кэш в оперативной памяти для исключения накладных расходов и блокировок
_cache_in_memory: Optional[Dict[str, Dict[str, Any]]] = None

# TTL (секунды) по namespace:
#   "avatar"  — аватары обновляются, кэшируем на 24 часа
#   "group"   — ID групп стабильны, кэшируем на 7 дней
#   default   — 24 часа
_TTL_BY_NAMESPACE: dict = {
    "avatar": 86400,       # 24 ч
    "group":  604800,      # 7 дней
}
_DEFAULT_TTL = 86400  # 24 ч

# futures фоновых записей в SQLite, чтобы их не собирал GC до завершения
_pending_db_futures: set = set()
_cleanup_task: Optional[asyncio.Task] = None
_cleanup_task_loop: Optional[asyncio.AbstractEventLoop] = None

# Лок первичной загрузки кэша привязан к loop: две параллельные загрузки
# не должны перезаписывать друг друга и терять результаты cache_id().
_init_lock: Optional[asyncio.Lock] = None
_init_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_init_lock() -> asyncio.Lock:
    global _init_lock, _init_lock_loop
    loop = asyncio.get_running_loop()
    if _init_lock is None or _init_lock_loop is not loop:
        _init_lock = asyncio.Lock()
        _init_lock_loop = loop
    return _init_lock


def _namespace_ttl(namespace: str) -> int:
    return _TTL_BY_NAMESPACE.get(namespace, _DEFAULT_TTL)


def _schedule_db(fn, *args) -> None:
    """Пишет в SQLite без блокировки event loop, если он уже запущен."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        fn(*args)
        return
    future = loop.run_in_executor(None, fn, *args)
    _pending_db_futures.add(future)

    def _on_done(fut):
        _pending_db_futures.discard(fut)
        try:
            exc = fut.exception()
        except asyncio.CancelledError:
            return
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/group_cache.py:_schedule_db")
            return
        if exc is not None:
            log_suppressed_exception(exc, "modules_utils/system/group_cache.py:_schedule_db")

    future.add_done_callback(_on_done)


async def _run_db(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, fn, *args)


def _load_cache() -> Dict[str, Dict[str, Any]]:
    global _cache_in_memory
    if _cache_in_memory is None:
        _cache_in_memory = _db.load_all_active_sync()
    return _cache_in_memory


def get_cached_id(screen_name: Any, namespace: str = "group") -> Optional[Any]:
    if screen_name is None:
        return None
    key = f"{namespace}:{str(screen_name).strip().lower()}"
    cache = _load_cache()
    entry = cache.get(key)
    if entry is None:
        return None

    if isinstance(entry, dict) and "value" in entry:
        ttl = _namespace_ttl(namespace)
        now = time.time()
        expire_at = entry.get("expire_at", entry.get("ts", now) + ttl)
        if now > expire_at:
            cache.pop(key, None)
            _schedule_db(_db.delete_sync, key)
            return None
        return entry["value"]

    return entry


def cache_id(screen_name: Any, value: Any, namespace: str = "group", ttl: Optional[int] = None) -> None:
    if screen_name is None or value is None:
        return
    key = f"{namespace}:{str(screen_name).strip().lower()}"
    actual_ttl = ttl if ttl is not None else _namespace_ttl(namespace)
    now = time.time()
    expire_at = now + actual_ttl

    cache = _load_cache()
    cache[key] = {
        "value": value,
        "ts": now,
        "expire_at": expire_at
    }
    _schedule_db(_db.set_sync, key, namespace, value, actual_ttl)


async def _ensure_cache_loaded_async() -> Dict[str, Dict[str, Any]]:
    """Грузит SQLite в executor, даже если purge вызван до init_group_cache()."""
    global _cache_in_memory
    if _cache_in_memory is not None:
        return _cache_in_memory
    async with _get_init_lock():
        if _cache_in_memory is None:
            _cache_in_memory = await _run_db(_db.load_all_active_sync)
    return _cache_in_memory


async def purge_expired_async() -> int:
    """Асинхронно удаляет устаревшие записи, SQLite вызывается через executor."""
    cache = await _ensure_cache_loaded_async()
    now = time.time()
    stale_keys = []
    for k, v in list(cache.items()):
        if isinstance(v, dict):
            expire_at = v.get("expire_at", v.get("ts", now) + _namespace_ttl(k.split(":", 1)[0] if ":" in k else ""))
            if now > expire_at:
                stale_keys.append(k)

    for k in stale_keys:
        cache.pop(k, None)

    db_deleted = await _run_db(_db.purge_expired_sync)
    return max(len(stale_keys), db_deleted or 0)


async def init_group_cache() -> None:
    """Асинхронная инициализация БД и миграция при старте бота."""
    await _db.init_db()
    global _cache_in_memory
    async with _get_init_lock():
        _cache_in_memory = await _run_db(_db.load_all_active_sync)


async def _cleanup_loop() -> None:
    """Фоновый цикл: раз в час запускает purge_expired()."""
    while True:
        await asyncio.sleep(3600)
        try:
            removed = await purge_expired_async()
            if removed:
                from log_system.logger_helper import send_to_any_log
                from constants.emojis import LogEmojis
                await send_to_any_log(
                    "debug",
                    BotStrings.LOG_GROUP_CACHE_GROUPCACHE.format(removed=removed),
                    emoji=LogEmojis.DEBUG,
                    targets=["console", "file"],
                )
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/group_cache.py:_cleanup_loop")


def start_periodic_cleanup() -> None:
    """Запускает фоновый цикл очистки кэша (раз в час).
    Повторные вызовы не создают дублирующие задачи."""
    global _cleanup_task, _cleanup_task_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if (loop is not None and _cleanup_task is not None
            and _cleanup_task_loop is loop and not _cleanup_task.done()):
        return
    _cleanup_task = safe_create_task(_cleanup_loop())
    _cleanup_task_loop = loop
    if _cleanup_task is not None:
        def _on_done(task):
            global _cleanup_task
            if _cleanup_task is task:
                _cleanup_task = None
            try:
                exc = task.exception()
            except asyncio.CancelledError:
                return
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/system/group_cache.py:_cleanup_loop:done")
                return
            if exc is not None:
                log_suppressed_exception(exc, "modules_utils/system/group_cache.py:_cleanup_loop:done")

        _cleanup_task.add_done_callback(_on_done)
