# modules/gaming/game_tracker/helpers.py
from __future__ import annotations
from typing import Dict

import discord

from constants.emojis import Emojis
from constants.strings import BotStrings


def get_game_emoji(game_name: str) -> str:
    """Определяет подходящий эмодзи для игры по её названию."""
    game_lower = game_name.lower()
    if "division" in game_lower:
        return Emojis.TARGET  # Оранжевый прицел или щит для The Division
    elif "warcraft" in game_lower or "wow" in game_lower:
        return Emojis.SWORD
    elif "dota" in game_lower:
        return Emojis.SHIELD
    elif "counter-strike" in game_lower or "cs:" in game_lower or "csgo" in game_lower:
        return Emojis.GUN
    elif "gta" in game_lower:
        return Emojis.CAR
    return Emojis.GAME


def extract_games(member: discord.Member) -> Dict[str, discord.Activity]:
    """Извлекает активные игровые активности пользователя из Discord Presence."""
    games = {}
    if not member or not hasattr(member, 'activities'):
        return games

    for activity in member.activities:
        # Игнорируем CustomActivity и Spotify
        if isinstance(activity, (discord.CustomActivity, discord.Spotify)):
            continue
        # Игнорируем статус прослушивания медиа
        if hasattr(activity, 'type') and activity.type == discord.ActivityType.listening:
            continue

        is_playing = False
        if isinstance(activity, discord.Game):
            is_playing = True
        elif hasattr(activity, 'type') and activity.type == discord.ActivityType.playing:
            is_playing = True

        if is_playing and activity.name:
            games[activity.name] = activity
    return games


def format_duration(seconds: int) -> str:
    """Форматирует продолжительность игровой сессии в человекочитаемом виде."""
    if seconds < 60:
        return BotStrings.TIME_SEC.format(seconds=seconds)
    minutes = seconds // 60
    if minutes < 60:
        return BotStrings.TIME_MIN.format(minutes=minutes)
    hours = minutes // 60
    rem_minutes = minutes % 60
    if rem_minutes > 0:
        return BotStrings.TIME_HOURS_MIN.format(hours=hours, minutes=rem_minutes)
    return BotStrings.TIME_HOURS.format(hours=hours)
