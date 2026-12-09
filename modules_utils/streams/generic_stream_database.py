# modules_utils/streams/generic_stream_database.py
from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any, Dict, List, Optional

import aiosqlite

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.sqlite_recovery import backup_sqlite_files, is_sqlite_corruption
from settings.config import Config

_SAFE_TABLE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class GenericStreamDatabase:
    """Универсальный класс для работы с БД стримов разных платформ."""

    def __init__(self, db_path: str, table_name: str):
        if not _SAFE_TABLE_NAME_RE.match(table_name):
            raise ValueError(str(BotStrings.DB_INVALID_TABLE_NAME).format(name=repr(table_name)))
        self.db_path = db_path
        self.table_name = table_name
        self._db = None
        self._db_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()

    async def _get_db(self):
        """Общее для этого экземпляра соединение (не на каждый вызов)."""
        async with self._db_lock:
            if self._db is None:
                self._db = await aiosqlite.connect(self.db_path, timeout=20.0)
            return self._db

    async def _close_db(self):
        """Сбрасывает соединение перед резервным копированием повреждённой БД."""
        async with self._db_lock:
            if self._db is not None:
                try:
                    await self._db.close()
                except Exception as exc:
                    log_suppressed_exception(exc, "generic_stream_database.py:_close_db")
                finally:
                    self._db = None

    @contextlib.asynccontextmanager
    async def _connect(self):
        """Выдаёт общее соединение, удерживая блокировку до конца транзакции."""
        async with self._operation_lock:
            db = await self._get_db()
            try:
                yield db
            except Exception:
                await self._close_db()
                raise

    _is_corruption = staticmethod(is_sqlite_corruption)

    async def _backup_db_files(self) -> List[str]:
        return await backup_sqlite_files(self.db_path)

    async def _log_corruption(self) -> None:
        # Не пишем путь к файлу и исходный текст SQLite-ошибки: они могут
        # содержать чувствительные данные или внутренние абсолютные пути.
        await send_to_any_log(
            "warning",
            BotStrings.STREAM_DB_CORRUPTION_LOG.format(table=self.table_name),
            emoji=LogEmojis.WARNING,
        )

    async def _log_error(self, operation: str, error: BaseException) -> None:
        await send_to_any_log(
            "error",
            BotStrings.STREAM_DB_OPERATION_ERROR.format(
                operation=operation,
                table=self.table_name,
                error_type=type(error).__name__,
            ),
            emoji=LogEmojis.ERROR,
        )

    async def _recover_corruption(self) -> None:
        await self._log_corruption()
        await self._close_db()
        # Если backup не удался, исключение прерывает восстановление. Новый
        # пустой файл не создаётся, пока единственная история не сохранена.
        await self._backup_db_files()
        await self.init_db()

    async def init_db(self) -> None:
        """Инициализирует таблицу и безопасно восстанавливается после corruption."""
        try:
            await self._init_db_internal()
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
            else:
                await self._log_error("init_db", exc)
                raise

    async def _init_db_internal(self) -> None:
        async with self._connect() as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA synchronous=NORMAL")
            await db.execute(f'''
                CREATE TABLE IF NOT EXISTS {self.table_name} (
                    stream_id TEXT PRIMARY KEY,
                    platform_id TEXT,
                    event_id TEXT,
                    is_finished INTEGER DEFAULT 0,
                    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    message_id TEXT,
                    channel_id TEXT,
                    start_time INTEGER
                )
            ''')
            await db.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_platform_id "
                f"ON {self.table_name} (platform_id)"
            )
            await db.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_is_finished "
                f"ON {self.table_name} (is_finished)"
            )
            # Отдельная additive-таблица переживает cleanup истории. Существующие
            # БД получают marker лениво, если у платформы уже есть processed IDs.
            await db.execute(
                f"CREATE TABLE IF NOT EXISTS {self.table_name}_initialization ("
                "platform_id TEXT PRIMARY KEY, "
                "initialized_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
            await db.commit()

    async def get_active_stream_ids(self, platform_id: str) -> List[str]:
        """Получает активные ID. Ошибка чтения никогда не маскируется пустым списком."""
        try:
            return await self._get_active_stream_ids_internal(platform_id)
        except Exception as exc:
            # Не восстанавливаем БД внутри read-метода: свежая пустая таблица
            # выглядела бы как «активных стримов нет» и вызвала бы повторы.
            await self._log_error("get_active_stream_ids", exc)
            raise

    async def _get_active_stream_ids_internal(self, platform_id: str) -> List[str]:
        async with self._connect() as db:
            async with db.execute(
                f"SELECT stream_id FROM {self.table_name} "
                "WHERE platform_id = ? AND is_finished = 0",
                (str(platform_id),),
            ) as cursor:
                rows = await cursor.fetchall()
                return [row[0] for row in rows] if rows else []

    async def save_stream(
        self,
        stream_id: str,
        platform_id: str,
        event_id: Optional[str] = None,
        message_id: Optional[str] = None,
        channel_id: Optional[str] = None,
        start_time: Optional[int] = None,
    ) -> None:
        """Сохраняет новый активный стрим с метаданными сообщения."""
        try:
            await self._save_stream_internal(
                stream_id, platform_id, event_id, message_id, channel_id, start_time
            )
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
                await self._save_stream_internal(
                    stream_id, platform_id, event_id, message_id, channel_id, start_time
                )
            else:
                await self._log_error("save_stream", exc)
                raise

    async def _save_stream_internal(
        self,
        stream_id: str,
        platform_id: str,
        event_id: Optional[str] = None,
        message_id: Optional[str] = None,
        channel_id: Optional[str] = None,
        start_time: Optional[int] = None,
    ) -> None:
        async with self._connect() as db:
            await db.execute(
                f"""INSERT OR REPLACE INTO {self.table_name}
                    (stream_id, platform_id, event_id, is_finished, message_id, channel_id, start_time, last_updated)
                    VALUES (?, ?, ?, 0, ?, ?, ?, CURRENT_TIMESTAMP)""",
                (
                    str(stream_id), str(platform_id), event_id,
                    str(message_id) if message_id else None,
                    str(channel_id) if channel_id else None,
                    start_time,
                ),
            )
            await db.commit()

    async def update_event_id(self, stream_id: str, event_id: str) -> None:
        """Обновляет ID Discord-события у уже сохранённого стрима."""
        try:
            async with self._connect() as db:
                await db.execute(
                    f"UPDATE {self.table_name} SET event_id = ?, "
                    "last_updated = CURRENT_TIMESTAMP WHERE stream_id = ?",
                    (str(event_id), str(stream_id)),
                )
                await db.commit()
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
                async with self._connect() as db:
                    await db.execute(
                        f"UPDATE {self.table_name} SET event_id = ?, "
                        "last_updated = CURRENT_TIMESTAMP WHERE stream_id = ?",
                        (str(event_id), str(stream_id)),
                    )
                    await db.commit()
            else:
                await self._log_error("update_event_id", exc)
                raise

    async def get_stream_details(self, stream_id: str) -> Optional[Dict[str, Any]]:
        """Получает полные данные стрима; ошибка чтения отличается от отсутствия записи."""
        try:
            async with self._connect() as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    f"SELECT stream_id, platform_id, event_id, message_id, channel_id, "
                    f"start_time, is_finished FROM {self.table_name} WHERE stream_id = ?",
                    (str(stream_id),),
                ) as cursor:
                    row = await cursor.fetchone()
                    return dict(row) if row else None
        except Exception as exc:
            await self._log_error("get_stream_details", exc)
            raise

    async def mark_finished(self, stream_id: str) -> None:
        """Помечает стрим как завершенный только после подтверждённой доставки."""
        try:
            await self._mark_finished_internal(stream_id)
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
                await self._mark_finished_internal(stream_id)
            else:
                await self._log_error("mark_finished", exc)
                raise

    async def _mark_finished_internal(self, stream_id: str) -> None:
        async with self._connect() as db:
            await db.execute(
                f"UPDATE {self.table_name} SET is_finished = 1, "
                "last_updated = CURRENT_TIMESTAMP WHERE stream_id = ?",
                (str(stream_id),),
            )
            await db.commit()

    async def get_event_id(self, stream_id: str) -> Optional[str]:
        """Получает ID Discord-события; ошибка чтения не маскируется отсутствием ID."""
        try:
            return await self._get_event_id_internal(stream_id)
        except Exception as exc:
            await self._log_error("get_event_id", exc)
            raise

    async def _get_event_id_internal(self, stream_id: str) -> Optional[str]:
        async with self._connect() as db:
            async with db.execute(
                f"SELECT event_id FROM {self.table_name} "
                "WHERE stream_id = ? AND is_finished = 0",
                (str(stream_id),),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None

    async def cleanup(self, days: Optional[int] = None) -> None:
        """Удаляет старые завершённые записи, сохраняя активную историю."""
        if days is None:
            days = Config.RETENTION_STREAMS_DAYS
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 45
        if days <= 0:
            days = 45
        try:
            await self._cleanup_internal(days)
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
                await self._cleanup_internal(days)
            else:
                await self._log_error("cleanup", exc)
                raise

    async def _cleanup_internal(self, days: int) -> None:
        async with self._connect() as db:
            await db.execute(
                f"DELETE FROM {self.table_name} WHERE is_finished = 1 "
                "AND last_updated < datetime('now', ?)",
                (f"-{days} days",),
            )
            await db.commit()

    async def save_video(self, video_id: str, platform_id: str) -> None:
        """Сохраняет новое видео (сразу помеченное как завершенное)."""
        try:
            await self._save_video_internal(video_id, platform_id)
        except Exception as exc:
            if self._is_corruption(exc):
                await self._recover_corruption()
                await self._save_video_internal(video_id, platform_id)
            else:
                await self._log_error("save_video", exc)
                raise

    async def _save_video_internal(self, video_id: str, platform_id: str) -> None:
        async with self._connect() as db:
            await db.execute(
                f"INSERT OR REPLACE INTO {self.table_name} "
                "(stream_id, platform_id, event_id, is_finished) VALUES (?, ?, ?, 1)",
                (str(video_id), str(platform_id), None),
            )
            await db.commit()

    async def is_platform_initialized(self, platform_id: str) -> bool:
        """Возвращает persistent-признак завершённого первого сканирования."""
        try:
            async with self._connect() as db:
                async with db.execute(
                    f"SELECT 1 FROM {self.table_name}_initialization WHERE platform_id = ?",
                    (str(platform_id),),
                ) as cursor:
                    if await cursor.fetchone() is not None:
                        return True

                # Идемпотентная миграция существующих БД: не announcing старый
                # backlog после обновления, если история платформы не пуста.
                async with db.execute(
                    f"SELECT 1 FROM {self.table_name} WHERE platform_id = ? LIMIT 1",
                    (str(platform_id),),
                ) as cursor:
                    has_history = await cursor.fetchone() is not None
                if has_history:
                    await db.execute(
                        f"INSERT OR IGNORE INTO {self.table_name}_initialization (platform_id) VALUES (?)",
                        (str(platform_id),),
                    )
                    await db.commit()
                return has_history
        except Exception as exc:
            await self._log_error("is_platform_initialized", exc)
            raise

    async def mark_platform_initialized(self, platform_id: str) -> None:
        """Фиксирует успешное первое сканирование независимо от cleanup истории."""
        try:
            async with self._connect() as db:
                await db.execute(
                    f"INSERT OR IGNORE INTO {self.table_name}_initialization (platform_id) VALUES (?)",
                    (str(platform_id),),
                )
                await db.commit()
        except Exception as exc:
            await self._log_error("mark_platform_initialized", exc)
            raise

    async def get_all_processed_ids(self, platform_id: str) -> List[str]:
        """Получает все ID платформы; ошибка чтения никогда не маскируется пустым списком."""
        try:
            return await self._get_all_processed_ids_internal(platform_id)
        except Exception as exc:
            await self._log_error("get_all_processed_ids", exc)
            raise

    async def _get_all_processed_ids_internal(self, platform_id: str) -> List[str]:
        async with self._connect() as db:
            async with db.execute(
                f"SELECT stream_id FROM {self.table_name} WHERE platform_id = ?",
                (str(platform_id),),
            ) as cursor:
                rows = await cursor.fetchall()
                return [row[0] for row in rows] if rows else []
