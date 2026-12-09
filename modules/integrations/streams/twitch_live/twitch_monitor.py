# modules/integrations/streams/twitch_live/twitch_monitor.py
import asyncio
import time
import uuid
from typing import Dict, Any, Optional, List, Tuple
from log_system.logger_helper import send_to_any_log
from constants.base import TWITCH_GQL_CLIENT_ID
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase
from constants.base import BROWSER_USER_AGENT


class TwitchMonitor(BaseStreamMonitor):
    """
    Монитор стримов для Twitch.
    Поддерживает два метода работы:
    1. Без ключей (через GQL / ivr.fi скрапинг).
    2. Через официальный Twitch Helix API (требует TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET).
    Приоритет методов управляется переменной TWITCH_USE_SCRAPER_PRIMARY в .env / config.

    Сбой всех методов — RuntimeError: check_status не закрывает стрим в БД.
    Пустой список только при явном оффлайне (канал есть, эфира нет).
    """

    _oauth_token: Optional[str] = None
    _oauth_token_expires_at: float = 0
    _oauth_token_lock: Optional[asyncio.Lock] = None
    _cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
    CACHE_TTL: int = 60
    _gql_device_id: Optional[str] = None

    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)
        self.client_id = Config.TWITCH_CLIENT_ID
        self.client_secret = Config.TWITCH_CLIENT_SECRET
        self.use_scraper_primary = getattr(Config, "TWITCH_USE_SCRAPER_PRIMARY", True)

    @classmethod
    def _get_gql_device_id(cls) -> str:
        if not cls._gql_device_id:
            cls._gql_device_id = uuid.uuid4().hex
        return cls._gql_device_id

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает статус стрима с использованием основного и резервного метода."""
        now = time.time()
        cache_key = self.platform_id.lower()
        if cache_key in self._cache:
            cached_time, cached_streams = self._cache[cache_key]
            if now - cached_time < self.CACHE_TTL:
                return cached_streams

        streams = None
        if self.use_scraper_primary:
            streams = await self._fetch_via_scraper()
            if streams is None and self.client_id and self.client_secret:
                streams = await self._fetch_via_api()
        else:
            if self.client_id and self.client_secret:
                streams = await self._fetch_via_api()
            if streams is None:
                streams = await self._fetch_via_scraper()

        if streams is None:
            raise RuntimeError(
                str(BotStrings.LOG_TWITCH_LIVE_STATUS_UNAVAILABLE.format(platform_id=self.platform_id))
            )

        self._cache[cache_key] = (now, streams)
        return streams

    def _gql_headers(self) -> Dict[str, str]:
        device_id = self._get_gql_device_id()
        return {
            "Client-ID": TWITCH_GQL_CLIENT_ID,
            "User-Agent": BROWSER_USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://www.twitch.tv",
            "Referer": f"https://www.twitch.tv/{self.platform_id}",
            "Client-Session-Id": device_id,
            "X-Device-Id": device_id,
            "Device-ID": device_id,
        }

    def _parse_gql_payload(self, data: Any) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Разбирает GQL: (ok, user). ok=False — сбой; user=None при ok — канала нет."""
        item = None
        if isinstance(data, list) and data:
            item = data[0]
        elif isinstance(data, dict):
            item = data
        if not isinstance(item, dict):
            return False, None
        if item.get("errors"):
            return False, None
        data_part = item.get("data")
        if not isinstance(data_part, dict) or "user" not in data_part:
            return False, None
        user = data_part.get("user")
        if user is None:
            return True, None
        if isinstance(user, dict):
            return True, user
        return False, None

    def _stream_from_gql_user(self, user: Dict[str, Any]) -> List[Dict[str, Any]]:
        stream = user.get("stream")
        if not stream or not isinstance(stream, dict):
            return []
        if stream.get("type") and stream.get("type") != "live":
            return []
        stream_id = stream.get("id")
        if not stream_id:
            return []
        game_data = stream.get("game")
        game_name = game_data.get("name", "") if isinstance(game_data, dict) else ""
        preview_img = stream.get("previewImageURL") or (
            f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{self.platform_id.lower()}-1280x720.jpg"
        )
        return [{
            "stream_id": str(stream_id),
            "title": stream.get("title", "Twitch Live"),
            "url": f"https://www.twitch.tv/{self.platform_id}",
            "author": user.get("displayName", self.platform_id),
            "game": game_name,
            "viewers": stream.get("viewersCount", 0),
            "thumbnail": preview_img,
            "avatar": user.get("profileImageURL"),
        }]

    async def _fetch_via_scraper(self) -> Optional[List[Dict[str, Any]]]:
        """Получает статус стрима без API-ключей (через Twitch GQL или ivr.fi API)."""
        from modules_utils.net.http_client import HttpClient

        gql_url = "https://gql.twitch.tv/gql"
        gql_query = """
        query GetStreamInfo($channel: String!) {
          user(login: $channel) {
            id
            login
            displayName
            profileImageURL(width: 300)
            stream {
              id
              title
              type
              viewersCount
              createdAt
              game {
                id
                name
              }
              previewImageURL(width: 1280, height: 720)
            }
          }
        }
        """
        operation = {
            "operationName": "GetStreamInfo",
            "variables": {"channel": self.platform_id},
            "query": gql_query,
        }
        headers = self._gql_headers()

        for payload in (operation, [operation]):
            try:
                data = await HttpClient.post(
                    gql_url,
                    json=payload,
                    headers=headers,
                    timeout=10,
                    max_retries=2,
                    error_level="warning",
                )
                ok, user = self._parse_gql_payload(data)
                if ok:
                    if user is None:
                        return []
                    return self._stream_from_gql_user(user)
            except Exception as e:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_TWITCH_TWITCH_GQL_SCRAPING_UNAVAILABLE.format(
                        self_platform_id=self.platform_id, e=e
                    ),
                    emoji=LogEmojis.WARNING,
                )

        try:
            ivr_url = f"https://api.ivr.fi/v2/twitch/user?login={self.platform_id}"
            data = await HttpClient.get(
                ivr_url,
                headers={"User-Agent": BROWSER_USER_AGENT},
                timeout=10,
                max_retries=2,
                error_level="warning",
            )
            if data and isinstance(data, list) and data:
                user = data[0]
                if user and isinstance(user, dict):
                    stream = user.get("stream")
                    if stream and isinstance(stream, dict) and stream.get("id"):
                        game_data = stream.get("game")
                        game_name = game_data.get("displayName", "") if isinstance(game_data, dict) else ""
                        return [{
                            "stream_id": str(stream.get("id")),
                            "title": stream.get("title", "Twitch Live"),
                            "url": f"https://www.twitch.tv/{self.platform_id}",
                            "author": user.get("displayName", self.platform_id),
                            "game": game_name,
                            "viewers": stream.get("viewersCount", 0),
                            "thumbnail": f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{self.platform_id.lower()}-1280x720.jpg",
                            "avatar": user.get("logo") or user.get("profileImageUrl") or user.get("avatar"),
                        }]
                    return []
        except Exception as e:
            await send_to_any_log(
                "warning",
                BotStrings.LOG_TWITCH_TWITCH_IVR_FI_SCRAPING_UNAVAILABLE.format(
                    self_platform_id=self.platform_id, e=e
                ),
                emoji=LogEmojis.WARNING,
            )

        return None

    def _helix_is_error_payload(self, data: Dict[str, Any]) -> bool:
        if data.get("status") in (400, 401, 403, 429):
            return True
        if "error" in data and "data" not in data:
            return True
        return False

    async def _fetch_via_api(self) -> Optional[List[Dict[str, Any]]]:
        """Получает статус стрима через Twitch Helix API с повторами и авто-сбросом просроченного токена."""
        if not self.client_id or not self.client_secret:
            return None

        token = await self._get_token()
        if not token:
            return None

        from modules_utils.net.http_client import HttpClient
        url = "https://api.twitch.tv/helix/streams"
        params = {"user_login": self.platform_id}

        for attempt in range(2):
            headers = {
                "Client-ID": self.client_id,
                "Authorization": f"Bearer {token}"
            }
            try:
                data = await HttpClient.get(url, params=params, headers=headers, timeout=10)
                if not data or not isinstance(data, dict):
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TWITCH_HELIX_UNEXPECTED_RESPONSE.format(
                            platform_id=self.platform_id, payload=data
                        ),
                        emoji=LogEmojis.ERROR,
                    )
                    if attempt < 1:
                        await asyncio.sleep(2)
                    continue

                if data.get("status") == 401:
                    TwitchMonitor._oauth_token = None
                    token = await self._get_token()
                    continue

                if self._helix_is_error_payload(data):
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TWITCH_HELIX_UNEXPECTED_RESPONSE.format(
                            platform_id=self.platform_id, payload=data
                        ),
                        emoji=LogEmojis.ERROR,
                    )
                    if attempt < 1:
                        await asyncio.sleep(2)
                    continue

                if "data" not in data:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TWITCH_HELIX_UNEXPECTED_RESPONSE.format(
                            platform_id=self.platform_id, payload=data
                        ),
                        emoji=LogEmojis.ERROR,
                    )
                    if attempt < 1:
                        await asyncio.sleep(2)
                    continue

                items = data.get("data") or []
                streams = []
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and item.get("type") == "live":
                            stream_id = str(item.get("id"))
                            raw_thumb = item.get("thumbnail_url", "")
                            thumbnail = (
                                raw_thumb.replace("{width}", "1280").replace("{height}", "720")
                                if raw_thumb
                                else f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{self.platform_id.lower()}-1280x720.jpg"
                            )
                            streams.append({
                                "stream_id": stream_id,
                                "title": item.get("title", "Twitch Live"),
                                "url": f"https://www.twitch.tv/{self.platform_id}",
                                "author": item.get("user_name", self.platform_id),
                                "game": item.get("game_name", ""),
                                "viewers": item.get("viewer_count", 0),
                                "thumbnail": thumbnail,
                                "avatar": None,
                            })
                return streams
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TWITCH_TWITCH_API_ERROR_ATTEMPT.format(
                        self_platform_id=self.platform_id, v0=attempt + 1, e=e
                    ),
                    emoji=LogEmojis.ERROR,
                )

            if attempt < 1:
                await asyncio.sleep(2)

        return None

    async def _get_token(self) -> Optional[str]:
        """Получает и кэширует OAuth токен для Twitch API."""
        now = time.time()
        if TwitchMonitor._oauth_token and now < TwitchMonitor._oauth_token_expires_at:
            return TwitchMonitor._oauth_token

        # Lock: несколько мониторов, стартующих одновременно, иначе параллельно
        # запрашивали один и тот же токен (гонка «проверил-запросил-записал»)
        if TwitchMonitor._oauth_token_lock is None:
            TwitchMonitor._oauth_token_lock = asyncio.Lock()
        async with TwitchMonitor._oauth_token_lock:
            # Повторная проверка после ожидания: первый запрос мог уже обновить токен
            now = time.time()
            if TwitchMonitor._oauth_token and now < TwitchMonitor._oauth_token_expires_at:
                return TwitchMonitor._oauth_token

            from modules_utils.net.http_client import HttpClient
            url = "https://id.twitch.tv/oauth2/token"
            params = {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials"
            }

            try:
                data = await HttpClient.post(url, params=params, timeout=10)
                if data and isinstance(data, dict) and "access_token" in data:
                    TwitchMonitor._oauth_token = data.get("access_token")
                    expires_in = data.get("expires_in", 3600)
                    TwitchMonitor._oauth_token_expires_at = now + max(0, expires_in - 60)
                    return TwitchMonitor._oauth_token
                await send_to_any_log("error", BotStrings.LOG_TWITCH_FAILED_OBTAIN_TWITCH_API_TOKEN, emoji=LogEmojis.ERROR)
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_TWITCH_ERROR_OBTAINING_TWITCH_TOKEN.format(e=e), emoji=LogEmojis.ERROR)

            return None
