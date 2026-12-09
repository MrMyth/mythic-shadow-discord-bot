# modules/integrations/trello/trello_database.py
from datetime import datetime, timezone
from typing import Optional, Dict, Union

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from modules_utils.core.sqlite_store import SQLiteStore


class TrelloDatabase(SQLiteStore):
    """Хранит обработанные карточки Trello и привязку к сообщениям Discord."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.TRELLO_DATABASE_FILE

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_TRELLO_TRELLO_B7F9.format(LogEmojis_WARNING=LogEmojis.WARNING, self_db_path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_TRELLO_TRELLO_1C37.format(retry_err=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_TRELLO_TRELLO_E12A.format(self_db_path=self.db_path, e=e),
            emoji=LogEmojis.ERROR,
        )

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA synchronous=NORMAL")
            await db.execute('''
                CREATE TABLE IF NOT EXISTS trello_cards (
                    board_id TEXT NOT NULL,
                    card_id TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    name TEXT,
                    last_activity TEXT,
                    message_id TEXT,
                    channel_id TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (board_id, card_id)
                )
            ''')
            await db.execute("CREATE INDEX IF NOT EXISTS idx_trello_board_id ON trello_cards (board_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_trello_card_id ON trello_cards (card_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_trello_updated_at ON trello_cards (updated_at)")
            await db.commit()


    async def get_board_cards_map(self, board_id: str) -> Dict[str, str]:
        """Возвращает {card_id: checksum}; ошибка чтения не маскируется пустой картой."""
        try:
            async with self._connect() as db:
                async with db.execute(
                    "SELECT card_id, checksum FROM trello_cards WHERE board_id = ?",
                    (str(board_id),),
                ) as cursor:
                    rows = await cursor.fetchall()
                    return {row[0]: row[1] for row in rows if row}
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_TRELLO_TRELLO.format(e=e),
                emoji=LogEmojis.ERROR,
            )
            raise

    async def save_card(
        self,
        board_id: str,
        card_id: str,
        checksum: str,
        name: Optional[str] = None,
        last_activity: Optional[str] = None,
        message_id: Optional[Union[str, int]] = None,
        channel_id: Optional[Union[str, int]] = None,
    ) -> bool:
        msg_id_str = str(message_id) if message_id is not None else None
        ch_id_str = str(channel_id) if channel_id is not None else None
        now_str = datetime.now(timezone.utc).isoformat()

        try:
            async with self._connect() as db:
                await db.execute(
                    """
                    INSERT INTO trello_cards (board_id, card_id, checksum, name, last_activity, message_id, channel_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(board_id, card_id) DO UPDATE SET
                        checksum = excluded.checksum,
                        name = COALESCE(excluded.name, trello_cards.name),
                        last_activity = COALESCE(excluded.last_activity, trello_cards.last_activity),
                        message_id = COALESCE(excluded.message_id, trello_cards.message_id),
                        channel_id = COALESCE(excluded.channel_id, trello_cards.channel_id),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(board_id), str(card_id), str(checksum), name,
                        last_activity, msg_id_str, ch_id_str, now_str,
                    ),
                )
                await db.commit()
                return True
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_TRELLO_TRELLO_4B07.format(e=e),
                emoji=LogEmojis.ERROR,
            )
            return False
