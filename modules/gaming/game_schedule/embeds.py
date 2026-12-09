# modules/gaming/game_schedule/embeds.py
from __future__ import annotations
import os
from datetime import datetime
from typing import Dict, Any, Optional, List, Tuple, Callable
import discord

from constants.emojis import ScheduleEmojis
from constants.strings import BotStrings
from log_system.redaction import MASK, sanitize_text
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.core.url_utils import clean_embed_urls
from modules_utils.discord.discord_utils import get_embed_visual, resolve_asset_url
from modules.gaming.game_schedule.rotation import (
    MSK_TZ,
    DEFAULT_LEGENDARY_ROTATION,
    DEFAULT_REFERENCE_DATE,
    get_current_legendary_mission,
)


class ScheduleEmbedBuilder:
    """Генератор Embed и файлов вложений для игрового расписания."""

    @staticmethod
    def format_event_title(
        config: Dict[str, Any],
        item: Dict[str, Any],
        target_dt: Optional[datetime] = None
    ) -> str:
        """Возвращает отформатированный заголовок события с подставленными плейсхолдерами."""
        title_template = item.get("title") or item.get("id", str(BotStrings.SCHEDULE_EVENT_DEFAULT))

        leg_rotation = config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION)
        ref_date_str = config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE)
        start_idx = config.get("legendary_start_index", 0)
        leg_override = config.get("legendary_override")

        curr_leg_mission = get_current_legendary_mission(
            rotation=leg_rotation,
            ref_date_str=ref_date_str,
            start_index=start_idx,
            target_dt=target_dt,
            override=leg_override
        )

        fmt_kwargs = {
            "legendary_mission": curr_leg_mission,
            "emoji_reset": ScheduleEmojis.RESET,
            "emoji_trophy": ScheduleEmojis.TROPHY,
            "emoji_college": ScheduleEmojis.COLLEGE,
            "emoji_container": ScheduleEmojis.CONTAINER,
            "emoji_gear": ScheduleEmojis.GEAR,
            "emoji_link": ScheduleEmojis.LINK,
            "emoji_user": ScheduleEmojis.USER,
            "emoji_avatar": ScheduleEmojis.AVATAR,
            "emoji_color": ScheduleEmojis.COLOR,
            "emoji_channel": ScheduleEmojis.CHANNEL,
            "emoji_role": ScheduleEmojis.ROLE,
        }

        try:
            return title_template.format(**fmt_kwargs)
        except Exception:
            res = str(title_template)
            for k, v in fmt_kwargs.items():
                res = res.replace(f"{{{k}}}", str(v))
            return res

    @staticmethod
    def build_event_embed_and_files(
        config: Dict[str, Any],
        item: Dict[str, Any],
        target_dt: Optional[datetime] = None,
        resolve_file_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Tuple[discord.Embed, List[discord.File]]:
        """Создает Embed и список файлов-вложений для конкретного события расписания."""
        color_rgb = item.get("color") or config.get("color", "244, 102, 27")
        embed_color = parse_color_to_int(color_rgb, 0xF4661B)

        title = ScheduleEmbedBuilder.format_event_title(config, item, target_dt)
        desc_template = item.get("description", "")

        leg_rotation = config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION)
        ref_date_str = config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE)
        start_idx = config.get("legendary_start_index", 0)
        leg_override = config.get("legendary_override")

        curr_leg_mission = get_current_legendary_mission(
            rotation=leg_rotation,
            ref_date_str=ref_date_str,
            start_index=start_idx,
            target_dt=target_dt,
            override=leg_override
        )

        fmt_kwargs = {
            "legendary_mission": curr_leg_mission,
            "emoji_reset": ScheduleEmojis.RESET,
            "emoji_trophy": ScheduleEmojis.TROPHY,
            "emoji_college": ScheduleEmojis.COLLEGE,
            "emoji_container": ScheduleEmojis.CONTAINER,
            "emoji_gear": ScheduleEmojis.GEAR,
            "emoji_link": ScheduleEmojis.LINK,
            "emoji_user": ScheduleEmojis.USER,
            "emoji_avatar": ScheduleEmojis.AVATAR,
            "emoji_color": ScheduleEmojis.COLOR,
            "emoji_channel": ScheduleEmojis.CHANNEL,
            "emoji_role": ScheduleEmojis.ROLE,
        }

        try:
            desc = desc_template.format(**fmt_kwargs)
        except Exception:
            desc = str(desc_template)
            for k, v in fmt_kwargs.items():
                desc = desc.replace(f"{{{k}}}", str(v))

        embed = discord.Embed(
            title=title,
            description=desc,
            color=embed_color,
            timestamp=datetime.now(MSK_TZ)
        )

        files: List[discord.File] = []
        attached_filenames = set()

        author_name = get_embed_visual(item, "author_name") or get_embed_visual(config, "author_name") or config.get("name")
        author_icon = get_embed_visual(item, "author_icon_url") or get_embed_visual(config, "author_icon_url")
        if author_name or author_icon:
            author_icon_url = None
            if author_icon:
                resolved_author = resolve_asset_url(author_icon)
                if resolved_author and (resolved_author.startswith('http://') or resolved_author.startswith('https://')):
                    author_icon_url = resolved_author
                else:
                    loc = resolve_file_fn(author_icon) if resolve_file_fn else None
                    if loc:
                        fname = f"author_{os.path.basename(loc)}"
                        if fname not in attached_filenames:
                            files.append(discord.File(loc, filename=fname))
                            attached_filenames.add(fname)
                        author_icon_url = f"attachment://{fname}"
                    elif resolved_author and (resolved_author.startswith('http://') or resolved_author.startswith('https://') or resolved_author.startswith('attachment://')):
                        author_icon_url = resolved_author
                    else:
                        author_icon_url = None
            embed.set_author(name=author_name or "\u200b", icon_url=author_icon_url)

        footer_text = get_embed_visual(item, "footer_text") or get_embed_visual(config, "footer_text") or config.get("name") or str(BotStrings.SCHEDULE_DEFAULT_FOOTER)
        footer_icon = get_embed_visual(item, "footer_icon_url") or get_embed_visual(config, "footer_icon_url")
        if footer_text or footer_icon:
            footer_icon_url = None
            if footer_icon:
                resolved_footer = resolve_asset_url(footer_icon)
                if resolved_footer and (resolved_footer.startswith('http://') or resolved_footer.startswith('https://')):
                    footer_icon_url = resolved_footer
                else:
                    loc = resolve_file_fn(footer_icon) if resolve_file_fn else None
                    if loc:
                        fname = f"footer_{os.path.basename(loc)}"
                        if fname not in attached_filenames:
                            files.append(discord.File(loc, filename=fname))
                            attached_filenames.add(fname)
                        footer_icon_url = f"attachment://{fname}"
                    elif resolved_footer and (resolved_footer.startswith('http://') or resolved_footer.startswith('https://') or resolved_footer.startswith('attachment://')):
                        footer_icon_url = resolved_footer
                    else:
                        footer_icon_url = None
            embed.set_footer(text=footer_text, icon_url=footer_icon_url)

        # Thumbnail: item thumbnail_url OR fallback to webhook_avatar_url
        item_thumb = get_embed_visual(item, "thumbnail_url") or get_embed_visual(config, "thumbnail_url") or get_embed_visual(config, "webhook_avatar_url")
        if item_thumb:
            loc = resolve_file_fn(item_thumb) if resolve_file_fn else None
            if loc:
                fname = f"thumb_{os.path.basename(loc)}"
                if fname not in attached_filenames:
                    files.append(discord.File(loc, filename=fname))
                    attached_filenames.add(fname)
                embed.set_thumbnail(url=f"attachment://{fname}")
            else:
                resolved_thumb = resolve_asset_url(item_thumb)
                if resolved_thumb and (resolved_thumb.startswith('http://') or resolved_thumb.startswith('https://') or resolved_thumb.startswith('attachment://')):
                    embed.set_thumbnail(url=resolved_thumb)

        # Main image banner: item image_url
        item_image = get_embed_visual(item, "image_url") or get_embed_visual(config, "image_url")
        if item_image:
            loc = resolve_file_fn(item_image) if resolve_file_fn else None
            if loc:
                fname = f"image_{os.path.basename(loc)}"
                if fname not in attached_filenames:
                    files.append(discord.File(loc, filename=fname))
                    attached_filenames.add(fname)
                embed.set_image(url=f"attachment://{fname}")
            else:
                resolved_image = resolve_asset_url(item_image)
                if resolved_image and (resolved_image.startswith('http://') or resolved_image.startswith('https://') or resolved_image.startswith('attachment://')):
                    embed.set_image(url=resolved_image)

        clean_embed_urls(embed)
        return embed, files

    @staticmethod
    def build_event_embed(
        config: Dict[str, Any],
        item: Dict[str, Any],
        target_dt: Optional[datetime] = None,
        resolve_file_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> discord.Embed:
        embed, _ = ScheduleEmbedBuilder.build_event_embed_and_files(config, item, target_dt, resolve_file_fn)
        return embed

    @staticmethod
    def get_config_embed_and_files(
        config: Dict[str, Any],
        resolve_file_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Tuple[discord.Embed, List[discord.File]]:
        """Генерирует Embed и файлы для предпросмотра текущих настроек модуля расписания."""
        auto_pub = config.get("auto_publish", True)
        webhook_url = str(config.get("webhook_url") or "").strip()

        def mask_text(value: Any) -> str:
            text = sanitize_text(value)
            return text.replace(webhook_url, MASK) if webhook_url else text

        username = mask_text(get_embed_visual(config, "webhook_username") or str(BotStrings.SCHEDULE_DEFAULT_USERNAME))
        avatar_url = mask_text(get_embed_visual(config, "webhook_avatar_url") or "")
        channel_id = config.get("channel_id")
        ping_role_id = config.get("ping_role_id")
        color_rgb = config.get("color", "244, 102, 27")
        author_name = mask_text(get_embed_visual(config, "author_name") or "")
        footer_text = mask_text(get_embed_visual(config, "footer_text") or "")

        embed = discord.Embed(
            title=f"{ScheduleEmojis.GEAR} {BotStrings.SCHEDULE_EMBED_TITLE}",
            color=parse_color_to_int(color_rgb, 0xF4661B)
        )
        not_set_str = str(BotStrings.VENDOR_CFG_NOT_SET)
        not_set_fem_str = str(BotStrings.VENDOR_CFG_NOT_SET_FEMALE)
        default_str = str(BotStrings.VENDOR_CFG_DEFAULT)

        pub_str = str(BotStrings.SCHEDULE_AUTOPUB_ENABLED) if auto_pub else str(BotStrings.SCHEDULE_AUTOPUB_DISABLED)
        embed.add_field(
            name=str(BotStrings.SCHEDULE_AUTOPUB_FIELD),
            value=pub_str,
            inline=True
        )
        embed.add_field(
            name=f"{ScheduleEmojis.LINK} {BotStrings.VENDOR_CFG_FIELD_WEBHOOK}",
            value=f"`{MASK}`" if webhook_url else not_set_str,
            inline=False
        )
        embed.add_field(
            name=f"{ScheduleEmojis.USER} {BotStrings.VENDOR_CFG_FIELD_NAME}",
            value=f"`{username}`",
            inline=True
        )
        embed.add_field(
            name=f"{ScheduleEmojis.AVATAR} {BotStrings.VENDOR_CFG_FIELD_AVATAR}",
            value=f"`{avatar_url}`" if avatar_url else default_str,
            inline=True
        )
        embed.add_field(
            name=f"{ScheduleEmojis.COLOR} {BotStrings.SCHEDULE_CFG_FIELD_COLOR}",
            value=f"`{mask_text(color_rgb)}`",
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.SCHEDULE_CFG_FIELD_AUTHOR),
            value=f"`{author_name}`" if author_name else not_set_fem_str,
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.SCHEDULE_CFG_FIELD_FOOTER),
            value=f"`{footer_text}`" if footer_text else not_set_str,
            inline=True
        )
        embed.add_field(
            name=f"{ScheduleEmojis.CHANNEL} {BotStrings.VENDOR_CFG_FIELD_CHANNEL}",
            value=f"<#{channel_id}>" if channel_id else not_set_str,
            inline=True
        )
        embed.add_field(
            name=f"{ScheduleEmojis.ROLE} {BotStrings.VENDOR_CFG_FIELD_ROLE}",
            value=f"<@&{ping_role_id}>" if ping_role_id else not_set_fem_str,
            inline=True
        )

        schedule = config.get("schedule", [])
        schedule_info = []
        for item in schedule:
            item_id = item.get("id", "unknown")
            title = ScheduleEmbedBuilder.format_event_title(config, item)

            item_role_id = item.get("ping_role_id")
            if item_role_id:
                role_str = f"<@&{item_role_id}>"
            elif ping_role_id:
                role_str = BotStrings.SCHEDULE_PING_SHARED.format(role_id=ping_role_id)
            else:
                role_str = str(BotStrings.SCHEDULE_NO_PING)

            thumb = get_embed_visual(item, "thumbnail_url") or ""
            img = get_embed_visual(item, "image_url") or ""
            thumb_str = f"`{thumb[:25]}...`" if len(thumb) > 25 else f"`{thumb}`" if thumb else str(BotStrings.SCHEDULE_THUMB_DEFAULT)
            img_str = f"`{img[:25]}...`" if len(img) > 25 else f"`{img}`" if img else str(BotStrings.SCHEDULE_NO_BANNER)
            fpath_val = os.path.basename(item.get("_file_path", f"{item_id}.json"))
            schedule_info.append(mask_text(BotStrings.SCHEDULE_CFG_EVENT_LINE.format(
                title=title,
                item_id=item_id,
                fpath=fpath_val,
                role=role_str,
                thumb=thumb_str,
                banner=img_str,
            )))

        if schedule_info:
            embed.add_field(
                name=f"{ScheduleEmojis.CALENDAR} {BotStrings.SCHEDULE_CFG_EVENTS_FIELD}",
                value="\n".join(schedule_info),
                inline=False
            )

        files: List[discord.File] = []
        if avatar_url:
            loc = resolve_file_fn(avatar_url) if resolve_file_fn else None
            if loc:
                fname = f"config_{os.path.basename(loc)}"
                files.append(discord.File(loc, filename=fname))
                embed.set_thumbnail(url=f"attachment://{fname}")
            else:
                resolved_avatar = resolve_asset_url(avatar_url)
                if resolved_avatar and (resolved_avatar.startswith('http://') or resolved_avatar.startswith('https://') or resolved_avatar.startswith('attachment://')):
                    embed.set_thumbnail(url=resolved_avatar)

        clean_embed_urls(embed)
        return embed, files

