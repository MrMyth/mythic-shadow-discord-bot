# modules_utils/core/sqlite_store.py
"""Базовый класс SQLite-хранилищ модулей.

Консолидирует шаблон, который раньше был скопирован в database.py каждого
gaming-модуля (и не только): corruption-восстановление, удаление файлов БД,
общее соединение вместо нового aiosqlite.connect() на каждый вызов.

Наследник обязан:
  - установить self.db_path в __init__;
  - реализовать _init_db_internal() (схема + индексы);
  - переопределить hook'и логирования _log_corruption() / _log_init_retry_error()
    / _log_init_error() со СВОИМИ BotStrings-сообщениями;


Методы наследника используют `async with self._connect() as db:` — совместимо
со старым `async with aiosqlite.connect(self.db_path, ...) as db:`, но общее
соединение не закрывается.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import List, Optional

import aiosqlite

from modules_utils.core.sqlite_recovery import (
    backup_sqlite_files,
    backup_sqlite_files_sync,
    is_sqlite_corruption,
)
from modules_utils.core.suppressed_log import log_suppressed_exception


class SQLiteStore:
    db_path: str = ""

    # Общее соединение создаётся лениво (db_path известен только после __init__).
    # Lock и connection привязаны к loop: авто-перезапуск может создать новый loop.
    _db: Optional[aiosqlite.Connection] = None
    _db_lock: Optional[asyncio.Lock] = None
    _db_lock_loop: Optional[asyncio.AbstractEventLoop] = None
    _db_loop: Optional[asyncio.AbstractEventLoop] = None

    # ------------------------------------------------------------------
    # Хуки логирования — наследник переопределяет со своими BotStrings
    # ------------------------------------------------------------------

    async def _log_corruption(self) -> None:
        """Предупреждение при повреждении файла БД."""

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        """Ошибка повторной инициализации после восстановления."""

    async def _log_init_error(self, e: Exception) -> None:
        """Ошибка инициализации, не связанная с corruption."""

    # ------------------------------------------------------------------
    # Соединение
    # ------------------------------------------------------------------

    def _get_lock_for_loop(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        if self._db_lock is None or self._db_lock_loop is not loop:
            self._db_lock = asyncio.Lock()
            self._db_lock_loop = loop
        return self._db_lock

    async def _close_db_unlocked(self) -> None:
        db = self._db
        self._db = None
        self._db_loop = None
        if db is not None:
            try:
                await db.close()
            except Exception as _exc:
                log_suppressed_exception(_exc, f"{type(self).__name__}:_close_db")

    async def _get_db_unlocked(self, loop: asyncio.AbstractEventLoop) -> aiosqlite.Connection:
        if self._db is not None and self._db_loop is not loop:
            # Старое соединение нельзя использовать из нового event loop.
            await self._close_db_unlocked()

        if self._db is None:
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
            db = await aiosqlite.connect(self.db_path, timeout=20.0)
            try:
                await db.execute("PRAGMA journal_mode=WAL")
                await db.execute("PRAGMA synchronous=NORMAL")
            except BaseException:
                try:
                    await db.close()
                except Exception as _exc:
                    log_suppressed_exception(_exc, f"{type(self).__name__}:_get_db:init_close")
                raise
            self._db = db
            self._db_loop = loop
        return self._db

    async def _get_db(self) -> aiosqlite.Connection:
        """Возвращает соединение; блокировка закрывается после получения."""
        loop = asyncio.get_running_loop()
        async with self._get_lock_for_loop(loop):
            return await self._get_db_unlocked(loop)

    async def _close_db(self) -> None:
        """Сброс общего соединения (corruption-восстановление / ошибка)."""
        loop = asyncio.get_running_loop()
        async with self._get_lock_for_loop(loop):
            await self._close_db_unlocked()

    @contextlib.asynccontextmanager
    async def _connect(self):
        """Совместим с `async with aiosqlite.connect(self.db_path, ...) as db:`.

        Вложенные вызовы не поддерживаются: общий lock удерживается до выхода
        из тела, поэтому транзакции и rollback разных задач не пересекаются.
        """
        loop = asyncio.get_running_loop()
        async with self._get_lock_for_loop(loop):
            db = await self._get_db_unlocked(loop)
            # Один упавший запрос не должен закрывать общее соединение: остальные
            # запросы продолжают работать. Закрытие нужно только при corruption
            # в init_db() (там вызывается _close_db() явно). Но транзакцию после
            # ошибки обязательно откатываем, иначе соединение остаётся «отравленным»
            # и следующий commit() непреднамеренно зафиксирует незавершённые изменения.
            try:
                yield db
            except BaseException:
                try:
                    await db.rollback()
                except Exception as _exc:
                    log_suppressed_exception(_exc, f"{type(self).__name__}:_connect:rollback")
                raise

    # ------------------------------------------------------------------
    # Файлы БД
    # ------------------------------------------------------------------

    _is_corruption = staticmethod(is_sqlite_corruption)
    _backup_db_files_sync = staticmethod(backup_sqlite_files_sync)

    async def _backup_db_files(self) -> List[str]:
        return await backup_sqlite_files(self.db_path)

    # ------------------------------------------------------------------
    # Инициализация с corruption-восстановлением
    # ------------------------------------------------------------------

    async def init_db(self):
        """Инициализирует БД; при повреждении сохраняет файлы и пересоздаёт схему."""
        try:
            await self._init_db_internal()
        except Exception as e:
            if self._is_corruption(e):
                await self._log_corruption()
                await self._close_db()
                await self._backup_db_files()
                try:
                    await self._init_db_internal()
                except Exception as retry_err:
                    await self._log_init_retry_error(retry_err)
                    raise
            else:
                await self._log_init_error(e)
                raise



    async def _init_db_internal(self):
        raise NotImplementedError("Наследник обязан реализовать _init_db_internal()")
