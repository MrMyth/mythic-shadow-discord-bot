# startup/bot.py
# Основной класс приложения. Управляет Discord-клиентом, менеджерами платформ,
# регистрацией событий и жизненным циклом бота.
import asyncio
import os
import importlib
from datetime import datetime, timezone
from typing import Dict

import discord
from discord.ext import commands
from discord.utils import MISSING

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task, cancel_all_tracked_tasks, set_main_loop
from settings.config import Config
from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from clients.discord_client import DiscordBotManager
from log_system.discord_logger import DiscordLogger
from modules_utils.system.restart_helper import RestartHelper
from startup.error_handler import register_error_handlers, sanitize_error

import clients.bot_instance
from modules_utils.system.group_cache import start_periodic_cleanup, init_group_cache
from modules_utils.discord.presence_manager import PresenceManager
from modules.integrations.trello.trello_boards import get_trello_boards
from modules_utils.system.stats_manager import stats_manager
from modules.integrations.vk_wall.group_search import load_groups
from modules_utils.net.http_client import HttpClient
from modules_utils.system.restart_scheduler import RestartScheduleManager
from modules_utils.core.suppressed_log import log_suppressed_exception

# Project root relative to this file (startup/bot.py -> project_root)
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# --- Именованные тайминги и лимиты (вместо «магических чисел») ---
GROUP_LOAD_MAX_ATTEMPTS = 3
GROUP_LOAD_RETRY_DELAY_SEC = 30.0
DEFAULT_MODULES_STARTUP_DELAY_SEC = 10
DB_MAINTENANCE_INTERVAL_HOURS = 24
MAIN_LOOP_IDLE_SLEEP_SEC = 60.0
GRACEFUL_RESTART_PRESENCE_DELAY_SEC = 1.5
GRACEFUL_STOP_DELAY_SEC = 1.0
RUNTIME_FAILURE_RESTART_DELAY_SEC = 5.0
DEFAULT_TIMEZONE_REGION = "Europe/Moscow"


def _load_bot_identity_defaults() -> dict:
    """Синхронное чтение default_embeds_config.json (вызывать через asyncio.to_thread)."""
    import json

    path = Files.DEFAULT_EMBEDS_CONFIG_PATH
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


async def _manager_count(manager) -> int:
    """Количество конфигов менеджера; отсутствующий менеджер даёт 0."""
    if not manager:
        return 0
    configs = await manager.get_monitored_configs()
    return len(configs) if configs is not None else 0


def _register_config_secrets(configs, *fields: str) -> None:
    from log_system.redaction import register_secret_values

    values = []
    for config in configs:
        if not isinstance(config, dict):
            continue
        for field in fields:
            value = config.get(field)
            if isinstance(value, str) and value.startswith("env:"):
                value = os.environ.get(value[4:].strip(), "")
            if isinstance(value, str) and value:
                values.append(value)
    register_secret_values(values)


class MythicShadowBot:
    """Главный класс приложения.

    Отвечает за инициализацию Discord-клиента, менеджеров платформ,
    регистрацию событий и жизненный цикл бота.
    """

    def __init__(self):
        self._started = False
        self._runtime_initialized = False
        self._runtime_task = None
        # Guard against double invocation of request_graceful_restart/shutdown
        self._graceful_exit_in_progress = False

        intents = discord.Intents.default()
        intents.message_content = Config.INTENTS_MESSAGE_CONTENT
        intents.presences = Config.INTENTS_PRESENCES
        intents.members = Config.INTENTS_MEMBERS
        intents.voice_states = Config.INTENTS_VOICE_STATES

        allowed_mentions = discord.AllowedMentions(roles=True, users=True, everyone=False)
        self.discord_client = commands.Bot(command_prefix=Config.COMMAND_PREFIX, intents=intents, allowed_mentions=allowed_mentions, help_command=None)
        register_error_handlers(self.discord_client)
        self.discord_client.app = self
        clients.bot_instance.bot = self.discord_client

        self.group_mappings = {}
        self.discord_bot = DiscordBotManager(bot=self.discord_client, group_mappings=self.group_mappings)

        # Standalone modules (populated on extension loading)
        self.STANDALONE_MODULE_ATTRS = [
            "voice_region_module",
            "user_activity_module",
            "game_tracker_module",
            "protection_module",
            "role_dependency_module",
            "div2_wendors_week_module",
            "secret_vendors_module",
            "game_schedule_module",
            "twitch_drops_module",
            "auto_publish_module",
            "channel_notify_module",
        ]
        for attr in self.STANDALONE_MODULE_ATTRS:
            setattr(self, attr, None)

        # Registry of standalone Discord extensions: (config_flag, extension_name)
        self.EXTENSION_REGISTRY = [
            ("ENABLE_VOICE_REGION_MODULE", "modules.discord_features.management.voice_region"),
            ("ENABLE_USER_ACTIVITY_MODULE", "modules.discord_features.activity.user_activity"),
            ("ENABLE_GAME_TRACKER_MODULE", "modules.gaming.game_tracker"),
            ("ENABLE_DISCORD_CHANNEL_PROTECTION", "modules.discord_features.moderation.protection"),
            ("ENABLE_ROLE_DEPENDENCY_MODULE", "modules.discord_features.moderation.role_dependency"),
            ("ENABLE_DIV2_WENDORS_WEEK", "modules.gaming.div2_wendors_week"),
            ("ENABLE_SECRET_VENDORS_MODULE", "modules.gaming.secret_vendors"),
            ("ENABLE_GAME_SCHEDULE_MODULE", "modules.gaming.game_schedule"),
            ("ENABLE_TWITCH_DROPS_MODULE", "modules.gaming.twitch_drops"),
            ("ENABLE_AUTO_PUBLISH_MODULE", "modules.discord_features.management.auto_publish"),
            ("ENABLE_CHANNEL_NOTIFY_MODULE", "modules.discord_features.management.channel_notify"),
        ]

        # Platform managers registry: (attribute_name, config_flag, import_path, class_name, argument_type)
        # argument_type: 'bot_manager' (pass self.discord_bot) or 'client' (pass bot=self.discord_client)
        self.MANAGER_REGISTRY = [
            ("vk_live_manager", "ENABLE_VK_LIVE_MONITORING", "modules.integrations.streams.vk_live.live_manager", "LiveManager", "bot_manager"),
            ("trello_module", "ENABLE_TRELLO_MODULE", "modules.integrations.trello", "TrelloModule", "client"),
            ("youtube_manager", "ENABLE_YOUTUBE_MONITORING", "modules.integrations.streams.youtube", "YouTubeManager", "bot_manager"),
            ("rutube_manager", "ENABLE_RUTUBE_MONITORING", "modules.integrations.streams.rutube.rutube_manager", "RutubeManager", "bot_manager"),
            ("twitch_live_manager", "ENABLE_TWITCH_LIVE_MONITORING", "modules.integrations.streams.twitch_live.twitch_manager", "TwitchLiveManager", "bot_manager"),
            ("kick_live_manager", "ENABLE_KICK_LIVE_MONITORING", "modules.integrations.streams.kick_live.kick_manager", "KickLiveManager", "bot_manager"),
            ("vk_asset_manager", "ENABLE_VK_ASSETS_MONITORING", "modules.integrations.vk_assets.asset_manager", "VKAssetManager", "bot_manager"),
            ("vk_com_live_manager", "ENABLE_VK_COM_LIVE_MONITORING", "modules.integrations.streams.vk_com_live.live_manager", "VKComLiveManager", "bot_manager"),
            ("goodgame_live_manager", "ENABLE_GOODGAME_MONITORING", "modules.integrations.streams.goodgame.goodgame_manager", "GoodGameLiveManager", "bot_manager"),
        ]

        self._standalone_flags = {
            "voice_region_module": "ENABLE_VOICE_REGION_MODULE",
            "user_activity_module": "ENABLE_USER_ACTIVITY_MODULE",
            "game_tracker_module": "ENABLE_GAME_TRACKER_MODULE",
            "protection_module": "ENABLE_DISCORD_CHANNEL_PROTECTION",
            "role_dependency_module": "ENABLE_ROLE_DEPENDENCY_MODULE",
            "div2_wendors_week_module": "ENABLE_DIV2_WENDORS_WEEK",
            "secret_vendors_module": "ENABLE_SECRET_VENDORS_MODULE",
            "game_schedule_module": "ENABLE_GAME_SCHEDULE_MODULE",
            "twitch_drops_module": "ENABLE_TWITCH_DROPS_MODULE",
            "auto_publish_module": "ENABLE_AUTO_PUBLISH_MODULE",
            "channel_notify_module": "ENABLE_CHANNEL_NOTIFY_MODULE",
        }
        self._standalone_status_keys = {
            "voice_region_module": "voice_region",
            "user_activity_module": "user_activity",
            "game_tracker_module": "game_tracker",
            "protection_module": "channel_protection",
            "role_dependency_module": "role_dependency",
            "div2_wendors_week_module": "div2_wendors_week",
            "secret_vendors_module": "secret_vendors",
            "game_schedule_module": "game_schedule",
            "twitch_drops_module": "twitch_drops",
            "auto_publish_module": "auto_publish",
            "channel_notify_module": "channel_notify",
        }
        self._manager_status_keys = {
            "vk_live_manager": "live",
            "trello_module": "trello",
            "youtube_manager": "youtube",
            "rutube_manager": "rutube",
            "twitch_live_manager": "twitch_live",
            "kick_live_manager": "kick_live",
            "vk_asset_manager": "vk_assets",
            "vk_com_live_manager": "vk_com_live",
            "goodgame_live_manager": "goodgame_live",
        }
        self._extension_status_keys = {
            "modules.discord_features.management.voice_region": "voice_region",
            "modules.discord_features.activity.user_activity": "user_activity",
            "modules.gaming.game_tracker": "game_tracker",
            "modules.discord_features.moderation.protection": "channel_protection",
            "modules.discord_features.moderation.role_dependency": "role_dependency",
            "modules.gaming.div2_wendors_week": "div2_wendors_week",
            "modules.gaming.secret_vendors": "secret_vendors",
            "modules.gaming.game_schedule": "game_schedule",
            "modules.gaming.twitch_drops": "twitch_drops",
            "modules.discord_features.management.auto_publish": "auto_publish",
            "modules.discord_features.management.channel_notify": "channel_notify",
        }
        self._module_status = {"posts": bool(Config.ENABLE_VK_WALL_MONITORING)}
        for attr, flag in self._standalone_flags.items():
            self._module_status[self._standalone_status_keys[attr]] = bool(getattr(Config, flag, False))
        for attr, flag, _, _, _ in self.MANAGER_REGISTRY:
            self._module_status[self._manager_status_keys[attr]] = bool(getattr(Config, flag, False))
        self._module_errors: Dict[str, str] = {}
        self._monitor_errors: set[str] = set()
        self._expected_monitor_tasks = 0
        self._monitor_start_incomplete = False

        self.vk_wall_manager = None
        if Config.ENABLE_VK_WALL_MONITORING:
            try:
                from modules.integrations.vk_wall.monitor_manager import MonitorManager
                self.vk_wall_manager = MonitorManager(self.discord_bot)
            except Exception as exc:
                self._mark_module_failure("posts", exc, monitor=True)
                print(BotStrings.LOG_STARTUP_STARTUP_ERROR_LOADING_MANAGER.format(
                    class_name="MonitorManager",
                    import_path="modules.integrations.vk_wall.monitor_manager",
                    e=sanitize_error(exc) or type(exc).__name__,
                ))

        # Dynamic initialization of platform managers from registry
        for attr_name, config_flag, import_path, class_name, arg_type in self.MANAGER_REGISTRY:
            setattr(self, attr_name, None)
            if getattr(Config, config_flag, False):
                try:
                    module = importlib.import_module(import_path)
                    manager_class = getattr(module, class_name)
                    if arg_type == "client":
                        instance = manager_class(bot=self.discord_client)
                    else:
                        instance = manager_class(self.discord_bot)
                    setattr(self, attr_name, instance)
                except Exception as exc:
                    status_key = self._manager_status_keys[attr_name]
                    self._mark_module_failure(status_key, exc, monitor=config_flag != "ENABLE_TRELLO_MODULE")
                    print(BotStrings.LOG_STARTUP_STARTUP_ERROR_LOADING_MANAGER.format(
                        class_name=class_name,
                        import_path=import_path,
                        e=sanitize_error(exc) or type(exc).__name__,
                    ))

        self.groups = []
        self.start_time = None

        self.discord_client.setup_hook = self._make_setup_hook()
        self._register_events()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _mark_module_failure(self, status_key: str, exc: Exception, monitor: bool = False) -> None:
        self._module_status[status_key] = False
        self._module_errors[status_key] = sanitize_error(exc) or type(exc).__name__
        if monitor:
            self._monitor_errors.add(status_key)

    def _make_setup_hook(self):
        """Returns setup_hook coroutine for discord.py."""
        async def setup_hook():
            try:
                await self.discord_client.load_extension("modules.discord_features.commands")
            except Exception as e:
                await send_to_any_log(
                    "critical",
                    BotStrings.LOG_STARTUP_COMMANDS_LOAD_FAILED.format(e=e),
                    emoji=LogEmojis.CRITICAL,
                    targets=["console", "file"],
                )
                raise

            for config_flag, ext_name in self.EXTENSION_REGISTRY:
                if getattr(Config, config_flag, False):
                    try:
                        await self.discord_client.load_extension(ext_name)
                    except Exception as exc:
                        status_key = self._extension_status_keys.get(ext_name)
                        if status_key:
                            self._mark_module_failure(status_key, exc)
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_STARTUP_EXTENSION_LOAD_FAILED.format(ext_name=ext_name, e=sanitize_error(exc) or type(exc).__name__),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file"],
                        )

            await self._sync_commands_if_needed()
            start_periodic_cleanup()

        return setup_hook

    async def _sync_commands_if_needed(self):
        """
        Checks if slash commands need sync with Discord API.
        """
        tree = self.discord_client.tree

        def _strip_vs(value):
            # Discord API вырезает variation selector (U+FE0F) из имён choice/опций
            # (⚙️ → ⚙), поэтому без нормализации сравнение всегда находило расхождение.
            if isinstance(value, str):
                return value.replace('\ufe0f', '')
            return value

        def normalize_option(opt):
            res = {
                'name': _strip_vs(opt.get('name')),
                'description': _strip_vs(opt.get('description', '')),
                'type': opt.get('type'),
                'required': opt.get('required', False),
            }
            if 'choices' in opt and opt['choices']:
                choices = [{'name': _strip_vs(c['name']), 'value': c['value']} for c in opt['choices']]
                res['choices'] = sorted(choices, key=lambda c: (c['name'], str(c['value'])))
            if 'options' in opt and opt['options']:
                sub_opts = [normalize_option(sub) for sub in opt['options']]
                res['options'] = sorted(sub_opts, key=lambda x: x['name'])
            return res

        def normalize_command(cmd_dict):
            opts = [normalize_option(o) for o in cmd_dict.get('options', [])]
            res = {
                'name': _strip_vs(cmd_dict.get('name')),
                'description': _strip_vs(cmd_dict.get('description', '')),
                'type': cmd_dict.get('type', 1),
                'options': sorted(opts, key=lambda x: x['name']),
            }
            if 'nsfw' in cmd_dict and cmd_dict['nsfw']:
                res['nsfw'] = True
            return res

        try:
            guild = None
            if Config.SERVER_ID:
                guild = discord.Object(id=int(Config.SERVER_ID))
                tree.copy_global_to(guild=guild)
                # В guild-режиме глобальные копии создают второй набор команд в Discord.
                tree.clear_commands(guild=None)
                await tree.sync()

            local_commands = tree.get_commands(guild=guild) if guild else tree.get_commands()
            fetched_commands = await tree.fetch_commands(guild=guild)

            def command_payload(cmd):
                try:
                    payload = cmd.to_dict()
                except TypeError:
                    payload = cmd.to_dict(tree)
                if not isinstance(payload, dict):
                    payload = {}
                return normalize_command(payload)

            need_sync = False
            diff_reason = ""
            if len(local_commands) != len(fetched_commands):
                need_sync = True
                diff_reason = str(BotStrings.LOG_STARTUP_SYNC_COUNT.format(
                    local=len(local_commands), remote=len(fetched_commands)
                ))
            else:
                local_by_name = {cmd.name: command_payload(cmd) for cmd in local_commands}
                fetched_by_name = {cmd.name: command_payload(cmd) for cmd in fetched_commands}

                if set(local_by_name.keys()) != set(fetched_by_name.keys()):
                    need_sync = True
                    only_local = sorted(set(local_by_name) - set(fetched_by_name))
                    only_remote = sorted(set(fetched_by_name) - set(local_by_name))
                    diff_reason = str(BotStrings.LOG_STARTUP_SYNC_NAMES.format(
                        local_only=only_local, remote_only=only_remote
                    ))
                else:
                    diff_names = sorted(n for n in local_by_name if local_by_name[n] != fetched_by_name[n])
                    if diff_names:
                        need_sync = True
                        details = []
                        for n in diff_names[:3]:
                            details.append(str(BotStrings.LOG_STARTUP_SYNC_DIFF_DETAIL.format(
                                name=n,
                                local=local_by_name[n],
                                remote=fetched_by_name[n],
                            )))
                        diff_reason = str(BotStrings.LOG_STARTUP_SYNC_DIFF.format(
                            names=", ".join(diff_names), details="\n".join(details)
                        ))

            if need_sync:
                if diff_reason:
                    # Диагностика причины постоянной синхронизации
                    await send_to_any_log(
                        "warning",
                        str(BotStrings.LOG_STARTUP_SYNC_REASON.format(reason=diff_reason)),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"],
                    )
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_STARTUP_MSG.format(LogEmojis_CONNECTING=LogEmojis.CONNECTING),
                    targets=["console", "file"],
                )
                synced = await tree.sync(guild=guild) if guild else await tree.sync()
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_STARTUP_MSG_DE29.format(LogEmojis_SUCCESS=LogEmojis.SUCCESS, v0=len(synced)),
                    targets=["console", "file"],
                )
            else:
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_STARTUP_MSG_F724.format(LogEmojis_SUCCESS=LogEmojis.SUCCESS, v0=len(local_commands)),
                    targets=["console", "file"],
                )
        except Exception as err:
            await send_to_any_log(
                "error",
                BotStrings.LOG_STARTUP_MSG_EF98.format(LogEmojis_CONNECTING=LogEmojis.CONNECTING, err=err),
                targets=["console", "file"],
            )
            try:
                guild = discord.Object(id=int(Config.SERVER_ID)) if Config.SERVER_ID else None
                if guild:
                    tree.copy_global_to(guild=guild)
                    synced = await tree.sync(guild=guild)
                else:
                    synced = await tree.sync()
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_STARTUP_MSG_DE292.format(LogEmojis_SUCCESS=LogEmojis.SUCCESS, v0=len(synced)),
                    targets=["console", "file"],
                )
            except Exception as sync_err:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_STARTUP_SYNC_FAILED.format(e=sync_err),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file"],
                )
                raise

    def _register_events(self):
        """Registers Discord event listeners."""

        @self.discord_client.event
        async def on_ready():
            runtime_task = getattr(self, "_runtime_task", None)
            already_initialized = (
                self._started
                or self._runtime_initialized
                or self._graceful_exit_in_progress
                or (runtime_task is not None and not runtime_task.done())
            )
            if already_initialized:
                from modules_utils.system.gateway_watchdog import GatewayWatchdog
                GatewayWatchdog.notify_reconnected(self.discord_client)
                safe_create_task(send_to_any_log("info", BotStrings.LOG_STARTUP_READY,
                                                 emoji=LogEmojis.INFO, targets=["console", "file"]))
                return
            self._started = True
            RestartHelper.reset_attempts()

            # Guild chunking
            if self.discord_client.intents.members and Config.ENABLE_GUILD_CHUNKING:
                async def chunk_guilds_task():
                    try:
                        await self.discord_client.wait_until_ready()
                        for guild in self.discord_client.guilds:
                            try:
                                await send_to_any_log("info", BotStrings.LOG_STARTUP_CHUNKING.format(guild_name=guild.name, guild_id=guild.id),
                                                                 emoji=LogEmojis.INFO, targets=["console", "file"])
                                await guild.chunk()
                                await send_to_any_log("success", BotStrings.LOG_STARTUP_MSG_FCB7.format(v0=len(guild.members), guild_name=guild.name),
                                                                 emoji=LogEmojis.SUCCESS, targets=["console", "file"])
                            except Exception as chunk_err:
                                await send_to_any_log("error", BotStrings.LOG_STARTUP_MSG_78D3.format(guild_name=guild.name, chunk_err=chunk_err),
                                                                 emoji=LogEmojis.ERROR, targets=["console", "file"])
                    except Exception as t_err:
                        print(BotStrings.LOG_STARTUP_CHUNK.format(t_err=t_err))

                safe_create_task(chunk_guilds_task())

            try:
                safe_create_task(PresenceManager.apply_presence(self.discord_client))
            except Exception as e:
                print(BotStrings.LOG_STARTUP_STARTUP_ERROR_APPLYING_PRESENCE_STATUS.format(e=e))

            # Bot identity
            async def apply_bot_identity():
                try:
                    await self.discord_client.wait_until_ready()
                    bot_username = Config.BOT_USERNAME
                    bot_nickname = Config.BOT_NICKNAME

                    try:
                        # Файловый ввод/вывод не должен блокировать event loop.
                        base_data = await asyncio.to_thread(_load_bot_identity_defaults)
                        if not bot_username:
                            bot_username = base_data.get("bot_username", "")
                        if not bot_nickname:
                            bot_nickname = base_data.get("bot_nickname", "")
                    except Exception as json_err:
                        print(BotStrings.LOG_STARTUP_IDENTITY_ERROR_READING_BOT_IDENTITY_JSON.format(json_err=json_err))

                    # 1. Update global username
                    if bot_username and self.discord_client.user.name != bot_username:
                        try:
                            await self.discord_client.user.edit(username=bot_username)
                            await send_to_any_log("success", BotStrings.LOG_NAME_CHANGED.format(username=bot_username),
                                                             emoji=LogEmojis.SUCCESS, targets=["console", "file"])
                        except Exception as edit_err:
                            await send_to_any_log("error", BotStrings.LOG_NAME_CHANGE_ERROR.format(username=bot_username, error=edit_err),
                                                             emoji=LogEmojis.ERROR, targets=["console", "file"])

                    # 2. Update local guild nicknames
                    if bot_nickname:
                        for guild in self.discord_client.guilds:
                            member = guild.me
                            if not member:
                                try:
                                    member = await guild.fetch_member(self.discord_client.user.id)
                                except Exception as _exc:
                                    log_suppressed_exception(_exc, "startup/bot.py:apply_bot_identity")
                            if member and member.nick != bot_nickname:
                                try:
                                    await member.edit(nick=bot_nickname)
                                    await send_to_any_log("success", BotStrings.LOG_NICKNAME_CHANGED.format(guild=guild.name, nickname=bot_nickname),
                                                                     emoji=LogEmojis.SUCCESS, targets=["console", "file"])
                                except Exception as nick_err:
                                    await send_to_any_log("error", BotStrings.LOG_NICKNAME_CHANGE_ERROR.format(guild=guild.name, error=nick_err),
                                                                     emoji=LogEmojis.ERROR, targets=["console", "file"])
                except Exception as t_err:
                    print(BotStrings.LOG_STARTUP_IDENTITY_ERROR_UPDATING_BOT_IDENTITY.format(t_err=t_err))

            safe_create_task(apply_bot_identity())

            # Discord CDN assets sync
            async def sync_discord_assets():
                try:
                    await self.discord_client.wait_until_ready()
                    if getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None):
                        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
                        await DiscordAssetStorage.sync_assets(self.discord_client)
                except Exception as asset_err:
                    print(BotStrings.LOG_STARTUP_ASSETS_ERROR_SYNCING_DISCORD_ASSETS.format(asset_err=asset_err))

            safe_create_task(sync_discord_assets())

            safe_create_task(send_to_any_log("success", BotStrings.LOG_DISCORD_CONNECTED.format(user=self.discord_client.user),
                                             emoji=LogEmojis.SUCCESS, targets=["console", "file"]))
            self._runtime_task = safe_create_task(self._run_runtime())

        @self.discord_client.event
        async def on_guild_join(guild):
            if self.discord_client.intents.members and Config.ENABLE_GUILD_CHUNKING:
                try:
                    await send_to_any_log("info", BotStrings.LOG_GUILD_JOIN_CHUNKING.format(guild=guild.name, guild_id=guild.id),
                                                     emoji=LogEmojis.INFO, targets=["console", "file"])
                    await guild.chunk()
                    await send_to_any_log("success", BotStrings.LOG_GUILD_JOIN_CHUNKED.format(count=len(guild.members), guild=guild.name),
                                                     emoji=LogEmojis.SUCCESS, targets=["console", "file"])
                except Exception as chunk_err:
                    await send_to_any_log("error", BotStrings.LOG_MEMBER_CACHE_ERROR.format(guild=guild.name, error=chunk_err),
                                                     emoji=LogEmojis.ERROR, targets=["console", "file"])

            # Apply nickname on new guild
            try:
                bot_nickname = Config.BOT_NICKNAME
                try:
                    base_data = await asyncio.to_thread(_load_bot_identity_defaults)
                    if not bot_nickname:
                        bot_nickname = base_data.get("bot_nickname", "")
                except Exception as _exc:
                    log_suppressed_exception(_exc, "startup/bot.py:on_guild_join")

                if bot_nickname:
                    member = guild.me
                    if not member:
                        try:
                            member = await guild.fetch_member(self.discord_client.user.id)
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "startup/bot.py:on_guild_join")
                    if member and member.nick != bot_nickname:
                        await member.edit(nick=bot_nickname)
                        await send_to_any_log("success", BotStrings.LOG_NICKNAME_NEW_GUILD_CHANGED.format(guild=guild.name, nickname=bot_nickname),
                                                         emoji=LogEmojis.SUCCESS, targets=["console", "file"])
            except Exception as nick_err:
                await send_to_any_log("error", BotStrings.LOG_NICKNAME_NEW_GUILD_ERROR.format(guild=guild.name, error=nick_err),
                                                 emoji=LogEmojis.ERROR, targets=["console", "file"])

        @self.discord_client.event
        async def on_disconnect():
            from modules_utils.system.gateway_watchdog import GatewayWatchdog
            GatewayWatchdog.mark_disconnected()
            safe_create_task(send_to_any_log("info", BotStrings.LOG_DISCORD_DISCONNECTED,
                                             emoji=LogEmojis.DISCONNECTED, targets=["console", "file"]))

        @self.discord_client.event
        async def on_resumed():
            from modules_utils.system.gateway_watchdog import GatewayWatchdog
            GatewayWatchdog.notify_reconnected(self.discord_client)

        # on_close удалён: события 'close' в discord.py не существует (агент сверил
        # с исходниками 2.4.0) — хендлер никогда не вызывался; disconnect покрывает on_disconnect.

    # ------------------------------------------------------------------
    # Startup notification
    # ------------------------------------------------------------------

    async def send_startup_notification(self):
        """Collects statistics and sends startup notification."""
        stop_reason = RestartHelper.load_stop_reason()

        startup_data = {
            'stop_reason': stop_reason,
            'timezone_region': getattr(Config, "TIMEZONE_REGION", DEFAULT_TIMEZONE_REGION),
            'disable_logger': Config.DISABLE_LOGGER,
            'use_auto_restart': Config.USE_AUTO_RESTART,
            'auto_restart_interval': Config.AUTO_RESTART_INTERVAL_MINUTES,
            'restart_schedule_enabled': RestartScheduleManager.is_enabled(),
            'restart_schedule_info': RestartScheduleManager.get_info_display(),
            'modules_status': dict(self._module_status),
            'module_errors': dict(self._module_errors),
            'is_windows': getattr(Config, 'IS_WINDOWS', False),
            'assets_storage_mode': getattr(Config, 'ASSETS_STORAGE_MODE', 'remote'),
        }

        if self.protection_module:
            protected_channels = await self.protection_module.get_protected_channels()
            startup_data['protected_count'] = len(protected_channels)
        else:
            startup_data['protected_count'] = 0

        startup_data['vk_wall_count'] = len(self.groups)
        
        if self.vk_live_manager:
            vk_live_configs = await self.vk_live_manager.get_monitored_configs()
            startup_data['vk_live_count'] = len(vk_live_configs)
        else:
            startup_data['vk_live_count'] = 0

        youtube_manager = getattr(self, "youtube_manager", None)
        rutube_manager = getattr(self, "rutube_manager", None)

        youtube_live_count = youtube_video_count = 0
        youtube_api_count = youtube_rss_count = 0
        if youtube_manager:
            yt_configs = await youtube_manager.get_monitored_configs()
            _register_config_secrets(yt_configs, "api_key")
            for m in yt_configs:
                if (m.get('monitor_live', True) if isinstance(m, dict) else getattr(m, 'monitor_live', True)):
                    youtube_live_count += 1
                if (m.get('monitor_video', True) if isinstance(m, dict) else getattr(m, 'monitor_video', True)):
                    youtube_video_count += 1
                # Tracking type: by API token or pure RSS
                from modules_utils.core.type_utils import resolve_env_reference
                api_key = resolve_env_reference(
                    m.get('api_key', None) if isinstance(m, dict) else getattr(m, 'api_key', None)
                )
                if api_key or Config.YOUTUBE_API_KEY:
                    youtube_api_count += 1
                else:
                    youtube_rss_count += 1
        startup_data['youtube_live_count'] = youtube_live_count
        startup_data['youtube_video_count'] = youtube_video_count
        startup_data['youtube_api_count'] = youtube_api_count
        startup_data['youtube_rss_count'] = youtube_rss_count

        rutube_live_count = rutube_video_count = 0
        if rutube_manager:
            rt_configs = await rutube_manager.get_monitored_configs()
            for m in rt_configs:
                if (m.get('monitor_live', True) if isinstance(m, dict) else getattr(m, 'monitor_live', True)):
                    rutube_live_count += 1
                if (m.get('monitor_video', True) if isinstance(m, dict) else getattr(m, 'monitor_video', True)):
                    rutube_video_count += 1
        startup_data['rutube_live_count'] = rutube_live_count
        startup_data['rutube_video_count'] = rutube_video_count

        # Все get_monitored_configs обращаются к JSON/SQLite — запускаем их
        # параллельно, а не пятью последовательными await.
        (
            twitch_count,
            kick_count,
            vk_com_count,
            goodgame_count,
            vk_assets_count,
        ) = await asyncio.gather(
            _manager_count(self.twitch_live_manager),
            _manager_count(self.kick_live_manager),
            _manager_count(self.vk_com_live_manager),
            _manager_count(self.goodgame_live_manager),
            _manager_count(self.vk_asset_manager),
        )
        startup_data['twitch_count'] = twitch_count
        startup_data['kick_count'] = kick_count
        startup_data['vk_com_count'] = vk_com_count
        startup_data['goodgame_count'] = goodgame_count
        startup_data['vk_assets_count'] = vk_assets_count

        # Human-readable Twitch check type
        twitch_enabled = Config.ENABLE_TWITCH_LIVE_MONITORING
        has_twitch_keys = bool(Config.TWITCH_CLIENT_ID and Config.TWITCH_CLIENT_SECRET)
        use_scraper_primary = getattr(Config, "TWITCH_USE_SCRAPER_PRIMARY", True)

        if twitch_enabled:
            if has_twitch_keys:
                if use_scraper_primary:
                    twitch_check_type = BotStrings.STARTUP_TWITCH_CHECK_GQL_API
                else:
                    twitch_check_type = BotStrings.STARTUP_TWITCH_CHECK_API
            else:
                twitch_check_type = BotStrings.STARTUP_TWITCH_CHECK_NO_KEYS
        else:
            twitch_check_type = ""

        startup_data['twitch_check_type'] = twitch_check_type

        if self.trello_module:
            # get_trello_boards() делает синхронный HTTP/файловый вызов.
            trello_boards = await asyncio.to_thread(get_trello_boards)
            startup_data['trello_count'] = len(trello_boards)
        else:
            startup_data['trello_count'] = 0

        startup_data['div2_wendors_week_count'] = 1 if self.div2_wendors_week_module else 0
        startup_data['role_dependency_count'] = (
            len(self.role_dependency_module.dependencies) if self.role_dependency_module else 0
        )
        startup_data['channel_notify_count'] = (
            len(self.channel_notify_module.chains) if getattr(self, "channel_notify_module", None) else 0
        )

        await DiscordLogger.send_startup_notification(startup_data)

    # ------------------------------------------------------------------
    # Main run loop
    # ------------------------------------------------------------------

    async def _shutdown_runtime_after_failure(self, reason: str) -> None:
        """Stop a partially initialized runtime and request a clean supervisor restart."""
        self._started = False
        self._runtime_initialized = False
        try:
            if not self._graceful_exit_in_progress:
                self._graceful_exit_in_progress = True
                RestartHelper.save_stop_reason(reason)
                RestartHelper._restart_requested = True
                RestartHelper._delay_before_start = RUNTIME_FAILURE_RESTART_DELAY_SEC
            await self.stop(reason=reason)
        except Exception as stop_err:
            safe_reason = sanitize_error(stop_err) or type(stop_err).__name__
            try:
                await send_to_any_log(
                    "critical",
                    BotStrings.LOG_RUNTIME_CLEANUP_FAILED.format(error=safe_reason),
                    emoji=LogEmojis.CRITICAL,
                    targets=["console", "file"],
                )
            except Exception:
                pass
        finally:
            # stop() contains several best-effort cleanup steps. Repeat the
            # essential task/client cleanup if one of them raised prematurely.
            self._started = False
            try:
                await cancel_all_tracked_tasks()
            except Exception as cleanup_err:
                log_suppressed_exception(cleanup_err, "startup/bot.py:_shutdown_runtime_after_failure:tasks")
            try:
                from modules_utils.system.task_scheduler import scheduler
                await scheduler.stop_all()
            except Exception as cleanup_err:
                log_suppressed_exception(cleanup_err, "startup/bot.py:_shutdown_runtime_after_failure:scheduler")
            try:
                if self.discord_client and not self.discord_client.is_closed():
                    await self.discord_client.close()
            except Exception as cleanup_err:
                log_suppressed_exception(cleanup_err, "startup/bot.py:_shutdown_runtime_after_failure:client")

    async def _run_runtime(self) -> None:
        """Run initialization once and never leave a failed half-start alive."""
        current_task = asyncio.current_task()
        try:
            await self.run()
            if not self._graceful_exit_in_progress:
                self._runtime_initialized = True
        except asyncio.CancelledError:
            # stop() clears _started before cancelling tracked tasks. A cancel
            # while still marked started is unexpected and needs the same
            # cleanup as an ordinary initialization exception.
            if self._started and not self._graceful_exit_in_progress:
                await self._shutdown_runtime_after_failure(
                    str(BotStrings.LOG_RUNTIME_INIT_CANCELLED)
                )
            raise
        except Exception as exc:
            safe_error = sanitize_error(exc) or type(exc).__name__
            reason = BotStrings.LOG_RUNTIME_INIT_FAILED.format(
                error_type=type(exc).__name__, error=safe_error
            )
            try:
                await send_to_any_log(
                    "critical", reason, emoji=LogEmojis.CRITICAL,
                    targets=["console", "file"],
                )
            except Exception as log_err:
                log_suppressed_exception(log_err, "startup/bot.py:_run_runtime:log")
            await self._shutdown_runtime_after_failure(reason)
        finally:
            if self._runtime_task is current_task:
                self._runtime_task = None

    async def run(self):
        """Main bot loop: loads groups and starts all modules."""
        # Фиксируем loop для корутин, создаваемых из to_thread-конфигов.
        set_main_loop()
        self.start_time = datetime.now(timezone.utc)

        # Инициализация и миграция SQLite кэша групп/аватаров
        try:
            await init_group_cache()
        except Exception as gc_err:
            print(BotStrings.LOG_STARTUP_GROUP_CACHE_ERROR_INITIALIZING_GROUP_CACHE.format(gc_err=gc_err))

        try:
            stats_manager.reset()
        except Exception as e:
            print(BotStrings.LOG_STARTUP_STATS_ERROR_RESETTING_STATISTICS_STARTUP.format(e=e))

        for _attempt in range(1, GROUP_LOAD_MAX_ATTEMPTS + 1):
            try:
                self.groups = await load_groups()
                break
            except Exception as e:
                safe_create_task(send_to_any_log("critical",
                    BotStrings.LOG_STARTUP_MSG_2905.format(_attempt=_attempt, e=e),
                    emoji=LogEmojis.CRITICAL, targets=["console", "file"]))
                if _attempt < GROUP_LOAD_MAX_ATTEMPTS:
                    await asyncio.sleep(GROUP_LOAD_RETRY_DELAY_SEC)
                else:
                    reason = BotStrings.LOG_STARTUP_GROUPS_LOAD_FAILED.format(error=e)
                    await self.request_graceful_restart(reason, delay=30.0)
                    return

        _register_config_secrets(self.groups, "vk_token")

        for group in self.groups:
            screen_name = group.get('platform_id')
            channel_id = group.get('discord_channel_id')
            if screen_name and channel_id:
                self.group_mappings[screen_name] = int(channel_id)
                channel = self.discord_client.get_channel(int(channel_id))
                channel_info = f"'{channel.name}' ({channel_id})" if channel else str(channel_id)
                safe_create_task(send_to_any_log("info", BotStrings.LOG_STARTUP_MSG_E70F.format(channel_info=channel_info, screen_name=screen_name),
                                                 emoji=LogEmojis.INFO, targets=["console", "file"]))
            else:
                safe_create_task(send_to_any_log("error",
                    BotStrings.LOG_STARTUP_SCREEN_NAME_CHANNEL_ID.format(v0=group.get('name')),
                    emoji=LogEmojis.ERROR, targets=["console", "file"]))

        if Config.ENABLE_VK_LIVE_MONITORING:
            try:
                from modules.integrations.streams.vk_live.live_config import load_live_configs
                live_configs = await load_live_configs()
                _register_config_secrets(live_configs, "vk_token")
                for live_config in live_configs:
                    screen_name = live_config.get('platform_id')
                    channel_id = live_config.get('discord_channel_id')
                    if screen_name and channel_id:
                        self.group_mappings[screen_name] = int(channel_id)
                        channel = self.discord_client.get_channel(int(channel_id))
                        channel_info = f"'{channel.name}' ({channel_id})" if channel else str(channel_id)
                        safe_create_task(send_to_any_log("info",
                            BotStrings.LOG_STARTUP_MSG_9B89.format(channel_info=channel_info, screen_name=screen_name),
                            emoji=LogEmojis.INFO, targets=["console", "file"]))
                    else:
                        safe_create_task(send_to_any_log("error",
                            BotStrings.LOG_STARTUP_SCREEN_NAME_CHANNEL_ID_9465.format(v0=live_config.get('name')),
                            emoji=LogEmojis.ERROR, targets=["console", "file"]))
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_STARTUP_MSG_346D.format(e=e),
                                                 emoji=LogEmojis.ERROR, targets=["console", "file"]))

        await self.discord_client.wait_until_ready()
        safe_create_task(send_to_any_log("info", BotStrings.LOG_CLIENT_READY,
                                         emoji=LogEmojis.CONNECTING, targets=["console", "file"]))

        try:
            from modules_utils.discord.webhook_manager import WebhookManager
            await WebhookManager.ensure_all_webhooks(self.discord_client)
        except Exception as wh_init_err:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_STARTUP_WEBHOOKS.format(wh_init_err=wh_init_err), emoji=LogEmojis.ERROR))

        # 1. Настраиваемая пауза перед запуском всех модулей мониторинга
        startup_delay = getattr(Config, "MODULES_STARTUP_DELAY_SECONDS", DEFAULT_MODULES_STARTUP_DELAY_SEC)
        if startup_delay and startup_delay > 0:
            safe_create_task(send_to_any_log(
                "info",
                BotStrings.LOG_STARTUP_MSG_3067.format(startup_delay=startup_delay),
                emoji=LogEmojis.CONNECTING,
                targets=["console", "file"]
            ))
            await asyncio.sleep(startup_delay)

        # 2. Запуск модулей мониторинга постов VK
        if Config.ENABLE_VK_WALL_MONITORING and self.vk_wall_manager:
            try:
                await self.vk_wall_manager.start()
                self._expected_monitor_tasks += len(self.groups)
            except Exception as exc:
                self._mark_module_failure("posts", exc, monitor=True)
                safe_create_task(send_to_any_log(
                    "error",
                    BotStrings.LOG_STARTUP_ERROR_STARTING_VK_WALL_MANAGER.format(
                        e=sanitize_error(exc) or type(exc).__name__
                    ),
                    emoji=LogEmojis.ERROR,
                ))

        # 3. Запуск автономных модулей (Standalone)
        for attr in self.STANDALONE_MODULE_ATTRS:
            module = getattr(self, attr, None)
            if module and hasattr(module, "start"):
                try:
                    await module.start()
                    if attr == "twitch_drops_module":
                        self._expected_monitor_tasks += 1
                except Exception as exc:
                    status_key = self._standalone_status_keys[attr]
                    self._mark_module_failure(status_key, exc, monitor=attr == "twitch_drops_module")
                    safe_create_task(send_to_any_log(
                        "error",
                        BotStrings.LOG_STARTUP_ERROR_STARTING_STANDALONE_MODULE.format(
                            attr=attr,
                            e=sanitize_error(exc) or type(exc).__name__,
                        ),
                        emoji=LogEmojis.ERROR,
                    ))

        # 4. Запуск менеджеров платформ (Live/Video/Streams)
        for attr_name, config_flag, _, _, _ in self.MANAGER_REGISTRY:
            manager = getattr(self, attr_name, None)
            if manager and hasattr(manager, "start"):
                try:
                    await manager.start()
                    if config_flag != "ENABLE_TRELLO_MODULE":
                        self._expected_monitor_tasks += len(getattr(manager, "monitors", {}) or {})
                        self._expected_monitor_tasks += int(getattr(manager, "startup_errors", 0) or 0)
                except Exception as exc:
                    status_key = self._manager_status_keys[attr_name]
                    self._mark_module_failure(status_key, exc, monitor=config_flag != "ENABLE_TRELLO_MODULE")
                    safe_create_task(send_to_any_log(
                        "error",
                        BotStrings.LOG_STARTUP_ERROR_STARTING_MANAGER.format(
                            attr_name=attr_name,
                            e=sanitize_error(exc) or type(exc).__name__,
                        ),
                        emoji=LogEmojis.ERROR,
                    ))

        from modules_utils.system.task_scheduler import scheduler
        self._monitor_start_incomplete = self._expected_monitor_tasks > 0 and not any(
            not task.done() for task in scheduler.tasks.values()
        )

        await self.send_startup_notification()

        # 6. Запуск фоновых служб и воркеров
        from modules_utils.system.heartbeat_manager import HeartbeatManager
        HeartbeatManager.start(self)

        from modules_utils.system.gateway_watchdog import GatewayWatchdog
        GatewayWatchdog.start(self)
        try:
            from modules_utils.system.silence_watchdog import get_silence_watchdog
            get_silence_watchdog().start()
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/bot.py:run:silence_watchdog")

        from modules_utils.system.restart_scheduler import RestartScheduleManager
        await RestartScheduleManager.start(self)

        from modules_utils.system.db_maintenance import DatabaseMaintenanceManager
        DatabaseMaintenanceManager.start_periodic_scheduler(interval_hours=DB_MAINTENANCE_INTERVAL_HOURS)

        safe_create_task(self._auto_restart_on_zero_monitors())
        safe_create_task(self._scheduled_periodic_restart())

        if Config.ENABLE_KICK_LIVE_MONITORING:
            try:
                from modules_utils.net.selenium_helper import SeleniumHelper
                safe_create_task(SeleniumHelper.run_periodic_cleanup_task())
            except Exception as e:
                print(BotStrings.LOG_STARTUP_SELENIUM_AUTO_CLEAN_FAILED_START_CLEANUP.format(e=e))

        # Mark successful initialization only after every service has started.
        # Subsequent on_ready events are reconnects, not fresh startups.
        self._runtime_initialized = True

        while True:
            await asyncio.sleep(MAIN_LOOP_IDLE_SLEEP_SEC)

    # ------------------------------------------------------------------
    # Maintenance workers
    # ------------------------------------------------------------------

    async def _auto_restart_on_zero_monitors(self):
        """Restarts bot if all monitors stopped."""
        from modules_utils.system.task_scheduler import scheduler

        startup_grace = getattr(Config, "ZERO_MONITORS_STARTUP_GRACE_SECONDS", 300) or 300
        if startup_grace > 0:
            await asyncio.sleep(startup_grace)

        check_interval = getattr(Config, "ZERO_MONITORS_CHECK_INTERVAL_SECONDS", 60) or 60
        restart_delay = getattr(Config, "ZERO_MONITORS_RESTART_DELAY_SECONDS", 30)
        try:
            restart_delay = float(restart_delay)
        except (TypeError, ValueError):
            restart_delay = 30.0
        if restart_delay < 0:
            restart_delay = 30.0
        while True:
            try:
                all_tasks = scheduler.tasks
                active_tasks = [name for name, t in all_tasks.items() if not t.done()]

                if not active_tasks and (all_tasks or self._monitor_errors or self._monitor_start_incomplete):
                    reason = str(BotStrings.LOG_ZERO_MONITORS_RESTART)
                    await send_to_any_log("critical", reason, emoji=LogEmojis.CRITICAL,
                                         targets=["console", "file"])
                    await self.request_graceful_restart(reason, delay=restart_delay)
            except Exception as e:
                print(BotStrings.LOG_STARTUP_AUTO_RESTART_ERROR_CHECK_LOOP.format(e=e))

            await asyncio.sleep(check_interval)

    async def _scheduled_periodic_restart(self):
        """Scheduled periodic restart."""
        from modules_utils.system.restart_scheduler import RestartScheduleManager
        if RestartScheduleManager.is_enabled():
            return

        if not Config.USE_AUTO_RESTART:
            return

        interval_min = Config.AUTO_RESTART_INTERVAL_MINUTES
        if not interval_min or interval_min <= 0:
            return

        interval_sec = interval_min * 60
        await send_to_any_log("info",
            BotStrings.LOG_SCHEDULED_RESTART.format(interval_min=interval_min, interval_sec=interval_sec),
            emoji=LogEmojis.INFO, targets=["console", "file"])

        await asyncio.sleep(interval_sec)

        if RestartScheduleManager.is_enabled():
            return

        reason = BotStrings.LOG_SCHEDULED_RESTART_REASON.format(interval_min=interval_min)
        await send_to_any_log("info", reason, emoji=LogEmojis.INFO, targets=["console", "file"])
        await self.request_graceful_restart(reason)

    # ------------------------------------------------------------------
    # Shutdown & Module Management
    # ------------------------------------------------------------------

    async def stop_all_modules(self):
        """Останавливает все активные фоновые мониторы, платформенные менеджеры и автономные модули."""
        if hasattr(self, "vk_wall_manager") and self.vk_wall_manager and hasattr(self.vk_wall_manager, "stop"):
            try:
                await self.vk_wall_manager.stop()
            except Exception as e:
                print(BotStrings.LOG_STARTUP_DEBUG_ERROR_STOPPING_VK_WALL_MANAGER.format(e=e))

        # Stop standalone modules
        for attr in self.STANDALONE_MODULE_ATTRS:
            module = getattr(self, attr, None)
            if module and hasattr(module, "stop"):
                try:
                    await module.stop()
                except Exception as e:
                    print(BotStrings.LOG_STARTUP_DEBUG_ERROR_STOPPING_STANDALONE_MODULE.format(attr=attr, e=e))

        # Stop managers
        for attr_name, _, _, _, _ in self.MANAGER_REGISTRY:
            manager = getattr(self, attr_name, None)
            if manager and hasattr(manager, "stop"):
                try:
                    await manager.stop()
                except Exception as e:
                    print(BotStrings.LOG_STARTUP_DEBUG_ERROR_STOPPING_MANAGER.format(attr_name=attr_name, e=e))

    async def stop(self, reason: str = None):
        """Stops bot and all modules."""
        self._started = False

        from modules_utils.system.task_scheduler import scheduler
        scheduler.set_stopping(True)

        from modules_utils.system.heartbeat_manager import HeartbeatManager
        HeartbeatManager.stop()

        try:
            from modules_utils.system.gateway_watchdog import GatewayWatchdog
            GatewayWatchdog.stop()
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/bot.py:stop")
        try:
            from modules_utils.system.silence_watchdog import get_silence_watchdog
            get_silence_watchdog().stop()
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/bot.py:stop:silence_watchdog")

        try:
            from modules_utils.system.restart_scheduler import RestartScheduleManager
            await RestartScheduleManager.stop()
        except Exception as e:
            print(BotStrings.LOG_STARTUP_DEBUG_ERROR_RESTARTSCHEDULEMANAGER_STOP.format(e=e))

        try:
            from modules_utils.system.db_maintenance import DatabaseMaintenanceManager
            await DatabaseMaintenanceManager.stop()
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/bot.py:stop")

        if reason:
            RestartHelper.save_stop_reason(reason)

        await self.stop_all_modules()

        await HttpClient.close_session()

        await cancel_all_tracked_tasks()

        await scheduler.stop_all()

        if self.discord_client:
            try:
                if getattr(self.discord_client, "loop", MISSING) is not MISSING:
                    if not self.discord_client.is_closed():
                        await self.discord_client.close()
                else:
                    await send_to_any_log("debug",
                        BotStrings.LOG_STARTUP_DISCORD_CLIENT_LOOP_NOT_INITIALIZED_CLOSE,
                        targets=["console"])
            except Exception as e:
                print(BotStrings.LOG_STARTUP_DEBUG_ERROR_CLOSING_DISCORD_CLIENT.format(e=e))

    # ------------------------------------------------------------------
    # Graceful restart / shutdown
    # ------------------------------------------------------------------

    async def request_graceful_restart(self, reason: str, delay: float = 0.0) -> None:
        """Graceful restart: stops bot and signals run_forever() to restart main()."""
        if self._graceful_exit_in_progress:
            return
        self._graceful_exit_in_progress = True

        await send_to_any_log("info",
            BotStrings.LOG_GRACEFUL_RESTART.format(reason=reason),
            emoji=LogEmojis.INFO, targets=["console", "file"])

        try:
            if self.discord_client and not self.discord_client.is_closed():
                await self.discord_client.change_presence(status=discord.Status.dnd, activity=None)
                await asyncio.sleep(GRACEFUL_RESTART_PRESENCE_DELAY_SEC)
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/bot.py:request_graceful_restart")

        RestartHelper.save_stop_reason(reason)
        RestartHelper._restart_requested = True
        RestartHelper._delay_before_start = max(0.0, delay)

        await asyncio.sleep(GRACEFUL_STOP_DELAY_SEC)
        await self.stop()

    async def request_graceful_shutdown(self, reason: str) -> None:
        """Graceful shutdown: stops bot without relaunching."""
        if self._graceful_exit_in_progress:
            return
        self._graceful_exit_in_progress = True

        await send_to_any_log("info",
            BotStrings.LOG_GRACEFUL_SHUTDOWN.format(reason=reason),
            emoji=LogEmojis.INFO, targets=["console", "file"])

        RestartHelper.save_stop_reason(reason)
        RestartHelper._shutdown_requested = True

        await asyncio.sleep(GRACEFUL_STOP_DELAY_SEC)
        await self.stop()
