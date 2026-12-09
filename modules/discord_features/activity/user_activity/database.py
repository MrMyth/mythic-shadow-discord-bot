# modules/discord_features/activity/user_activity/database.py
from __future__ import annotations
import time
from typing import Optional, List, Dict

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.sqlite_store import SQLiteStore


class UserActivityDatabase(SQLiteStore):
    """Хранит время последней активности пользователей в SQLite."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.USER_ACTIVITY_DATABASE_FILE
        self.activity_cache: Dict[int, float] = {}

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_USER_ACT_MSG_3408.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_USER_ACT_MSG_5995.format(e=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_USER_ACT_MSG_5995.format(e=e),
            emoji=LogEmojis.ERROR,
        )

    async def _init_db_internal(self) -> None:
        async with self._connect() as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS user_activity (
                    user_id INTEGER PRIMARY KEY,
                    last_seen_online INTEGER
                )
            """)
            await db.commit()

    async def close(self):
        await self._close_db()

    async def update_activity(self, user_id: int):
        current_time = time.time()
        if user_id in self.activity_cache and (current_time - self.activity_cache[user_id]) < 600:
            return

        async with self._connect() as db:
            await db.execute(
                "INSERT OR REPLACE INTO user_activity (user_id, last_seen_online) VALUES (?, ?)",
                (user_id, int(current_time)),
            )
            await db.commit()
        self.activity_cache[user_id] = current_time

    async def update_activity_batch(self, user_ids: List[int]):
        current_time = int(time.time())
        to_update = [
            (uid, current_time)
            for uid in user_ids
            if uid not in self.activity_cache or (current_time - self.activity_cache[uid]) >= 600
        ]
        if not to_update:
            return

        async with self._connect() as db:
            await db.executemany(
                "INSERT OR REPLACE INTO user_activity (user_id, last_seen_online) VALUES (?, ?)",
                to_update,
            )
            await db.commit()
        for user_id, last_seen in to_update:
            self.activity_cache[user_id] = float(last_seen)

    async def get_user_activity_info(self, user_id: int) -> Optional[int]:
        async with self._connect() as db:
            async with db.execute(
                "SELECT last_seen_online FROM user_activity WHERE user_id = ?",
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None

    async def get_all_activity_map(self) -> Dict[int, int]:
        async with self._connect() as db:
            async with db.execute("SELECT user_id, last_seen_online FROM user_activity") as cursor:
                rows = await cursor.fetchall()
                return {row[0]: row[1] for row in rows}

    async def delete_user_activity(self, user_id: int):
        async with self._connect() as db:
            await db.execute("DELETE FROM user_activity WHERE user_id = ?", (user_id,))
            await db.commit()
        self.activity_cache.pop(user_id, None)

    async def is_empty(self) -> bool:
        async with self._connect() as db:
            async with db.execute("SELECT 1 FROM user_activity LIMIT 1") as cursor:
                return await cursor.fetchone() is None

    async def seed_activity_batch(self, records: List[tuple]) -> int:
        if not records:
            return 0
        async with self._connect() as db:
            await db.executemany(
                "INSERT OR REPLACE INTO user_activity (user_id, last_seen_online) VALUES (?, ?)",
                records,
            )
            await db.commit()
        for user_id, last_seen in records:
            self.activity_cache[int(user_id)] = float(last_seen)
        return len(records)
