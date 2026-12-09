# modules/integrations/streams/youtube/api_client.py
from __future__ import annotations
import asyncio
from typing import Dict, Any, Optional, List

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.net.http_client import HttpClient


def pick_best_thumbnail(thumbnails: Any, video_id: str) -> str:
    """
    Выбирает thumbnail с максимальным разрешением (по площади).
    Не даёт понизить качество до 480p, если доступно 1280p (maxres).
    """
    fallback = f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
    if not isinstance(thumbnails, dict):
        return fallback

    best_url = None
    best_area = -1
    for meta in thumbnails.values():
        if not isinstance(meta, dict):
            continue
        url = meta.get("url")
        if not url:
            continue
        area = (meta.get("width") or 0) * (meta.get("height") or 0)
        if area > best_area:
            best_area = area
            best_url = url

    return best_url or fallback


class YouTubeApiClient:
    """
    Клиент для взаимодействия с официальным YouTube Data API v3.
    Использует playlistItems для получения свежих видео (UU-плейлист)
    и Videos API для детализации статуса (liveBroadcastContent, thumbnails).
    """

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key
        self._api_error_reported: bool = False

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)

    async def fetch_uploads_playlist_items(
        self,
        channel_id: str,
        default_author: str,
        max_results: int = 15
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Запрашивает последние видео канала через playlistItems плейлиста загрузок (UU...).
        Квота: всего 1 единица квоты (в 100 раз дешевле search API).
        """
        if not self.api_key:
            return None

        uploads_playlist_id = "UU" + channel_id[2:] if (channel_id and channel_id.startswith("UC")) else channel_id
        playlist_url = "https://www.googleapis.com/youtube/v3/playlistItems"
        params = {
            "part": "snippet",
            "playlistId": uploads_playlist_id,
            "maxResults": max_results,
            "key": self.api_key
        }

        try:
            api_data = await HttpClient.get(
                playlist_url,
                params=params,
                suppress_errors=True,
                error_level="warning"
            )
            if api_data and isinstance(api_data, dict) and "items" in api_data:
                items = []
                for item in api_data.get("items", []):
                    snippet = item.get("snippet", {})
                    resource_id = snippet.get("resourceId", {})
                    video_id = resource_id.get("videoId")
                    if not video_id:
                        continue
                    title = snippet.get("title", "")
                    author = snippet.get("channelTitle", default_author)
                    description = snippet.get("description", "")

                    image_url = pick_best_thumbnail(
                        snippet.get("thumbnails", {}), video_id
                    )

                    items.append({
                        "video_id": video_id,
                        "title": title,
                        "author": author,
                        "description": description,
                        "image": image_url,
                        "is_live": False
                    })

                if not self._api_error_reported:
                    await send_to_any_log(
                        "success",
                        BotStrings.YOUTUBE_API_FETCH_SUCCESS.format(channel_id=channel_id),
                        emoji=LogEmojis.SUCCESS
                    )
                return items
        except Exception as e:
            await send_to_any_log(
                "info",
                BotStrings.YOUTUBE_API_FETCH_FALLBACK.format(channel_id=channel_id, error=e),
                emoji=LogEmojis.INFO,
                targets=["console", "file"],
                exc_info=False,
            )
        return None

    async def fetch_videos_details(
        self,
        video_ids: List[str],
        default_author: str
    ) -> Optional[Dict[str, Dict[str, Any]]]:
        """
        Уточняет статус видео через Videos API (liveBroadcastContent, liveStreamingDetails).
        Возвращает словарь {video_id: metadata_dict}.
        """
        if not self.api_key or not video_ids:
            return None

        videos_url = "https://www.googleapis.com/youtube/v3/videos"
        # Отсутствие item в успешном ответе означает deleted/private, а не none.
        # Неудачный чанк тоже остаётся unknown: resolver не должен завершать
        # ранее активный стрим по неполному ответу.
        unique_ids = list(dict.fromkeys(str(video_id) for video_id in video_ids if video_id))
        status_map: Dict[str, Dict[str, Any]] = {
            video_id: {"status": "unknown"} for video_id in unique_ids
        }
        any_success = False
        # Чанкуем по 50 ID (лимит одного запроса к Videos API).
        for offset in range(0, len(unique_ids), 50):
            batch_ids = unique_ids[offset:offset + 50]
            params = {
                "part": "snippet,liveStreamingDetails",
                "id": ",".join(batch_ids),
                "key": self.api_key
            }

            try:
                data = await HttpClient.get(
                    videos_url,
                    params=params,
                    suppress_errors=True,
                    error_level="warning"
                )
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    any_success = True
                    returned_ids = set()
                    for item in data["items"]:
                        if not isinstance(item, dict):
                            continue
                        vid = item.get("id")
                        if not vid:
                            continue
                        returned_ids.add(str(vid))
                        snippet = item.get("snippet", {})
                        status = snippet.get("liveBroadcastContent")
                        if status not in {"live", "upcoming", "none"}:
                            status = "unknown"

                        title = snippet.get("title", "")
                        author = snippet.get("channelTitle", default_author)
                        description = snippet.get("description", "")

                        image_url = pick_best_thumbnail(
                            snippet.get("thumbnails", {}), vid
                        )

                        status_map[str(vid)] = {
                            "status": status,
                            "title": title,
                            "author": author,
                            "description": description,
                            "image": image_url
                        }
                    for missing_id in set(batch_ids) - returned_ids:
                        status_map[missing_id] = {
                            "status": "none",
                            "title": "",
                            "author": default_author,
                            "description": "",
                            "image": pick_best_thumbnail({}, missing_id),
                        }
                if offset + 50 < len(unique_ids):
                    await asyncio.sleep(0.5)
            except Exception:
                # Продолжаем остальные чанки; unknown-записи сохраняют активные стримы.
                continue
        return status_map if any_success else None

    def mark_error_reported(self, reported: bool):
        self._api_error_reported = reported

    @property
    def error_reported(self) -> bool:
        return self._api_error_reported
