# modules/gaming/game_tracker/cog.py
from __future__ import annotations
from typing import Dict, List, Optional, Tuple

import discord
from discord.ext import commands

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings

from modules.gaming.game_tracker.tracker import GamePresenceTracker


class GameTrackerModule(commands.Cog):
    """Модуль для отслеживания игровых активностей пользователей в Discord."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.is_running: bool = False
        self.channel_id: Optional[int] = getattr(Config, "GAME_TRACKER_CHANNEL_ID", None)
        self.ignore_role_ids: List[int] = getattr(Config, "GAME_TRACKER_IGNORE_ROLE_IDS", [])

        self.tracker = GamePresenceTracker(
            bot=self.bot,
            channel_id=self.channel_id,
            ignore_role_ids=self.ignore_role_ids
        )

    @property
    def active_sessions(self) -> Dict[Tuple[int, str], float]:
        return self.tracker.active_sessions

    @active_sessions.setter
    def active_sessions(self, value: Dict[Tuple[int, str], float]):
        self.tracker.active_sessions = value

    async def start(self):
        """Запускает модуль и регистрирует события."""
        if not self.channel_id:
            await send_to_any_log("warning", BotStrings.GAME_TRACKER_CHANNEL_NOT_SET, emoji=LogEmojis.WARNING)

        self.bot.remove_listener(self.on_presence_update_game, 'on_presence_update')
        self.bot.add_listener(self.on_presence_update_game, 'on_presence_update')

        self.is_running = True
        log_info = str(BotStrings.GAME_TRACKER_MODULE_STARTED)
        if self.channel_id:
            log_channel = self.bot.get_channel(self.channel_id)
            channel_info = f"'{log_channel.name}'" if log_channel else str(self.channel_id)
            log_info += BotStrings.GAME_TRACKER_TRACKING_CHANNEL.format(channel=channel_info)

        await send_to_any_log("info", log_info, emoji=LogEmojis.STARTUP)

    async def stop(self):
        """Останавливает модуль."""
        self.is_running = False
        self.bot.remove_listener(self.on_presence_update_game, 'on_presence_update')
        await send_to_any_log("info", BotStrings.GAME_TRACKER_MODULE_STOPPED, emoji=LogEmojis.INFO)

    async def cog_unload(self):
        """Вызывается при выгрузке модуля."""
        await self.stop()

    async def on_presence_update_game(self, before: discord.Member, after: discord.Member):
        """Обработчик обновлений присутствия для отслеживания игр."""
        if not self.is_running:
            return
        await self.tracker.handle_presence_update(before, after)


async def setup(bot: commands.Bot):
    cog = GameTrackerModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, 'app'):
        bot.app.game_tracker_module = cog
