# modules/gaming/game_schedule/database.py
from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, Dict, Any
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class GameScheduleDatabase(SQLiteStore):
    """
    Асинхронный менеджер базы данных SQLite для игрового расписания (Game Schedule).
    Хранит список отправленных событий/напоминаний, дату отправки, message_id и channel_id.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.GAME_SCHEDULE_DATABASE_FILE

    # --- Хуки логирования базового класса ---

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_GAME_SCHEDULE_MSG_BFFF.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_GAME_SCHEDULE_MSG_FD8E.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_MSG_C4B4.format(self_db_path=self.db_path, e=e), emoji=LogEmojis.ERROR)

    # --- Схема ---

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS sent_schedule_events (
                    event_id TEXT PRIMARY KEY,
                    event_key TEXT NOT NULL,
                    sent_at TIMESTAMP NOT NULL,
                    message_id INTEGER,
                    channel_id INTEGER,
                    details TEXT
                )
            """)

            await db.execute("CREATE INDEX IF NOT EXISTS idx_sched_sent_at ON sent_schedule_events(sent_at)")
            await db.commit()


    async def get_sent_events(self) -> Dict[str, str]:
        """Возвращает словарь {event_id: event_key} всех отправленных событий."""
        try:
            async with self._connect() as db:
                async with db.execute("SELECT event_id, event_key FROM sent_schedule_events") as cur:
                    rows = await cur.fetchall()
                    return {row[0]: row[1] for row in rows}
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_MSG_E743.format(e=e), emoji=LogEmojis.ERROR)
            # Пустой словарь означал бы «ещё ничего не отправлялось» и мог
            # привести к повторной ежедневной рассылке после ошибки чтения.
            raise

    async def save_sent_event(
        self,
        event_id: str,
        event_key: str,
        message_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Сохраняет или обновляет запись об отправленном событии."""
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            details_json = json.dumps(details, ensure_ascii=False) if details else None

            async with self._connect() as db:
                await db.execute("""
                    INSERT INTO sent_schedule_events
                    (event_id, event_key, sent_at, message_id, channel_id, details)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO UPDATE SET
                        event_key = excluded.event_key,
                        sent_at = excluded.sent_at,
                        message_id = COALESCE(excluded.message_id, sent_schedule_events.message_id),
                        channel_id = COALESCE(excluded.channel_id, sent_schedule_events.channel_id),
                        details = COALESCE(excluded.details, sent_schedule_events.details)
                """, (event_id, event_key, now_iso, message_id, channel_id, details_json))
                await db.commit()
            return True
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_MSG_8D59.format(event_id=event_id, e=e), emoji=LogEmojis.ERROR)
            return False
