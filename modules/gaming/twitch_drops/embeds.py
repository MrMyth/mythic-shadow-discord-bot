# modules/gaming/twitch_drops/embeds.py
from __future__ import annotations
import os
from datetime import datetime, timezone
from urllib.parse import urlparse
from typing import Dict, Any, Optional, List, Tuple, Callable
import discord

from constants.base import TWITCH_DROPS_CAMPAIGNS_URL
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
from modules.gaming.twitch_drops.client import _parse_iso_datetime


class TwitchDropsEmbedBuilder:
    """Генератор Embed и файлов вложений для модуля Twitch Drops."""

    @staticmethod
    def build_drops_embed_and_files(
        config: Dict[str, Any],
        campaign: Dict[str, Any],
        resolve_file_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> Tuple[discord.Embed, List[discord.File]]:
        """
        Формирует Discord Embed с поддержкой официальных изображений Twitch и локальных фоллбэков из настроек.
        Возвращает кортеж (embed, files).
        """
        cfg = config
        game = campaign.get("game") or {}
        game_name = game.get("displayName") or game.get("name") or str(BotStrings.TD_GAME_FALLBACK)
        campaign_name = campaign.get("name") or str(BotStrings.TD_CAMPAIGN_FALLBACK)
        details_url = campaign.get("detailsURL") or TWITCH_DROPS_CAMPAIGNS_URL
        status = campaign.get("status") or "ACTIVE"

        box_art_url = (
            game.get("boxArtURL")
            or game.get("box_art_url")
            or campaign.get("boxArtURL")
            or campaign.get("box_art_url")
            or ""
        )
        if isinstance(box_art_url, str):
            box_art_url = box_art_url.replace("{width}", "600").replace("{height}", "800")

        game_name_encoded = game_name.replace(" ", "%20")
        game_url = f"https://www.twitch.tv/directory/category/{game_name_encoded}"

        start_dt = _parse_iso_datetime(campaign.get("startAt"))
        end_dt = _parse_iso_datetime(campaign.get("endAt"))

        now_utc = datetime.now(timezone.utc)
        start_ts = int(start_dt.timestamp()) if start_dt else int(now_utc.timestamp())
        end_ts = int(end_dt.timestamp()) if end_dt else int(now_utc.timestamp() + 86400 * 3)

        status_badge = f"🟢 **{BotStrings.TD_STATUS_ACTIVE}**" if status == "ACTIVE" else f"⏳ **{BotStrings.TD_STATUS_UPCOMING}**" if status == "UPCOMING" else f"🔴 **{BotStrings.TD_STATUS_ENDED}**"

        time_drops = campaign.get("timeBasedDrops") or []
        rewards_list_lines: List[str] = []
        preview_image_url: Optional[str] = None

        for drop in time_drops:
            if not isinstance(drop, dict):
                continue
            drop_name = drop.get("name") or str(BotStrings.TD_REWARD_FALLBACK)
            req_min = drop.get("requiredMinutesWatched", 0) or 0
            if req_min >= 60:
                h = req_min // 60
                m = req_min % 60
                time_str = str(BotStrings.TD_TIME_HOURS).format(h=h) if m == 0 else str(BotStrings.TD_TIME_HOURS_MIN).format(h=h, m=m)
            elif req_min > 0:
                time_str = str(BotStrings.TD_TIME_MIN).format(m=req_min)
            else:
                time_str = str(BotStrings.TD_TIME_SUB_OR_NONE)

            benefits = []
            for edge in (drop.get("benefitEdges") or []):
                if isinstance(edge, dict):
                    benefit = edge.get("benefit")
                    if isinstance(benefit, dict):
                        b_name = benefit.get("name")
                        if b_name:
                            benefits.append(b_name)
                        if not preview_image_url and benefit.get("imageAssetURL"):
                            preview_image_url = benefit.get("imageAssetURL")

            benefits_str = ", ".join(benefits) if benefits else drop_name
            rewards_list_lines.append(str(BotStrings.TD_REWARD_LINE).format(benefits=benefits_str, time=time_str))

        rewards_list = "\n".join(rewards_list_lines) if rewards_list_lines else str(BotStrings.TD_REWARDS_DETAILS)

        fmt_kwargs = {
            "game_name": game_name,
            "campaign_name": campaign_name,
            "details_url": details_url,
            "game_url": game_url,
            "status_badge": status_badge,
            "start_timestamp": start_ts,
            "end_timestamp": end_ts,
            "rewards_list": rewards_list,
            "box_art_url": box_art_url
        }

        title_tpl = cfg.get("title_template", str(BotStrings.TD_DEFAULT_TITLE))
        desc_tpl = cfg.get("description_template", str(BotStrings.TD_DEFAULT_DESCRIPTION))

        try:
            title = title_tpl.format(**fmt_kwargs)
        except Exception:
            title = str(BotStrings.TD_DEFAULT_TITLE).format(game_name=game_name)

        try:
            description = desc_tpl.format(**fmt_kwargs)
        except Exception:
            description = str(BotStrings.TD_DEFAULT_DESCRIPTION).format(
                campaign_name=campaign_name,
                details_url=details_url,
                game_name=game_name,
                status_badge=status_badge,
                start_timestamp=start_ts,
                end_timestamp=end_ts,
            )

        color_int = parse_color_to_int(cfg.get("embed_color", "145, 70, 255"))

        embed = discord.Embed(
            title=title,
            description=description,
            color=color_int,
            timestamp=start_dt or now_utc
        )

        files: List[discord.File] = []

        author_name_tpl = get_embed_visual(cfg, "author_name") or ""
        author_icon_setting = get_embed_visual(cfg, "author_icon_url") or ""
        if author_name_tpl or author_icon_setting:
            try:
                author_name = author_name_tpl.format(**fmt_kwargs) if author_name_tpl else "\u200b"
            except Exception:
                author_name = author_name_tpl or "\u200b"

            author_icon_url = None
            if author_icon_setting:
                resolved_author = resolve_asset_url(author_icon_setting)
                if resolved_author and (resolved_author.startswith("http://") or resolved_author.startswith("https://")):
                    author_icon_url = resolved_author
                else:
                    local_path = resolve_file_fn(author_icon_setting) if resolve_file_fn else None
                    if local_path:
                        filename = f"author_{os.path.basename(local_path)}"
                        files.append(discord.File(local_path, filename=filename))
                        author_icon_url = f"attachment://{filename}"
                    elif resolved_author and (resolved_author.startswith("http://") or resolved_author.startswith("https://") or resolved_author.startswith("attachment://")):
                        author_icon_url = resolved_author
            embed.set_author(name=author_name, icon_url=author_icon_url)

        # Кастомные поля (fields)
        fields = cfg.get("fields", [])
        if isinstance(fields, list):
            for field in fields:
                if not isinstance(field, dict):
                    continue
                fname_tpl = field.get("name", "")
                fval_tpl = field.get("value", "")
                inline = bool(field.get("inline", False))

                try:
                    fname = fname_tpl.format(**fmt_kwargs)
                except Exception:
                    fname = fname_tpl

                try:
                    fval = fval_tpl.format(**fmt_kwargs)
                except Exception:
                    fval = fval_tpl

                if fname and fval:
                    embed.add_field(name=fname, value=fval, inline=inline)

        # 1. Обложка игры (Thumbnail)
        if box_art_url and isinstance(box_art_url, str) and (box_art_url.startswith("http://") or box_art_url.startswith("https://")):
            embed.set_thumbnail(url=box_art_url)
        else:
            thumb_setting = get_embed_visual(cfg, "thumbnail_url") or ""
            if thumb_setting:
                resolved_thumb = resolve_asset_url(thumb_setting)
                if resolved_thumb and (resolved_thumb.startswith("http://") or resolved_thumb.startswith("https://")):
                    embed.set_thumbnail(url=resolved_thumb)
                else:
                    local_path = resolve_file_fn(thumb_setting) if resolve_file_fn else None
                    if local_path:
                        filename = f"thumb_{os.path.basename(local_path)}"
                        files.append(discord.File(local_path, filename=filename))
                        embed.set_thumbnail(url=f"attachment://{filename}")
                    elif resolved_thumb and (resolved_thumb.startswith("http://") or resolved_thumb.startswith("https://") or resolved_thumb.startswith("attachment://")):
                        embed.set_thumbnail(url=resolved_thumb)

        # 2. Превью награды (Image)
        if preview_image_url and isinstance(preview_image_url, str) and (preview_image_url.startswith("http://") or preview_image_url.startswith("https://")):
            embed.set_image(url=preview_image_url)
        else:
            image_setting = get_embed_visual(cfg, "image_url") or ""
            if image_setting:
                resolved_image = resolve_asset_url(image_setting)
                if resolved_image and (resolved_image.startswith("http://") or resolved_image.startswith("https://")):
                    embed.set_image(url=resolved_image)
                else:
                    local_path = resolve_file_fn(image_setting) if resolve_file_fn else None
                    if local_path:
                        filename = f"image_{os.path.basename(local_path)}"
                        files.append(discord.File(local_path, filename=filename))
                        embed.set_image(url=f"attachment://{filename}")
                    elif resolved_image and (resolved_image.startswith("http://") or resolved_image.startswith("https://") or resolved_image.startswith("attachment://")):
                        embed.set_image(url=resolved_image)

        # Подвал (Footer)
        footer_text_tpl = get_embed_visual(cfg, "footer_text") or "Twitch Drops • {game_name}"
        try:
            footer_text = footer_text_tpl.format(**fmt_kwargs)
        except Exception:
            footer_text = f"Twitch Drops • {game_name}"

        footer_icon_setting = get_embed_visual(cfg, "footer_icon_url") or ""
        footer_icon_url = None
        if footer_icon_setting:
            resolved_footer = resolve_asset_url(footer_icon_setting)
            if resolved_footer and (resolved_footer.startswith("http://") or resolved_footer.startswith("https://")):
                footer_icon_url = resolved_footer
            else:
                local_path = resolve_file_fn(footer_icon_setting) if resolve_file_fn else None
                if local_path:
                    filename = f"footer_{os.path.basename(local_path)}"
                    files.append(discord.File(local_path, filename=filename))
                    footer_icon_url = f"attachment://{filename}"
                elif resolved_footer and (resolved_footer.startswith("http://") or resolved_footer.startswith("https://") or resolved_footer.startswith("attachment://")):
                    footer_icon_url = resolved_footer

        embed.set_footer(text=footer_text, icon_url=footer_icon_url)

        return embed, files

    @staticmethod
    def get_config_embed(
        config: Dict[str, Any],
        webhook_url: Optional[str] = None,
        channel_id: Optional[int] = None,
        ping_role_id: Optional[int] = None,
        interval: int = 3600,
        games: Optional[List[str]] = None,
        channels: Optional[List[str]] = None
    ) -> discord.Embed:
        """Генерирует Embed с текущими настройками модуля и указанием их источника."""
        cfg = config
        username = get_embed_visual(cfg, "webhook_username") or "Twitch Drops"
        avatar_url = get_embed_visual(cfg, "webhook_avatar_url") or ""
        embed_color = cfg.get("embed_color", "145, 70, 255")
        auto_pub = bool(cfg.get("auto_publish", True))
        notif_text = cfg.get("notification_text", str(BotStrings.TD_DEFAULT_NOTIFICATION))
        thumb_fallback = get_embed_visual(cfg, "thumbnail_url") or ""
        image_fallback = get_embed_visual(cfg, "image_url") or ""

        games = games or []
        channels = channels or []

        if cfg.get("webhook_url"):
            wh_source = str(BotStrings.TD_CFG_WH_JSON)
        else:
            wh_source = str(BotStrings.TD_CFG_WH_AUTO)
        ch_source = str(BotStrings.TD_CFG_JSON) if cfg.get("channel_id") else ""
        role_source = str(BotStrings.TD_CFG_JSON) if cfg.get("ping_role_id") else ""
        not_set = str(BotStrings.TD_CFG_NOT_SET)

        embed = discord.Embed(
            title=str(BotStrings.TD_CFG_TITLE),
            description=str(BotStrings.TD_CFG_DESC),
            color=parse_color_to_int(embed_color)
        )

        webhook_display = not_set
        if webhook_url:
            try:
                host = urlparse(webhook_url).hostname
            except (TypeError, ValueError):
                host = None
            # В embed никогда не попадает token/path пользовательского webhook.
            webhook_display = f"`{host}`" if host else "`***`"

        embed.add_field(
            name=str(BotStrings.TD_CFG_WEBHOOK_URL).format(source=wh_source),
            value=webhook_display,
            inline=False
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_WEBHOOK_NAME),
            value=f"`{username}`",
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_WEBHOOK_AVATAR),
            value=f"`{avatar_url}`" if avatar_url else str(BotStrings.TD_CFG_DEFAULT),
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_CHANNEL).format(source=ch_source),
            value=f"<#{channel_id}>" if channel_id else not_set,
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_PING_ROLE).format(source=role_source),
            value=f"<@&{ping_role_id}>" if ping_role_id else not_set,
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_AUTO_PUBLISH),
            value=str(BotStrings.TD_CFG_ON) if auto_pub else str(BotStrings.TD_CFG_OFF),
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_INTERVAL),
            value=str(BotStrings.TD_CFG_INTERVAL_VAL).format(interval=interval, minutes=interval // 60),
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_NOTIF_TEXT),
            value=f"`{notif_text}`",
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_EMBED_COLOR),
            value=f"`{embed_color}`",
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_THUMB),
            value=f"`{thumb_fallback}`" if thumb_fallback else not_set,
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_IMAGE),
            value=f"`{image_fallback}`" if image_fallback else not_set,
            inline=True
        )
        embed.add_field(
            name=str(BotStrings.TD_CFG_GAMES),
            value=", ".join(f"`{g}`" for g in games) if games else str(BotStrings.TD_CFG_ALL_GAMES),
            inline=False
        )
        if channels:
            embed.add_field(
                name=str(BotStrings.TD_CFG_CHANNELS),
                value=", ".join(f"`{c}`" for c in channels),
                inline=False
            )

        return embed
