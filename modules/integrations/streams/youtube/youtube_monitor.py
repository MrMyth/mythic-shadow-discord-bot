# modules/integrations/streams/youtube/youtube_monitor.py
from __future__ import annotations
import copy
import time
from typing import Dict, Any, Optional, List

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase
from modules_utils.core.type_utils import resolve_env_reference

from modules.integrations.streams.youtube.api_client import YouTubeApiClient
from modules.integrations.streams.youtube.resolver import YouTubeStreamResolver


class YouTubeMonitor(BaseStreamMonitor):
    """
    Объединенный монитор YouTube для отслеживания стримов и видео.
    Использует RSS ленту канала для мгновенного и надежного получения видео без лимитов и 403 Forbidden,
    а затем проверяет детальный статус live-вещания через Videos API (сверхнизкая квота, нет ошибок поиска).
    """

    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)
        self.api_key = self._resolve_api_key(config)

        # Настройки из конфига + Глобальные флаги
        self.monitor_live = config.get("monitor_live", True)
        self.monitor_video = config.get("monitor_video", True)

        # Декомпозированные сервисы
        self.api_client = YouTubeApiClient(self.api_key)
        self.resolver = YouTubeStreamResolver(self.api_client)

        # Кэш для минимизации сетевых запросов в рамках одной итерации (live + video)
        self._cached_items: List[Dict[str, Any]] = []
        self._cache_time: float = 0.0

    @staticmethod
    def _resolve_api_key(config: Dict[str, Any]) -> Optional[str]:
        return resolve_env_reference(config.get("api_key")) or Config.YOUTUBE_API_KEY

    def apply_config(self, config: Dict[str, Any]) -> None:
        new_key = self._resolve_api_key(config)
        if new_key != self.api_key:
            self.api_key = new_key
            self.api_client = YouTubeApiClient(self.api_key)
            self.resolver = YouTubeStreamResolver(self.api_client)
            self._cached_items = []
            self._cache_time = 0.0

    @property
    def _api_error_reported(self) -> bool:
        return self.api_client.error_reported

    @_api_error_reported.setter
    def _api_error_reported(self, val: bool):
        self.api_client.mark_error_reported(val)

    async def _fetch_latest_youtube_items(self) -> List[Dict[str, Any]]:
        """
        Получает последние видео/стримы через объединённый резолвер (API + RSS).
        Результаты кэшируются на 30 секунд для предотвращения дублирующих запросов.
        """
        now = time.time()
        if self._cache_time > 0 and (now - self._cache_time < 30.0):
            return copy.deepcopy(self._cached_items)

        # Кэш НЕ обнуляем до запроса: раньше при исключении в resolve_items
        # на 30 сек кэшировался пустой результат («явный оффлайн») вместо ретрая.

        # Получаем ID активных стримов из БД и памяти
        active_db_ids = []
        try:
            active_db_ids = await self.get_active_streams_from_db()
        except Exception as e:
            await send_to_any_log(
                "warning",
                BotStrings.LOG_YOUTUBE_YOUTUBE.format(self_platform_id=self.platform_id, e=e),
                emoji=LogEmojis.WARNING
            )

        active_memory_ids = list(self.active_streams_data.keys())
        all_active_ids = list(set(active_db_ids + active_memory_ids))
        default_author = self.config.get('name', self.platform_id)

        items = await self.resolver.resolve_items(
            channel_id=self.platform_id,
            default_author=default_author,
            all_active_ids=all_active_ids,
            active_memory_streams=self.active_streams_data,
            detect_live=self.monitor_live,
        )

        if not isinstance(items, list):
            raise TypeError("YouTube resolver returned a non-list result")

        # Храня отдельную копию, не позволяем потребителям live/video-результатов
        # мутировать кэш. Пустой успешный результат тоже кэшируется на 30 секунд;
        # исключение выше не меняет _cache_time и поэтому не кэшируется.
        self._cached_items = copy.deepcopy(items)
        self._cache_time = time.time()
        return items

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает список текущих активных стримов с YouTube."""
        if not self.monitor_live:
            return []

        items = await self._fetch_latest_youtube_items()
        streams = []
        for item in items:
            if item.get("is_live"):
                streams.append({
                    "stream_id": item["video_id"],
                    "title": item["title"],
                    "url": f"https://www.youtube.com/watch?v={item['video_id']}",
                    "author": item["author"],
                    "description": item["description"],
                    "image": item["image"]
                })
        return streams

    async def _check_status(self, force_end: bool = False):
        """Проверяет статус стримов и новых видео внутри общего check-lock."""
        if self.monitor_live:
            await super()._check_status(force_end=force_end)

        if self.monitor_video:
            await self._check_videos()

    async def fetch_current_videos(self) -> List[Dict[str, Any]]:
        """Получает список текущих опубликованных видео с YouTube."""
        if not self.monitor_video:
            return []

        items = await self._fetch_latest_youtube_items()
        videos = []
        for item in items:
            if not item.get("is_live"):
                videos.append({
                    "video_id": item["video_id"],
                    "title": item["title"],
                    "url": f"https://www.youtube.com/watch?v={item['video_id']}",
                    "author": item["author"],
                    "description": item["description"],
                    "image": item["image"]
                })
        return videos
