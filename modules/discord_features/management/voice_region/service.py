# modules/discord_features/management/voice_region/service.py
from __future__ import annotations
import asyncio
from typing import Optional, Tuple, List

import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from modules.discord_features.management.voice_region.constants import SUPPORTED_REGIONS


class VoiceRegionService:
    """
    Сервис управления RTC-регионами голосовых каналов Discord гильдии.
    """

    @staticmethod
    def normalize_region(region_input: Optional[str]) -> Optional[str]:
        """
        Нормализует строковый ввод региона в значение discord.py (None для Automatic).
        """
        if not region_input:
            return None
        clean = region_input.strip()
        if clean.lower() in ("automatic", "auto", "none", "автоматически", "авто"):
            return None
        canonical = next((region for region in SUPPORTED_REGIONS if region.lower() == clean.lower()), None)
        if canonical is None:
            raise ValueError(BotStrings.VOICE_REGION_ERR_UNSUPPORTED.format(
                regions=", ".join(SUPPORTED_REGIONS)
            ))
        return canonical

    @classmethod
    async def update_guild_voice_regions(
        cls,
        guild: discord.Guild,
        target_region: Optional[str],
        user: Optional[discord.User | discord.Member] = None,
    ) -> Tuple[int, int]:
        """
        Обновляет RTC region всех голосовых каналов гильдии.
        Возвращает кортеж (updated_count, errors_count).
        """
        rtc_value = cls.normalize_region(target_region)
        updated_count = 0
        errors_count = 0

        for channel in guild.voice_channels:
            try:
                # Пропускаем, если регион уже совпадает
                if str(channel.rtc_region) == str(rtc_value):
                    continue

                await channel.edit(rtc_region=rtc_value)
                updated_count += 1
                await asyncio.sleep(0.5)
            except Exception as exc:
                errors_count += 1
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_VOICE_REGION_UPDATE_FAILED.format(
                        channel=channel.name,
                        channel_id=channel.id,
                        error=exc,
                    ),
                    emoji=LogEmojis.WARNING,
                )

        status_display = BotStrings.VOICE_REGION_AUTOMATIC if rtc_value is None else f"'{rtc_value}'"
        user_str = str(user) if user else str(BotStrings.LOG_VOICE_REGION_SYSTEM_ACTOR)
        log_msg = BotStrings.LOG_VOICE_REGION_CHANGED.format(
            user=user_str, region=status_display, guild=guild.name, updated=updated_count
        )
        await send_to_any_log("info", log_msg, emoji=LogEmojis.INFO)

        return updated_count, errors_count

    @staticmethod
    def format_channels_list(guild: discord.Guild) -> List[str]:
        """
        Формирует список строк каналов и их текущих регионов с разбивкой на блоки <= 2000 символов.
        """
        lines = []
        channels = sorted(guild.voice_channels, key=lambda c: c.position)
        for channel in channels:
            region = str(channel.rtc_region) if channel.rtc_region else str(BotStrings.VOICE_REGION_AUTOMATIC)
            lines.append(f"{Emojis.SPEAKER} **{channel.name}** — `{region}`")

        if not lines:
            return []

        header = f"### {Emojis.STATUS} {BotStrings.VOICE_LIST_HEADER.format(guild=guild.name)}\n"
        chunks: List[str] = []
        current_message = header

        for line in lines:
            if len(current_message) + len(line) + 2 > 2000:
                chunks.append(current_message)
                current_message = ""
            current_message += line + "\n"

        if current_message:
            chunks.append(current_message)

        return chunks
