# modules/gaming/game_schedule/views.py
from __future__ import annotations
from typing import TYPE_CHECKING
import discord

from constants.emojis import ScheduleEmojis
from constants.strings import BotStrings
from modules.gaming.game_schedule.rotation import DEFAULT_LEGENDARY_ROTATION
from modules_utils.core.media_paths import resolve_local_media_file
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.discord.discord_utils import refresh_discord_files

if TYPE_CHECKING:
    from modules.gaming.game_schedule.cog import GameScheduleModule


class SelectLegendaryView(discord.ui.View):
    def __init__(self, cog: GameScheduleModule):
        super().__init__(timeout=180)
        self.cog = cog

        rotation = cog.config_manager.config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION)
        options = []
        for i, item in enumerate(rotation):
            options.append(
                discord.SelectOption(
                    label=f"{i+1}. {item[:90]}",
                    value=str(i+1),
                    description=str(BotStrings.SCHEDULE_SELECT_OPTION_DESC).format(mission=item[:45])
                )
            )

        select = discord.ui.Select(
            placeholder=str(BotStrings.SCHEDULE_SELECT_PLACEHOLDER),
            min_values=1,
            max_values=1,
            options=options
        )
        select.callback = self.select_callback
        self.add_item(select)

    async def select_callback(self, interaction: discord.Interaction):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return

        selected_val = interaction.data["values"][0]
        success, selected_m, reset_date, preview_text = await self.cog._set_active_legendary_mission(selected_val)
        if not success:
            await interaction.response.send_message(
                f"{ScheduleEmojis.ERROR} {preview_text}",
                ephemeral=True,
            )
            return

        item = self.cog.config_manager.get_schedule_item("legendary_mission")
        embed, files = self.cog.build_event_embed_and_files(item) if item else (None, [])

        title_str = str(BotStrings.SCHEDULE_ROTATION_TITLE)
        curr_str = str(BotStrings.SCHEDULE_ROTATION_CURRENT).format(mission=selected_m)
        tue_str = str(BotStrings.SCHEDULE_ROTATION_RESET_TUE).format(reset_date=reset_date)
        prev_head = str(BotStrings.SCHEDULE_ROTATION_PREVIEW_HEADER)

        msg = (
            f"{ScheduleEmojis.SUCCESS} **{title_str}**\n\n"
            f"{curr_str}\n"
            f"{tue_str}\n\n"
            f"**{prev_head}**\n{preview_text}"
        )
        await interaction.response.edit_message(content=msg, embed=embed, view=None, attachments=refresh_discord_files(files) or discord.utils.MISSING)


class ScheduleConfigModal(discord.ui.Modal, title=str(BotStrings.SCHEDULE_MODAL_TITLE)):
    webhook_url_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_URL),
        placeholder=str(BotStrings.SCHEDULE_PH_WEBHOOK_KEEP),
        required=False,
        style=discord.TextStyle.short
    )
    webhook_username_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_USERNAME),
        placeholder=str(BotStrings.SCHEDULE_DEFAULT_USERNAME),
        required=False,
        style=discord.TextStyle.short
    )
    webhook_avatar_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_AVATAR),
        placeholder=str(BotStrings.SCHEDULE_PH_AVATAR),
        required=False,
        style=discord.TextStyle.short
    )
    author_name_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_PARAM_AUTHOR),
        placeholder=str(BotStrings.SCHEDULE_DEFAULT_AUTHOR),
        required=False,
        style=discord.TextStyle.short
    )
    footer_text_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_PARAM_FOOTER),
        placeholder=str(BotStrings.SCHEDULE_DEFAULT_FOOTER),
        required=False,
        style=discord.TextStyle.short
    )

    def __init__(self, cog: GameScheduleModule):
        super().__init__()
        self.cog = cog
        default_name = str(BotStrings.SCHEDULE_DEFAULT_USERNAME)
        self.webhook_url_input.default = ""
        self.webhook_username_input.default = cog.config_manager.config.get("webhook_username", default_name) or default_name
        self.webhook_avatar_input.default = cog.config_manager.config.get("webhook_avatar_url", "") or ""
        self.author_name_input.default = cog.config_manager.config.get("author_name", "") or ""
        self.footer_text_input.default = cog.config_manager.config.get("footer_text", "") or ""

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}",
            )
            return

        keys = ("webhook_url", "webhook_username", "webhook_avatar_url", "author_name", "footer_text")
        previous = {key: self.cog.config_manager.config.get(key) for key in keys}
        webhook_url = self.webhook_url_input.value.strip()
        if webhook_url:
            self.cog.config_manager.config["webhook_url"] = webhook_url
        self.cog.config_manager.config["webhook_username"] = self.webhook_username_input.value.strip() or str(BotStrings.SCHEDULE_DEFAULT_USERNAME)
        self.cog.config_manager.config["webhook_avatar_url"] = self.webhook_avatar_input.value.strip()
        self.cog.config_manager.config["author_name"] = self.author_name_input.value.strip()
        self.cog.config_manager.config["footer_text"] = self.footer_text_input.value.strip()
        if not await self.cog.config_manager.save_module_config_async():
            self.cog.config_manager.config.update(previous)
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
            )
            return

        if not self.cog.config_manager.config.get("webhook_url") and self.cog.bot and self.cog.bot.is_ready():
            try:
                await self.cog.config_manager.ensure_webhook(self.cog.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/game_schedule/views.py:on_submit")

        embed, files = self.cog.get_config_embed_and_files()
        view = ScheduleConfigView(self.cog)
        await self.cog._send_followup(
            interaction,
            content=f"{ScheduleEmojis.SUCCESS} {BotStrings.SCHEDULE_CONFIG_SAVED}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING,
            view=view,
        )


class ScheduleEventImagesModal(discord.ui.Modal, title=str(BotStrings.SCHEDULE_IMG_MODAL_TITLE)):
    event_id_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_IMG_EVENT_ID),
        placeholder=str(BotStrings.SCHEDULE_IMG_EVENT_ID_PH),
        required=True,
        style=discord.TextStyle.short
    )
    thumbnail_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_IMG_THUMB),
        placeholder=str(BotStrings.SCHEDULE_IMG_PH),
        required=False,
        style=discord.TextStyle.short
    )
    image_input = discord.ui.TextInput(
        label=str(BotStrings.SCHEDULE_IMG_BANNER),
        placeholder=str(BotStrings.SCHEDULE_IMG_PH),
        required=False,
        style=discord.TextStyle.short
    )

    def __init__(self, cog: GameScheduleModule, default_event_id: str = ""):
        super().__init__()
        self.cog = cog
        if default_event_id:
            self.event_id_input.default = default_event_id
            for item in cog.config_manager.config.get("schedule", []):
                if item.get("id") == default_event_id:
                    self.thumbnail_input.default = item.get("thumbnail_url", "") or ""
                    self.image_input.default = item.get("image_url", "") or ""
                    break

    def _is_valid_media_reference(self, value: str) -> bool:
        clean = value.strip()
        if not clean or clean.lower().startswith(("https://", "http://", "attachment://")):
            return True
        return resolve_local_media_file(
            clean,
            self.cog.config_manager.config_file,
            self.cog.config_manager.config_folder,
        ) is not None

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}",
            )
            return

        event_id = self.event_id_input.value.strip()
        target_item = self.cog.config_manager.get_schedule_item(event_id)
        if not target_item:
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=event_id)}",
            )
            return

        thumbnail = self.thumbnail_input.value.strip()
        image = self.image_input.value.strip()
        if not self._is_valid_media_reference(thumbnail) or not self._is_valid_media_reference(image):
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_IMG_PH}",
            )
            return

        previous_thumbnail = target_item.get("thumbnail_url")
        previous_image = target_item.get("image_url")
        target_item["thumbnail_url"] = thumbnail
        target_item["image_url"] = image
        if not await self.cog.config_manager.save_module_config_async():
            target_item["thumbnail_url"] = previous_thumbnail
            target_item["image_url"] = previous_image
            await self.cog._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
            )
            return

        preview_embed, files = self.cog.build_event_embed_and_files(target_item)
        await self.cog._send_followup(
            interaction,
            content=f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_IMG_UPDATED).format(event_id=event_id)}",
            embed=preview_embed,
            files=refresh_discord_files(files) or discord.utils.MISSING,
        )


class ScheduleEventPreviewSelect(discord.ui.Select):
    def __init__(self, cog: GameScheduleModule):
        self.cog = cog
        options = []
        schedule = cog.config_manager.config.get("schedule", [])
        for item in schedule:
            event_id = item.get("id", "unknown")
            clean_title = self.cog.format_event_title(item)
            options.append(discord.SelectOption(
                label=clean_title[:100],
                value=event_id,
                description=str(BotStrings.SCHEDULE_PREVIEW_OPTION_DESC).format(event_id=event_id)[:100]
            ))

        if not options:
            options.append(discord.SelectOption(label=str(BotStrings.SCHEDULE_NO_EVENTS), value="none"))

        super().__init__(
            placeholder=f"{ScheduleEmojis.SEARCH} {BotStrings.SCHEDULE_PREVIEW_PLACEHOLDER}",
            min_values=1,
            max_values=1,
            options=options,
            row=0
        )

    async def callback(self, interaction: discord.Interaction):
        event_id = self.values[0]
        if event_id == "none":
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_EVENTS_MSG}", ephemeral=True)
            return

        schedule = self.cog.config_manager.config.get("schedule", [])
        target_item = None
        for item in schedule:
            if item.get("id") == event_id:
                target_item = item
                break

        if not target_item:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EVENT_NOT_FOUND_SHORT}", ephemeral=True)
            return

        embed, files = self.cog.build_event_embed_and_files(target_item)
        view = SchedulePreviewActionView(self.cog, event_id)
        await interaction.response.send_message(
            content=f"{ScheduleEmojis.SEARCH} {str(BotStrings.SCHEDULE_PREVIEW_HEADER_MSG).format(event_id=event_id)}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING,
            view=view,
            ephemeral=True
        )


class ScheduleEventRoleSelect(discord.ui.RoleSelect):
    def __init__(self, cog: GameScheduleModule, event_id: str):
        self.cog = cog
        self.event_id = event_id
        super().__init__(
            placeholder=str(BotStrings.SCHEDULE_ROLE_PLACEHOLDER),
            min_values=0,
            max_values=1,
            row=0
        )

    async def callback(self, interaction: discord.Interaction):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return

        item = self.cog.config_manager.get_schedule_item(self.event_id)
        if not item:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=self.event_id)}", ephemeral=True)
            return

        previous_role = item.get("ping_role_id")
        if self.values:
            role = self.values[0]
            item["ping_role_id"] = role.id
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_SET).format(event_id=self.event_id, role=f'<@&{role.id}>')}"
        else:
            item["ping_role_id"] = None
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_CLEARED).format(event_id=self.event_id)}"

        if not await self.cog.config_manager.save_module_config_async():
            item["ping_role_id"] = previous_role
            await interaction.response.send_message(
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return
        embed, files = self.cog.build_event_embed_and_files(item)
        await interaction.response.send_message(content=msg_text, embed=embed, files=refresh_discord_files(files) or discord.utils.MISSING, ephemeral=True)


class SchedulePreviewActionView(discord.ui.View):
    def __init__(self, cog: GameScheduleModule, event_id: str):
        super().__init__(timeout=180)
        self.cog = cog
        self.event_id = event_id
        self.add_item(ScheduleEventRoleSelect(cog, event_id))

    @discord.ui.button(label=str(BotStrings.SCHEDULE_BTN_EDIT_IMAGES_THIS), style=discord.ButtonStyle.secondary, emoji=ScheduleEmojis.IMAGE, row=1)
    async def edit_images_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return
        modal = ScheduleEventImagesModal(self.cog, default_event_id=self.event_id)
        await interaction.response.send_modal(modal)


class ScheduleConfigView(discord.ui.View):
    def __init__(self, cog: GameScheduleModule):
        super().__init__(timeout=180)
        self.cog = cog
        self.add_item(ScheduleEventPreviewSelect(cog))

        auto_pub = cog.config_manager.config.get("auto_publish", True)
        pub_label = str(BotStrings.SCHEDULE_BTN_AUTOPUB_OFF) if auto_pub else str(BotStrings.SCHEDULE_BTN_AUTOPUB_ON)
        pub_style = discord.ButtonStyle.danger if auto_pub else discord.ButtonStyle.success

        btn = discord.ui.Button(label=pub_label, style=pub_style, emoji="⚙️", row=1)
        btn.callback = self.toggle_auto_publish
        self.add_item(btn)

    async def toggle_auto_publish(self, interaction: discord.Interaction):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return

        current = self.cog.config_manager.config.get("auto_publish", True)
        self.cog.config_manager.config["auto_publish"] = not current
        if not await self.cog.config_manager.save_module_config_async():
            self.cog.config_manager.config["auto_publish"] = current
            await interaction.response.send_message(
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return

        embed, files = self.cog.get_config_embed_and_files()
        new_view = ScheduleConfigView(self.cog)
        status_str = str(BotStrings.SCHEDULE_AUTOPUB_ON_WORD) if not current else str(BotStrings.SCHEDULE_AUTOPUB_OFF_WORD)
        await interaction.response.send_message(
            content=f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_AUTOPUB_TOGGLED).format(status=status_str)}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING,
            view=new_view,
            ephemeral=True
        )

    @discord.ui.button(label=str(BotStrings.SCHEDULE_BTN_WEBHOOK), style=discord.ButtonStyle.primary, emoji=ScheduleEmojis.GEAR, row=2)
    async def edit_webhook_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return
        modal = ScheduleConfigModal(self.cog)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label=str(BotStrings.SCHEDULE_BTN_EDIT_IMAGES), style=discord.ButtonStyle.secondary, emoji=ScheduleEmojis.IMAGE, row=2)
    async def edit_event_images_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await interaction.response.send_message(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}", ephemeral=True)
            return
        modal = ScheduleEventImagesModal(self.cog)
        await interaction.response.send_modal(modal)
