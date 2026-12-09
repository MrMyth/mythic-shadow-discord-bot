# modules/discord_features/activity/user_activity/logger.py
from __future__ import annotations
import asyncio
import time
from typing import Optional, List, Dict, Any, Tuple

import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, EmojisFields
from constants.strings import BotStrings
from modules_utils.discord.discord_utils import resolve_discord_channel
from modules.discord_features.activity.user_activity.formatter import (
    format_status,
    get_voice_channel_status,
    get_custom_status,
)


class ActivityLogger:
    """
    Отвечает за логирование изменений статуса, кастомных статусов и статусов голосовых каналов в Discord-канал.
    """

    def __init__(self, bot: discord.Client):
        self.bot = bot
        self.channel_id: Optional[int] = Config.USER_ACTIVITY_LOG_CHANNEL_ID
        self.ignore_role_ids: List[int] = getattr(Config, "USER_ACTIVITY_IGNORE_ROLE_IDS", [])
        self.last_updates: Dict[int, float] = {}
        self.voice_status_cache: Dict[Tuple[int, int], str] = {}
        self.custom_status_cache: Dict[int, str] = {}

    def reload_config(
        self,
        channel_id: Optional[int],
        ignore_role_ids: List[int]
    ):
        """Обновление параметров логгера при перезагрузке конфига."""
        self.channel_id = channel_id
        self.ignore_role_ids = ignore_role_ids

    def cleanup_member(self, member_id: int):
        """Очистка кэшей пользователя при выходе с сервера."""
        self.last_updates.pop(member_id, None)
        self.custom_status_cache.pop(member_id, None)
        for cache_key in [key for key in self.voice_status_cache if key[0] == member_id]:
            self.voice_status_cache.pop(cache_key, None)

    async def log_presence_change(self, before: discord.Member, after: discord.Member):
        """Логирует изменение статуса или кастомного статуса пользователя в канал."""
        if after.bot:
            return

        if self.ignore_role_ids:
            if any(role.id in self.ignore_role_ids for role in after.roles):
                return

        current_time = time.time()
        if after.id in self.last_updates and (current_time - self.last_updates[after.id]) < 5:
            return
        self.last_updates[after.id] = current_time

        messages: List[str] = []
        if before.status != after.status:
            status_text = format_status(after.status)
            tmpl = str(BotStrings.ACT_LOG_STATUS_CHANGED)
            messages.append(tmpl.format(name=after.display_name, status=status_text))

        if not after.voice or not after.voice.channel:
            before_custom = get_custom_status(before)
            after_custom = get_custom_status(after)
            if before_custom != after_custom:
                if after_custom:
                    tmpl = str(BotStrings.ACT_LOG_CUSTOM_STATUS_SET)
                    messages.append(tmpl.format(name=after.display_name, status=after_custom))
                else:
                    tmpl = str(BotStrings.ACT_LOG_CUSTOM_STATUS_REMOVED)
                    messages.append(tmpl.format(name=after.display_name))

        await self.send_messages(messages)

    async def log_voice_state_update(self, member: discord.Member, before: Any, after: Any):
        """Логирует изменение статуса голосового канала участником."""
        if member.bot:
            return

        if not after.channel:
            for cache_key in [key for key in self.voice_status_cache if key[0] == member.id]:
                self.voice_status_cache.pop(cache_key, None)
            return

        if before.channel and before.channel.id != after.channel.id:
            self.voice_status_cache.pop((member.id, before.channel.id), None)

        if self.ignore_role_ids:
            if any(role.id in self.ignore_role_ids for role in member.roles):
                return

        current_time = time.time()
        if member.id in self.last_updates and (current_time - self.last_updates[member.id]) < 5:
            return
        self.last_updates[member.id] = current_time

        voice_status = get_voice_channel_status(member)
        channel_id = after.channel.id
        # Голосовой статус — персональный (per-user per-channel): кэш по одному
        # channel_id смешивал статусы разных участников одного канала и давал
        # ложные уведомления «удаления статуса».
        cache_key = (member.id, channel_id)
        prev_status = self.voice_status_cache.get(cache_key)

        if voice_status != prev_status:
            self.voice_status_cache[cache_key] = voice_status
            channel_name = after.channel.name

            if voice_status:
                tmpl = str(BotStrings.ACT_LOG_VOICE_STATUS_CHANGED)
                msg = tmpl.format(
                    emoji=EmojisFields.VOICE,
                    channel=channel_name,
                    status=voice_status,
                    name=member.display_name
                )
            else:
                tmpl = str(BotStrings.ACT_LOG_VOICE_STATUS_REMOVED)
                msg = tmpl.format(
                    emoji=EmojisFields.VOICE,
                    channel=channel_name,
                    name=member.display_name
                )

            await self.send_messages([msg])

    async def send_messages(self, messages: List[str]):
        """Отправляет список сообщений в лог-канал с повторными попытками при сбоях."""
        if not messages or not self.channel_id:
            return

        try:
            log_channel = await resolve_discord_channel(self.bot, self.channel_id)
        except (TypeError, ValueError, discord.HTTPException):
            log_channel = None
        channel_name = log_channel.name if log_channel else str(self.channel_id)

        if not log_channel:
            await send_to_any_log(
                "error",
                BotStrings.LOG_USER_ACT_MSG_EDC6.format(self_channel_id=self.channel_id),
                emoji=LogEmojis.ERROR
            )
            return

        for msg in messages:
            error = None
            for attempt in range(1, 4):
                try:
                    await log_channel.send(msg)
                    error = None
                    break
                except Exception as e:
                    error = e
                    if attempt < 3:
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_USER_ACT_MSG_C28F.format(channel_name=channel_name, attempt=attempt, e=e, v0=attempt * 2),
                            emoji=LogEmojis.WARNING,
                            targets=["console", "file"]
                        )
                        await asyncio.sleep(attempt * 2)
                    else:
                        break

            if error:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_USER_ACT_MSG_140E.format(channel_name=channel_name, error=error),
                    emoji=LogEmojis.ERROR
                )

            if getattr(Config, "FULL_LOG_USER_ACTIVITY", False):
                if error:
                    log_text = BotStrings.LOG_USER_ACT_EVENT_SEND_ERROR.format(
                        channel=channel_name, msg=msg, error=error
                    )
                else:
                    log_text = BotStrings.LOG_USER_ACT_EVENT.format(channel=channel_name, msg=msg)
                await send_to_any_log("info", log_text, emoji=LogEmojis.INFO)
