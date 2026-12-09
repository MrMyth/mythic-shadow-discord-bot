# modules_utils/streams/base_monitor_manager.py
import os
import json
import asyncio
import aiofiles
from typing import List, Dict, Any, Type, Optional
from modules_utils.system.config_watcher import ConfigWatcher
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.files import get_config_path
from modules_utils.system.task_scheduler import scheduler
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.streams.base_stream_monitor import default_check_interval, resolve_check_interval

class BaseMonitorManager:
    """Базовый менеджер для управления любыми типами мониторов (посты, стримы и т.д.)."""
    
    def __init__(
        self, 
        platform_name: str, 
        monitor_class: Type, 
        discord_bot, 
        config_dir_name: str, 
        enable_flag: bool,
        db_init_func=None,
        db_cleanup_func=None,
        extra_init_args: Optional[Dict[str, Any]] = None
    ):
        self.platform_name = platform_name
        self.monitor_class = monitor_class
        self.discord_bot = discord_bot
        self.config_dir_name = config_dir_name
        self.enable_flag = enable_flag
        self.db_init_func = db_init_func
        self.db_cleanup_func = db_cleanup_func
        self.extra_init_args = extra_init_args or {}
        
        self.monitors: Dict[str, Any] = {}
        self.config_watcher = ConfigWatcher()
        self.is_running = False
        self.startup_errors = 0
        self._cleanup_task: Optional[asyncio.Task] = None

    async def get_monitored_configs(self) -> List[Dict[str, Any]]:
        """Returns currently monitored configs or loaded JSON configs if not started."""
        if self.monitors:
            return [getattr(m, "config", getattr(m, "group_config", {})) for m in self.monitors.values()]
        return await self._load_configs()

    @staticmethod
    def _validate_config_schema(data: dict, filename: str) -> List[str]:
        """Minimal config schema validation during load.
        Returns a list of warnings (empty list = ok)."""
        errors: List[str] = []

        # platform_id must be a non-empty string or integer
        pid = data.get("platform_id")
        if pid is not None:
            if isinstance(pid, bool) or not isinstance(pid, (str, int)):
                errors.append(f"platform_id must be a string or number, got: {type(pid).__name__}")
            elif isinstance(pid, int) and pid <= 0:
                errors.append(f"platform_id must be positive when numeric, got: {pid}")
            elif isinstance(pid, str) and not pid.strip():
                errors.append("platform_id must not be empty")

        # check_interval — numeric only
        if "check_interval" in data:
            ci = data["check_interval"]
            if not isinstance(ci, (int, float)):
                errors.append(f"check_interval must be a number, got: {type(ci).__name__} ({ci!r})")
            elif ci <= 0:
                errors.append(f"check_interval must be > 0, got: {ci}")

        # discord_channel_id — positive int or digit string
        if "discord_channel_id" in data:
            dcid = data["discord_channel_id"]
            if dcid is not None:
                if isinstance(dcid, str):
                    if not dcid.strip() or not dcid.strip().isdigit():
                        errors.append(f"discord_channel_id must be a non-empty digit string, got: {dcid!r}")
                elif isinstance(dcid, int):
                    if dcid <= 0:
                        errors.append(f"discord_channel_id must be a positive number, got: {dcid}")
                else:
                    errors.append(f"discord_channel_id must be a number or numeric string, got: {type(dcid).__name__}")

        # notify_stream_end является главным выключателем, stream_end_mode — только способом доставки.
        if "stream_end_mode" in data:
            raw_mode = data["stream_end_mode"]
            mode = raw_mode.strip().lower() if isinstance(raw_mode, str) else ""
            if not isinstance(raw_mode, str) or mode not in {"", "send_new", "edit_start", "none"}:
                errors.append(str(BotStrings.STREAM_END_MODE_INVALID))
            elif data.get("notify_stream_end") is True and mode == "none":
                errors.append(str(BotStrings.STREAM_END_MODE_CONFLICT))

        # vk_token — if present, must be string
        if "vk_token" in data:
            tok = data["vk_token"]
            if tok is not None and not isinstance(tok, str):
                errors.append(f"vk_token must be a string, got: {type(tok).__name__}")

        return errors

    async def start_all(self):
        """Database initialization and starting all monitors."""
        if not self.enable_flag or self.is_running:
            return

        self.is_running = True

        if self.db_init_func:
            await self.db_init_func()
        if self.db_cleanup_func:
            await self.db_cleanup_func()
            from modules_utils.core.async_utils import safe_create_task
            self._cleanup_task = safe_create_task(self._periodic_db_cleanup_loop())
        
        await self._load_and_start_monitors()
        
        config_path = get_config_path(self.config_dir_name)
        if config_path:
            self.config_watcher.watch_directory(config_path, self.reload_all)
            self.config_watcher.start()

    async def start(self):
        """Unified lifecycle method to start all monitors."""
        await self.start_all()

    async def stop(self):
        """Unified lifecycle method to stop all monitors."""
        await self.stop_all()

    async def _periodic_db_cleanup_loop(self):
        """Background loop for periodic database cleanup."""
        while self.is_running:
            try:
                await asyncio.sleep(24 * 3600)
                if self.is_running and self.db_cleanup_func:
                    await send_to_any_log("info", BotStrings.LOG_MONITOR_CLEANUP_RUNNING.format(platform_name=self.platform_name), emoji=LogEmojis.CLEANUP)
                    await self.db_cleanup_func()
            except asyncio.CancelledError:
                break
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_MONITOR_CLEANUP_ERROR.format(platform_name=self.platform_name, error=e), emoji=LogEmojis.ERROR)
                await asyncio.sleep(3600)

    async def _load_and_start_monitors(self):
        """Loads configs and creates monitors."""
        configs = await self._load_configs()
        for config in configs:
            platform_id = str(config.get("platform_id", ""))
            if not platform_id:
                continue
            
            if platform_id not in self.monitors:
                try:
                    await self.add_monitor(config)
                except Exception as exc:
                    self.startup_errors += 1
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_MONITOR_CONFIG_START_ERROR.format(
                            filename=platform_id,
                            platform_name=self.platform_name,
                            error=exc,
                        ),
                        emoji=LogEmojis.ERROR,
                    )
                    continue
                await asyncio.sleep(0.5)

        await send_to_any_log("info", BotStrings.LOG_MONITORS_STARTED.format(platform_name=self.platform_name, count=len(self.monitors)), emoji=LogEmojis.STARTUP)

    async def add_monitor(self, config: Dict[str, Any]):
        """Creates and registers a single monitor."""
        platform_id = str(config.get("platform_id", ""))
        if not platform_id:
            return

        # Повторное добавление того же platform_id раньше перезаписывало
        # запись, оставляя старый task/scheduler-запуск работать в фоне.
        if platform_id in self.monitors:
            await self.remove_monitor(platform_id)

        if self.discord_bot and hasattr(self.discord_bot, "bot") and self.discord_bot.bot and self.discord_bot.bot.is_ready():
            try:
                from modules_utils.discord.webhook_manager import WebhookManager
                await WebhookManager.ensure_config_webhook(self.discord_bot.bot, config)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/streams/base_monitor_manager.py:add_monitor")

        monitor = self.monitor_class(self.platform_name, config, self.discord_bot, **self.extra_init_args)
            
        self.monitors[platform_id] = monitor
        
        task_name = f"{self.platform_name}_{platform_id}"
        await scheduler.add_monitor(task_name, monitor.start(), restart_factory=monitor.start)

    async def reload_all(self):
        """Reload on configuration file changes."""
        await send_to_any_log("info", BotStrings.LOG_MONITORS_RELOADING.format(emoji=LogEmojis.CONFIG, platform_name=self.platform_name))
        
        configs = await self._load_configs()
        new_platform_ids = set()
        
        for config in configs:
            platform_id = str(config.get("platform_id", ""))
            if not platform_id:
                continue
            
            new_platform_ids.add(platform_id)
            
            if platform_id in self.monitors:
                monitor = self.monitors[platform_id]
                old_config = getattr(monitor, "config", getattr(monitor, "group_config", {}))
                
                if old_config != config:
                    if hasattr(monitor, "config"):
                        monitor.config = config
                    elif hasattr(monitor, "group_config"):
                        monitor.group_config = config
                        
                    fallback_interval = default_check_interval(getattr(monitor, "platform_name", ""))
                    
                    if hasattr(monitor, "check_interval"):
                        monitor.check_interval = resolve_check_interval(
                            config.get("check_interval", fallback_interval),
                            fallback_interval,
                        )
                    if hasattr(monitor, "send_channel_notification"):
                        monitor.send_channel_notification = config.get("send_channel_notification", True)
                    if hasattr(monitor, "monitor_live"):
                        monitor.monitor_live = config.get("monitor_live", True)
                    if hasattr(monitor, "monitor_video"):
                        monitor.monitor_video = config.get("monitor_video", True)
                    if hasattr(monitor, "create_discord_event"):
                        monitor.create_discord_event = config.get("create_discord_event", True)
                    if hasattr(monitor, "discord_channel_id"):
                        monitor.discord_channel_id = config.get("discord_channel_id")
                    if hasattr(monitor, "end_confirmation_checks"):
                        # Повторяем логику __init__ монитора: изменения в JSON
                        # раньше подхватывались только после рестарта монитора
                        try:
                            end_checks = int(config.get("end_confirmation_checks", 2))
                        except (TypeError, ValueError):
                            end_checks = 2
                        monitor.end_confirmation_checks = end_checks if end_checks > 0 else 2

                    if hasattr(monitor, "apply_config"):
                        monitor.apply_config(config)

                    if hasattr(monitor, "resolve_group_id"):
                        from modules_utils.core.async_utils import safe_create_task
                        safe_create_task(monitor.resolve_group_id())
            else:
                try:
                    await self.add_monitor(config)
                except Exception as exc:
                    self.startup_errors += 1
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_MONITOR_CONFIG_START_ERROR.format(
                            filename=platform_id,
                            platform_name=self.platform_name,
                            error=exc,
                        ),
                        emoji=LogEmojis.ERROR,
                    )

        for platform_id in list(self.monitors.keys()):
            if platform_id not in new_platform_ids:
                await self.remove_monitor(platform_id)

    async def remove_monitor(self, platform_id: str):
        """Stops and removes monitor."""
        if platform_id in self.monitors:
            monitor = self.monitors[platform_id]
            task_name = f"{self.platform_name}_{platform_id}"
            scheduler.mark_stopping(task_name)
            
            if hasattr(monitor, "active_streams_data") and hasattr(monitor, "platform_name"):
                try:
                    from modules_utils.discord.live_role_helper import LiveRoleHelper
                    for stream_id in list(monitor.active_streams_data.keys()):
                        await LiveRoleHelper.manage_role(
                            monitor.discord_bot,
                            getattr(monitor, "config", getattr(monitor, "group_config", {})),
                            monitor.platform_name,
                            stream_id,
                            assign=False,
                            generation=getattr(monitor, "_live_role_tokens", {}).get(stream_id),
                        )
                except Exception as e:
                    await send_to_any_log("error", BotStrings.LOG_MONITOR_ROLE_CLEAR_ERROR.format(error=e), emoji=LogEmojis.ERROR)

            await monitor.stop()
            
            config = getattr(monitor, "config", getattr(monitor, "group_config", {}))
            display_name = config.get("name", platform_id)
            
            task_name = f"{self.platform_name}_{platform_id}"
            await scheduler.remove_monitor(task_name)
            del self.monitors[platform_id]
            await send_to_any_log("success", BotStrings.LOG_MONITOR_REMOVED.format(platform_name=self.platform_name, display_name=display_name, platform_id=platform_id), emoji=LogEmojis.SUCCESS)

    async def stop_all(self):
        """Full stop of all monitors."""
        self.is_running = False
        self.config_watcher.stop()

        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_MONITOR_CLEANUP_TASK_STOP_ERROR.format(platform_name=self.platform_name, error=e), emoji=LogEmojis.ERROR)
            self._cleanup_task = None

        for platform_id in list(self.monitors.keys()):
            await self.remove_monitor(platform_id)
        
        await send_to_any_log("info", BotStrings.LOG_MONITORS_STOPPED.format(platform_name=self.platform_name), emoji=LogEmojis.INFO)

    async def _load_configs(self) -> List[Dict[str, Any]]:
        """Loads JSON configs from directory."""
        configs = []
        config_dir = get_config_path(self.config_dir_name)
        if not config_dir or not os.path.exists(config_dir):
            return configs

        filenames = await asyncio.to_thread(os.listdir, config_dir)
        for filename in filenames:
            if filename.endswith('.json'):
                file_path = os.path.join(config_dir, filename)
                try:
                    async with aiofiles.open(file_path, 'r', encoding='utf-8') as f:
                        content = await f.read()
                        data = json.loads(content)
                        # JSON может быть списком/строкой — .get у них отсутствует.
                        if not isinstance(data, dict):
                            await send_to_any_log(
                                "warning",
                                BotStrings.LOG_MONITOR_CONFIG_SCHEMA_WARNING.format(
                                    filename=filename,
                                    platform_name=self.platform_name,
                                    error="config root must be a JSON object",
                                ),
                                emoji=LogEmojis.WARNING,
                            )
                            continue
                        if data.get('platform_id'):
                            schema_errors = self._validate_config_schema(data, filename)
                            if schema_errors:
                                for err in schema_errors:
                                    await send_to_any_log("warning", BotStrings.LOG_MONITOR_CONFIG_SCHEMA_WARNING.format(filename=filename, platform_name=self.platform_name, error=err), emoji=LogEmojis.WARNING)
                                continue
                            configs.append(data)
                except Exception as e:
                    await send_to_any_log("error", BotStrings.LOG_MONITOR_CONFIG_LOAD_ERROR.format(filename=filename, platform_name=self.platform_name, error=e), emoji=LogEmojis.ERROR)
        return configs
