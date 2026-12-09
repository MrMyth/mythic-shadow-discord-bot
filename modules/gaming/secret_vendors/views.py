# modules/gaming/secret_vendors/views.py
from __future__ import annotations
from typing import TYPE_CHECKING

import discord

from constants.emojis import VendorEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

if TYPE_CHECKING:
    from modules.gaming.secret_vendors.cog import SecretVendorsModule


class VendorsConfigModal(discord.ui.Modal):
    webhook_url_input = discord.ui.TextInput(
        label=str(BotStrings.VENDOR_MODAL_WEBHOOK_URL),
        placeholder=str(BotStrings.VENDOR_PH_WEBHOOK_KEEP),
        required=False,
        style=discord.TextStyle.short
    )
    webhook_username_input = discord.ui.TextInput(
        label=BotStrings.VENDOR_MODAL_NAME,
        placeholder=BotStrings.VENDOR_DEFAULT_NAME,
        required=False,
        style=discord.TextStyle.short
    )
    webhook_avatar_input = discord.ui.TextInput(
        label=BotStrings.VENDOR_MODAL_AVATAR,
        placeholder=str(BotStrings.VENDOR_PH_AVATAR),
        required=False,
        style=discord.TextStyle.short
    )
    open_color_input = discord.ui.TextInput(
        label=str(BotStrings.VENDOR_CFG_FIELD_OPEN_COLOR),
        placeholder="46, 204, 113",
        required=False,
        style=discord.TextStyle.short
    )
    close_color_input = discord.ui.TextInput(
        label=str(BotStrings.VENDOR_CFG_FIELD_CLOSE_COLOR),
        placeholder="231, 76, 60",
        required=False,
        style=discord.TextStyle.short
    )

    def __init__(self, cog: SecretVendorsModule):
        super().__init__(title=BotStrings.VENDOR_MODAL_TITLE)
        self.cog = cog
        self.webhook_url_input.default = ""
        self.webhook_username_input.default = cog.config_manager.module_config.get("webhook_username", str(BotStrings.VENDOR_DEFAULT_NAME)) or str(BotStrings.VENDOR_DEFAULT_NAME)
        self.webhook_avatar_input.default = cog.config_manager.module_config.get("webhook_avatar_url", "") or ""
        self.open_color_input.default = cog.config_manager.module_config.get("open_color", "46, 204, 113") or "46, 204, 113"
        self.close_color_input.default = cog.config_manager.module_config.get("close_color", "231, 76, 60") or "231, 76, 60"

    async def on_submit(self, interaction: discord.Interaction):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{VendorEmojis.ERROR} {BotStrings.VENDOR_NO_PERMS}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        previous = dict(self.cog.config_manager.module_config)
        try:
            webhook_url = self.webhook_url_input.value.strip()
            if webhook_url:
                self.cog.config_manager.module_config["webhook_url"] = webhook_url
            self.cog.config_manager.module_config["webhook_username"] = self.webhook_username_input.value.strip() or str(BotStrings.VENDOR_DEFAULT_NAME)
            self.cog.config_manager.module_config["webhook_avatar_url"] = self.webhook_avatar_input.value.strip()
            if self.open_color_input.value.strip():
                self.cog.config_manager.module_config["open_color"] = self.open_color_input.value.strip()
            if self.close_color_input.value.strip():
                self.cog.config_manager.module_config["close_color"] = self.close_color_input.value.strip()
            await self.cog.config_manager.save_module_config_async()

            if not self.cog.config_manager.module_config.get("webhook_url") and self.cog.bot and self.cog.bot.is_ready():
                await self.cog.config_manager.ensure_webhook(self.cog.bot)
        except Exception as _exc:
            self.cog.config_manager.module_config.clear()
            self.cog.config_manager.module_config.update(previous)
            log_suppressed_exception(_exc, "modules/gaming/secret_vendors/views.py:on_submit")
            await interaction.followup.send(
                content=f"{VendorEmojis.ERROR} {BotStrings.VENDOR_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return

        embed = self.cog.get_config_embed()
        view = VendorsConfigView(self.cog)
        await interaction.followup.send(
            content=f"{VendorEmojis.SUCCESS} {BotStrings.VENDOR_CONFIG_SAVED_SUCCESS}",
            embed=embed,
            view=view,
            ephemeral=True,
        )


class VendorsConfigView(discord.ui.View):
    def __init__(self, cog: SecretVendorsModule):
        super().__init__(timeout=180)
        self.cog = cog

    @discord.ui.button(label=BotStrings.VENDOR_BTN_EDIT_WEBHOOK, style=discord.ButtonStyle.primary, emoji=VendorEmojis.GEAR)
    async def edit_webhook_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{VendorEmojis.ERROR} {BotStrings.VENDOR_NO_PERMS}", ephemeral=True)
            return
        modal = VendorsConfigModal(self.cog)
        await interaction.response.send_modal(modal)
