# modules/integrations/streams/youtube/rss_parser.py
from __future__ import annotations
import asyncio
import json
import re
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.net.http_client import HttpClient


class YouTubeRssParser:
    """
    Резервный парсер публичной RSS XML-ленты канала YouTube (https://www.youtube.com/feeds/videos.xml?channel_id=...).
    Работает без API-ключа и без расходования квот YouTube Data API.
    """

    @staticmethod
    async def fetch_live_statuses(video_ids: List[str]) -> Dict[str, Optional[bool]]:
        """Определяет live-статус по публичным страницам YouTube без API-ключа."""
        unique_ids = list(dict.fromkeys(str(video_id) for video_id in video_ids if video_id))
        semaphore = asyncio.Semaphore(5)

        async def _detect(video_id: str) -> Optional[bool]:
            async with semaphore:
                html = await HttpClient.get(
                    f"https://www.youtube.com/watch?v={video_id}",
                    suppress_errors=True,
                )
                if not isinstance(html, str) or not html:
                    return None
                marker_at = html.find("ytInitialPlayerResponse")
                if marker_at < 0:
                    return None
                json_at = html.find("{", marker_at)
                if json_at < 0:
                    return None
                try:
                    player, _ = json.JSONDecoder().raw_decode(html[json_at:])
                except (ValueError, json.JSONDecodeError):
                    return None
                if not isinstance(player, dict):
                    return None

                microformat = player.get("microformat", {})
                renderer = microformat.get("playerMicroformatRenderer", {}) if isinstance(microformat, dict) else {}
                live_details = renderer.get("liveBroadcastDetails") if isinstance(renderer, dict) else None
                if isinstance(live_details, dict) and isinstance(live_details.get("isLiveNow"), bool):
                    return live_details["isLiveNow"]

                details = player.get("videoDetails", {})
                if isinstance(details, dict) and isinstance(details.get("isLive"), bool):
                    return details["isLive"]
                return False

        statuses = await asyncio.gather(*(_detect(video_id) for video_id in unique_ids))
        return dict(zip(unique_ids, statuses))

    @staticmethod
    async def fetch_channel_rss_videos(channel_id: str, default_author: str) -> Optional[List[Dict[str, Any]]]:
        """Загружает и парсит RSS XML фид канала YouTube."""
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        try:
            xml_data = await HttpClient.get(rss_url, suppress_errors=True)
            if not xml_data or not isinstance(xml_data, str):
                return None

            # Очищаем от BOM, пробелов и недопустимых управляющих символов XML 1.0
            xml_clean = xml_data.lstrip('\ufeff').strip()
            xml_clean = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', xml_clean)
            xml_bytes = xml_clean.encode('utf-8')

            root = ET.fromstring(xml_bytes)
            namespaces = {
                'atom': 'http://www.w3.org/2005/Atom',
                'yt': 'http://www.youtube.com/xml/schemas/2015',
                'media': 'http://search.yahoo.com/mrss/'
            }

            videos = []
            for entry in root.findall('atom:entry', namespaces):
                video_id_elem = entry.find('yt:videoId', namespaces)
                if video_id_elem is not None and video_id_elem.text:
                    video_id = video_id_elem.text
                    title_elem = entry.find('atom:title', namespaces)
                    title = title_elem.text if title_elem is not None else ""

                    author_elem = entry.find('atom:author/atom:name', namespaces)
                    author = author_elem.text if author_elem is not None else default_author

                    description = ""
                    image_url = f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"

                    media_group = entry.find('media:group', namespaces)
                    if media_group is not None:
                        desc_elem = media_group.find('media:description', namespaces)
                        if desc_elem is not None and desc_elem.text:
                            description = desc_elem.text

                        thumb_elem = media_group.find('media:thumbnail', namespaces)
                        if thumb_elem is not None:
                            thumb_url = thumb_elem.attrib.get('url')
                            if thumb_url:
                                for low in ("hqdefault", "mqdefault", "sddefault", "default"):
                                    if low in thumb_url:
                                        thumb_url = thumb_url.replace(low, "maxresdefault")
                                        break
                                image_url = thumb_url

                    videos.append({
                        "video_id": video_id,
                        "title": title,
                        "author": author,
                        "description": description,
                        "image": image_url,
                        "is_live": False
                    })

            await send_to_any_log(
                "success",
                BotStrings.LOG_RSS_PARSER_YOUTUBE_RSS.format(channel_id=channel_id)          )
            return videos

        except Exception as e:
            await send_to_any_log(
                "info",
                BotStrings.LOG_RSS_PARSER_YOUTUBE_RSS_A23A.format(channel_id=channel_id, e=e),
                emoji=LogEmojis.INFO,
                targets=["console", "file"],
                exc_info=False,
            )
            return None
