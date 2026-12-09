# modules_utils/core/cache_utils.py
import json
import os
import asyncio
import time
import uuid
import threading
from typing import Dict, Any, List, Optional, Tuple
from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_from_thread, log_suppressed_exception

# Каждый лок хранится вместе с event loop-ом, к которому он был привязан при
# создании. asyncio.Lock привязывается к running loop-у при первом использовании,
# и если бот пересоздаёт loop (например, auto-restart без полного перезапуска
# процесса), старые локи из этого словаря останутся привязаны к уже закрытому
# loop-у и упадут с "bound to a different event loop" — тем же багом, что был
# исправлен в modules/integrations/vk_wall/database_wall.py.
_locks: Dict[str, "tuple[asyncio.Lock, asyncio.AbstractEventLoop]"] = {}
_json_transaction_lock = threading.RLock()


def get_file_lock(filepath: str) -> asyncio.Lock:
    abs_path = os.path.abspath(filepath)
    loop = asyncio.get_running_loop()
    entry = _locks.get(abs_path)
    if entry is None or entry[1] is not loop:
        lock = asyncio.Lock()
        _locks[abs_path] = (lock, loop)
        return lock
    return entry[0]


def load_json_cache(cache_file: str) -> Dict[str, Any]:
    """Загружает кэш из JSON-файла (синхронная версия с повторными попытками для Windows)."""
    if not os.path.exists(cache_file):
        return {}
    for attempt in range(5):
        try:
            with open(cache_file, "r", encoding=Config.LOG_FILE_ENCODING) as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except PermissionError:
            # На Windows файл может быть кратковременно заблокирован атомарной записью (os.replace) или антивирусом
            if attempt < 4:
                time.sleep(0.05 * (attempt + 1))
                continue
            log_from_thread(str(BotStrings.LOG_CACHE_UTILS_CACHE_ERRNO_PERMISSION_DENIED).format(cache_file=cache_file), level="ERROR", emoji=LogEmojis.ERROR)
            return {}
        except Exception as e:
            if attempt < 4 and isinstance(e, (OSError, IOError)):
                time.sleep(0.05 * (attempt + 1))
                continue
            log_from_thread(str(BotStrings.LOG_CACHE_UTILS_CACHE_E253).format(cache_file=cache_file, e=e), level="ERROR", emoji=LogEmojis.ERROR)
            return {}
    return {}


def _json_indent():
    indent = Config.JSON_INDENT
    if indent is None:
        return None
    try:
        indent = int(indent)
    except (TypeError, ValueError):
        return 2
    if indent < 0:
        return 2
    return indent


def _atomic_write(filepath: str, data_to_dump: Any) -> None:
    """Атомарная запись с уникальным временным файлом и ограниченными повторами."""
    temp_file = f"{filepath}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
        indent = _json_indent()
        with open(temp_file, "w", encoding=Config.LOG_FILE_ENCODING) as f:
            json.dump(
                data_to_dump,
                f,
                ensure_ascii=Config.JSON_ENSURE_ASCII,
                indent=indent,
            )

        last_error = None
        for attempt in range(5):
            try:
                os.replace(temp_file, filepath)
                return
            except PermissionError as exc:
                last_error = exc
                if attempt < 4:
                    time.sleep(0.05 * (attempt + 1))
            except Exception as exc:
                last_error = exc
                break
        if last_error is not None:
            raise last_error
        raise OSError("atomic replace failed")
    except Exception as exc:
        # Никогда не записываем в filepath напрямую: при ошибке старый файл
        # должен остаться целым, а вызывающий код — получить исключение.
        log_from_thread(
            str(BotStrings.LOG_CACHE_UTILS_CACHE).format(cache_file=filepath, e=exc),
            level="ERROR",
            emoji=LogEmojis.ERROR,
        )
        raise
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/core/cache_utils.py:_atomic_write:temp")


def save_json_cache(cache_file: str, cache: Dict[str, Any]) -> None:
    """Сохраняет кэш атомарно; ошибка записи логируется и пробрасывается."""
    _atomic_write(cache_file, cache)


def _snapshot_json_file(path: str) -> Optional[bytes]:
    if not os.path.exists(path):
        return None
    with open(path, "rb") as file:
        return file.read()


def _restore_json_file(path: str, contents: Optional[bytes]) -> None:
    if contents is None:
        if os.path.exists(path):
            os.remove(path)
        return

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp_file = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.rollback"
    try:
        with open(temp_file, "wb") as file:
            file.write(contents)
        os.replace(temp_file, path)
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except Exception as exc:
                log_suppressed_exception(exc, "modules_utils/core/cache_utils.py:_restore_json_file:temp")


def _restore_json_files(snapshots: Dict[str, Optional[bytes]]) -> None:
    for path, contents in snapshots.items():
        try:
            _restore_json_file(path, contents)
        except Exception as exc:
            log_suppressed_exception(exc, "modules_utils/core/cache_utils.py:_restore_json_files")


def save_json_files_transaction(writes: List[Tuple[str, Any]]) -> None:
    """Пишет набор JSON-файлов с откатом уже изменённых файлов при ошибке."""
    with _json_transaction_lock:
        normalized: List[Tuple[str, Any]] = []
        seen_paths: set[str] = set()
        for path, data in writes:
            absolute_path = os.path.abspath(path)
            normalized_path = os.path.normcase(absolute_path)
            if normalized_path in seen_paths:
                raise ValueError("JSON transaction paths must be unique")
            seen_paths.add(normalized_path)
            normalized.append((absolute_path, data))

        snapshots: Dict[str, Optional[bytes]] = {}
        for path, _ in normalized:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            snapshots[path] = _snapshot_json_file(path)

        attempted: List[str] = []
        try:
            for path, data in normalized:
                attempted.append(path)
                save_json_cache(path, data)
        except BaseException:
            _restore_json_files({path: snapshots[path] for path in attempted})
            raise


async def load_json_cache_async(cache_file: str) -> Dict[str, Any]:
    """Асинхронно и безопасно (с Lock) загружает кэш из JSON-файла с повторными попытками."""
    lock = get_file_lock(cache_file)
    async with lock:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, load_json_cache, cache_file)


async def save_json_cache_async(cache_file: str, cache: Any) -> None:
    """Асинхронно и безопасно (с Lock) сохраняет кэш в JSON-файл атомарно."""
    lock = get_file_lock(cache_file)
    async with lock:
        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, _atomic_write, cache_file, cache)
        except Exception as e:
            try:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_CACHE_UTILS_CACHE_0FAD.format(cache_file=cache_file, e=e),
                    emoji=LogEmojis.ERROR,
                )
            except Exception as log_exc:
                log_suppressed_exception(log_exc, "modules_utils/core/cache_utils.py:save_json_cache_async:log")
            raise
