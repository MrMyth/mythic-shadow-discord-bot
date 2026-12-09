# modules/discord_features/moderation/protection/cog.py
from __future__ import annotations
from typing import List, Optional, Any
import discord
from discord import app_commands
from discord.ext import commands

from modules_utils.core.async_utils import safe_create_task
from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules.discord_features.moderation.protection.collector import ChannelCollector
from modules.discord_features.moderation.protection.enforcer import ProtectionEnforcer
from modules.discord_features.moderation.protection.permissions import ProtectionPermissionManager
from modules.discord_features.moderation.protection.embeds import ProtectionEmbedBuilder
from modules.discord_features.moderation.protection.scheduler import ProtectionRunner
from constants.strings import BotStrings


class ChannelProtectionModule(commands.Cog):
    """
    Модуль защиты каналов Discord от несанкционированных сообщений,
    спама, упоминаний @everyone/@here и нежелательного текстового общения в голосовых чатах.
    """

    def __init__(
        self,
        bot: commands.Bot,
        list_path: Optional[str] = None,
        unprotected_list_path: Optional[str] = None,
        voice_list_path: Optional[str] = None,
        blocked_channels_path: Optional[str] = None
    ):
        self.bot = bot
        self.config_manager = ProtectionConfigManager(
            list_path=list_path,
            unprotected_list_path=unprotected_list_path,
            voice_list_path=voice_list_path,
            blocked_channels_path=blocked_channels_path
        )
        self.config_manager.load_all(verbose=True)
        self.runner = ProtectionRunner(bot=self.bot, config_manager=self.config_manager)

    async def is_channel_protected(self, channel_id: int) -> bool:
        return await self.config_manager.is_channel_protected(channel_id)

    async def get_protected_channels(self) -> List[int]:
        return await self.config_manager.get_protected_channels()

    async def gather_auto_protected_channels(self):
        await ChannelCollector.gather_auto_protected_channels(self.bot, self.config_manager)

    async def reload_configs(self):
        await self.runner.reload_configs()

    # --- Управление жизненным циклом и слушателями ---

    async def start(self):
        """Запускает модуль защиты каналов."""
        await self.runner.start()

        # Привязка слушателей событий
        self.bot.remove_listener(self.on_message, 'on_message')
        self.bot.remove_listener(self.on_guild_channel_create, 'on_guild_channel_create')
        self.bot.remove_listener(self.on_guild_channel_delete, 'on_guild_channel_delete')

        self.bot.add_listener(self.on_message, 'on_message')
        self.bot.add_listener(self.on_guild_channel_create, 'on_guild_channel_create')
        self.bot.add_listener(self.on_guild_channel_delete, 'on_guild_channel_delete')

    async def stop(self):
        """Останавливает модуль защиты каналов."""
        self.bot.remove_listener(self.on_message, 'on_message')
        self.bot.remove_listener(self.on_guild_channel_create, 'on_guild_channel_create')
        self.bot.remove_listener(self.on_guild_channel_delete, 'on_guild_channel_delete')
        await self.runner.stop()

    async def cog_unload(self):
        """Вызывается при выгрузке Cog."""
        await self.stop()

    # --- Слушатели событий ---

    async def on_message(self, message: discord.Message):
        """Обработчик входящих сообщений."""
        await ProtectionEnforcer.process_message(self.bot, self.config_manager, message)

    async def on_guild_channel_create(self, channel: Any):
        """Обрабатывает создание нового канала."""
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            self.config_manager.voice_channels.add(channel.id)
            safe_create_task(self.gather_auto_protected_channels())

        safe_create_task(ProtectionPermissionManager.apply_protection_permissions(self.bot, self.config_manager))

    async def on_guild_channel_delete(self, channel: Any):
        """Обрабатывает удаление канала."""
        self.config_manager.protected_channels.discard(channel.id)
        self.config_manager.auto_protected_channels.discard(channel.id)
        unprotected = getattr(self.config_manager, "unprotected_channels", None)
        if unprotected is not None:
            unprotected.discard(channel.id)
        self.config_manager.voice_channels.discard(channel.id)
        if channel.id in self.config_manager.currently_blocked_channels:
            self.config_manager.currently_blocked_channels.discard(channel.id)
            self.config_manager.save_currently_blocked_channels()
        # Пересохраняем JSON-списки без удалённого канала (а не только in-memory).
        safe_create_task(self._persist_lists_after_delete())

    async def _persist_lists_after_delete(self) -> None:
        """Пересохраняет protected/unprotected/voice JSON без удалённого канала."""
        cm = self.config_manager
        saver = getattr(cm, "_save_id_list", None)
        if not callable(saver):
            return
        try:
            list_path = getattr(cm, "list_path", None)
            unprotected_path = getattr(cm, "unprotected_list_path", None)
            voice_path = getattr(cm, "voice_list_path", None)
            if list_path:
                await saver(list_path, key="protected_channels", ids=sorted(cm.protected_channels))
            if unprotected_path:
                await saver(unprotected_path, key="unprotected_channels", ids=sorted(getattr(cm, "unprotected_channels", set())))
            if voice_path:
                await saver(voice_path, key="voice_channels", ids=sorted(cm.voice_channels))
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/cog.py:_persist_lists_after_delete")

    # --- Генерация Embeds и Команды ---

    def _build_protected_text_embeds(self, guild: Optional[discord.Guild] = None) -> List[discord.Embed]:
        return ProtectionEmbedBuilder.build_protected_text_embeds(self.bot, self.config_manager, guild=guild)

    def _build_protected_voice_embeds(self, guild: Optional[discord.Guild] = None) -> List[discord.Embed]:
        return ProtectionEmbedBuilder.build_protected_voice_embeds(self.bot, self.config_manager, guild=guild)

    @app_commands.command(name="protected_text", description=str(BotStrings.HELP_DESC_PROTECTED_TEXT))
    async def protected_text_slash(self, interaction: discord.Interaction):
        """Слэш-команда вывода списка защищенных текстовых каналов."""
        await interaction.response.defer()
        embeds = self._build_protected_text_embeds(interaction.guild)
        if len(embeds) == 1:
            await interaction.followup.send(embed=embeds[0])
        else:
            await interaction.followup.send(embeds=embeds[:10])

    @commands.command(name="protected_text", aliases=["protected_channels", "protected_text_channels", "защищенные_текстовые", "защищенные_каналы", "текстовые_каналы"])
    async def protected_text_prefix(self, ctx: commands.Context):
        """Префиксная команда вывода списка защищенных текстовых каналов."""
        embeds = self._build_protected_text_embeds(ctx.guild)
        for emb in embeds[:10]:
            await ctx.send(embed=emb)

    @app_commands.command(name="protected_voice", description=str(BotStrings.HELP_DESC_PROTECTED_VOICE))
    async def protected_voice_slash(self, interaction: discord.Interaction):
        """Слэш-команда вывода списка защищенных голосовых каналов."""
        await interaction.response.defer()
        embeds = self._build_protected_voice_embeds(interaction.guild)
        if len(embeds) == 1:
            await interaction.followup.send(embed=embeds[0])
        else:
            await interaction.followup.send(embeds=embeds[:10])

    @commands.command(name="protected_voice", aliases=["protected_voice_channels", "защищенные_голосовые", "защищенные_войсы", "голосовые_каналы"])
    async def protected_voice_prefix(self, ctx: commands.Context):
        """Префиксная команда вывода списка защищенных голосовых каналов."""
        embeds = self._build_protected_voice_embeds(ctx.guild)
        for emb in embeds[:10]:
            await ctx.send(embed=emb)


async def setup(bot):
    cog = ChannelProtectionModule(bot)
    await bot.add_cog(cog)
    # hasattr-фолбэк удалён: bot — чистый commands.Bot, атрибут никогда не существовал.
    if hasattr(bot, 'app') and bot.app:
        bot.app.protection_module = cog
