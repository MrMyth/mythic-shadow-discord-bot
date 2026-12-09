# modules/gaming/secret_vendors/cog.py
from __future__ import annotations
from typing import Optional, Dict, Any, List, Tuple, Union

import discord
from discord import app_commands
from discord.ext import commands

from settings.data_files import Files
from constants.emojis import VendorEmojis
from constants.strings import BotStrings
from modules.gaming.secret_vendors.rotation import get_vendor_schedule_info
from modules.gaming.secret_vendors.database import SecretVendorsDatabase
from modules.gaming.secret_vendors.config import VendorsConfigManager
from modules.gaming.secret_vendors.embeds import VendorsEmbedBuilder
from modules.gaming.secret_vendors.notifier import VendorsNotifier
from modules.gaming.secret_vendors.scheduler import VendorsRunner
from modules.gaming.secret_vendors.views import VendorsConfigView
from modules_utils.core.suppressed_log import log_suppressed_exception


class SecretVendorsModule(commands.Cog):
    """
    Модуль отслеживания открытия и закрытия секретных торговцев (Дэнни и Кэйси) в The Division 2.
    Поддерживает отправку через Discord Webhook и полную настройку параметров Embed через JSON.
    """

    def __init__(self, bot):
        self.bot = bot
        self.cache_file = Files.SECRET_VENDORS_CACHE_FILE
        self.config_file = Files.SECRET_VENDORS_CONFIG_FILE
        self.db = SecretVendorsDatabase()
        self.config_manager = VendorsConfigManager(self.config_file, self.cache_file)
        self.embed_builder = VendorsEmbedBuilder(self.config_manager)
        self.notifier = VendorsNotifier(self.bot, self.config_manager, self.db, self.embed_builder)
        self.runner = VendorsRunner(self)

    def reload_config(self) -> dict:
        return self.config_manager.reload_config()

    async def reload_config_async(self) -> dict:
        return await self.config_manager.reload_config_async()

    async def start(self):
        await self.runner.start()

    async def stop(self):
        await self.runner.stop()

    async def cog_unload(self):
        await self.stop()

    def build_vendors_embed_and_files(self, info: Dict[str, Any]) -> Tuple[discord.Embed, List[discord.File]]:
        return self.embed_builder.build_vendors_embed_and_files(info, self.config_manager.module_config)

    async def post_status_notification(self, info: Dict[str, Any]) -> bool:
        return await self.notifier.post_status_notification(info)

    # =========================
    # КОМАНДЫ
    # =========================

    @commands.command(name="vendors", aliases=["торговцы", "дэнни", "кэйси"])
    async def vendors_cmd(self, ctx: commands.Context):
        """Префиксная команда получения статуса секретных торговцев."""
        info = get_vendor_schedule_info()
        embed, files = self.build_vendors_embed_and_files(info)
        await ctx.send(embed=embed, files=files)

    @app_commands.command(name="vendors", description=str(BotStrings.CMD_VENDORS_DESC))
    async def vendors_slash(self, interaction: discord.Interaction):
        """Слэш-команда получения статуса секретных торговцев."""
        info = get_vendor_schedule_info()
        embed, files = self.build_vendors_embed_and_files(info)
        await interaction.response.send_message(embed=embed, files=files)

    @commands.command(name="vendors_send", aliases=["отправить_торговцев", "send_vendors"])
    @commands.has_permissions(administrator=True)
    async def vendors_send_cmd(self, ctx: commands.Context):
        """Префиксная команда принудительной отправки статуса торговцев."""
        info = get_vendor_schedule_info()
        success = await self.post_status_notification(info)
        if success:
            await ctx.send(f"{VendorEmojis.SUCCESS} {BotStrings.VENDOR_SEND_SUCCESS}")
        else:
            await ctx.send(f"{VendorEmojis.ERROR} {BotStrings.VENDOR_SEND_FAIL}")

    @app_commands.command(name="vendors_send", description=str(BotStrings.CMD_VENDORS_SEND_DESC))
    @app_commands.checks.has_permissions(administrator=True)
    async def vendors_send_slash(self, interaction: discord.Interaction):
        """Слэш-команда принудительной отправки статуса через Webhook или канал."""
        await interaction.response.defer(ephemeral=True)
        info = get_vendor_schedule_info()
        success = await self.post_status_notification(info)
        if success:
            await interaction.followup.send(f"{VendorEmojis.SUCCESS} {BotStrings.VENDOR_SEND_SUCCESS}")
        else:
            await interaction.followup.send(f"{VendorEmojis.ERROR} {BotStrings.VENDOR_SEND_FAIL}")

    @commands.command(name="vendors_config", aliases=["настройка_торговцев", "vendors_setup"])
    @commands.has_permissions(administrator=True)
    async def vendors_config_cmd(self, ctx: commands.Context):
        """Префиксная команда просмотра и настройки параметров секретных торговцев."""
        embed = self.get_config_embed()
        view = VendorsConfigView(self)
        await ctx.send(embed=embed, view=view)

    @app_commands.command(name="vendors_config", description=str(BotStrings.CMD_VENDORS_CONFIG_DESC))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        webhook_url=str(BotStrings.CMD_VENDORS_PARAM_WEBHOOK_URL),
        webhook_username=str(BotStrings.CMD_VENDORS_PARAM_WEBHOOK_NAME),
        webhook_avatar_url=str(BotStrings.CMD_VENDORS_PARAM_WEBHOOK_AVATAR),
        open_color=str(BotStrings.CMD_VENDORS_PARAM_OPEN_COLOR),
        close_color=str(BotStrings.CMD_VENDORS_PARAM_CLOSE_COLOR),
        channel=str(BotStrings.CMD_VENDORS_PARAM_CHANNEL),
        ping_role=str(BotStrings.CMD_VENDORS_PARAM_ROLE)
    )
    async def vendors_config_slash(
        self,
        interaction: discord.Interaction,
        webhook_url: Optional[str] = None,
        webhook_username: Optional[str] = None,
        webhook_avatar_url: Optional[str] = None,
        open_color: Optional[str] = None,
        close_color: Optional[str] = None,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
        ping_role: Optional[discord.Role] = None
    ):
        """Слэш-команда настройки параметров вебхука и канала секретных торговцев."""
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{VendorEmojis.ERROR} {BotStrings.VENDOR_NO_PERMS}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        previous = dict(self.config_manager.module_config)
        updated = False
        if webhook_url is not None:
            self.config_manager.module_config["webhook_url"] = webhook_url.strip()
            updated = True
        if webhook_username is not None:
            self.config_manager.module_config["webhook_username"] = webhook_username.strip()
            updated = True
        if webhook_avatar_url is not None:
            self.config_manager.module_config["webhook_avatar_url"] = webhook_avatar_url.strip()
            updated = True
        if open_color is not None:
            self.config_manager.module_config["open_color"] = open_color.strip()
            updated = True
        if close_color is not None:
            self.config_manager.module_config["close_color"] = close_color.strip()
            updated = True
        if channel is not None:
            self.config_manager.module_config["channel_id"] = channel.id
            updated = True
        if ping_role is not None:
            self.config_manager.module_config["ping_role_id"] = ping_role.id
            updated = True

        if updated:
            try:
                await self.config_manager.save_module_config_async()
                if self.bot and self.bot.is_ready():
                    await self.config_manager.ensure_webhook(self.bot)
            except Exception as _exc:
                self.config_manager.module_config.clear()
                self.config_manager.module_config.update(previous)
                log_suppressed_exception(_exc, "modules/gaming/secret_vendors/cog.py:vendors_config_slash")
                await interaction.followup.send(
                    content=f"{VendorEmojis.ERROR} {BotStrings.VENDOR_CONFIG_SAVE_FAILED}",
                    ephemeral=True,
                )
                return

        embed = self.get_config_embed()
        view = VendorsConfigView(self)
        msg = f"{VendorEmojis.SUCCESS} {BotStrings.VENDOR_CONFIG_UPDATED}" if updated else f"{VendorEmojis.GEAR} {BotStrings.VENDOR_CONFIG_CURRENT}"
        await interaction.followup.send(content=msg, embed=embed, view=view, ephemeral=True)


async def setup(bot):
    cog = SecretVendorsModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, 'app'):
        bot.app.secret_vendors_module = cog
