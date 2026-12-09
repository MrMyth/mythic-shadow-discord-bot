# modules/integrations/vk_wall/monitor_manager.py
from modules_utils.streams.base_monitor_manager import BaseMonitorManager
from modules.integrations.vk_wall.monitor import GroupMonitor
from modules.integrations.vk_wall.database_wall import init_db, cleanup_old_posts
from settings.config import Config
from modules_utils.core.suppressed_log import log_suppressed_exception

class MonitorManager(BaseMonitorManager):
    def __init__(self, discord_bot):
        super().__init__(
            platform_name="VK Wall",
            monitor_class=GroupMonitor,
            discord_bot=discord_bot,
            config_dir_name="group_configs",
            enable_flag=Config.ENABLE_VK_WALL_MONITORING,
            db_init_func=init_db,
            db_cleanup_func=cleanup_old_posts
        )

    async def start_all(self):
        await super().start_all()
        if not self.is_running or not self.monitors:
            return
        # Координатор отправляет одно объединённое уведомление об использовании
        # локальных токенов после завершения первых проверок всех групп.
        from modules_utils.core.async_utils import safe_create_task
        safe_create_task(self._send_combined_local_token_notices())

    async def _send_combined_local_token_notices(self):
        try:
            from modules.integrations.vk_wall import polling_runners
            await polling_runners.send_combined_local_token_notices(self)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/integrations/vk_wall/monitor_manager.py:_send_combined_local_token_notices")

    async def stop(self):
        try:
            from modules.integrations.vk_wall.fallback_aggregator import VKGroupTokenFallbackAggregator
            VKGroupTokenFallbackAggregator.reset()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/integrations/vk_wall/monitor_manager.py:stop")
        await super().stop()
