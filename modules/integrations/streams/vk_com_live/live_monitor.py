# modules/integrations/streams/vk_com_live/live_monitor.py
from typing import Dict, Any, Optional, List
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase
from modules_utils.core.suppressed_log import log_suppressed_exception

class VKComLiveMonitor(BaseStreamMonitor):
    """Монитор стримов (трансляций) для VK.com (группы и профили)."""

    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)
        self._owner_id: Optional[int] = None

    async def resolve_owner_id(self) -> Optional[int]:
        """Разрешает screen_name в числовой owner_id (отрицательный для групп, положительный для профилей)."""
        if self._owner_id is not None:
            return self._owner_id
            
        from modules_utils.net.vk_api_client import VKApiClient
        try:
            # Сначала проверяем, является ли platform_id уже числом
            val = int(self.platform_id)
            self._owner_id = val
            return val
        except (ValueError, TypeError) as _exc:
            log_suppressed_exception(_exc, "modules/integrations/streams/vk_com_live/live_monitor.py:resolve_owner_id")

        owner_id = await VKApiClient.get_group_id(self.platform_id, session=self.session)
        if owner_id is not None:
            self._owner_id = owner_id
            return owner_id
            
        return None

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает список активных трансляций через VK API video.get."""
        owner_id = await self.resolve_owner_id()
        if owner_id is None:
            await send_to_any_log(
                "error",
                BotStrings.LOG_LIVE_MONITOR_VK_COM_LIVE_FAILED_RESOLVE.format(self_platform_id=self.platform_id),
                emoji=LogEmojis.ERROR
            )
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                ))
            )

        from modules_utils.net.vk_api_client import VKApiClient
        return await VKApiClient.get_vk_com_live_streams(
            owner_id=owner_id,
            session=self.session
        )
