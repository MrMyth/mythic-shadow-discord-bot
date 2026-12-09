# modules/discord_features/management/auto_publish/database.py
from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class AutoPublishDatabase(SQLiteStore):
    """История опубликованных сообщений и агрегированная статистика AutoPublish."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.AUTO_PUBLISH_DATABASE_FILE

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_AUTOPUB_AUTOPUBLISH_9803.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_AUTOPUB_AUTOPUBLISH_B5E3.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_AUTOPUB_AUTOPUBLISH_06BA.format(self_db_path=self.db_path, e=e),
            emoji=LogEmojis.ERROR,
        )

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute("""CREATE TABLE IF NOT EXISTS published_messages (
                message_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                author_id TEXT,
                author_name TEXT,
                is_webhook INTEGER DEFAULT 0,
                published_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )""")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_autopub_ch ON published_messages (channel_id)")
            await db.execute("""CREATE TABLE IF NOT EXISTS channel_stats (
                channel_id TEXT PRIMARY KEY,
                count INTEGER DEFAULT 0,
                last_published_at TIMESTAMP
            )""")
            await db.commit()


    async def record_published_message(
        self,
        message_id: Any,
        channel_id: Any,
        author_id: Optional[Any] = None,
        author_name: Optional[str] = None,
        is_webhook: bool = False,
    ) -> bool:
        """Сохраняет публикацию; False — уже записана, ошибка БД пробрасывается."""
        msg_id_str = str(message_id)
        ch_id_str = str(channel_id)
        auth_id_str = str(author_id) if author_id is not None else None
        now_str = datetime.now(timezone.utc).isoformat()

        try:
            async with self._connect() as db:
                await db.execute("BEGIN IMMEDIATE")
                cursor = await db.execute(
                    """
                    INSERT OR IGNORE INTO published_messages
                    (message_id, channel_id, author_id, author_name, is_webhook, published_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (msg_id_str, ch_id_str, auth_id_str, author_name, 1 if is_webhook else 0, now_str),
                )
                inserted = (cursor.rowcount or 0) == 1
                if inserted:
                    await db.execute(
                        """
                        INSERT INTO channel_stats (channel_id, count, last_published_at)
                        VALUES (?, 1, ?)
                        ON CONFLICT(channel_id) DO UPDATE SET
                            count = channel_stats.count + 1,
                            last_published_at = excluded.last_published_at
                        """,
                        (ch_id_str, now_str),
                    )
                await db.commit()
                return inserted
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_AUTOPUB_AUTOPUBLISH.format(e=e),
                emoji=LogEmojis.ERROR,
            )
            raise

    async def has_published_message(self, message_id: Any) -> bool:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT 1 FROM published_messages WHERE message_id = ? LIMIT 1",
                (str(message_id),),
            )
            return await cursor.fetchone() is not None

    async def get_stats(self) -> Tuple[int, Dict[str, int]]:
        total_count = 0
        stats: Dict[str, int] = {}
        async with self._connect() as db:
            async with db.execute("SELECT channel_id, count FROM channel_stats") as cursor:
                rows = await cursor.fetchall()
                for ch_id, count in rows:
                    stats[ch_id] = count
                    total_count += count
        return total_count, stats
