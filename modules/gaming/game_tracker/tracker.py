# modules/gaming/game_tracker/tracker.py
from __future__ import annotations
import asyncio
import time
from typing import Dict, Tuple, List, Optional

import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from modules_utils.discord.discord_utils import resolve_discord_channel
from modules.gaming.game_tracker.helpers import get_game_emoji, extract_games, format_duration


class GamePresenceTracker:
    """
    Отвечает за учет активных сессий пользователей, расчет длительности
    и отправку структурированных логов в канал Discord с повторными попытками.
    """

    def __init__(self, bot: discord.Client, channel_id: Optional[int], ignore_role_ids: List[int]):
        self.bot = bot
        self.channel_id = channel_id
        self.ignore_role_ids = ignore_role_ids
        self.active_sessions: Dict[Tuple[int, str], float] = {}

    def is_member_ignored(self, member: discord.Member) -> bool:
        """Проверяет, попадает ли участник под исключение по ролям."""
        if not self.ignore_role_ids or not hasattr(member, "roles"):
            return False
        return any(role.id in self.ignore_role_ids for role in member.roles)

    async def handle_presence_update(self, before: discord.Member, after: discord.Member):
        """Обрабатывает смену активностей участника."""
        if after.bot:
            return
        if self.is_member_ignored(after):
            # Участник попал под ignore во время игры: закрываем его сессии молча —
            # иначе записи оставались в active_sessions навсегда (утечка)
            for key in [k for k in self.active_sessions if k[0] == after.id]:
                self.active_sessions.pop(key, None)
            return

        # Сweep: сессии старше 48ч (покинувшие гильдию / застрявшие) — чистим.
        # Обычная игровая сессия такой длительности не имеет.
        now_sweep = time.time()
        stale = [k for k, t in self.active_sessions.items() if now_sweep - t > 48 * 3600]
        for k in stale:
            self.active_sessions.pop(k, None)

        before_games = extract_games(before)
        after_games = extract_games(after)

        started_games = [name for name in after_games if name not in before_games]
        stopped_games = [name for name in before_games if name not in after_games]

        current_time = time.time()

        for game_name in started_games:
            self.active_sessions[(after.id, game_name)] = current_time
            await self.log_game_event(after, game_name, "start")

        for game_name in stopped_games:
            start_time = self.active_sessions.pop((after.id, game_name), None)
            duration_str = ""
            if start_time:
                elapsed = int(current_time - start_time)
                # Игнорируем супер-короткие игровые сессии менее 5 секунд (защита от миганий API)
                if elapsed < 5:
                    continue
                duration_str = format_duration(elapsed)
            await self.log_game_event(after, game_name, "stop", duration_str)

    async def log_game_event(
        self,
        member: discord.Member,
        game_name: str,
        event_type: str,
        duration_str: str = ""
    ):
        """Отправляет отформатированное сообщение о событии в канал логов Discord."""
        if not self.channel_id:
            return

        try:
            log_channel = await resolve_discord_channel(self.bot, self.channel_id)
        except (TypeError, ValueError, discord.HTTPException):
            log_channel = None
        if not log_channel:
            return

        emoji = get_game_emoji(game_name)

        if event_type == "start":
            msg = BotStrings.GAME_TRACKER_STARTED.format(
                emoji=emoji, user=member.display_name, game=game_name
            )
        else:
            if duration_str:
                msg = BotStrings.GAME_TRACKER_STOPPED_DURATION.format(
                    emoji=Emojis.STOP,
                    user=member.display_name,
                    game=game_name,
                    duration=duration_str
                )
            else:
                msg = BotStrings.GAME_TRACKER_STOPPED.format(
                    emoji=Emojis.STOP,
                    user=member.display_name,
                    game=game_name
                )

        for attempt in range(1, 4):
            try:
                await log_channel.send(msg)
                break
            except Exception as e:
                if attempt < 3:
                    await asyncio.sleep(attempt * 2)
                else:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRACKER_GAMETRACKER_FAILED_SEND_MESSAGE_DISCORD.format(e=e),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
