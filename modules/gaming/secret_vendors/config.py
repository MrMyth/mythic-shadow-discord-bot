# modules/gaming/secret_vendors/config.py
from __future__ import annotations
import asyncio
import json
import os
from typing import Optional, Dict, Any

import discord

from settings.data_files import Files
from modules_utils.core.media_paths import resolve_local_media_file
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_utils import resolve_asset_url
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, VendorEmojis
from constants.strings import BotStrings
from modules_utils.core.cache_utils import load_json_cache, save_json_cache_async, _atomic_write


def resolve_local_file(path_or_url: str, config_file: Optional[str] = None) -> Optional[str]:
    return resolve_local_media_file(path_or_url, config_file=config_file)


class VendorsConfigManager:
    """
    Менеджер конфигурации и кэша для модуля секретных торговцев.
    """

    def __init__(self, config_file: Optional[str] = None, cache_file: Optional[str] = None):
        self.config_file = config_file or Files.SECRET_VENDORS_CONFIG_FILE
        self.cache_file = cache_file or Files.SECRET_VENDORS_CACHE_FILE
        self.cache: Dict[str, Any] = self._load_cache()
        self.module_config: Dict[str, Any] = self._load_module_config()

    def _load_cache(self) -> dict:
        return load_json_cache(self.cache_file)

    async def save_cache(self):
        try:
            await save_json_cache_async(self.cache_file, self.cache)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_MSG.format(e=e), emoji=LogEmojis.ERROR)
            raise

    def get_default_config(self) -> dict:
        game_icon = "assets/images/bot-image/thedivision2-icon.png"
        preview_img = "assets/images/bot-image/torg.jpg"
        return {
            "webhook_url": "",
            "webhook_username": str(BotStrings.VENDOR_DEFAULT_NAME),
            "webhook_avatar_url": game_icon,
            "channel_id": None,
            "ping_role_id": None,
            "catalog_url": "",
            "guide_url": "",
            "author_name": "The Division 2",
            "author_icon_url": game_icon,
            "content_template": "{role_ping}",
            "open_title": BotStrings.VENDOR_OPEN_TITLE_DEFAULT.format(emoji=VendorEmojis.OPEN),
            "close_title": BotStrings.VENDOR_CLOSE_TITLE_DEFAULT.format(emoji=VendorEmojis.CLOSED),
            "open_color": "46, 204, 113",
            "close_color": "231, 76, 60",
            "description_template": str(BotStrings.VENDOR_DESC_TEMPLATE),
            "open_status_template": BotStrings.VENDOR_OPEN_STATUS_DEFAULT.format(emoji=VendorEmojis.OPEN),
            "close_status_template": BotStrings.VENDOR_CLOSE_STATUS_DEFAULT.format(emoji=VendorEmojis.CLOSED),
            "fields": [
                {
                    "name": BotStrings.VENDOR_FIELD_STATUS_NAME.format(emoji=VendorEmojis.STATUS),
                    "value": BotStrings.VENDOR_FIELD_STATUS_VALUE.format(emoji=VendorEmojis.TIME_REMAINING, status_text="{status_text}", formatted_remaining="{formatted_remaining}"),
                    "inline": False
                },
                {
                    "name": BotStrings.VENDOR_FIELD_ASSORTMENT_NAME.format(emoji=VendorEmojis.ASSORTMENT),
                    "value": str(BotStrings.VENDOR_FIELD_ASSORTMENT_VALUE).replace("{emoji}", VendorEmojis.BULLET),
                    "inline": False
                },
                {
                    "name": BotStrings.VENDOR_FIELD_SCHEDULE_NAME.format(emoji=VendorEmojis.SCHEDULE),
                    "value": str(BotStrings.VENDOR_FIELD_SCHEDULE_VALUE).replace("{emoji}", VendorEmojis.BULLET),
                    "inline": False
                }
            ],
            "image_url": preview_img,
            "thumbnail_url": game_icon,
            "footer_text": str(BotStrings.VENDOR_FOOTER_TEXT),
            "footer_icon_url": game_icon
        }

    def _load_module_config(self) -> dict:
        default_config = self.get_default_config()

        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        default_config.update(data)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_MSG_BCE2.format(self_config_file=self.config_file, e=e), emoji=LogEmojis.ERROR))

        return default_config

    def reload_config(self) -> dict:
        """Перезагружает конфигурацию из JSON файла."""
        self.module_config = self._load_module_config()
        return self.module_config

    def save_module_config(self):
        """Сохраняет текущую конфигурацию модуля в JSON файл."""
        try:
            _atomic_write(self.config_file, self.module_config)
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_MSG_77CB2.format(self_config_file=self.config_file, e=e), emoji=LogEmojis.ERROR))
            raise

    # --- Асинхронные обёртки: file I/O в executor ---
    async def load_module_config_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self._load_module_config)

    async def reload_config_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self.reload_config)

    async def save_module_config_async(self) -> None:
        await asyncio.to_thread(self.save_module_config)

    def get_webhook_url(self) -> Optional[str]:
        url = self.module_config.get("webhook_url")
        if url and isinstance(url, str) and url.strip():
            return url.strip()
        return None

    def get_target_channel_id(self) -> Optional[int]:
        ch_id = self.module_config.get("channel_id")
        if ch_id:
            try:
                return int(ch_id)
            except (TypeError, ValueError):
                return None
        return None

    def get_ping_role_id(self) -> Optional[int]:
        role_id = self.module_config.get("ping_role_id")
        if role_id:
            try:
                return int(role_id)
            except (TypeError, ValueError):
                return None
        return None

    async def ensure_webhook(self, bot, recreate: bool = False) -> Optional[str]:
        """Автоматически создает или получает вебхук в целевом канале Discord."""
        channel_id = self.get_target_channel_id()
        if not channel_id or not bot or not bot.is_ready():
            return self.get_webhook_url()
        try:
            from modules_utils.discord.webhook_manager import WebhookManager
            self.module_config["channel_id"] = channel_id
            wh_url = await WebhookManager.ensure_config_webhook(
                bot=bot,
                config=self.module_config,
                file_path=self.config_file,
                recreate=recreate
            )
            if wh_url:
                self.module_config["webhook_url"] = wh_url
            return wh_url
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_SECRET_VENDORS.format(e=e), emoji=LogEmojis.ERROR))
            return self.get_webhook_url()

    def get_config_embed(self) -> discord.Embed:
        """Генерирует Embed с текущей конфигурацией вебхука и настроек торговцев."""
        webhook_url = self.module_config.get("webhook_url", "")
        username = self.module_config.get("webhook_username", str(BotStrings.VENDOR_DEFAULT_NAME))
        avatar_url = self.module_config.get("webhook_avatar_url", "")
        channel_id = self.module_config.get("channel_id")
        ping_role_id = self.module_config.get("ping_role_id")
        open_color = self.module_config.get("open_color", "46, 204, 113")
        close_color = self.module_config.get("close_color", "231, 76, 60")

        embed = discord.Embed(
            title=f"{VendorEmojis.GEAR} {BotStrings.VENDOR_EMBED_TITLE}",
            color=discord.Color.blue()
        )
        not_set_str = str(BotStrings.VENDOR_CFG_NOT_SET)
        not_set_female_str = str(BotStrings.VENDOR_CFG_NOT_SET_FEMALE)
        default_str = str(BotStrings.VENDOR_CFG_DEFAULT)

        embed.add_field(
            name=f"{VendorEmojis.LINK} {BotStrings.VENDOR_CFG_FIELD_WEBHOOK}",
            value="`***`" if webhook_url else not_set_str,
            inline=False
        )
        embed.add_field(
            name=f"{VendorEmojis.USER} {BotStrings.VENDOR_CFG_FIELD_NAME}",
            value=f"`{username}`",
            inline=True
        )
        embed.add_field(
            name=f"{VendorEmojis.AVATAR} {BotStrings.VENDOR_CFG_FIELD_AVATAR}",
            value=f"`{avatar_url}`" if avatar_url else default_str,
            inline=True
        )
        embed.add_field(
            name=f"{VendorEmojis.CHANNEL} {BotStrings.VENDOR_CFG_FIELD_CHANNEL}",
            value=f"<#{channel_id}>" if channel_id else not_set_str,
            inline=True
        )
        embed.add_field(
            name=f"{VendorEmojis.ROLE} {BotStrings.VENDOR_CFG_FIELD_ROLE}",
            value=f"<@&{ping_role_id}>" if ping_role_id else not_set_female_str,
            inline=True
        )
        embed.add_field(
            name=f"{VendorEmojis.OPEN} {BotStrings.VENDOR_CFG_FIELD_OPEN_COLOR}",
            value=f"`{open_color}`",
            inline=True
        )
        embed.add_field(
            name=f"{VendorEmojis.CLOSED} {BotStrings.VENDOR_CFG_FIELD_CLOSE_COLOR}",
            value=f"`{close_color}`",
            inline=True
        )

        resolved_avatar = resolve_asset_url(avatar_url) if avatar_url else None
        if resolved_avatar and (resolved_avatar.startswith('http://') or resolved_avatar.startswith('https://') or resolved_avatar.startswith('attachment://')):
            embed.set_thumbnail(url=resolved_avatar)

        return embed
