# modules/gaming/twitch_drops/database.py
from __future__ import annotations
import json
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, Set, Union
from log_system.logger_helper import send_to_any_log
from constants.base import TWITCH_DROPS_CAMPAIGNS_URL
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class TwitchDropsDatabase(SQLiteStore):
    """
    Асинхронный менеджер базы данных SQLite для модуля Twitch Drops.
    Хранит информацию об обнаруженных и отправленных кампаниях Twitch Drops,
    ID сообщений в Discord, даты начала/окончания и статус.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.TWITCH_DROPS_DATABASE_FILE

    # --- Хуки логирования базового класса ---

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_F15D.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_F3C0.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_9FC9.format(self_db_path=self.db_path, e=e), emoji=LogEmojis.ERROR)

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS twitch_drops_campaigns (
                    campaign_id TEXT PRIMARY KEY,
                    name TEXT,
                    game_id TEXT,
                    game_name TEXT,
                    status TEXT,
                    start_at TEXT,
                    end_at TEXT,
                    details_url TEXT,
                    notified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    message_id TEXT,
                    channel_id TEXT,
                    raw_data TEXT
                )
            ''')
            await db.execute("CREATE INDEX IF NOT EXISTS idx_drops_game_name ON twitch_drops_campaigns (game_name)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_drops_status ON twitch_drops_campaigns (status)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_drops_end_at ON twitch_drops_campaigns (end_at)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_drops_notified_at ON twitch_drops_campaigns (notified_at)")
            await db.commit()


    async def get_notified_campaign_ids(self) -> Set[str]:
        """Возвращает множество всех сохраненных ID кампаний."""
        try:
            async with self._connect() as db:
                async with db.execute("SELECT campaign_id FROM twitch_drops_campaigns") as cursor:
                    rows = await cursor.fetchall()
                    return {row[0] for row in rows if row and row[0]}
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_E9C2.format(e=e), emoji=LogEmojis.ERROR)
            raise

    async def save_campaign(
        self,
        campaign: Dict[str, Any],
        message_id: Optional[Union[str, int]] = None,
        channel_id: Optional[Union[str, int]] = None
    ) -> bool:
        """Сохраняет новую или обновляет существующую кампанию в БД."""
        camp_id = campaign.get("id")
        if not camp_id:
            return False

        name = campaign.get("name") or "Twitch Drops"
        game = campaign.get("game") or {}
        game_id = str(game.get("id") or "")
        game_name = game.get("displayName") or game.get("name") or "Game"
        status = str(campaign.get("status") or "ACTIVE")
        start_at = campaign.get("startAt")
        end_at = campaign.get("endAt")
        details_url = campaign.get("detailsURL") or TWITCH_DROPS_CAMPAIGNS_URL
        notified_at = datetime.now(timezone.utc).isoformat()
        
        try:
            raw_data_str = json.dumps(campaign, ensure_ascii=False)
        except Exception:
            raw_data_str = None

        msg_id_str = str(message_id) if message_id is not None else None
        ch_id_str = str(channel_id) if channel_id is not None else None

        try:
            async with self._connect() as db:
                await db.execute(
                    """
                    INSERT INTO twitch_drops_campaigns 
                    (campaign_id, name, game_id, game_name, status, start_at, end_at, details_url, notified_at, message_id, channel_id, raw_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(campaign_id) DO UPDATE SET
                        name = excluded.name,
                        game_id = excluded.game_id,
                        game_name = excluded.game_name,
                        status = excluded.status,
                        start_at = excluded.start_at,
                        end_at = excluded.end_at,
                        details_url = excluded.details_url,
                        message_id = COALESCE(excluded.message_id, twitch_drops_campaigns.message_id),
                        channel_id = COALESCE(excluded.channel_id, twitch_drops_campaigns.channel_id),
                        raw_data = COALESCE(excluded.raw_data, twitch_drops_campaigns.raw_data)
                    """,
                    (
                        str(camp_id),
                        name,
                        game_id,
                        game_name,
                        status,
                        start_at,
                        end_at,
                        details_url,
                        notified_at,
                        msg_id_str,
                        ch_id_str,
                        raw_data_str
                    )
                )
                await db.commit()
                return True
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_5E68.format(e=e), emoji=LogEmojis.ERROR)
            return False

    async def get_active_campaigns_count(self) -> int:
        """Возвращает общее количество зарегистрированных кампаний в БД."""
        try:
            async with self._connect() as db:
                async with db.execute("SELECT COUNT(*) FROM twitch_drops_campaigns") as cursor:
                    row = await cursor.fetchone()
                    return row[0] if row else 0
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_10A9.format(e=e), emoji=LogEmojis.ERROR)
            raise

    async def cleanup_old_campaigns(self, retention_days: int = 60) -> int:
        """Удаляет только неактивные кампании с истёкшим end_at.

        notified_at не является признаком завершения: активная кампания может
        оставаться в БД месяцами и не должна удаляться из-за старого пинга.
        """
        try:
            retention_days = max(1, int(retention_days))
        except (TypeError, ValueError):
            retention_days = 60
        try:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
            async with self._connect() as db:
                cursor = await db.execute(
                    """
                    DELETE FROM twitch_drops_campaigns
                    WHERE UPPER(COALESCE(status, '')) <> 'ACTIVE'
                      AND end_at IS NOT NULL
                      AND end_at < ?
                    """,
                    (cutoff_date,)
                )
                deleted_count = cursor.rowcount
                await db.commit()
                if deleted_count > 0:
                    await send_to_any_log(
                        "success",
                        BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_6C56.format(LogEmojis_DATABASE=LogEmojis.DATABASE, deleted_count=deleted_count),
                        emoji=LogEmojis.DATABASE
                    )
                return deleted_count
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_B83F.format(e=e), emoji=LogEmojis.ERROR)
            raise
