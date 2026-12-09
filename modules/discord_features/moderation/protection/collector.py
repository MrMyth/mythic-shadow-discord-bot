# modules/discord_features/moderation/protection/collector.py
from __future__ import annotations
import asyncio
from typing import Any
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config
from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules_utils.core.suppressed_log import log_suppressed_exception


async def _channel_resolves(bot: Any, channel_id: int) -> bool:
    """Conservative: канал добавляется, если он резолвится ИЛИ отсутствие нельзя доказать.

    Мёртвые id всё равно отсеются позже в ProtectionConfigManager.prune_dead_channels_async,
    но здесь не добавляем заведомо невалидные/несуществующие.
    """
    from modules_utils.discord.dead_id_cleaner import channel_exists
    try:
        client = getattr(getattr(bot, "app", None), "discord_bot", None) or getattr(bot, "discord_bot", None) or bot
        client = getattr(client, "bot", None) or client
        return await channel_exists(client, channel_id)
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/collector.py:_channel_resolves")
        return True


class ChannelCollector:
    """Сборщик автоматически защищаемых каналов публикации и голосовых каналов."""

    @staticmethod
    async def gather_auto_protected_channels(bot: Any, config_manager: ProtectionConfigManager):
        """Автоматически собирает ID всех каналов, в которые бот что-либо постит."""
        if not Config.AUTO_PROTECT_POSTING_CHANNELS:
            return

        # Небольшая пауза, чтобы убедиться, что все менеджеры успели загрузить свои конфиги
        await asyncio.sleep(2)

        config_manager.auto_protected_channels.clear()

        # 1. Глобальные логи и системные каналы
        for attr in [
            "GLOBAL_LOG_CHANNEL_ID", "ERROR_LOG_CHANNEL_ID", "USER_ACTIVITY_LOG_CHANNEL_ID",
            "ASSETS_STORAGE_CHANNEL_ID", "GAME_TRACKER_CHANNEL_ID",
        ]:
            val = getattr(Config, attr, None)
            if val:
                try:
                    cid = int(val)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/collector.py:gather_auto_protected_channels")
                    continue
                if await _channel_resolves(bot, cid):
                    config_manager.auto_protected_channels.add(cid)

        app = getattr(bot, "app", None)
        if not app:
            return

        # 2. Каналы из мониторов (VK Wall, Live, YouTube, Rutube, Twitch, Kick, GoodGame и т.д.)
        managers = [
            getattr(app, "vk_wall_manager", None),
            getattr(app, "vk_live_manager", None),
            getattr(app, "vk_com_live_manager", None),
            getattr(app, "youtube_manager", None),
            getattr(app, "rutube_manager", None),
            getattr(app, "twitch_live_manager", None),
            getattr(app, "kick_live_manager", None),
            getattr(app, "goodgame_live_manager", None),
            getattr(app, "vk_asset_manager", None)
        ]

        for manager in managers:
            if manager and hasattr(manager, "monitors"):
                for _, monitor in manager.monitors.items():
                    cfg = getattr(monitor, "config", getattr(monitor, "group_config", {}))
                    ch_id = cfg.get("discord_channel_id") or cfg.get("channel_id")
                    if ch_id:
                        try:
                            cid = int(ch_id)
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/collector.py:gather_auto_protected_channels")
                            continue
                        if await _channel_resolves(bot, cid):
                            config_manager.auto_protected_channels.add(cid)

        # 3. Каналы автономных модулей
        for attr in (
            "div2_wendors_week_module",
            "secret_vendors_module",
            "game_schedule_module",
            "twitch_drops_module",
        ):
            module = getattr(app, attr, None)
            if not module:
                continue
            module_config_manager = getattr(module, "config_manager", None)
            getter = getattr(module_config_manager, "get_target_channel_id", None)
            ch_id = None
            if callable(getter):
                try:
                    ch_id = getter()
                except Exception:
                    ch_id = None
            if not ch_id:
                cfg = getattr(module, "config", None) or {}
                if isinstance(cfg, dict):
                    ch_id = cfg.get("channel_id")
            if ch_id:
                try:
                    cid = int(ch_id)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/collector.py:gather_auto_protected_channels")
                    continue
                if await _channel_resolves(bot, cid):
                    config_manager.auto_protected_channels.add(cid)

        if config_manager.auto_protected_channels:
            safe_create_task(send_to_any_log(
                "success",
                BotStrings.LOG_PROTECTION_MSG.format(v0=len(config_manager.auto_protected_channels))      ))

    @staticmethod
    def sync_voice_channels(bot: Any, config_manager: ProtectionConfigManager):
        """Синхронизирует список голосовых каналов с серверов бота."""
        new_voice = set()
        for guild in bot.guilds:
            for vc in guild.voice_channels:
                new_voice.add(vc.id)
            for sc in guild.stage_channels:
                new_voice.add(sc.id)
        config_manager.voice_channels = new_voice
