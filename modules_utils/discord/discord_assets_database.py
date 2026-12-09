# modules_utils/discord/discord_assets_database.py
import os
from datetime import datetime, timezone
from typing import Optional, Union

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class DiscordAssetsDatabase(SQLiteStore):
    """Хранит постоянные Discord CDN-ссылки на загруженные ассеты."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.DISCORD_ASSETS_DATABASE_FILE

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_ASSET_DISCORD_480C.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_ASSET_DISCORD_56B3.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_ASSET_DISCORD_6A78.format(self_db_path=self.db_path, e=e),
            emoji=LogEmojis.ERROR,
        )

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA synchronous=NORMAL")
            await db.execute('''
                CREATE TABLE IF NOT EXISTS discord_assets (
                    asset_key TEXT PRIMARY KEY,
                    cdn_url TEXT NOT NULL,
                    filename TEXT,
                    file_hash TEXT,
                    message_id TEXT,
                    channel_id TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            await db.execute("CREATE INDEX IF NOT EXISTS idx_discord_assets_filename ON discord_assets (filename)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_discord_assets_hash ON discord_assets (file_hash)")
            await db.commit()


    async def save_asset(
        self,
        asset_key: str,
        cdn_url: str,
        filename: Optional[str] = None,
        file_hash: Optional[str] = None,
        message_id: Optional[Union[str, int]] = None,
        channel_id: Optional[Union[str, int]] = None,
    ) -> bool:
        if not asset_key or not cdn_url:
            return False

        msg_id_str = str(message_id) if message_id is not None else None
        ch_id_str = str(channel_id) if channel_id is not None else None
        now_str = datetime.now(timezone.utc).isoformat()

        try:
            async with self._connect() as db:
                await db.execute(
                    """
                    INSERT INTO discord_assets (asset_key, cdn_url, filename, file_hash, message_id, channel_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(asset_key) DO UPDATE SET
                        cdn_url = excluded.cdn_url,
                        filename = COALESCE(excluded.filename, discord_assets.filename),
                        file_hash = COALESCE(excluded.file_hash, discord_assets.file_hash),
                        message_id = COALESCE(excluded.message_id, discord_assets.message_id),
                        channel_id = COALESCE(excluded.channel_id, discord_assets.channel_id),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(asset_key), str(cdn_url), filename, file_hash,
                        msg_id_str, ch_id_str, now_str,
                    ),
                )
                await db.commit()
                return True
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_ASSET_DISCORD_0C55.format(asset_key=asset_key, e=e),
                emoji=LogEmojis.ERROR,
            )
            return False

    async def clear_all(self) -> Optional[int]:
        """Возвращает число удалённых строк; None означает ошибку, 0 — пустую таблицу."""
        try:
            async with self._connect() as db:
                cursor = await db.execute("DELETE FROM discord_assets")
                await db.commit()
                return max(0, cursor.rowcount or 0)
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_ASSET_DISCORD_E34B.format(e=e),
                emoji=LogEmojis.ERROR,
            )
            return None

    async def get_total_count(self) -> int:
        try:
            async with self._connect() as db:
                async with db.execute("SELECT COUNT(*) FROM discord_assets") as cursor:
                    row = await cursor.fetchone()
                    return row[0] if row else 0
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_ASSET_DISCORD_FFDA.format(e=e),
                emoji=LogEmojis.ERROR,
            )
            return 0
