# modules/gaming/twitch_drops/views.py
from __future__ import annotations
import copy
from typing import TYPE_CHECKING
import discord

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

if TYPE_CHECKING:
    from modules.gaming.twitch_drops.cog import TwitchDropsModule


class TwitchDropsConfigModal(discord.ui.Modal):
    webhook_url_input = discord.ui.TextInput(
        label=str(BotStrings.TD_MODAL_WEBHOOK_URL),
        placeholder=str(BotStrings.TD_MODAL_WEBHOOK_KEEP),
        required=False,
        style=discord.TextStyle.short
    )
    webhook_username_input = discord.ui.TextInput(
        label=str(BotStrings.TD_MODAL_WEBHOOK_NAME),
        placeholder="Twitch Drops",
        required=False,
        style=discord.TextStyle.short
    )
    notification_text_input = discord.ui.TextInput(
        label=str(BotStrings.TD_MODAL_NOTIF_TEXT),
        placeholder=str(BotStrings.TD_DEFAULT_NOTIFICATION),
        required=False,
        style=discord.TextStyle.short
    )
    embed_color_input = discord.ui.TextInput(
        label=str(BotStrings.TD_MODAL_EMBED_COLOR),
        placeholder="145, 70, 255",
        required=False,
        style=discord.TextStyle.short
    )
    thumbnail_fallback_input = discord.ui.TextInput(
        label=str(BotStrings.TD_MODAL_THUMB),
        placeholder="assets/images/bot-image/twitch.png",
        required=False,
        style=discord.TextStyle.short
    )

    def __init__(self, cog: TwitchDropsModule):
        super().__init__(title=str(BotStrings.TD_MODAL_TITLE))
        self.cog = cog
        self.webhook_url_input.default = ""
        self.webhook_username_input.default = cog.config_manager.config.get("webhook_username", "Twitch Drops")
        self.notification_text_input.default = cog.config_manager.config.get("notification_text", str(BotStrings.TD_DEFAULT_NOTIFICATION))
        self.embed_color_input.default = cog.config_manager.config.get("embed_color", "145, 70, 255")
        self.thumbnail_fallback_input.default = cog.config_manager.config.get("thumbnail_url", "assets/images/bot-image/twitch.png")

    async def on_submit(self, interaction: discord.Interaction):
        permissions = getattr(interaction.user, "guild_permissions", None)
        if not permissions or not permissions.administrator:
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        previous_config = copy.deepcopy(self.cog.config_manager.config)
        webhook_url = self.webhook_url_input.value.strip()
        if webhook_url:
            self.cog.config_manager.config["webhook_url"] = webhook_url
        self.cog.config_manager.config["webhook_username"] = self.webhook_username_input.value.strip() or "Twitch Drops"
        self.cog.config_manager.config["notification_text"] = self.notification_text_input.value.strip() or str(BotStrings.TD_DEFAULT_NOTIFICATION)
        if self.embed_color_input.value.strip():
            self.cog.config_manager.config["embed_color"] = self.embed_color_input.value.strip()
        if self.thumbnail_fallback_input.value.strip():
            self.cog.config_manager.config["thumbnail_url"] = self.thumbnail_fallback_input.value.strip()

        if not await self.cog.config_manager.save_module_config_async():
            self.cog.config_manager.config.clear()
            self.cog.config_manager.config.update(previous_config)
            await interaction.followup.send(
                f"{Emojis.FAILURE} {BotStrings.TD_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return

        if not self.cog.config_manager.config.get("webhook_url") and self.cog.bot and self.cog.bot.is_ready():
            try:
                await self.cog.config_manager.ensure_webhook(self.cog.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/twitch_drops/views.py:on_submit")

        embed = self.cog.get_config_embed()
        view = TwitchDropsConfigView(self.cog)
        await interaction.followup.send(
            content=f"{Emojis.SUCCESS} {BotStrings.TD_SAVED}",
            embed=embed,
            view=view,
            ephemeral=True
        )


class TwitchDropsConfigView(discord.ui.View):
    def __init__(self, cog: TwitchDropsModule):
        super().__init__(timeout=180)
        self.cog = cog

    @discord.ui.button(label=str(BotStrings.TD_BTN_EDIT), style=discord.ButtonStyle.primary, emoji="⚙️")
    async def edit_config_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        permissions = getattr(interaction.user, "guild_permissions", None)
        if not permissions or not permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return
        modal = TwitchDropsConfigModal(self.cog)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label=str(BotStrings.TD_BTN_CLEAR_GAMES), style=discord.ButtonStyle.secondary, emoji="🧹")
    async def clear_games_filter(self, interaction: discord.Interaction, button: discord.ui.Button):
        permissions = getattr(interaction.user, "guild_permissions", None)
        if not permissions or not permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return
        previous_games = list(self.cog.config_manager.config.get("monitored_games", []))
        self.cog.config_manager.config["monitored_games"] = []
        if not await self.cog.config_manager.save_module_config_async():
            self.cog.config_manager.config["monitored_games"] = previous_games
            await interaction.response.edit_message(
                content=f"{Emojis.FAILURE} {BotStrings.TD_CONFIG_SAVE_FAILED}",
                embed=self.cog.get_config_embed(),
                view=self,
            )
            return
        embed = self.cog.get_config_embed()
        await interaction.response.edit_message(content=f"{Emojis.SUCCESS} {BotStrings.TD_GAMES_CLEARED}", embed=embed, view=self)
