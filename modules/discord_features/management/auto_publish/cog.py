# modules/discord_features/management/auto_publish/cog.py
from __future__ import annotations
import asyncio
import copy
from typing import Dict, Any, List, Union

import discord
from discord import app_commands
from discord.ext import commands

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from modules_utils.core.cache_utils import load_json_cache, save_json_cache_async
from modules_utils.core.suppressed_log import log_suppressed_exception

from modules.discord_features.management.auto_publish.database import AutoPublishDatabase
from modules.discord_features.management.auto_publish.config import (
    load_config, load_config_async, save_config_async,
)
from modules.discord_features.management.auto_publish.embeds import build_status_embed
from modules.discord_features.management.auto_publish.views import AutoPublishControlView
from modules.discord_features.management.auto_publish.publisher import MessagePublisher


class AutoPublishModule(commands.Cog):
    """
    Модуль универсальной автопубликации сообщений из каналов объявлений (News/Announcement channels).
    Автоматически публикует («делится» на подписанные серверы) сообщения, отправленные людьми,
    вебхуками или сторонними ботами.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.config_file = Files.AUTO_PUBLISH_CONFIG_FILE
        self.cache_file = Files.AUTO_PUBLISH_CACHE_FILE
        self.db = AutoPublishDatabase()
        self.module_config: Dict[str, Any] = self._load_config()
        self.cache: Dict[str, Any] = load_json_cache(self.cache_file)
        if "total_published_count" not in self.cache:
            self.cache["total_published_count"] = 0
        if "channel_stats" not in self.cache:
            self.cache["channel_stats"] = {}

        self.publisher = MessagePublisher(bot, self.db)
        self.is_running: bool = False

    @property
    def _publish_timestamps(self) -> Dict[int, List[float]]:
        return self.publisher._publish_timestamps

    @property
    def _lock(self) -> asyncio.Lock:
        return self.publisher._lock

    def _load_config(self) -> Dict[str, Any]:
        return load_config(self.config_file)

    async def _load_config_async(self) -> Dict[str, Any]:
        return await load_config_async(self.config_file)

    async def _save_config_async(self) -> None:
        await save_config_async(self.config_file, self.module_config)

    async def _save_cache(self) -> bool:
        """Сохраняет кэш статистики и возвращает результат записи."""
        try:
            result = await save_json_cache_async(self.cache_file, self.cache)
            return result is not False
        except Exception as e:
            await send_to_any_log("error", BotStrings.AUTOPUB_CACHE_SAVE_ERROR.format(error=e), emoji=LogEmojis.ERROR)
            return False

    async def _apply_config_changes(self, interaction: discord.Interaction, changes: Dict[str, Any]) -> bool:
        previous_config = copy.deepcopy(self.module_config)
        self.module_config.update(changes)
        try:
            await self._save_config_async()
            return True
        except Exception as exc:
            self.module_config.clear()
            self.module_config.update(previous_config)
            log_suppressed_exception(exc, "auto_publish:save_config")
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.AP_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return False

    async def cog_unload(self):
        """Вызывается при выгрузке кога."""
        await self.stop()

    async def start(self):
        """Запуск модуля."""
        if self.is_running:
            return
        try:
            await self.db.init_db()
            db_total, db_stats = await self.db.get_stats()
            if db_total > 0:
                if db_total > self.cache.get("total_published_count", 0):
                    self.cache["total_published_count"] = db_total
                cur_stats = self.cache.setdefault("channel_stats", {})
                for ch_id, cnt in db_stats.items():
                    cur_stats[ch_id] = max(cur_stats.get(ch_id, 0), cnt)

            enabled = self.module_config.get("enabled", True)
            mode = self.module_config.get("mode", "all_news_channels")
            mode_str = str(BotStrings.AP_MODE_ALL) if mode == "all_news_channels" else str(BotStrings.AP_MODE_WHITELIST)
            channels_count = len(self.module_config.get("channel_ids", []))

            status_val = BotStrings.AUTOPUB_STATUS_ENABLED if enabled else BotStrings.AUTOPUB_STATUS_DISABLED
            status_msg = BotStrings.AUTOPUB_MODULE_STARTED.format(status=status_val, mode=mode_str, channels="")
            if channels_count > 0:
                status_msg += BotStrings.AUTOPUB_CHANNELS_CONFIGURED.format(count=channels_count)

            await send_to_any_log("info", status_msg, emoji=LogEmojis.STARTUP)
            self.is_running = True
        except BaseException:
            self.is_running = False
            raise

    async def stop(self):
        """Остановка модуля."""
        if not self.is_running:
            return
        self.is_running = False
        pending = await self.publisher.flush_pending_records(self.cache, self._save_cache)
        if pending:
            await send_to_any_log(
                "error",
                BotStrings.LOG_AUTOPUB_PENDING_AFTER_STOP.format(pending=pending),
                emoji=LogEmojis.ERROR,
            )
        await self._save_cache()
        await self.db._close_db()
        await send_to_any_log("info", BotStrings.AUTOPUB_MODULE_STOPPED, emoji=LogEmojis.SHUTDOWN)

    async def _publish_message_safely(self, message: discord.Message):
        await self.publisher.publish_message_safely(
            message=message,
            module_config=self.module_config,
            cache=self.cache,
            save_cache_coro=self._save_cache
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Слушатель сообщений для автоматической публикации новостей."""
        # После stop() модуль считается остановленным: раньше слушатель продолжал
        # публиковать, проверяя только module_config["enabled"].
        if not self.is_running:
            return
        if not await self.publisher.reserve_message(message.id):
            return
        try:
            if not await self.publisher.should_publish(message, self.module_config):
                return

            # Задержка перед публикацией (дает автору время исправить опечатку)
            raw_delay = self.module_config.get("delay_seconds", 2)
            try:
                delay = int(raw_delay)
            except (TypeError, ValueError):
                delay = 2
            if delay < 0:
                delay = 0
            if delay > 0:
                await asyncio.sleep(delay)

            # За время задержки модуль мог быть остановлен — не публикуем после stop().
            if not self.is_running or not self.module_config.get("enabled", True):
                return
            # Настройки и правила канала могли измениться во время delay.
            if not await self.publisher.should_publish(message, self.module_config):
                return

            await self._publish_message_safely(message)
        finally:
            await self.publisher.release_message(message.id)

    def get_status_embed(self) -> discord.Embed:
        """Формирует информативный Embed со статусом и настройками модуля."""
        total_pub = self.cache.get("total_published_count", 0)
        return build_status_embed(self.module_config, total_pub)

    # --- Slash Commands Group ---

    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    class AutoPublishGroup(app_commands.Group, name="auto_publish", description=str(BotStrings.HELP_DESC_AP_GROUP)):
        pass

    auto_publish_group = AutoPublishGroup()

    @auto_publish_group.command(name="status", description=str(BotStrings.HELP_DESC_AP_STATUS))
    async def status_command(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        embed = self.get_status_embed()
        view = AutoPublishControlView(self)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @auto_publish_group.command(name="toggle", description=str(BotStrings.HELP_DESC_AP_TOGGLE))
    async def toggle_command(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        current = self.module_config.get("enabled", True)
        if not await self._apply_config_changes(interaction, {"enabled": not current}):
            return

        status_text = str(BotStrings.AP_STATUS_ON) if self.module_config["enabled"] else str(BotStrings.AP_STATUS_OFF)
        await interaction.response.send_message(str(BotStrings.AP_TOGGLE_NOW).format(status=status_text), ephemeral=True)

    @auto_publish_group.command(name="add_channel", description=str(BotStrings.HELP_DESC_AP_ADD_CHANNEL))
    @app_commands.describe(channel=str(BotStrings.AP_PARAM_CHANNEL))
    async def add_channel_command(self, interaction: discord.Interaction, channel: Union[discord.TextChannel, discord.Thread]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        channels = list(self.module_config.get("channel_ids", []))
        if channel.id in channels:
            await interaction.response.send_message(str(BotStrings.AP_CHANNEL_ALREADY_WATCHED).format(channel_id=channel.id), ephemeral=True)
            return

        channels.append(channel.id)
        ignored = list(self.module_config.get("ignored_channel_ids", []))
        if channel.id in ignored:
            ignored.remove(channel.id)

        if not await self._apply_config_changes(interaction, {"channel_ids": channels, "ignored_channel_ids": ignored}):
            return
        await interaction.response.send_message(f"{Emojis.SUCCESS} {str(BotStrings.AP_CHANNEL_ADDED).format(channel_id=channel.id)}", ephemeral=True)

    @auto_publish_group.command(name="remove_channel", description=str(BotStrings.HELP_DESC_AP_REMOVE_CHANNEL))
    @app_commands.describe(channel=str(BotStrings.AP_PARAM_CHANNEL_REMOVE))
    async def remove_channel_command(self, interaction: discord.Interaction, channel: Union[discord.TextChannel, discord.Thread]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        channels = list(self.module_config.get("channel_ids", []))
        if channel.id not in channels:
            await interaction.response.send_message(str(BotStrings.AP_CHANNEL_NOT_IN_WHITELIST).format(channel_id=channel.id), ephemeral=True)
            return

        channels.remove(channel.id)
        if not await self._apply_config_changes(interaction, {"channel_ids": channels}):
            return
        await interaction.response.send_message(f"{Emojis.SUCCESS} {str(BotStrings.AP_CHANNEL_REMOVED).format(channel_id=channel.id)}", ephemeral=True)

    @auto_publish_group.command(name="ignore_channel", description=str(BotStrings.HELP_DESC_AP_IGNORE_CHANNEL))
    @app_commands.describe(channel=str(BotStrings.AP_PARAM_CHANNEL_IGNORE))
    async def ignore_channel_command(self, interaction: discord.Interaction, channel: Union[discord.TextChannel, discord.Thread]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        ignored = list(self.module_config.get("ignored_channel_ids", []))
        if channel.id in ignored:
            await interaction.response.send_message(str(BotStrings.AP_CHANNEL_ALREADY_IGNORED).format(channel_id=channel.id), ephemeral=True)
            return

        ignored.append(channel.id)
        channels = list(self.module_config.get("channel_ids", []))
        if channel.id in channels:
            channels.remove(channel.id)

        if not await self._apply_config_changes(interaction, {"ignored_channel_ids": ignored, "channel_ids": channels}):
            return
        await interaction.response.send_message(str(BotStrings.AP_CHANNEL_IGNORED).format(channel_id=channel.id), ephemeral=True)

    @auto_publish_group.command(name="unignore_channel", description=str(BotStrings.HELP_DESC_AP_UNIGNORE_CHANNEL))
    @app_commands.describe(channel=str(BotStrings.AP_PARAM_CHANNEL_UNIGNORE))
    async def unignore_channel_command(self, interaction: discord.Interaction, channel: Union[discord.TextChannel, discord.Thread]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        ignored = list(self.module_config.get("ignored_channel_ids", []))
        if channel.id not in ignored:
            await interaction.response.send_message(str(BotStrings.AP_CHANNEL_NOT_IGNORED).format(channel_id=channel.id), ephemeral=True)
            return

        ignored.remove(channel.id)
        if not await self._apply_config_changes(interaction, {"ignored_channel_ids": ignored}):
            return
        await interaction.response.send_message(f"{Emojis.SUCCESS} {str(BotStrings.AP_CHANNEL_UNIGNORED).format(channel_id=channel.id)}", ephemeral=True)

    @auto_publish_group.command(name="mode", description=str(BotStrings.HELP_DESC_AP_MODE))
    @app_commands.describe(mode=str(BotStrings.AP_PARAM_MODE))
    @app_commands.choices(mode=[
        app_commands.Choice(name=str(BotStrings.AP_CHOICE_ALL_NEWS), value="all_news_channels"),
        app_commands.Choice(name=str(BotStrings.AP_CHOICE_WHITELIST), value="whitelisted_channels"),
    ])
    async def mode_command(self, interaction: discord.Interaction, mode: app_commands.Choice[str]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        if not await self._apply_config_changes(interaction, {"mode": mode.value}):
            return
        await interaction.response.send_message(f"{Emojis.SUCCESS} {str(BotStrings.AP_MODE_CHANGED).format(mode=mode.name)}", ephemeral=True)


async def setup(bot: commands.Bot):
    cog = AutoPublishModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, "app"):
        bot.app.auto_publish_module = cog
