# modules/integrations/streams/vk_live/live_monitor.py
from typing import Dict, Any, Optional, List
from constants.strings import BotStrings
from constants.base import VKAPI
from modules_utils.net.vk_api_client import VKApiClient
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase

class LiveMonitor(BaseStreamMonitor):
    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает список текущих активных стримов с VK."""
        resp = await VKApiClient.get_live_status(self.platform_id)
        if not resp or not isinstance(resp, dict) or "data" not in resp:
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                ))
            )

        api_streams = resp.get("data", {}).get("streams", [])
        channel_user = resp.get("data", {}).get("user", {}) or resp.get("data", {}).get("channel", {}).get("user", {})
        channel_avatar = channel_user.get("avatarUrl") or channel_user.get("avatar")
        streams = []
        
        for stream in api_streams:
            if stream.get("isOnline") and not stream.get("isEnded"):
                stream_id = str(stream.get("id"))
                stream_avatar = stream.get("user", {}).get("avatarUrl") or stream.get("author", {}).get("avatarUrl") or channel_avatar
                streams.append({
                    "stream_id": stream_id,
                    "title": stream.get("title") or str(BotStrings.VK_COM_DEFAULT_LIVE_TITLE),
                    "url": f"https://{VKAPI.BASE_URL_VK_LIVE}/{self.platform_id}",
                    "game": stream.get("category", {}).get("title", ""),
                    "viewers": stream.get("count", {}).get("viewers", 0),
                    "author": self.platform_id,
                    "image": stream.get("previewUrl") or stream.get("preview_url"),
                    "avatar": stream_avatar
                })
        return streams

    # Методы БД теперь наследуются от BaseStreamMonitor и используют db_helper
