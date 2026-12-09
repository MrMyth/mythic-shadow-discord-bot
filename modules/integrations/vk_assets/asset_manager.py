# modules/integrations/vk_assets/asset_manager.py
from typing import List, Dict
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules.integrations.vk_assets.asset_config import load_asset_configs
from modules.integrations.vk_assets.asset_monitor import VKAssetMonitor
from modules.integrations.vk_assets.asset_database import init_assets_db, cleanup_old_assets
from modules_utils.system.config_watcher import ConfigWatcher
from modules_utils.core.files import get_config_path

from modules_utils.system.task_scheduler import scheduler

class VKAssetManager:
    """Менеджер для управления мониторами ассетов ВК."""
    
    def __init__(self, discord_bot):
        self.discord_bot = discord_bot
        self.monitors: Dict[str, VKAssetMonitor] = {}
        self.config_watcher = ConfigWatcher()
        self.is_running = False

    async def get_monitored_configs(self) -> List[dict]:
        """Returns active configs or loaded configs from disk."""
        if self.monitors:
            return [getattr(m, "config", {}) for m in self.monitors.values()]
        return await load_asset_configs() or []

    async def start_all(self):
        """Запускает мониторинг ассетов для всех настроенных групп."""
        if not Config.ENABLE_VK_ASSETS_MONITORING or self.is_running:
            return

        self.is_running = True
        await init_assets_db()
        retention_days = Config.RETENTION_MODULES_DAYS
        if retention_days is None or retention_days <= 0:
            retention_days = 90
        await cleanup_old_assets(retention_days)
        
        await self._load_and_start_monitors()
        
        # Запускаем отслеживание изменений в конфигах
        config_path = get_config_path("vk_asset_configs")
        self.config_watcher.watch_directory(config_path, self.reload_all)
        self.config_watcher.start()

    async def start(self):
        """Unified lifecycle method."""
        await self.start_all()

    async def stop(self):
        """Unified lifecycle method."""
        await self.stop_all()

    async def _load_and_start_monitors(self):
        configs = await load_asset_configs()
        if not configs:
            return

        for config in configs:
            platform_id = str(config.get("platform_id", ""))
            if not platform_id:
                continue
            
            if platform_id not in self.monitors:
                monitor = VKAssetMonitor(config, self.discord_bot)
                self.monitors[platform_id] = monitor
                await scheduler.add_monitor(f"VKAssets_{platform_id}", monitor.start(), restart_factory=monitor.start)
                await send_to_any_log("info", BotStrings.VK_ASSET_MONITOR_STARTED.format(name=config.get('name', platform_id)), emoji=LogEmojis.INFO)

    async def reload_all(self):
        """Перезагружает конфигурации и обновляет мониторы."""
        await send_to_any_log("info", BotStrings.VK_ASSET_MONITOR_RELOAD, emoji=LogEmojis.CONFIG)
        
        configs = await load_asset_configs()
        new_platform_ids = set()
        
        for config in configs:
            platform_id = str(config.get("platform_id", ""))
            if not platform_id:
                continue
            
            new_platform_ids.add(platform_id)
            
            if platform_id in self.monitors:
                # VKAssetMonitor копирует настройки (интервалы, каналы) из конфига
                # в поля при __init__, поэтому простая подмена .config не применялась.
                # Пересоздаём монитор с новым конфигом.
                old_monitor = self.monitors[platform_id]
                await old_monitor.stop()
                await scheduler.remove_monitor(f"VKAssets_{platform_id}")
                monitor = VKAssetMonitor(config, self.discord_bot)
                self.monitors[platform_id] = monitor
                await scheduler.add_monitor(f"VKAssets_{platform_id}", monitor.start(), restart_factory=monitor.start)
                await send_to_any_log("success", BotStrings.VK_ASSET_MONITOR_ADDED.format(name=config.get('name', platform_id)), emoji=LogEmojis.SUCCESS)
            else:
                # Создаем новый монитор
                monitor = VKAssetMonitor(config, self.discord_bot)
                self.monitors[platform_id] = monitor
                await scheduler.add_monitor(f"VKAssets_{platform_id}", monitor.start(), restart_factory=monitor.start)
                await send_to_any_log("success", BotStrings.VK_ASSET_MONITOR_ADDED.format(name=config.get('name', platform_id)), emoji=LogEmojis.SUCCESS)

        # Удаляем мониторы, которых больше нет в конфигах
        for platform_id in list(self.monitors.keys()):
            if platform_id not in new_platform_ids:
                monitor = self.monitors[platform_id]
                display_name = getattr(monitor, "config", {}).get("name", platform_id)
                await monitor.stop()
                await scheduler.remove_monitor(f"VKAssets_{platform_id}")
                del self.monitors[platform_id]
                await send_to_any_log("success", BotStrings.VK_ASSET_MONITOR_REMOVED.format(name=display_name, platform_id=platform_id), emoji=LogEmojis.SUCCESS)

    async def stop_all(self):
        """Останавливает все мониторы."""
        if not self.is_running:
            return
        self.is_running = False
        self.config_watcher.stop()
        for monitor in self.monitors.values():
            await monitor.stop()
        self.monitors.clear()
        await send_to_any_log("info", BotStrings.VK_ASSET_MONITOR_ALL_STOPPED, emoji=LogEmojis.INFO)
