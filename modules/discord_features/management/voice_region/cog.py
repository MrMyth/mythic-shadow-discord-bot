# modules/discord_features/management/voice_region/cog.py
from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings

from modules.discord_features.management.voice_region.constants import VoiceRegionType
from modules.discord_features.management.voice_region.service import VoiceRegionService


class VoiceRegionModule(commands.Cog):
    """
    Модуль динамической оптимизации и массовой смены регионов (RTC region) голосовых каналов.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.is_running: bool = False
        self.service = VoiceRegionService()

    async def cog_unload(self):
        """Вызывается при выгрузке кога."""
        await self.stop()

    async def start(self):
        """Запуск модуля."""
        if self.is_running:
            return
        self.is_running = True
        await send_to_any_log(
            "info",
            BotStrings.LOG_VOICE_REGION_MSG,
            emoji=LogEmojis.STARTUP
        )

    async def stop(self):
        """Остановка модуля."""
        if not self.is_running:
            return
        self.is_running = False
        await send_to_any_log(
            "info",
            BotStrings.LOG_VOICE_REGION_MSG_A552,
            emoji=LogEmojis.INFO
        )

    @staticmethod
    def _format_region_result(region: Optional[str], updated_count: int, errors_count: int) -> str:
        status_display = BotStrings.VOICE_REGION_AUTOMATIC if region is None else f"'{region}'"
        success_msg = BotStrings.VOICE_REGION_SUCCESS.format(
            status=status_display,
            updated=updated_count,
        )
        if errors_count and updated_count:
            return f"{Emojis.WARNING} {success_msg}" + BotStrings.VOICE_REGION_ERRORS.format(errors=errors_count)
        if errors_count:
            return f"{Emojis.FAILURE} " + BotStrings.VOICE_REGION_ERRORS.format(errors=errors_count)
        return f"{Emojis.SUCCESS} {success_msg}"

    @app_commands.command(name="voice-region", description=str(BotStrings.VOICE_REGION_CMD_DESC))
    @app_commands.describe(region=str(BotStrings.VOICE_REGION_PARAM_DESC))
    @app_commands.checks.has_permissions(manage_channels=True)
    async def voice_region(
        self,
        interaction: discord.Interaction,
        region: VoiceRegionType
    ):
        """Сменяет регион (RTC Region) для всех голосовых каналов сервера."""
        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild
        if not guild:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_GUILD_ONLY}")
            return

        # Проверка прав бота
        if not guild.me.guild_permissions.manage_channels:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_NO_PERMS}")
            return

        try:
            rtc_normalized = self.service.normalize_region(region)
        except ValueError as exc:
            await interaction.followup.send(f"{Emojis.FAILURE} {exc}")
            return

        updated_count, errors_count = await self.service.update_guild_voice_regions(
            guild=guild,
            target_region=rtc_normalized,
            user=interaction.user
        )

        await interaction.followup.send(
            self._format_region_result(rtc_normalized, updated_count, errors_count)
        )

    @commands.command(name="voice-region", aliases=["voice_region"])
    @commands.has_permissions(manage_channels=True)
    async def voice_region_cmd(self, ctx: commands.Context, region: str = "Automatic"):
        """Префиксная команда смены региона голосовых каналов."""
        guild = ctx.guild
        if not guild:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_GUILD_ONLY}")
            return

        if not guild.me.guild_permissions.manage_channels:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_NO_PERMS}")
            return

        try:
            rtc_normalized = self.service.normalize_region(region)
        except ValueError as exc:
            await ctx.send(f"{Emojis.FAILURE} {exc}")
            return

        updated_count, errors_count = await self.service.update_guild_voice_regions(
            guild=guild,
            target_region=rtc_normalized,
            user=ctx.author
        )

        await ctx.send(
            self._format_region_result(rtc_normalized, updated_count, errors_count)
        )

    @commands.command(name="voice-list", aliases=["voice_list"])
    async def voice_list_cmd(self, ctx: commands.Context):
        """Префиксная команда вывода списка голосовых каналов и их регионов."""
        guild = ctx.guild
        if not guild:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_GUILD_ONLY}")
            return

        chunks = self.service.format_channels_list(guild)
        if not chunks:
            await ctx.send(BotStrings.VOICE_ERR_NO_CHANNELS)
            return

        for chunk in chunks:
            await ctx.send(chunk)

    @app_commands.command(name="voice-list", description=str(BotStrings.VOICE_LIST_CMD_DESC))
    async def voice_list(self, interaction: discord.Interaction):
        """Выводит список каналов и их RTC регионов."""
        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild
        if not guild:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.VOICE_ERR_GUILD_ONLY}")
            return

        chunks = self.service.format_channels_list(guild)
        if not chunks:
            await interaction.followup.send(BotStrings.VOICE_ERR_NO_CHANNELS)
            return

        for chunk in chunks:
            await interaction.followup.send(chunk)


async def setup(bot: commands.Bot):
    cog = VoiceRegionModule(bot)
    await bot.add_cog(cog)
    # hasattr-фолбэк удалён: bot — чистый commands.Bot, атрибут никогда не существовал.
    if hasattr(bot, "app") and bot.app:
        bot.app.voice_region_module = cog
