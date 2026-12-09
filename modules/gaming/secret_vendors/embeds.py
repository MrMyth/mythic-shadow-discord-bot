# modules/gaming/secret_vendors/embeds.py
from __future__ import annotations
import os
from typing import Dict, Any, List, Tuple, Optional

import discord

from constants.emojis import VendorEmojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
from modules.gaming.secret_vendors.rotation import RU_DAYS
from modules.gaming.secret_vendors.config import resolve_local_file, VendorsConfigManager


class VendorsEmbedBuilder:
    """
    Построитель Discord Embed сообщений и файловых вложений для секретных торговцев.
    """

    def __init__(self, config_manager: Optional[VendorsConfigManager] = None):
        self.config_manager = config_manager

    def build_vendors_embed_and_files(
        self,
        info: Dict[str, Any],
        cfg: Optional[dict] = None
    ) -> Tuple[discord.Embed, List[discord.File]]:
        """
        Формирует discord.Embed и подготавливает локальные файлы discord.File 
        на основе загруженного JSON-конфига и текущего состояния торговцев.
        """
        if cfg is None:
            if self.config_manager:
                # Уже загруженный конфиг вместо перечитывания файла с диска
                cfg = self.config_manager.module_config
            else:
                cfg = {}

        config_file = self.config_manager.config_file if self.config_manager else None

        is_open = info["is_open"]
        next_dt = info["next_event_dt"]
        next_day_ru = RU_DAYS.get(next_dt.weekday(), "") if next_dt else ""
        next_time_str = next_dt.strftime("%H:%M") if next_dt else ""
        catalog_url = cfg.get("catalog_url") or ""
        guide_url = cfg.get("guide_url") or ""

        default_open_status = BotStrings.VENDOR_OPEN_STATUS_DEFAULT.format(emoji=VendorEmojis.OPEN)
        default_close_status = BotStrings.VENDOR_CLOSE_STATUS_DEFAULT.format(emoji=VendorEmojis.CLOSED)
        default_open_title = BotStrings.VENDOR_OPEN_TITLE_DEFAULT.format(emoji=VendorEmojis.OPEN)
        default_close_title = BotStrings.VENDOR_CLOSE_TITLE_DEFAULT.format(emoji=VendorEmojis.CLOSED)

        if is_open:
            status_template = cfg.get("open_status_template", default_open_status)
            title_template = cfg.get("open_title", default_open_title)
            color_val = cfg.get("open_color", "46, 204, 113")
        else:
            status_template = cfg.get("close_status_template", default_close_status)
            title_template = cfg.get("close_title", default_close_title)
            color_val = cfg.get("close_color", "231, 76, 60")

        # Обработка цвета
        default_color = 0x2ECC71 if is_open else 0xE74C3C
        color = parse_color_to_int(color_val, default=default_color)

        fmt_kwargs = {
            "catalog_url": catalog_url,
            "guide_url": guide_url,
            "next_day_ru": next_day_ru,
            "next_time_str": next_time_str,
            "formatted_remaining": info.get("formatted_remaining", ""),
            "status": info.get("status", ""),
            "emoji_open": VendorEmojis.OPEN,
            "emoji_closed": VendorEmojis.CLOSED,
            "emoji_location": VendorEmojis.LOCATION,
            "emoji_link": VendorEmojis.LINK,
            "emoji_status": VendorEmojis.STATUS,
            "emoji_time": VendorEmojis.TIME_REMAINING,
            "emoji_assortment": VendorEmojis.ASSORTMENT,
            "emoji_schedule": VendorEmojis.SCHEDULE,
            "emoji_bullet": VendorEmojis.BULLET,
            "emoji_success": VendorEmojis.SUCCESS,
            "emoji_error": VendorEmojis.ERROR,
        }

        try:
            status_text = status_template.format(**fmt_kwargs)
        except Exception:
            status_text = f"**{BotStrings.VENDOR_STATUS_OPEN if is_open else BotStrings.VENDOR_STATUS_CLOSED}**"

        fmt_kwargs["status_text"] = status_text

        try:
            title = title_template.format(**fmt_kwargs)
        except Exception:
            title = str(BotStrings.VENDOR_DEFAULT_NAME)

        description_template = cfg.get("description_template", "")
        try:
            description = description_template.format(**fmt_kwargs)
        except Exception:
            description = description_template

        embed = discord.Embed(
            title=title,
            description=description,
            color=color,
            timestamp=info.get("now_dt_msk")
        )

        files: List[discord.File] = []
        # Дедуп: один и тот же файл (author/thumbnail/footer) раньше прикладывался
        # до трёх раз с разными именами — теперь один File на путь.
        attached_files: Dict[str, str] = {}

        def _attach(local_path: str, prefix: str) -> str:
            if local_path not in attached_files:
                filename = f"{prefix}_{os.path.basename(local_path)}"
                files.append(discord.File(local_path, filename=filename))
                attached_files[local_path] = filename
            return attached_files[local_path]

        author_name = get_embed_visual(cfg, "author_name") or ""
        author_icon_setting = get_embed_visual(cfg, "author_icon_url") or ""
        if author_name or author_icon_setting:
            author_icon_url = None
            if author_icon_setting:
                resolved_author = resolve_asset_url(author_icon_setting)
                if resolved_author and (resolved_author.startswith("http://") or resolved_author.startswith("https://")):
                    author_icon_url = resolved_author
                else:
                    local_path = resolve_local_file(author_icon_setting, config_file)
                    if local_path:
                        author_icon_url = f"attachment://{_attach(local_path, 'author')}"
                    elif resolved_author and (resolved_author.startswith("http://") or resolved_author.startswith("https://") or resolved_author.startswith("attachment://")):
                        author_icon_url = resolved_author
            embed.set_author(name=author_name or "\u200b", icon_url=author_icon_url)

        # Кастомные поля (fields) из JSON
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

        image_setting = get_embed_visual(cfg, "image_url") or ""
        if image_setting:
            resolved_img = resolve_asset_url(image_setting)
            if resolved_img and (resolved_img.startswith("http://") or resolved_img.startswith("https://")):
                embed.set_image(url=resolved_img)
            else:
                local_path = resolve_local_file(image_setting, config_file)
                if local_path:
                    filename = os.path.basename(local_path)
                    files.append(discord.File(local_path, filename=filename))
                    embed.set_image(url=f"attachment://{filename}")
                elif resolved_img and (resolved_img.startswith("http://") or resolved_img.startswith("https://") or resolved_img.startswith("attachment://")):
                    embed.set_image(url=resolved_img)

        thumb_setting = get_embed_visual(cfg, "thumbnail_url") or ""
        if thumb_setting:
            resolved_thumb = resolve_asset_url(thumb_setting)
            if resolved_thumb and (resolved_thumb.startswith("http://") or resolved_thumb.startswith("https://")):
                embed.set_thumbnail(url=resolved_thumb)
            else:
                local_path = resolve_local_file(thumb_setting, config_file)
                if local_path:
                    embed.set_thumbnail(url=f"attachment://{_attach(local_path, 'thumb')}")
                elif resolved_thumb and (resolved_thumb.startswith("http://") or resolved_thumb.startswith("https://") or resolved_thumb.startswith("attachment://")):
                    embed.set_thumbnail(url=resolved_thumb)

        # Подвал (footer)
        footer_text_tpl = get_embed_visual(cfg, "footer_text") or str(BotStrings.VENDOR_FOOTER_TEXT)
        try:
            footer_text = footer_text_tpl.format(**fmt_kwargs)
        except Exception:
            footer_text = footer_text_tpl

        footer_icon_setting = get_embed_visual(cfg, "footer_icon_url") or ""
        if footer_icon_setting:
            resolved_footer = resolve_asset_url(footer_icon_setting)
            if resolved_footer and (resolved_footer.startswith("http://") or resolved_footer.startswith("https://")):
                embed.set_footer(text=footer_text, icon_url=resolved_footer)
            else:
                local_path = resolve_local_file(footer_icon_setting, config_file)
                if local_path:
                    embed.set_footer(text=footer_text, icon_url=f"attachment://{_attach(local_path, 'footer')}")
                elif resolved_footer and (resolved_footer.startswith("http://") or resolved_footer.startswith("https://") or resolved_footer.startswith("attachment://")):
                    embed.set_footer(text=footer_text, icon_url=resolved_footer)
                else:
                    embed.set_footer(text=footer_text)
        else:
            embed.set_footer(text=footer_text)

        return embed, files
