# modules/gaming/secret_vendors/database.py
from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, Dict, Any

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class SecretVendorsDatabase(SQLiteStore):
    """
    Асинхронный менеджер базы данных SQLite для отслеживания состояния секретных торговцев (Дэнни и Кэйси).
    Хранит последнее сработавшее событие (last_triggered_event), статус (OPEN/CLOSED), ID отправленного сообщения
    и историю смены расписания.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.SECRET_VENDORS_DATABASE_FILE

    # --- Хуки логирования базового класса ---

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_SECRET_VENDORS_MSG_C9AE.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_SECRET_VENDORS_MSG_8E6F.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_SECRET_VENDORS_MSG_F32E.format(self_db_path=self.db_path, e=e),
            emoji=LogEmojis.ERROR
        )

    # --- Схема ---

    async def _init_db_internal(self):
        async with self._connect() as db:
            # Таблица текущего состояния
            await db.execute('''
                CREATE TABLE IF NOT EXISTS vendor_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Таблица истории срабатываний
            await db.execute('''
                CREATE TABLE IF NOT EXISTS vendor_event_history (
                    event_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    message_id TEXT,
                    channel_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            await db.commit()


    async def get_state(self) -> Dict[str, Any]:
        """Возвращает словарь текущего состояния торговцев."""
        state = {}
        try:
            async with self._connect() as db:
                async with db.execute("SELECT key, value, updated_at FROM vendor_state") as cursor:
                    rows = await cursor.fetchall()
                    for k, v, up in rows:
                        state[k] = v
                        state["updated_at"] = up
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_SECRET_VENDORS_673D.format(e=e), emoji=LogEmojis.ERROR)

        return state

    async def save_event_state(
        self,
        event_key: str,
        status: str,
        message_id: Optional[Any] = None,
        channel_id: Optional[Any] = None,
        dt_str: Optional[str] = None
    ) -> bool:
        """Сохраняет состояние события и фиксирует запись в истории."""
        now_str = dt_str or datetime.now(timezone.utc).isoformat()
        msg_id_str = str(message_id) if message_id is not None else None
        ch_id_str = str(channel_id) if channel_id is not None else None

        try:
            async with self._connect() as db:
                await db.execute(
                    "INSERT OR REPLACE INTO vendor_state (key, value, updated_at) VALUES ('last_triggered_event', ?, ?)",
                    (str(event_key), now_str)
                )
                await db.execute(
                    "INSERT OR REPLACE INTO vendor_state (key, value, updated_at) VALUES ('last_status', ?, ?)",
                    (str(status), now_str)
                )
                if msg_id_str:
                    await db.execute(
                        "INSERT OR REPLACE INTO vendor_state (key, value, updated_at) VALUES ('last_message_id', ?, ?)",
                        (msg_id_str, now_str)
                    )
                await db.execute(
                    """
                    INSERT INTO vendor_event_history (event_key, status, message_id, channel_id, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(event_key) DO UPDATE SET
                        status = excluded.status,
                        message_id = COALESCE(excluded.message_id, vendor_event_history.message_id),
                        channel_id = COALESCE(excluded.channel_id, vendor_event_history.channel_id),
                        created_at = excluded.created_at
                    """,
                    (str(event_key), str(status), msg_id_str, ch_id_str, now_str)
                )
                await db.commit()
                return True
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_SECRET_VENDORS_83F0.format(e=e), emoji=LogEmojis.ERROR)
            return False
