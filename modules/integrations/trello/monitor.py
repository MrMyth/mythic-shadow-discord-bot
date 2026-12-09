# modules/integrations/trello/monitor.py
from __future__ import annotations
import asyncio
from typing import Dict, List, Any, Optional

import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules.integrations.trello.trello_boards import (
    load_trello_config, ensure_board_webhook,
    get_trello_boards_async,
)
from modules.integrations.trello.trello_database import TrelloDatabase
from modules.integrations.trello.processor import TrelloBoardProcessor
from modules.integrations.trello.notifier import TrelloNotifier


class TrelloModule:
    """
    Основной сервис мониторинга досок Trello.
    Координирует работу клиента, процессора карточек, базы данных SQLite и нотификатора Discord.
    """

    def __init__(self, bot: discord.Client):
        self.bot = bot
        self.running: bool = False
        self.task: Optional[asyncio.Task] = None
        self.db = TrelloDatabase()
        trello_cfg = load_trello_config()
        interval = trello_cfg.get("poll_interval")
        if interval is None:
            interval = Config.TRELLO_POLL_INTERVAL
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            interval = 1800
        if interval <= 0:
            interval = 1800
        self.poll_interval: int = interval

        self.processor = TrelloBoardProcessor(self.db)
        self.notifier = TrelloNotifier(self.bot, self.db)

    @property
    def is_running(self) -> bool:
        return self.running

    @is_running.setter
    def is_running(self, val: bool):
        self.running = val

    async def send_aggregated_notification(self, board_config: Dict[str, Any], cards: List[Dict[str, Any]]):
        await self.notifier.send_aggregated_notification(board_config, cards)

    async def poll_boards(self):
        """Основной цикл опроса досок Trello."""
        while self.running:
            try:
                await send_to_any_log(
                    "info",
                    BotStrings.LOG_TRELLO_NEW_CHECK_STARTED.format(interval=self.poll_interval),
                    emoji=LogEmojis.INFO,
                    targets=["console", "file"]
                )

                active_boards = await get_trello_boards_async()
                for board_config in active_boards:
                    if not self.running:
                        break
                    try:
                        updated_cards = await self.processor.process_board(board_config)
                        if updated_cards:
                            await self.send_aggregated_notification(board_config, updated_cards)
                        await asyncio.sleep(2)
                    except Exception as e:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_TRELLO_PROCESS_BOARD_ERROR.format(
                                name=board_config.get('name'), error=e
                            ),
                            emoji=LogEmojis.ERROR
                        )

                await asyncio.sleep(self.poll_interval)

            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TRELLO_POLL_LOOP_ERROR.format(error=e),
                    emoji=LogEmojis.ERROR
                )
                await asyncio.sleep(60)

    async def start(self):
        """Запускает модуль Trello."""
        if self.running:
            return

        boards = await get_trello_boards_async()
        if not boards:
            await send_to_any_log("warning", BotStrings.LOG_TRELLO_NO_BOARDS, emoji=LogEmojis.WARNING)
            return

        self.running = True
        try:
            await self.db.init_db()

            if self.bot and getattr(self.bot, "is_ready", lambda: False)():
                for board_config in boards:
                    try:
                        await ensure_board_webhook(self.bot, board_config)
                    except Exception as e:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_TRELLO_WEBHOOK_ENSURE_ERROR.format(error=e),
                            emoji=LogEmojis.ERROR,
                        )

            from modules_utils.system.task_scheduler import scheduler
            await scheduler.add_monitor("TrelloMonitor", self.poll_boards(), restart_factory=self.poll_boards)
            self.task = scheduler.tasks.get("TrelloMonitor")

            board_names = [board.get("name") or str(BotStrings.TRELLO_UNKNOWN_BOARD) for board in boards]
            await send_to_any_log(
                "info",
                BotStrings.LOG_TRELLO_STARTED.format(boards=', '.join(board_names)),
                emoji=LogEmojis.STARTUP
            )
        except BaseException:
            self.running = False
            self.task = None
            raise

    async def start_all(self):
        """Unified manager alias."""
        await self.start()

    async def stop(self):
        """Останавливает модуль Trello."""
        if not self.running:
            return
        self.running = False

        from modules_utils.system.task_scheduler import scheduler
        await scheduler.remove_monitor("TrelloMonitor")
        self.task = None

        await send_to_any_log("info", BotStrings.LOG_TRELLO_STOPPED, emoji=LogEmojis.INFO)

    async def stop_all(self):
        """Unified manager alias."""
        await self.stop()
