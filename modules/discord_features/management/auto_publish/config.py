# modules/discord_features/management/auto_publish/config.py
from __future__ import annotations
import asyncio
import json
import os
from typing import Dict, Any

from log_system.logger_helper import send_to_any_log
from constants.emojis import Emojis, LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.cache_utils import _atomic_write


def load_config(config_file: str) -> Dict[str, Any]:
    """Загружает конфигурацию из JSON или инициализирует дефолтную."""
    default_config = {
        "enabled": True,
        "mode": "all_news_channels",  # "all_news_channels" или "whitelisted_channels"
        "channel_ids": [],
        "ignored_channel_ids": [],
        "publish_user_messages": True,
        "publish_bot_messages": False,
        "publish_webhook_messages": True,
        "ignore_command_prefixes": ["!", "/", ".", "$", "%", "?"],
        "delay_seconds": 2,
        "max_published_per_channel_per_hour": 10,
        "log_publications": True,
        "add_reaction": True,
        "reaction_emoji": Emojis.AUTO_PUBLISH_REACTION,
        "discord_log": True,
        "embed_color": "88, 101, 242"
    }

    if os.path.exists(config_file):
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    default_config.update(loaded)
        except Exception as e:
            safe_create_task(
                send_to_any_log(
                    "error",
                    BotStrings.AUTOPUB_CONFIG_LOAD_ERROR.format(file=config_file, error=e),
                    emoji=LogEmojis.ERROR
                )
            )

    if not os.path.exists(config_file):
        save_config(config_file, default_config)
    return default_config


async def load_config_async(config_file: str) -> Dict[str, Any]:
    """Асинхронная загрузка конфигурации (I/O в executor)."""
    return await asyncio.to_thread(load_config, config_file)


def save_config(config_file: str, module_config: Dict[str, Any]):
    """Сохраняет конфигурацию в JSON."""
    try:
        _atomic_write(config_file, module_config)
    except Exception as e:
        safe_create_task(
            send_to_any_log(
                "error",
                BotStrings.AUTOPUB_CONFIG_SAVE_ERROR.format(error=e),
                emoji=LogEmojis.ERROR
            )
        )
        raise


async def save_config_async(config_file: str, module_config: Dict[str, Any]) -> None:
    """Асинхронное сохранение конфигурации (I/O в executor)."""
    await asyncio.to_thread(save_config, config_file, module_config)
