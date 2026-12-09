# modules/integrations/streams/youtube/resolver.py
from __future__ import annotations
from typing import Dict, Any, List

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules.integrations.streams.youtube.api_client import YouTubeApiClient
from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser


class YouTubeStreamResolver:
    """
    Разрешает актуальный статус видео/стримов, комбинируя результаты RSS-ленты,
    YouTube Data API v3 (videos) и защищая активные стримы от ложных завершений при сбоях API.
    """

    def __init__(self, api_client: YouTubeApiClient):
        self.api_client = api_client
        self._source_error_reported = False

    async def resolve_items(
        self,
        channel_id: str,
        default_author: str,
        all_active_ids: List[str],
        active_memory_streams: Dict[str, Any],
        detect_live: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Основной метод получения и сверки видео/стримов канала.
        1) Пытается загрузить плейлист загрузок через YouTube API.
        2) Если API недоступен — парсит RSS-ленту.
        3) Уточняет лайв-статус через Videos API.
        4) Обеспечивает fallback-защиту для активных стримов при сбое API.
        """
        # 1. Запрос плейлиста загрузок через API (если есть ключ)
        raw_videos = await self.api_client.fetch_uploads_playlist_items(
            channel_id=channel_id,
            default_author=default_author
        )

        # 2. Если API не вернуло данных — используем RSS
        source_failed = raw_videos is None
        if source_failed:
            raw_videos = await YouTubeRssParser.fetch_channel_rss_videos(
                channel_id=channel_id,
                default_author=default_author
            )
            source_failed = raw_videos is None

        if source_failed:
            raw_videos = []
            if not self._source_error_reported:
                self._source_error_reported = True
                await send_to_any_log(
                    "warning",
                    BotStrings.YOUTUBE_RSS_FETCH_FAILED.format(channel_id=channel_id),
                    emoji=LogEmojis.WARNING,
                    exc_info=False,
                )
        elif self._source_error_reported:
            self._source_error_reported = False
            await send_to_any_log(
                "success",
                BotStrings.YOUTUBE_SOURCE_RECOVERED.format(channel_id=channel_id),
                emoji=LogEmojis.SUCCESS,
                exc_info=False,
            )

        # Собираем ID для проверки лайв-статуса
        video_ids_to_query = [v["video_id"] for v in raw_videos]
        for aid in all_active_ids:
            if aid not in video_ids_to_query:
                video_ids_to_query.append(aid)

        api_failed = False
        resolved_items = []

        # 3. Уточняем статус (live/none/upcoming) через Videos API
        if self.api_client.has_key and video_ids_to_query:
            status_map = await self.api_client.fetch_videos_details(
                video_ids=video_ids_to_query,
                default_author=default_author
            )

            if status_map is not None:
                # Сопоставляем видео из первоначального списка
                for v in raw_videos:
                    vid = v["video_id"]
                    if vid in status_map:
                        info = status_map[vid]
                        status = info["status"]
                        if status == "live":
                            v["is_live"] = True
                            v["title"] = info["title"]
                            v["author"] = info["author"]
                            v["description"] = info["description"]
                            v["image"] = info["image"]
                            resolved_items.append(v)
                        elif status == "upcoming":
                            # Пропускаем будущие запланированные премьеры
                            continue
                        elif status == "none":
                            v["is_live"] = False
                            resolved_items.append(v)
                        else:
                            # unknown/deleted/private не подтверждает offline.
                            # Активный ID сохраняем в эфире, новый не уведомляем.
                            if vid in all_active_ids:
                                v["is_live"] = True
                                resolved_items.append(v)
                    else:
                        if vid in all_active_ids:
                            old_data = active_memory_streams.get(vid, {})
                            resolved_items.append({
                                "video_id": vid,
                                "title": old_data.get("title", v.get("title", "")),
                                "author": old_data.get("author", v.get("author", default_author)),
                                "description": old_data.get("description", v.get("description", "")),
                                "image": old_data.get("image", v.get("image", f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg")),
                                "is_live": True
                            })

                # Обрабатываем ранее активные стримы, которых нет в RSS/плейлисте
                for aid in all_active_ids:
                    if any(r["video_id"] == aid for r in resolved_items):
                        continue

                    if aid in status_map:
                        info = status_map[aid]
                        if info["status"] == "live":
                            resolved_items.append({
                                "video_id": aid,
                                "title": info["title"],
                                "author": info["author"],
                                "description": info["description"],
                                "image": info["image"],
                                "is_live": True
                            })
                        elif info["status"] == "none":
                            # Только явный none подтверждает завершение.
                            resolved_items.append({
                                "video_id": aid,
                                "title": info["title"],
                                "author": info["author"],
                                "description": info["description"],
                                "image": info["image"],
                                "is_live": False
                            })
                        else:
                            # upcoming/unknown/deleted: сохраняем предыдущий активный стрим.
                            old_data = active_memory_streams.get(aid, {})
                            resolved_items.append({
                                "video_id": aid,
                                "title": old_data.get("title", info.get("title", str(BotStrings.YOUTUBE_LIVE_STREAM_FALLBACK_TITLE))),
                                "author": old_data.get("author", info.get("author", default_author)),
                                "description": old_data.get("description", info.get("description", "")),
                                "image": old_data.get("image", info.get("image", f"https://i.ytimg.com/vi/{aid}/maxresdefault.jpg")),
                                "is_live": True
                            })
                    else:
                        # Защита для неполного status_map без явного unknown.
                        old_data = active_memory_streams.get(aid, {})
                        resolved_items.append({
                            "video_id": aid,
                            "title": old_data.get("title", str(BotStrings.YOUTUBE_LIVE_STREAM_FALLBACK_TITLE)),
                            "author": old_data.get("author", default_author),
                            "description": old_data.get("description", ""),
                            "image": old_data.get("image", f"https://i.ytimg.com/vi/{aid}/maxresdefault.jpg"),
                            "is_live": True
                        })

                if self.api_client.error_reported:
                    self.api_client.mark_error_reported(False)
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_YOUTUBE_YOUTUBE_VIDEOS_API_RSS_API.format(channel_id=channel_id),
                        emoji=LogEmojis.SUCCESS
                    )
                return resolved_items
            else:
                api_failed = True

        # 4. Fallback-режим: API ключа нет или API временно недоступен
        live_statuses = {}
        if detect_live and raw_videos:
            live_statuses = await YouTubeRssParser.fetch_live_statuses(
                [video["video_id"] for video in raw_videos]
            )

        resolved_items = []
        for v in raw_videos:
            v["is_live"] = live_statuses.get(v["video_id"]) is True
            resolved_items.append(v)

        if all_active_ids:
            if api_failed and self.api_client.has_key and not self.api_client.error_reported and not source_failed:
                self.api_client.mark_error_reported(True)
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_YOUTUBE_YOUTUBE_VIDEOS_API_UNAVAILABLE_CHANNEL_ERROR.format(channel_id=channel_id, all_active_ids=all_active_ids),
                    emoji=LogEmojis.WARNING
                )

            for aid in all_active_ids:
                found = False
                for r in resolved_items:
                    if r["video_id"] == aid:
                        r["is_live"] = True
                        found = True
                        break
                if not found:
                    old_data = active_memory_streams.get(aid, {})
                    resolved_items.append({
                        "video_id": aid,
                        "title": old_data.get("title", str(BotStrings.YOUTUBE_LIVE_STREAM_FALLBACK_TITLE)),
                        "author": old_data.get("author", default_author),
                        "description": old_data.get("description", ""),
                        "image": old_data.get("image", f"https://i.ytimg.com/vi/{aid}/maxresdefault.jpg"),
                        "is_live": True
                    })

        return resolved_items
