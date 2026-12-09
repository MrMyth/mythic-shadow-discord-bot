# modules/discord_features/management/channel_notify/views.py
from __future__ import annotations
import os
from typing import TYPE_CHECKING

import discord

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

if TYPE_CHECKING:
    from modules.discord_features.management.channel_notify.cog import ChannelNotifyModule


class AddChainModal(discord.ui.Modal, title=str(BotStrings.CN_MODAL_TITLE)):
    name_input = discord.ui.TextInput(
        label=str(BotStrings.CN_MODAL_NAME),
        placeholder=str(BotStrings.CN_MODAL_NAME_PH),
        required=True,
        max_length=60
    )
    channel_input = discord.ui.TextInput(
        label=str(BotStrings.CN_MODAL_CHANNEL),
        placeholder=str(BotStrings.CN_MODAL_CHANNEL_PH),
        required=True,
        max_length=40
    )
    role_input = discord.ui.TextInput(
        label=str(BotStrings.CN_MODAL_ROLE),
        placeholder=str(BotStrings.CN_MODAL_ROLE_PH),
        required=False,
        max_length=40
    )
    message_input = discord.ui.TextInput(
        label=str(BotStrings.CN_MODAL_MESSAGE),
        placeholder=str(BotStrings.CN_MODAL_MESSAGE_PH),
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1500
    )

    def __init__(self, cog: ChannelNotifyModule):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}",
                ephemeral=True,
            )
            return
        clean_ch = self.channel_input.value.strip().replace("<#", "").replace(">", "").strip()
        if not clean_ch.isdigit():
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CN_ERR_BAD_CHANNEL}", ephemeral=True)
            return
        channel_id = int(clean_ch)
        guild = interaction.guild
        channel = guild.get_channel(channel_id) if guild else None
        if channel is None and guild:
            try:
                channel = await guild.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if (
            channel is None
            or getattr(channel, "guild", None) is None
            or channel.guild.id != guild.id
            or not isinstance(channel, (discord.TextChannel, discord.Thread))
        ):
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CN_ERR_BAD_CHANNEL}", ephemeral=True)
            return

        clean_r = self.role_input.value.strip().replace("<@&", "").replace(">", "").replace("@", "").strip()
        role_ids = []
        if clean_r.isdigit():
            role_id = int(clean_r)
            if guild.get_role(role_id) is None:
                await interaction.response.send_message(
                    f"{Emojis.FAILURE} {BotStrings.CN_ERR_BAD_ROLE}",
                    ephemeral=True,
                )
                return
            role_ids.append(role_id)
        elif clean_r.lower() in ("everyone", "here"):
            role_ids.append(f"@{clean_r.lower()}")
        elif clean_r:
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.CN_ERR_BAD_ROLE}",
                ephemeral=True,
            )
            return

        # Ищем свободный id: после ручной правки файлов chain_N мог уже существовать
        chain_num = len(self.cog.chains) + 1
        chain_id = f"chain_{chain_num}"
        existing_ids = {c.get("id") for c in self.cog.chains}
        while chain_id in existing_ids:
            chain_num += 1
            chain_id = f"chain_{chain_num}"
        new_chain = {
            "id": chain_id,
            "name": self.name_input.value.strip(),
            "channel_ids": [channel_id],
            "role_ids": role_ids,
            "message": self.message_input.value.strip(),
            "enabled": True,
            "trigger_on_bot": True,
            "trigger_on_webhook": True,
            "trigger_on_news": True,
            "trigger_on_user": False,
            "reply_to_message": True,
            "delete_after_seconds": None,
            "cooldown_seconds": 0,
            "_file_path": os.path.join(self.cog.config_folder, f"{chain_id}.json"),
        }

        raw_chains = self.cog.module_config.get("chains", [])
        raw_chains.append(new_chain)
        self.cog.module_config["chains"] = raw_chains
        try:
            await self.cog._save_config_async()
        except Exception as exc:
            raw_chains.remove(new_chain)
            self.cog.config_manager.rebuild_lookup_map()
            log_suppressed_exception(exc, "channel_notify:AddChainModal")
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.CN_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return

        embed = self.cog.get_status_embed(interaction.guild)
        view = ChannelNotifyControlView(self.cog)
        await interaction.response.send_message(
            content=f"{Emojis.SUCCESS} {str(BotStrings.CN_CHAIN_ADDED).format(name=self.name_input.value.strip())}",
            embed=embed,
            view=view,
            ephemeral=True
        )


class ChannelNotifyControlView(discord.ui.View):
    def __init__(self, cog: ChannelNotifyModule):
        super().__init__(timeout=180)
        self.cog = cog

    @discord.ui.button(label=str(BotStrings.CN_BTN_TOGGLE), style=discord.ButtonStyle.primary, emoji="⚡", row=0)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        cur = self.cog.module_config.get("enabled", True)
        self.cog.module_config["enabled"] = not cur
        try:
            await self.cog._save_config_async()
        except Exception as exc:
            self.cog.module_config["enabled"] = cur
            log_suppressed_exception(exc, "channel_notify:toggle_button")
            await interaction.response.edit_message(
                content=f"{Emojis.FAILURE} {BotStrings.CN_CONFIG_SAVE_FAILED}",
                view=self,
            )
            return
        embed = self.cog.get_status_embed(interaction.guild)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label=str(BotStrings.CN_BTN_ADD), style=discord.ButtonStyle.success, emoji="➕", row=0)
    async def add_chain_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        modal = AddChainModal(self.cog)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label=str(BotStrings.CN_BTN_RELOAD), style=discord.ButtonStyle.secondary, emoji="🔄", row=0)
    async def reload_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        await self.cog._load_config_async()
        embed = self.cog.get_status_embed(interaction.guild)
        await interaction.response.edit_message(embed=embed, view=self)
