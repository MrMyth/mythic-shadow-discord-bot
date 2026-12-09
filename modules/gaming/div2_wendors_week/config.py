# modules/gaming/div2_wendors_week/config.py
from __future__ import annotations
import asyncio
import json
import os
from typing import Optional, Dict, Any

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.cache_utils import _atomic_write

DEFAULT_PAGE_URL = ""


class VendorsWeekConfigManager:
    """
    JSON-конфиг еженедельного сброса торговцев Division 2.
    Набор полей совпадает с прежним division_reset.json.
    """

    def __init__(self, config_file: Optional[str] = None):
        self.config_file = config_file or Files.DIV2_WENDORS_WEEK_CONFIG_FILE
        self.module_config: Dict[str, Any] = self._load_module_config()

    def get_default_config(self) -> dict:
        return {
            "name": str(BotStrings.DIV2_WW_DEFAULT_NAME),
            "webhook_url": "",
            "webhook_username": str(BotStrings.DIV2_WW_WEBHOOK_USERNAME),
            "webhook_avatar_url": "assets/images/bot-image/Div2Maskot1.jpg",
            "auto_publish": True,
            "url": DEFAULT_PAGE_URL,
            "check_interval": 1800,
            "channel_id": None,
            "role_id": None,
            "color": "255, 69, 0",
            "emoji": "📊",
            "author_name": str(BotStrings.DIV2_WW_WEBHOOK_USERNAME),
            "author_icon_url": "assets/images/bot-image/Div2Maskot1.jpg",
            "thumbnail_url": "assets/images/bot-image/Div2Maskot1.jpg",
            "image_url": "assets/images/bot-image/torg.jpg",
            "footer_text": str(BotStrings.DIV2_WW_WEBHOOK_USERNAME),
            "footer_icon_url": "assets/images/bot-image/Div2Maskot1.jpg",
            "use_base_info_field": False,
            "webhook_id": "",
        }

    def _persist_config(self, data: dict) -> None:
        try:
            persist = dict(data)
            _atomic_write(self.config_file, persist)
        except Exception as e:
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.DIV2_WW_LOAD_CONFIG_ERROR.format(filename=os.path.basename(self.config_file), error=e),
                emoji=LogEmojis.ERROR,
            ))
            raise

    def _load_module_config(self) -> dict:
        default_config = self.get_default_config()
        file_exists = os.path.exists(self.config_file)

        if file_exists:
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        default_config.update(data)
            except Exception as e:
                safe_create_task(send_to_any_log(
                    "error",
                    BotStrings.DIV2_WW_LOAD_CONFIG_ERROR.format(filename=os.path.basename(self.config_file), error=e),
                    emoji=LogEmojis.ERROR,
                ))

        if not default_config.get("url"):
            default_config["url"] = DEFAULT_PAGE_URL
            # Пустой URL — штатная, но важная ситуация: без неё монитор не сможет
            # получить дату. Пишем warning через BotStrings (без хардкода текста).
            safe_create_task(send_to_any_log(
                "warning",
                BotStrings.DIV2_WW_FETCH_ERROR.format(url="url", error=str(BotStrings.VALUE_NOT_SET)),
                emoji=LogEmojis.WARNING,
            ))
        if not file_exists:
            self._persist_config(default_config)

        return default_config

    def reload_config(self) -> dict:
        self.module_config = self._load_module_config()
        return self.module_config

    # --- Асинхронные обёртки: file I/O в executor ---
    async def reload_config_async(self) -> dict:
        return await asyncio.to_thread(self.reload_config)

    async def save_module_config_async(self) -> None:
        await asyncio.to_thread(self.save_module_config)

    def save_module_config(self):
        try:
            self._persist_config(self.module_config)
        except Exception as e:
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.DIV2_WW_LOAD_CONFIG_ERROR.format(filename=os.path.basename(self.config_file), error=e),
                emoji=LogEmojis.ERROR,
            ))
            raise

    def get_webhook_url(self) -> Optional[str]:
        url = self.module_config.get("webhook_url")
        if url and isinstance(url, str) and url.strip():
            return url.strip()
        return None

    def get_page_url(self) -> str:
        url = self.module_config.get("url") or DEFAULT_PAGE_URL
        return str(url).strip() if url else DEFAULT_PAGE_URL

    def get_check_interval(self) -> int:
        interval = self.module_config.get("check_interval")
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            return 1800
        if interval <= 0:
            return 1800
        return interval

    def get_target_channel_id(self) -> Optional[int]:
        ch_id = self.module_config.get("channel_id")
        if ch_id:
            try:
                return int(ch_id)
            except (TypeError, ValueError):
                return None
        return None

    def get_ping_role_id(self) -> Optional[int]:
        role_id = self.module_config.get("role_id")
        if role_id:
            try:
                return int(role_id)
            except (TypeError, ValueError):
                return None
        return None

    async def ensure_webhook(self, bot, recreate: bool = False) -> Optional[str]:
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
                recreate=recreate,
            )
            if wh_url:
                self.module_config["webhook_url"] = wh_url
            return wh_url
        except Exception as e:
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.DIV2_WW_WEBHOOK_ENSURE_ERROR.format(error=e),
                emoji=LogEmojis.ERROR,
            ))
            return self.get_webhook_url()
