# modules_utils/system/group_database.py
import os
import time
import asyncio
import contextlib
import sqlite3
import aiosqlite
from typing import Optional, Any, Dict
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.suppressed_log import log_from_thread
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.sqlite_recovery import (
    backup_sqlite_files,
    backup_sqlite_files_sync,
    is_sqlite_corruption,
)

# Должно совпадать с modules_utils/system/group_cache.py
_TTL_BY_NAMESPACE = {"avatar": 86400, "group": 604800}
_DEFAULT_TTL = 86400  # 24 ч


class GroupCacheDatabase:
    """
    Менеджер базы данных SQLite для постоянного хранения кэша групп и аватаров (group_cache.db).
    Поддерживает как синхронные быстрые вызовы из in-memory кэша / SQLite,
    так и асинхронные операции и миграцию из старого group_cache.json.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or getattr(Files, "GROUP_CACHE_DATABASE_FILE", os.path.join(Files.DB_FOLDER, "group_cache.db"))

    def _backup_db_files_sync(self):
        return backup_sqlite_files_sync(self.db_path)

    _SCHEMA_SQL = """
        CREATE TABLE IF NOT EXISTS group_cache (
            cache_key TEXT PRIMARY KEY,
            namespace TEXT NOT NULL,
            val_text TEXT,
            val_int INTEGER,
            val_type TEXT NOT NULL,
            created_at REAL NOT NULL,
            expire_at REAL NOT NULL
        )
    """
    _INDEX_SQL = (
        "CREATE INDEX IF NOT EXISTS idx_group_cache_ns ON group_cache(namespace)",
        "CREATE INDEX IF NOT EXISTS idx_group_cache_expire ON group_cache(expire_at)",
    )

    def init_db_sync(self):
        """Синхронная инициализация таблицы и индексов (при старте до запуска async лупов)."""
        try:
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute(self._SCHEMA_SQL)
                for idx in self._INDEX_SQL:
                    db.execute(idx)
                db.commit()
        except Exception as e:
            if is_sqlite_corruption(e):
                self._backup_db_files_sync()
                with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("PRAGMA synchronous=NORMAL")
                    db.execute(self._SCHEMA_SQL)
                    for idx in self._INDEX_SQL:
                        db.execute(idx)
                    db.commit()
            else:
                raise

    async def init_db(self):
        """Асинхронная инициализация таблицы и миграция из старого JSON кэша."""
        try:
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
            async with aiosqlite.connect(self.db_path, timeout=20.0) as db:
                await db.execute("PRAGMA journal_mode=WAL")
                await db.execute("PRAGMA synchronous=NORMAL")
                await db.execute(self._SCHEMA_SQL)
                for idx in self._INDEX_SQL:
                    await db.execute(idx)
                await db.commit()
        except Exception as e:
            if is_sqlite_corruption(e):
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_GROUP_DB_GROUP_CACHE.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
                    emoji=LogEmojis.WARNING
                )
                await backup_sqlite_files(self.db_path)
                async with aiosqlite.connect(self.db_path, timeout=20.0) as db:
                    await db.execute("PRAGMA journal_mode=WAL")
                    await db.execute("PRAGMA synchronous=NORMAL")
                    await db.execute(self._SCHEMA_SQL)
                    for idx in self._INDEX_SQL:
                        await db.execute(idx)
                    await db.commit()
            else:
                await send_to_any_log("error", BotStrings.LOG_GROUP_DB_GROUP_CACHE_BE59.format(e=e), emoji=LogEmojis.ERROR)
                raise




    def load_all_active_sync(self) -> Dict[str, Dict[str, Any]]:
        """Синхронно загружает все неустаревшие записи из SQLite в оперативную память."""
        now = time.time()
        for attempt in range(2):
            result: Dict[str, Dict[str, Any]] = {}
            try:
                # Обычно инициализация уже сделана через init_group_cache() при старте.
                # Но если purge/загрузка вызваны раньше, таблицы может ещё не быть —
                # создаём её один раз и повторяем запрос, вместо тихой пустой загрузки.
                with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                    cursor = db.cursor()
                    cursor.execute("""
                        SELECT cache_key, val_text, val_int, val_type, created_at, expire_at
                        FROM group_cache
                        WHERE expire_at > ?
                    """, (now,))
                    for row in cursor.fetchall():
                        key, v_text, v_int, v_type, created_at, expire_at = row
                        val = v_int if v_type == "int" else v_text
                        result[key] = {
                            "value": val,
                            "ts": created_at,
                            "expire_at": expire_at
                        }
                return result
            except sqlite3.OperationalError as e:
                if attempt == 0 and "no such table" in str(e).lower():
                    self.init_db_sync()
                    continue
                log_from_thread(BotStrings.LOG_CACHE_UTILS_CACHE.format(cache_file=self.db_path, e=e))
                return {}
            except Exception as e:
                # sync-методы исполняются в executor-потоке: safe_create_task там
                # молча закрывает корутину и лог терялся полностью.
                log_from_thread(BotStrings.LOG_CACHE_UTILS_CACHE.format(cache_file=self.db_path, e=e))
                return {}
        return {}

    def set_sync(self, key: str, namespace: str, val: Any, ttl: int):
        """Синхронно сохраняет или обновляет запись в SQLite."""
        now = time.time()
        expire_at = now + ttl
        if isinstance(val, int):
            v_text = None
            v_int = val
            v_type = "int"
        else:
            v_text = str(val)
            v_int = None
            v_type = "str"

        try:
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                db.execute("""
                    INSERT OR REPLACE INTO group_cache (
                        cache_key, namespace, val_text, val_int, val_type, created_at, expire_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (key, namespace, v_text, v_int, v_type, now, expire_at))
                db.commit()
        except Exception as e:
            # sync-методы исполняются в executor-потоке: safe_create_task там
            # молча закрывает корутину и лог терялся полностью.
            log_from_thread(BotStrings.LOG_CACHE_UTILS_CACHE.format(cache_file=self.db_path, e=e))

    def delete_sync(self, key: str):
        """Синхронно удаляет запись из SQLite."""
        try:
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                db.execute("DELETE FROM group_cache WHERE cache_key = ?", (key,))
                db.commit()
        except Exception as e:
            # sync-методы исполняются в executor-потоке: safe_create_task там
            # молча закрывает корутину и лог терялся полностью.
            log_from_thread(BotStrings.LOG_CACHE_UTILS_CACHE.format(cache_file=self.db_path, e=e))

    def purge_expired_sync(self) -> int:
        """Синхронно удаляет все устаревшие записи из SQLite и возвращает количество удалённых."""
        now = time.time()
        try:
            with contextlib.closing(sqlite3.connect(self.db_path, timeout=20.0)) as db:
                cursor = db.cursor()
                cursor.execute("DELETE FROM group_cache WHERE expire_at <= ?", (now,))
                deleted = cursor.rowcount
                db.commit()
                return max(0, deleted)
        except Exception as e:
            # sync-методы исполняются в executor-потоке: safe_create_task там
            # молча закрывает корутину и лог терялся полностью.
            log_from_thread(BotStrings.LOG_CACHE_UTILS_CACHE.format(cache_file=self.db_path, e=e))
            return 0
