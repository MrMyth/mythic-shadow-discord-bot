# modules/discord_features/activity/user_activity/formatter.py
from __future__ import annotations
from typing import Optional

import discord

from constants.emojis import StatusEmojis
from constants.strings import BotStrings


def format_status(status: discord.Status) -> str:
    """Форматирует статус пользователя Discord в читаемый вид с эмодзи."""
    online_str = str(BotStrings.STATUS_NAME_ONLINE)
    offline_str = str(BotStrings.STATUS_NAME_OFFLINE)
    idle_str = str(BotStrings.STATUS_NAME_IDLE)
    dnd_str = str(BotStrings.STATUS_NAME_DND)
    unknown_str = str(BotStrings.STATUS_NAME_UNKNOWN)

    status_map = {
        discord.Status.online: f"{online_str} {StatusEmojis.ONLINE}",
        discord.Status.offline: f"{offline_str} {StatusEmojis.OFFLINE}",
        discord.Status.idle: f"{idle_str} {StatusEmojis.IDLE}",
        discord.Status.dnd: f"{dnd_str} {StatusEmojis.DND}"
    }
    return status_map.get(status, f"{unknown_str} {StatusEmojis.UNKNOWN}")


def get_voice_channel_status(member: discord.Member) -> Optional[str]:
    """
    Извлекает статус, заданный через 'Задать статус голосового канала'.
    Discord помечает это как CustomActivity с полем state и без name.
    """
    if not member.voice or not member.voice.channel:
        return None

    for activity in member.activities:
        if (
            isinstance(activity, discord.CustomActivity)
            and getattr(activity, "state", None)
            and not getattr(activity, "name", None)
        ):
            return activity.state
    return None


def get_custom_status(member: discord.Member) -> Optional[str]:
    """Извлекает обычный кастомный статус участника (не в голосовом канале)."""
    for activity in member.activities:
        if isinstance(activity, discord.CustomActivity) and getattr(activity, "name", None):
            return activity.name
    return None
