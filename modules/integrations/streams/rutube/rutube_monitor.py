# modules/integrations/streams/rutube/rutube_monitor.py
import time
from typing import Dict, Any, Optional, List
from constants.strings import BotStrings
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase

# Стримы и видео на Rutube берутся из одного и того же ответа API
# (person/{id}/), поэтому кэшируем "сырые" результаты на короткое время, чтобы
# check_status() не делал два одинаковых HTTP-запроса подряд (fetch_current_streams
# + fetch_current_videos) в рамках одного цикла проверки.
_RAW_RESPONSE_TTL_SECONDS = 10

class RutubeMonitor(BaseStreamMonitor):
    """
    Объединенный монитор Rutube для отслеживания стримов и видео.
    """
    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)
        
        # Настройки из конфига + Глобальные флаги
        self.monitor_live = config.get("monitor_live", True)
        self.monitor_video = config.get("monitor_video", True)

        self._raw_response_cache: Optional[Dict[str, Any]] = None
        self._raw_response_cache_time: float = 0.0

    async def _fetch_person_data(self) -> Optional[Dict[str, Any]]:
        """Запрашивает (с коротким кэшем) общий ответ API Rutube для канала.

        Используется и стримами, и видео — без кэша каждый цикл check_status()
        делал бы этот запрос дважды подряд впустую.
        """
        now = time.monotonic()
        if self._raw_response_cache is not None and (now - self._raw_response_cache_time) < _RAW_RESPONSE_TTL_SECONDS:
            return self._raw_response_cache

        from modules_utils.net.http_client import HttpClient
        url = f"https://rutube.ru/api/video/person/{self.platform_id}/"
        data = await HttpClient.get(url)
        self._raw_response_cache = data if isinstance(data, dict) else None
        self._raw_response_cache_time = now
        return self._raw_response_cache

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает список текущих активных стримов с Rutube."""
        if not self.monitor_live:
            return []

        data = await self._fetch_person_data()
        if not data:
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                ))
            )

        streams = []
        results = data.get("results", [])
        for item in results:
            if item.get("is_livestream") and not item.get("is_ended"):
                stream_id = str(item.get("id"))
                author_obj = item.get("author", {})
                author_avatar = author_obj.get("avatar_url") if isinstance(author_obj, dict) else None
                streams.append({
                    "stream_id": stream_id,
                    "title": item.get("title", "Rutube Live"),
                    "url": item.get("video_url") or f"https://rutube.ru/video/{stream_id}/",
                    "author": (item.get("author") or {}).get("name", self.platform_id),
                    "game": (item.get("category") or {}).get("title", ""),
                    "viewers": item.get("viewers_count", 0),
                    "image": item.get("thumbnail_url"),
                    "avatar": author_avatar
                })
        return streams

    async def _check_status(self, force_end: bool = False):
        """Добавляем проверку видео внутри общего check-lock."""
        if self.monitor_live:
            await super()._check_status(force_end=force_end)
        
        if self.monitor_video:
            await self._check_videos()

    async def fetch_current_videos(self) -> List[Dict[str, Any]]:
        """Получает список текущих видео с Rutube."""
        if not self.monitor_video:
            return []

        data = await self._fetch_person_data()
        if not data:
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                ))
            )

        videos = []
        results = data.get("results", [])
        display_name = self.config.get('name', self.platform_id)
        for item in results:
            if not item.get("is_livestream"):
                video_id = str(item.get("id"))
                author_obj = item.get("author", {})
                author_avatar = author_obj.get("avatar_url") if isinstance(author_obj, dict) else None
                videos.append({
                    "video_id": video_id,
                    "title": item.get("title", ""),
                    "url": item.get("video_url") or f"https://rutube.ru/video/{video_id}/",
                    "author": (item.get("author") or {}).get("name", display_name),
                    "image": item.get("thumbnail_url"),
                    "avatar": author_avatar,
                    "description": item.get("description", "")
                })
        return videos
