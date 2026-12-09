# modules/gaming/twitch_drops/config.py
from __future__ import annotations
import asyncio
import copy
import json
import os
from typing import Dict, Any, Optional, List

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.cache_utils import load_json_cache, save_json_cache_async
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.media_paths import resolve_local_media_file
from settings.data_files import Files
from modules_utils.core.suppressed_log import log_suppressed_exception


class TwitchDropsConfigManager:
    """Менеджер конфигурации и кэша для модуля Twitch Drops."""

    def __init__(
        self,
        config_file: Optional[str] = None,
        cache_file: Optional[str] = None
    ):
        self.config_file = config_file or Files.TWITCH_DROPS_CONFIG_FILE
        self.cache_file = cache_file or Files.TWITCH_DROPS_CACHE_FILE
        self.config: Dict[str, Any] = {}
        self.cache: Dict[str, Any] = {
            "notified_campaign_ids": [],
            "active_campaigns": {}
        }

    def get_default_config(self) -> Dict[str, Any]:
        """Дефолтные параметры модуля (хранятся в JSON)."""
        return {
            "webhook_url": "",
            "webhook_username": "Twitch Drops",
            "webhook_avatar_url": "assets/images/bot-image/twitch.png",
            "channel_id": None,
            "ping_role_id": None,
            "auto_publish": True,
            "check_interval": 3600,
            "embed_color": "145, 70, 255",
            "monitored_games": [],
            "monitored_channels": [],
            "notification_text": str(BotStrings.TD_DEFAULT_NOTIFICATION),
            "content_template": "{role_ping} {notification_text}",
            "title_template": str(BotStrings.TD_DEFAULT_TITLE),
            "description_template": str(BotStrings.TD_DEFAULT_DESCRIPTION),
            "fields": [
                {
                    "name": str(BotStrings.TD_DEFAULT_FIELD_REWARDS),
                    "value": "{rewards_list}",
                    "inline": False
                },
                {
                    "name": str(BotStrings.TD_DEFAULT_FIELD_LINKS),
                    "value": str(BotStrings.TD_DEFAULT_FIELD_LINKS_VALUE),
                    "inline": False
                }
            ],
            "author_name": "Twitch Drops",
            "author_icon_url": "assets/images/bot-image/twitch.png",
            "thumbnail_url": "assets/images/bot-image/twitch.png",
            "image_url": "assets/images/bot-image/fallback-image.jpg",
            "footer_text": "Twitch Drops • {game_name}",
            "footer_icon_url": "assets/images/bot-image/twitch.png",
            "seed_existing_on_first_run": True
        }

    def load_cache(self) -> Dict[str, Any]:
        """Загружает кэш проверенных кампаний."""
        data = load_json_cache(self.cache_file)
        if not isinstance(data, dict):
            data = {}
        if "notified_campaign_ids" not in data:
            data["notified_campaign_ids"] = []
        if "active_campaigns" not in data:
            data["active_campaigns"] = {}
        self.cache = data
        return self.cache

    async def save_cache_async(self) -> bool:
        """Атомарно сохраняет кэш и сообщает вызывающему коду об ошибке."""
        try:
            result = await save_json_cache_async(self.cache_file, self.cache)
            return result is not False
        except Exception as e:
            await send_to_any_log("error", BotStrings.TWITCH_DROPS_CACHE_SAVE_ERROR.format(error=e), emoji=LogEmojis.ERROR)
            return False

    def load_module_config(self) -> Dict[str, Any]:
        """Загружает конфигурацию модуля из JSON файла."""
        default_config = self.get_default_config()

        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        default_config.update(data)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.TWITCH_DROPS_CONFIG_LOAD_ERROR.format(file=self.config_file, error=e), emoji=LogEmojis.ERROR))

        self.config = default_config
        return self.config

    # --- Асинхронные обёртки: file I/O в executor ---
    async def load_module_config_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self.load_module_config)

    async def reload_config_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self.reload_config)

    async def save_module_config_async(self) -> bool:
        try:
            result = await save_json_cache_async(self.config_file, self.config)
            return result is not False
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.TWITCH_DROPS_CONFIG_SAVE_ERROR.format(file=self.config_file, error=e),
                emoji=LogEmojis.ERROR,
            )
            return False

    def reload_config(self) -> Dict[str, Any]:
        """Перезагружает конфигурацию из JSON файла."""
        return self.load_module_config()

    def resolve_file(self, path_or_url: Optional[str]) -> Optional[str]:
        return resolve_local_media_file(path_or_url, config_file=self.config_file)

    async def ensure_webhook(self, bot: Any, recreate: bool = False) -> Optional[str]:
        """Автоматически создает или проверяет вебхук в целевом канале Discord."""
        channel_id = self.get_target_channel_id()
        if not channel_id or not bot or not bot.is_ready():
            return self.get_webhook_url()
        previous_config = copy.deepcopy(self.config)
        try:
            from modules_utils.discord.webhook_manager import WebhookManager
            self.config["channel_id"] = channel_id
            wh_url = await WebhookManager.ensure_config_webhook(
                bot=bot,
                config=self.config,
                file_path=None,
                recreate=recreate
            )
            if wh_url:
                self.config["webhook_url"] = wh_url
                if not await self.save_module_config_async():
                    self.config.clear()
                    self.config.update(previous_config)
                    return None
            return wh_url
        except Exception as e:
            self.config.clear()
            self.config.update(previous_config)
            safe_create_task(send_to_any_log("error", BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS.format(e=e), emoji=LogEmojis.ERROR))
            return self.get_webhook_url()

    def get_webhook_url(self) -> Optional[str]:
        val = self.config.get("webhook_url")
        if val and isinstance(val, str) and val.strip():
            return val.strip()
        return None

    def get_target_channel_id(self) -> Optional[int]:
        val = self.config.get("channel_id")
        if val:
            try:
                return int(val)
            except (ValueError, TypeError) as _exc:
                log_suppressed_exception(_exc, "modules/gaming/twitch_drops/config.py:get_target_channel_id")
        return None

    def get_ping_role_id(self) -> Optional[int]:
        val = self.config.get("ping_role_id")
        if val:
            try:
                return int(val)
            except (ValueError, TypeError) as _exc:
                log_suppressed_exception(_exc, "modules/gaming/twitch_drops/config.py:get_ping_role_id")
        return None

    def get_check_interval(self) -> int:
        val = self.config.get("check_interval")
        try:
            ival = int(val)
        except (ValueError, TypeError):
            return 3600
        if ival <= 0:
            return 3600
        return max(60, ival)

    def get_monitored_games(self) -> List[str]:
        games = self.config.get("monitored_games", [])
        if isinstance(games, list):
            return [str(g).strip() for g in games if str(g).strip()]
        return []

    def get_monitored_channels(self) -> List[str]:
        channels = self.config.get("monitored_channels", [])
        if isinstance(channels, list):
            return [str(c).strip() for c in channels if str(c).strip()]
        return []
