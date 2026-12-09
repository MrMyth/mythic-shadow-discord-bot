# modules/gaming/div2_wendors_week/database.py
from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class VendorsWeekDatabase(SQLiteStore):
    """
    SQLite-история обработанных дат Last updated: для еженедельного сброса торговцев.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.DIV2_WENDORS_WEEK_DATABASE_FILE

    # --- Хуки логирования базового класса ---

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.DIV2_WW_DB_CORRUPT.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.DIV2_WW_DB_RECREATE_FAILED.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.DIV2_WW_DB_INIT_ERROR.format(self_db_path=self.db_path, e=e),
            emoji=LogEmojis.ERROR,
        )

    # --- Схема ---

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS vendor_week_history (
                    date_key TEXT PRIMARY KEY,
                    source_url TEXT,
                    update_date TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            await db.commit()

    async def has_date(self, date_key: str) -> Optional[bool]:
        try:
            async with self._connect() as db:
                cursor = await db.execute(
                    "SELECT 1 FROM vendor_week_history WHERE date_key = ?",
                    (str(date_key),),
                )
                row = await cursor.fetchone()
                return row is not None
        except Exception as e:
            await send_to_any_log("error", BotStrings.DIV2_WW_DB_READ_ERROR.format(e=e), emoji=LogEmojis.ERROR)
            return None

    async def count_dates(self) -> Optional[int]:
        try:
            async with self._connect() as db:
                cursor = await db.execute("SELECT COUNT(*) FROM vendor_week_history")
                row = await cursor.fetchone()
                return int(row[0]) if row else 0
        except Exception as e:
            await send_to_any_log("error", BotStrings.DIV2_WW_DB_READ_ERROR.format(e=e), emoji=LogEmojis.ERROR)
            return None

    async def add_date(self, date_key: str, source_url: Optional[str] = None, update_date: Optional[str] = None) -> bool:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._connect() as db:
                await db.execute(
                    """
                    INSERT OR IGNORE INTO vendor_week_history (date_key, source_url, update_date, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (str(date_key), source_url, update_date, now_str),
                )
                await db.commit()
                return True
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.DIV2_WW_DB_SAVE_ERROR.format(date_key=date_key, e=e),
                emoji=LogEmojis.ERROR,
            )
            return False
