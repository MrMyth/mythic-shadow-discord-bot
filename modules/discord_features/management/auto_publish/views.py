# modules/discord_features/management/auto_publish/views.py
from __future__ import annotations
from typing import TYPE_CHECKING
import discord

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

if TYPE_CHECKING:
    from modules.discord_features.management.auto_publish.cog import AutoPublishModule


class AutoPublishSettingsModal(discord.ui.Modal, title=str(BotStrings.AP_MODAL_TITLE)):
    delay_input = discord.ui.TextInput(
        label=str(BotStrings.AP_MODAL_DELAY),
        placeholder="2",
        required=True,
        max_length=4
    )
    prefixes_input = discord.ui.TextInput(
        label=str(BotStrings.AP_MODAL_PREFIXES),
        placeholder="!, /, ., $, %, ?",
        required=False
    )
    color_input = discord.ui.TextInput(
        label=str(BotStrings.AP_MODAL_COLOR),
        placeholder="88, 101, 242",
        required=False,
        max_length=20
    )

    def __init__(self, cog: AutoPublishModule):
        super().__init__()
        self.cog = cog
        self.delay_input.default = str(cog.module_config.get("delay_seconds", 2))
        prefixes = cog.module_config.get("ignore_command_prefixes", ["!", "/", ".", "$", "%", "?"])
        self.prefixes_input.default = ", ".join(prefixes)
        self.color_input.default = str(cog.module_config.get("embed_color", "88, 101, 242"))

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        changes: dict[str, object] = {}
        try:
            delay = int(self.delay_input.value.strip())
            changes["delay_seconds"] = max(0, min(60, delay))
        except ValueError as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/management/auto_publish/views.py:on_submit")

        raw_prefixes = self.prefixes_input.value.strip()
        changes["ignore_command_prefixes"] = [
            p.strip() for p in raw_prefixes.split(",") if p.strip()
        ] if raw_prefixes else []

        if self.color_input.value.strip():
            changes["embed_color"] = self.color_input.value.strip()

        if not await self.cog._apply_config_changes(interaction, changes):
            return
        embed = self.cog.get_status_embed()
        view = AutoPublishControlView(self.cog)
        await interaction.response.send_message(
            content=f"{Emojis.SUCCESS} {BotStrings.AP_SAVED}",
            embed=embed,
            view=view,
            ephemeral=True
        )


class AutoPublishControlView(discord.ui.View):
    def __init__(self, cog: AutoPublishModule):
        super().__init__(timeout=180)
        self.cog = cog

    @discord.ui.button(label=str(BotStrings.AP_BTN_TOGGLE), style=discord.ButtonStyle.primary, emoji="⚡")
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        cur = self.cog.module_config.get("enabled", True)
        if not await self.cog._apply_config_changes(interaction, {"enabled": not cur}):
            return
        embed = self.cog.get_status_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label=str(BotStrings.AP_BTN_MODE), style=discord.ButtonStyle.secondary, emoji="🔄")
    async def switch_mode_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        cur_mode = self.cog.module_config.get("mode", "all_news_channels")
        new_mode = "whitelisted_channels" if cur_mode == "all_news_channels" else "all_news_channels"
        if not await self.cog._apply_config_changes(interaction, {"mode": new_mode}):
            return
        embed = self.cog.get_status_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label=str(BotStrings.AP_BTN_SETTINGS), style=discord.ButtonStyle.secondary, emoji="⚙️")
    async def settings_modal_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        modal = AutoPublishSettingsModal(self.cog)
        await interaction.response.send_modal(modal)
