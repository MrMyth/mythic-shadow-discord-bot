# modules_utils/system/stats_manager.py
import glob
import os
import time
from datetime import datetime
from typing import Dict, Any
from modules_utils.core.suppressed_log import log_suppressed_exception

class StatsManager:
    def __init__(self):
        self.start_time = time.time()
        self.processed_posts = 0
        self.processed_streams = 0
        self.processed_videos = 0
        self.processed_assets = 0
        self.errors = 0
        self.platform_stats: Dict[str, int] = {}
        self.total_processing_time = 0.0
        self.processing_time_count = 0
        self.circuit_breakers_triggered = 0

    @staticmethod
    def _count_id_list(data: Any, *keys: str) -> int:
        if isinstance(data, list):
            return len(data)
        if isinstance(data, dict):
            for key in keys:
                val = data.get(key)
                if isinstance(val, list):
                    return len(val)
        return 0

    def reset(self):
        self.start_time = time.time()
        self.processed_posts = 0
        self.processed_streams = 0
        self.processed_videos = 0
        self.processed_assets = 0
        self.errors = 0
        self.platform_stats.clear()
        self.total_processing_time = 0.0
        self.processing_time_count = 0
        self.circuit_breakers_triggered = 0

    # Максимальное число уникальных ключей в platform_stats.
    # Ограничивает медленную утечку памяти при необычно большом наборе платформ/типов.
    _MAX_PLATFORM_KEYS = 100

    # platform_name мониторов ("VK Live", "vk_com") не совпадает с ключами,
    # читаемыми в get_stats() ("vk_live", "vk_com_live") — без нормализации
    # счётчики этих платформ всегда показывали 0.
    _PLATFORM_KEY_ALIASES = {
        "vk live": "vk_live",
        "vk_live": "vk_live",
        "vk_com": "vk_com_live",
        "vk_com_live": "vk_com_live",
    }

    def _increment_platform_stat(self, key: str) -> None:
        """Безопасно увеличивает счётчик ключа, не давая словарю расти бесконечно."""
        key = str(key).strip().lower()
        key = self._PLATFORM_KEY_ALIASES.get(key, key)
        if key in self.platform_stats:
            self.platform_stats[key] += 1
        elif len(self.platform_stats) < self._MAX_PLATFORM_KEYS:
            self.platform_stats[key] = 1
        # else: новый ключ сверх лимита молча игнорируется

    def log_post(self, platform: str = "vk_wall"):
        self.processed_posts += 1
        self._increment_platform_stat(platform)

    def log_processing_time(self, duration: float):
        self.total_processing_time += duration
        self.processing_time_count += 1

    def log_error(self):
        self.errors += 1

    def log_circuit_breaker(self):
        self.circuit_breakers_triggered += 1

    def log_stream(self, platform: str):
        self.processed_streams += 1
        self._increment_platform_stat(platform)

    def log_video(self, platform: str):
        self.processed_videos += 1
        self._increment_platform_stat(platform)

    def log_asset(self, asset_type: str):
        self.processed_assets += 1
        self._increment_platform_stat(f"asset_{asset_type}")

    def get_stats(self) -> Dict[str, Any]:
        # Пытаемся получить информацию из бота
        bot_instance = None
        bot_ready = False
        latency_ms = None
        guilds_count = 0
        users_count = 0
        channels_count = 0
        queue_size = 0

        effective_start_time = self.start_time
        try:
            from clients.bot_instance import bot
            if bot is not None:
                bot_instance = bot
                bot_st = getattr(bot, "start_time", None)
                if bot_st is not None:
                    if isinstance(bot_st, datetime):
                        effective_start_time = bot_st.timestamp()
                    elif isinstance(bot_st, (int, float)):
                        effective_start_time = float(bot_st)

                bot_ready = bool(getattr(bot, "is_ready", lambda: False)())
                if bot_ready and getattr(bot, "latency", None) is not None:
                    latency_ms = round(bot.latency * 1000, 1)
                
                if hasattr(bot, "guilds") and bot.guilds:
                    guilds_count = len(bot.guilds)
                    users_count = sum(getattr(g, "member_count", 0) or 0 for g in bot.guilds)
                    channels_count = sum(len(getattr(g, "channels", [])) for g in bot.guilds)

                if (hasattr(bot, 'app')
                        and hasattr(bot.app, 'discord_bot')
                        and hasattr(bot.app.discord_bot, '_message_queue')):
                    queue_size = bot.app.discord_bot._message_queue.qsize()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/stats_manager.py:get_stats")

        uptime_seconds = max(0, int(time.time() - effective_start_time))
        days, rem = divmod(uptime_seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        
        from modules_utils.core.time_utils import format_uptime_seconds
        uptime_str = format_uptime_seconds(uptime_seconds)
        uptime_str_en = f"{int(days)}d {int(hours)}h {int(minutes)}m {int(seconds)}s"

        # Использование памяти (RAM)
        memory_mb = 0.0
        try:
            import psutil
            process = psutil.Process()
            memory_mb = round(process.memory_info().rss / (1024 * 1024), 2)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/stats_manager.py:get_stats")

        avg_time = self.total_processing_time / self.processing_time_count if self.processing_time_count > 0 else 0.0

        from settings.config import Config
        from settings.data_files import Files
        from constants.strings import BotStrings
        from modules_utils.core.time_utils import format_timestamp_local, get_human_timezone
        from modules_utils.core.cache_utils import load_json_cache
        from modules_utils.system.task_scheduler import scheduler
        from modules_utils.system.silence_watchdog import get_silence_watchdog

        app = getattr(bot_instance, "app", None) if bot_instance else None
        standalone_details = {}

        try:
            from modules.gaming.secret_vendors import get_vendor_schedule_info, RU_DAYS
            v_info = get_vendor_schedule_info()
            is_open = v_info.get("status") == "OPEN"
            next_dt = v_info.get("next_event_dt")
            next_day = RU_DAYS.get(next_dt.weekday(), "") if next_dt else ""
            next_time = next_dt.strftime("%H:%M") if next_dt else ""
            next_change = (
                BotStrings.STATS_VENDORS_NEXT_CHANGE.format(day=next_day, time=next_time)
                if next_day else str(BotStrings.STATS_VENDORS_CALCULATING)
            )
            standalone_details["secret_vendors"] = {
                "status_text": str(BotStrings.STATS_VENDORS_OPEN) if is_open else str(BotStrings.STATS_VENDORS_CLOSED),
                "is_open": is_open,
                "next_change": next_change,
                "remaining": v_info.get("formatted_remaining", "")
            }
        except Exception:
            standalone_details["secret_vendors"] = {
                "status_text": str(BotStrings.STATS_VENDORS_WAITING),
                "is_open": False,
            }

        try:
            from modules.gaming.game_schedule import get_current_legendary_mission
            standalone_details["game_schedule"] = {
                "legendary_mission": get_current_legendary_mission(),
                "reset_day": str(BotStrings.STATS_SCHEDULE_RESET_DAY),
            }
        except Exception:
            standalone_details["game_schedule"] = {
                "legendary_mission": str(BotStrings.STATS_SCHEDULE_DEFAULT_ROTATION),
            }

        try:
            ap_mod = getattr(app, "auto_publish_module", None) if app else None
            ap_cfg = getattr(ap_mod, "module_config", None) if ap_mod else None
            if not isinstance(ap_cfg, dict):
                ap_cfg = load_json_cache(Files.AUTO_PUBLISH_CONFIG_FILE)
            mode_name = (
                str(BotStrings.STATS_AUTOPUB_MODE_ALL)
                if ap_cfg.get("mode") == "all_news_channels"
                else str(BotStrings.STATS_AUTOPUB_MODE_WHITELIST)
            )
            standalone_details["auto_publish"] = {
                "enabled": ap_cfg.get("enabled", True),
                "mode": mode_name,
                "whitelist_count": len(ap_cfg.get("channel_ids", [])),
                "ignored_count": len(ap_cfg.get("ignored_channel_ids", [])),
            }
        except Exception:
            standalone_details["auto_publish"] = {
                "enabled": True,
                "mode": str(BotStrings.STATS_AUTOPUB_MODE_ALL),
            }

        try:
            cn_mod = getattr(app, "channel_notify_module", None) if app else None
            cn_cfg = getattr(cn_mod, "module_config", None) if cn_mod else None
            chains = getattr(cn_mod, "chains", None) if cn_mod else None
            if chains is None:
                if not isinstance(cn_cfg, dict):
                    cn_cfg = load_json_cache(Files.CHANNEL_NOTIFY_CONFIG_FILE)
                chains = (
                    (cn_cfg.get("chains") if isinstance(cn_cfg, dict) else None)
                    or []
                )
                if not chains:
                    from modules.discord_features.management.channel_notify.config import (
                        ChannelNotifyConfigManager,
                    )
                    folder = Files.CHANNEL_NOTIFY_FOLDER
                    chains = []
                    if os.path.isdir(folder):
                        for fpath in sorted(glob.glob(os.path.join(folder, "*.json"))):
                            item = load_json_cache(fpath)
                            chains.extend(ChannelNotifyConfigManager.extract_chains_from_obj(item))
            enabled = True
            if isinstance(cn_cfg, dict):
                enabled = cn_cfg.get("enabled", True)
            elif cn_mod is not None:
                enabled = getattr(cn_mod, "module_config", {}).get("enabled", True)
            standalone_details["channel_notify"] = {
                "enabled": enabled,
                "chains_count": len(chains) if isinstance(chains, list) else 0,
            }
        except Exception:
            standalone_details["channel_notify"] = {"enabled": True, "chains_count": 0}

        try:
            td_cfg = load_json_cache(Files.TWITCH_DROPS_CONFIG_FILE)
            monitored_games = td_cfg.get("monitored_games", [])
            game_filter_str = (
                ", ".join(monitored_games)
                if monitored_games
                else str(BotStrings.STATS_DROPS_ALL_GAMES)
            )
            td_interval = td_cfg.get("check_interval", 600)
            if td_interval is None:
                td_interval = 600
            try:
                td_interval = int(td_interval)
            except (TypeError, ValueError):
                td_interval = 600
            if td_interval <= 0:
                td_interval = 600
            interval_min = td_interval // 60
            standalone_details["twitch_drops"] = {
                "enabled": td_cfg.get("enabled", True),
                "game_filter": game_filter_str,
                "check_interval": BotStrings.STATS_DROPS_INTERVAL.format(minutes=interval_min),
            }
        except Exception:
            standalone_details["twitch_drops"] = {
                "enabled": True,
                "game_filter": str(BotStrings.STATS_DROPS_ALL_GAMES),
            }

        try:
            p_text = load_json_cache(Files.CHANNEL_PROTECTION_LIST_PATH)
            p_voice = load_json_cache(Files.VOICE_CHANNEL_LIST_PATH)
            p_unprot = load_json_cache(Files.UNPROTECTED_CHANNELS_LIST_PATH)
            standalone_details["protection"] = {
                "enabled": getattr(Config, "ENABLE_DISCORD_CHANNEL_PROTECTION", True),
                "protected_text_count": self._count_id_list(p_text, "protected_channels"),
                "protected_voice_count": self._count_id_list(p_voice, "voice_channels"),
                "exceptions_count": self._count_id_list(p_unprot, "unprotected_channels"),
            }
        except Exception:
            standalone_details["protection"] = {
                "enabled": True,
                "protected_text_count": 0,
                "protected_voice_count": 0,
            }

        type_live = str(BotStrings.STATS_TYPE_LIVE)
        type_video = str(BotStrings.STATS_TYPE_VIDEO_STREAMS)
        cat_game = str(BotStrings.STATS_CAT_GAME_MODULE)

        monitors_list = [
            {
                "id": "vk_wall",
                "name": str(BotStrings.STATS_MOD_VK_WALL_NAME),
                "icon": "🔴",
                "enabled": bool(getattr(Config, "ENABLE_VK_WALL_MONITORING", True)),
                "type": str(BotStrings.STATS_TYPE_COMMUNITIES),
                "desc": str(BotStrings.STATS_MOD_VK_WALL_DESC),
                "count": self.platform_stats.get("vk_wall", 0)
            },
            {
                "id": "vk_live",
                "name": str(BotStrings.STATS_MOD_VK_LIVE_NAME),
                "icon": "🎮",
                "enabled": bool(getattr(Config, "ENABLE_VK_LIVE_MONITORING", True)),
                "type": type_live,
                "desc": str(BotStrings.STATS_MOD_VK_LIVE_DESC),
                "count": self.platform_stats.get("vk_live", 0)
            },
            {
                "id": "vk_com_live",
                "name": str(BotStrings.STATS_MOD_VK_COM_LIVE_NAME),
                "icon": "📹",
                "enabled": bool(getattr(Config, "ENABLE_VK_COM_LIVE_MONITORING", False)),
                "type": type_live,
                "desc": str(BotStrings.STATS_MOD_VK_COM_LIVE_DESC),
                "count": self.platform_stats.get("vk_com_live", 0)
            },
            {
                "id": "youtube",
                "name": str(BotStrings.STATS_MOD_YOUTUBE_NAME),
                "icon": "▶️",
                "enabled": bool(getattr(Config, "ENABLE_YOUTUBE_MONITORING", False)),
                "type": type_video,
                "desc": str(BotStrings.STATS_MOD_YOUTUBE_DESC),
                "count": self.platform_stats.get("youtube", 0)
            },
            {
                "id": "twitch",
                "name": str(BotStrings.STATS_MOD_TWITCH_NAME),
                "icon": "🟣",
                "enabled": bool(getattr(Config, "ENABLE_TWITCH_LIVE_MONITORING", False)),
                "type": type_live,
                "desc": str(BotStrings.STATS_MOD_TWITCH_DESC),
                "count": self.platform_stats.get("twitch", 0)
            },
            {
                "id": "rutube",
                "name": str(BotStrings.STATS_MOD_RUTUBE_NAME),
                "icon": "🎬",
                "enabled": bool(getattr(Config, "ENABLE_RUTUBE_MONITORING", False)),
                "type": type_video,
                "desc": str(BotStrings.STATS_MOD_RUTUBE_DESC),
                "count": self.platform_stats.get("rutube", 0)
            },
            {
                "id": "kick",
                "name": str(BotStrings.STATS_MOD_KICK_NAME),
                "icon": "🟢",
                "enabled": bool(getattr(Config, "ENABLE_KICK_LIVE_MONITORING", False)),
                "type": type_live,
                "desc": str(BotStrings.STATS_MOD_KICK_DESC),
                "count": self.platform_stats.get("kick", 0)
            },
            {
                "id": "goodgame",
                "name": str(BotStrings.STATS_MOD_GOODGAME_NAME),
                "icon": "🎯",
                "enabled": bool(getattr(Config, "ENABLE_GOODGAME_MONITORING", False)),
                "type": type_live,
                "desc": str(BotStrings.STATS_MOD_GOODGAME_DESC),
                "count": self.platform_stats.get("goodgame", 0)
            },
            {
                "id": "vk_assets",
                "name": str(BotStrings.STATS_MOD_VK_ASSETS_NAME),
                "icon": "📦",
                "enabled": bool(getattr(Config, "ENABLE_VK_ASSETS_MONITORING", False)),
                "type": str(BotStrings.STATS_TYPE_CLIPS_GOODS),
                "desc": str(BotStrings.STATS_MOD_VK_ASSETS_DESC),
                "count": self.processed_assets
            },
            {
                "id": "trello",
                "name": str(BotStrings.STATS_MOD_TRELLO_NAME),
                "icon": "📋",
                "enabled": bool(getattr(Config, "ENABLE_TRELLO_MODULE", False)),
                "type": str(BotStrings.STATS_TYPE_TASK_BOARDS),
                "desc": str(BotStrings.STATS_MOD_TRELLO_DESC),
                "count": self.platform_stats.get("trello", 0)
            },
            {
                "id": "div2_wendors_week",
                "name": str(BotStrings.STATS_MOD_DIV2_WW_NAME),
                "icon": "📊",
                "enabled": bool(getattr(Config, "ENABLE_DIV2_WENDORS_WEEK", False)),
                "type": str(BotStrings.STATS_TYPE_VENDOR_CATALOG),
                "desc": str(BotStrings.STATS_MOD_DIV2_WW_DESC),
                "count": self.platform_stats.get("div2_wendors_week", 0)
            }
        ]

        silence_snapshot = {}
        try:
            silence_snapshot = get_silence_watchdog().snapshot()
        except Exception:
            silence_snapshot = {}
        silent_modules = [v.get("name", k) for k, v in silence_snapshot.items() if v.get("enabled") and not v.get("healthy")]
        stopped_tasks = [name for name, t in list(getattr(scheduler, "tasks", {}).items()) if getattr(t, "done", lambda: False)()]

        gateway_up = None
        gateway_latency_ms = None
        try:
            from modules_utils.system.gateway_watchdog import GatewayWatchdog
            gateway_up = GatewayWatchdog._is_gateway_up()
            if bot_instance and getattr(bot_instance, "latency", None) is not None:
                gateway_latency_ms = round(bot_instance.latency * 1000, 1)
        except Exception:
            pass

        discord_logger_ok = None
        try:
            from log_system.discord_logger import DiscordLogger
            discord_logger_ok = DiscordLogger.is_available()
        except Exception:
            pass

        eventsub = None
        try:
            tw = getattr(app, "twitch_live_manager", None) if app else None
            es = getattr(tw, "eventsub_ws", None) if tw else None
            if es is not None:
                eventsub = {
                    "connected": bool(getattr(es, "_is_connected", False)),
                    "session_id": getattr(es, "_session_id", None),
                    "subscribed_count": len(getattr(es, "_subscribed_event_ids", []) or []),
                    "monitors_count": len(getattr(es, "monitors", {}) or {}),
                }
        except Exception:
            eventsub = None

        event_manager_active = 0
        try:
            from modules_utils.discord.event_manager import EventManager
            event_manager_active = len(getattr(EventManager, "_active_events", {}) or {})
        except Exception:
            event_manager_active = 0

        health = {
            "gateway_up": gateway_up,
            "gateway_latency_ms": gateway_latency_ms,
            "scheduler_tasks_total": len(getattr(scheduler, "tasks", {}) or {}),
            "scheduler_tasks_stopped": stopped_tasks,
            "discord_logger_available": discord_logger_ok,
            "eventsub": eventsub,
            "silence_alerts": silent_modules,
            "silence_snapshot": silence_snapshot,
            "event_manager_active": event_manager_active,
        }

        standalone_list = [
            {
                "id": "twitch_drops",
                "name": str(BotStrings.STATS_MOD_TWITCH_DROPS_NAME),
                "icon": "🎁",
                "enabled": bool(getattr(Config, "ENABLE_TWITCH_DROPS_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_GAME_SERVICE),
                "desc": str(BotStrings.STATS_MOD_TWITCH_DROPS_DESC),
                "details": standalone_details.get("twitch_drops", {})
            },
            {
                "id": "auto_publish",
                "name": str(BotStrings.STATS_MOD_AUTO_PUBLISH_NAME),
                "icon": "📢",
                "enabled": bool(getattr(Config, "ENABLE_AUTO_PUBLISH_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_AUTOMATION),
                "desc": str(BotStrings.STATS_MOD_AUTO_PUBLISH_DESC),
                "details": standalone_details.get("auto_publish", {})
            },
            {
                "id": "channel_notify",
                "name": str(BotStrings.STATS_MOD_CHANNEL_NOTIFY_NAME),
                "icon": "🔔",
                "enabled": bool(getattr(Config, "ENABLE_CHANNEL_NOTIFY_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_NOTIFICATIONS),
                "desc": str(BotStrings.STATS_MOD_CHANNEL_NOTIFY_DESC),
                "details": standalone_details.get("channel_notify", {})
            },
            {
                "id": "secret_vendors",
                "name": str(BotStrings.STATS_MOD_SECRET_VENDORS_NAME),
                "icon": "🕵️",
                "enabled": bool(getattr(Config, "ENABLE_SECRET_VENDORS_MODULE", True)),
                "category": cat_game,
                "desc": str(BotStrings.STATS_MOD_SECRET_VENDORS_DESC),
                "details": standalone_details.get("secret_vendors", {})
            },
            {
                "id": "game_schedule",
                "name": str(BotStrings.STATS_MOD_GAME_SCHEDULE_NAME),
                "icon": "🎮",
                "enabled": bool(getattr(Config, "ENABLE_GAME_SCHEDULE_MODULE", True)),
                "category": cat_game,
                "desc": str(BotStrings.STATS_MOD_GAME_SCHEDULE_DESC),
                "details": standalone_details.get("game_schedule", {})
            },
            {
                "id": "protection",
                "name": str(BotStrings.STATS_MOD_PROTECTION_NAME),
                "icon": "🛡️",
                "enabled": bool(getattr(Config, "ENABLE_DISCORD_CHANNEL_PROTECTION", True)),
                "category": str(BotStrings.STATS_CAT_SECURITY),
                "desc": str(BotStrings.STATS_MOD_PROTECTION_DESC),
                "details": standalone_details.get("protection", {})
            },
            {
                "id": "role_dependency",
                "name": str(BotStrings.STATS_MOD_ROLE_DEP_NAME),
                "icon": "🎭",
                "enabled": bool(getattr(Config, "ENABLE_ROLE_DEPENDENCY_MODULE", False)),
                "category": str(BotStrings.STATS_CAT_ROLE_MGMT),
                "desc": str(BotStrings.STATS_MOD_ROLE_DEP_DESC),
                "details": {"enabled": getattr(Config, "ENABLE_ROLE_DEPENDENCY_MODULE", False)}
            },
            {
                "id": "user_activity",
                "name": str(BotStrings.STATS_MOD_USER_ACTIVITY_NAME),
                "icon": "⏱️",
                "enabled": bool(getattr(Config, "ENABLE_USER_ACTIVITY_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_ACTIVITY),
                "desc": str(BotStrings.STATS_MOD_USER_ACTIVITY_DESC),
                "details": {"enabled": getattr(Config, "ENABLE_USER_ACTIVITY_MODULE", True)}
            },
            {
                "id": "game_tracker",
                "name": str(BotStrings.STATS_MOD_GAME_TRACKER_NAME),
                "icon": "🎲",
                "enabled": bool(getattr(Config, "ENABLE_GAME_TRACKER_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_GAME_TRACKER),
                "desc": str(BotStrings.STATS_MOD_GAME_TRACKER_DESC),
                "details": {"enabled": getattr(Config, "ENABLE_GAME_TRACKER_MODULE", True)}
            },
            {
                "id": "voice_regions",
                "name": str(BotStrings.STATS_MOD_VOICE_REGIONS_NAME),
                "icon": "🔊",
                "enabled": bool(getattr(Config, "ENABLE_VOICE_REGION_MODULE", True)),
                "category": str(BotStrings.STATS_CAT_VOICE),
                "desc": str(BotStrings.STATS_MOD_VOICE_REGIONS_DESC),
                "details": {"enabled": getattr(Config, "ENABLE_VOICE_REGION_MODULE", True)}
            },
            {
                "id": "commands",
                "name": str(BotStrings.STATS_MOD_COMMANDS_NAME),
                "icon": "⚡",
                "enabled": True,
                "category": str(BotStrings.STATS_CAT_INTERFACE),
                "desc": str(BotStrings.STATS_MOD_COMMANDS_DESC),
                "details": {"prefix": Config.COMMAND_PREFIX}
            }
        ]

        active_monitors_count = sum(1 for m in monitors_list if m.get("enabled"))
        active_standalone_count = sum(1 for m in standalone_list if m.get("enabled"))
        total_active_modules = active_monitors_count + active_standalone_count
        total_modules_count = len(monitors_list) + len(standalone_list)

        import platform
        import discord

        version_info = BotStrings.get_version_info()
        version_num = version_info["version"]
        version_date = version_info.get("date", "")
        version_changes = version_info.get("changes", "")

        return {
            "bot_name": str(BotStrings.STATS_BOT_NAME),
            "bot_version": BotStrings.get_full_version(),
            "version": version_num,
            "version_date": version_date,
            "version_changes": version_changes,
            "whats_new": version_changes,
            "status": "disabled" if getattr(Config, "DISABLE_BOT", False) else ("online" if bot_ready else ("starting" if bot_instance else "autonomous")),
            "status_label": (
                str(BotStrings.STATUS_LABEL_DISABLED) if getattr(Config, "DISABLE_BOT", False)
                else (str(BotStrings.STATUS_LABEL_ONLINE) if bot_ready
                      else (str(BotStrings.STATUS_LABEL_STARTING) if bot_instance
                            else str(BotStrings.STATUS_LABEL_AUTONOMOUS)))
            ),
            "uptime": uptime_str,
            "uptime_en": uptime_str_en,
            "uptime_seconds": uptime_seconds,
            "start_time": format_timestamp_local(effective_start_time),
            "timezone": getattr(Config, "TIMEZONE_REGION", "Europe/Moscow"),
            "timezone_human": get_human_timezone(getattr(Config, "TIMEZONE_REGION", "Europe/Moscow")),
            "latency_ms": latency_ms,
            "guilds_count": guilds_count,
            "users_count": users_count,
            "channels_count": channels_count,
            "processed_posts": self.processed_posts,
            "processed_streams": self.processed_streams,
            "processed_videos": self.processed_videos,
            "processed_assets": self.processed_assets,
            "total_processed": self.processed_posts + self.processed_streams + self.processed_videos + self.processed_assets,
            "errors": self.errors,
            "active_monitors": active_monitors_count,
            "total_monitors": len(monitors_list),
            "active_standalone": active_standalone_count,
            "total_standalone": len(standalone_list),
            "active_modules": total_active_modules,
            "total_modules": total_modules_count,
            "platform_breakdown": self.platform_stats,
            "queue_size": queue_size,
            "avg_processing_time": round(avg_time, 2),
            "avg_processing_time_ms": round(avg_time * 1000, 2),
            "circuit_breakers_triggered": self.circuit_breakers_triggered,
            "system_info": {
                "memory_mb": memory_mb,
                "python_version": platform.python_version(),
                "discord_version": discord.__version__,
                "os": f"{platform.system()} {platform.release()}"
            },
            "monitors": monitors_list,
            "standalone_modules": standalone_list,
            "standalone_details": standalone_details,
            "health": health,
        }

# Global instance
stats_manager = StatsManager()
