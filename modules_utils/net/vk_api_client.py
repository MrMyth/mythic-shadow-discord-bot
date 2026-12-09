# modules_utils/net/vk_api_client.py
import aiohttp
import asyncio
import re
from urllib.parse import quote
from typing import Dict, Any, List, Optional
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from constants.base import VKAPI, VKConstants
from modules_utils.system.group_cache import get_cached_id, cache_id
from modules_utils.core.suppressed_log import log_suppressed_exception
from constants.base import BROWSER_USER_AGENT
from startup.error_handler import sanitize_error

class VKAPIException(Exception):
    """Исключение для ошибок VK API."""
    def __init__(self, error_code: int, error_msg: str):
        self.error_code = error_code
        self.error_msg = sanitize_error(error_msg)
        super().__init__(f"VK API Error {error_code}: {self.error_msg}")


class VKApiClient:
    """Универсальный клиент для работы с VK API (официальным и VK Video/Live)."""

    @staticmethod
    async def call_api(method: str, params: Dict[str, Any], session: Optional[aiohttp.ClientSession] = None, token: Optional[str] = None, silent_errors: bool = False, raise_on_error: bool = False, _rate_limit_attempt: int = 0) -> Optional[Dict[str, Any]]:
        """Call VK API with bounded, iterative auth-token and rate-limit retries."""
        from modules_utils.core.type_utils import clean_vk_token

        explicit_token = clean_vk_token(token) if token else None
        global_tokens = [
            clean_vk_token(getattr(Config, "VK_TOKEN", None)),
            clean_vk_token(getattr(Config, "VK_SERVICE_TOKEN", None)),
        ]
        if explicit_token:
            candidates = [explicit_token]
            # Preserve explicit-token precedence. Global fallback was historically
            # disabled for raise_on_error callers, so keep that contract.
            if not raise_on_error:
                candidates.extend(global_tokens)
        else:
            candidates = global_tokens

        # Normalize and de-duplicate before any request: each distinct token gets
        # one auth-fallback attempt, even if configuration repeats the same value.
        distinct_tokens = []
        seen_tokens = set()
        for candidate in candidates:
            if candidate and candidate not in seen_tokens:
                seen_tokens.add(candidate)
                distinct_tokens.append(candidate)
        if not distinct_tokens:
            return None

        from modules_utils.net.http_client import HttpClient
        url = f"{VKAPI.BASE_URL}/{method}"
        max_retries = getattr(VKAPI, "MAX_RETRIES", 3)
        api_timeout = getattr(VKAPI, "TIMEOUT", 30)

        for token_index, actual_token in enumerate(distinct_tokens):
            api_params = params.copy()
            api_params["access_token"] = actual_token
            api_params["v"] = getattr(VKAPI, "VERSION", "5.199")
            rate_limit_attempt = _rate_limit_attempt

            while True:
                # HttpClient already handles HTTP 429/5xx retries. Pass VK's
                # timeout explicitly instead of inheriting the global default.
                data = await HttpClient.get(
                    url, params=api_params, max_retries=max_retries, timeout=api_timeout
                )
                if not data or not isinstance(data, dict):
                    return None
                if "error" not in data:
                    return data.get("response")

                error = data["error"]
                if not isinstance(error, dict):
                    error = {}
                error_code = error.get("error_code")
                error_msg = sanitize_error(error.get("error_msg", "Unknown error"))
                is_auth_error = (
                    error_code in [5, 15, 27, 28]
                    or "group auth" in error_msg.lower()
                    or "revoke" in error_msg.lower()
                )

                if is_auth_error and token_index + 1 < len(distinct_tokens):
                    if not silent_errors:
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_VK_AUTH_RETRY_GLOBAL.format(
                                method=method, error=error_msg
                            ),
                            emoji=LogEmojis.WARNING,
                        )
                    break

                if raise_on_error:
                    raise VKAPIException(error_code, error_msg)

                # VK rate limits arrive as HTTP 200 with an error payload. Keep
                # retries bounded and iterative rather than recursing.
                if error_code in [6, 29] and rate_limit_attempt < 2:
                    base_delay = Config.VK_RATE_LIMIT_RETRY_DELAY
                    if base_delay is None or base_delay <= 0:
                        base_delay = 1
                    delay = base_delay * (2 ** rate_limit_attempt)
                    if not silent_errors:
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_VK_RATE_LIMIT_RETRY.format(
                                method=method, error=error_msg, delay=delay,
                                attempt=rate_limit_attempt + 1,
                            ),
                            emoji=LogEmojis.WARNING,
                        )
                    await asyncio.sleep(delay)
                    rate_limit_attempt += 1
                    continue
                if error_code in [6, 29]:
                    if not silent_errors:
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_VK_RATE_LIMIT_EXHAUSTED.format(method=method),
                            emoji=LogEmojis.WARNING,
                        )
                    return None

                if not silent_errors:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_VK_API_ERROR.format(method=method, error=error_msg),
                        emoji=LogEmojis.ERROR,
                    )
                return None

        return None

    @staticmethod
    def normalize_group_id(screen_name: str) -> Optional[int]:
        """Normalizes group or user ID, handling prefixes and numeric values."""
        if screen_name is None:
            return None
        s = str(screen_name).strip()
        prefixes = "|".join(VKConstants.GROUP_PREFIXES)
        m = re.match(rf'^(?:{prefixes})(\d+)$', s, re.IGNORECASE)
        if m:
            return -int(m.group(1))
        user_prefixes = "|".join(VKConstants.USER_PREFIXES)
        m_user = re.match(rf'^(?:{user_prefixes})(\d+)$', s, re.IGNORECASE)
        if m_user:
            return int(m_user.group(1))
        try:
            return int(s)
        except (ValueError, TypeError):
            return None

    @staticmethod
    async def get_group_id(screen_name: str, session: Optional[aiohttp.ClientSession] = None, token: Optional[str] = None) -> Optional[int]:
        """Converts screen_name to numeric group or user ID."""
        s_name = str(screen_name).strip()
        
        cached = get_cached_id(s_name, namespace="group")
        if cached is not None:
            return cached
            
        normalized = VKApiClient.normalize_group_id(s_name)
        if isinstance(normalized, int):
            cache_id(s_name, normalized, namespace="group")
            return normalized

        params = {"screen_name": s_name}
        result = await VKApiClient.call_api("utils.resolveScreenName", params, session=session, token=token, silent_errors=True)
        
        if result:
            obj_type = result.get("type")
            obj_id = result.get("object_id")
            if obj_type == "group":
                resolved_id = -abs(obj_id)
                cache_id(s_name, resolved_id, namespace="group")
                return resolved_id
            elif obj_type == "user":
                resolved_id = abs(obj_id)
                cache_id(s_name, resolved_id, namespace="group")
                return resolved_id
            
        try:
            g_resp = await VKApiClient.call_api("groups.getById", {"group_ids": s_name}, session=session, token=token, silent_errors=True)
            if g_resp and len(g_resp) > 0:
                obj_id = g_resp[0].get("id")
                if obj_id:
                    resolved_id = -abs(obj_id)
                    cache_id(s_name, resolved_id, namespace="group")
                    return resolved_id
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/net/vk_api_client.py:get_group_id")

        try:
            u_resp = await VKApiClient.call_api("users.get", {"user_ids": s_name}, session=session, token=token, silent_errors=True)
            if u_resp and len(u_resp) > 0:
                obj_id = u_resp[0].get("id")
                if obj_id:
                    resolved_id = abs(obj_id)
                    cache_id(s_name, resolved_id, namespace="group")
                    return resolved_id
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/net/vk_api_client.py:get_group_id")
            
        await send_to_any_log("warning", BotStrings.LOG_VK_OBJECT_ID_NOT_FOUND.format(name=s_name), emoji=LogEmojis.WARNING)
        return None

    @staticmethod
    async def get_group_avatar(group_id: Any, session: Optional[aiohttp.ClientSession] = None, token: Optional[str] = None) -> Optional[str]:
        """Получает аватар группы или пользователя по ID (числовому или буквенному screen_name)."""
        if group_id is None:
            return None
            
        try:
            val_id = int(group_id)
        except (ValueError, TypeError):
            # Если передан буквенный screen_name, разрешаем его в числовой ID через VK API
            if isinstance(group_id, str) and group_id.strip():
                val_id = await VKApiClient.get_group_id(group_id.strip(), session=session, token=token)
            else:
                return None
            
        if val_id is None:
            return None
            
        from modules_utils.core.url_utils import normalize_url, _is_http_url_loose

        cache_token = f"{val_id}:photo_max"
        cached = get_cached_id(cache_token, namespace="avatar")
        if cached:
            norm_cached = normalize_url(cached) if isinstance(cached, str) else None
            if not norm_cached and _is_http_url_loose(cached):
                norm_cached = str(cached).strip()
            if norm_cached:
                return norm_cached

        def _pick_photo(info: Dict[str, Any], fields) -> Optional[str]:
            if not isinstance(info, dict):
                return None
            for field in fields:
                raw = info.get(field)
                if not raw:
                    continue
                norm = normalize_url(str(raw))
                if norm:
                    return norm
                if _is_http_url_loose(raw):
                    return str(raw).strip()
            return None

        if val_id < 0:
            g_id = str(abs(val_id))
            params = {
                "group_ids": g_id,
                "fields": ",".join(VKAPI.GROUP_PHOTO_FIELDS) or VKAPI.GROUP_PHOTO_FIELD,
            }
            response = await VKApiClient.call_api("groups.getById", params, session=session, token=token)
            if response and len(response) > 0:
                norm_avatar = _pick_photo(response[0], VKAPI.GROUP_PHOTO_FIELDS)
                if norm_avatar:
                    cache_id(cache_token, norm_avatar, namespace="avatar")
                    return norm_avatar
        else:
            u_id = str(val_id)
            params = {
                "user_ids": u_id,
                "fields": ",".join(VKAPI.USER_PHOTO_FIELDS) or "photo_max_orig,photo_max,photo_200",
            }
            response = await VKApiClient.call_api("users.get", params, session=session, token=token)
            if response and len(response) > 0:
                norm_avatar = _pick_photo(response[0], VKAPI.USER_PHOTO_FIELDS)
                if norm_avatar:
                    cache_id(cache_token, norm_avatar, namespace="avatar")
                    return norm_avatar
        return None

    @staticmethod
    async def is_live_video(video_owner_id: int, video_id: int, session: Optional[aiohttp.ClientSession] = None) -> Optional[bool]:
        """Возвращает True/False при известном статусе и None при сбое API."""
        params = {
            "videos": f"{video_owner_id}_{video_id}"
        }
        response = await VKApiClient.call_api("video.get", params, session=session)

        if not isinstance(response, dict):
            return None
        items = response.get("items")
        if not isinstance(items, list) or not items:
            return None
        for video in items:
            if not isinstance(video, dict):
                continue
            try:
                same_owner = int(video.get("owner_id")) == int(video_owner_id)
                same_video = int(video.get("id")) == int(video_id)
            except (TypeError, ValueError):
                same_owner = False
                same_video = False
            if same_owner and same_video:
                return bool(video.get("is_live")) and video.get("live_status") == "started"
        return None

    @staticmethod
    async def get_vk_com_live_streams(
        owner_id: int,
        session: Optional[aiohttp.ClientSession] = None,
        token: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Получает текущие активные трансляции для группы или пользователя ВКонтакте через официальный API."""
        from modules_utils.core.url_utils import normalize_url
        params = {
            "owner_id": owner_id,
            "count": 10,
            "filters": "live",
            "extended": 1
        }
        
        response = await VKApiClient.call_api("video.get", params, session=session, token=token, silent_errors=False)
        if not response or not isinstance(response, dict):
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name="VK.com Live",
                    platform_id=owner_id,
                ))
            )
            
        items = response.get("items", [])
        streams = []
        for item in items:
            is_live = item.get("is_live") == 1 or item.get("live_status") == "started"
            if is_live and item.get("live_status") != "finished":
                stream_id = str(item.get("id"))
                owner_id_val = item.get("owner_id")
                
                preview_url = None
                image_items = item.get("image") or []
                if image_items:
                    preview_url = image_items[-1].get("url")
                elif item.get("first_frame"):
                    first_frame_items = item.get("first_frame") or []
                    if first_frame_items:
                        preview_url = first_frame_items[-1].get("url")
                
                if preview_url:
                    preview_url = normalize_url(preview_url) or preview_url

                viewers = item.get("spectators", item.get("views", 0))
                avatar = await VKApiClient.get_group_avatar(owner_id_val or owner_id, session=session, token=token)
                
                streams.append({
                    "stream_id": stream_id,
                    "title": item.get("title", str(BotStrings.VK_COM_DEFAULT_LIVE_TITLE)),
                    # VKAPI.DOMAIN вместо вшитого vk.com: домен переключается USE_VK_RU_DOMAIN
                    "url": f"https://{VKAPI.DOMAIN}/video{owner_id_val}_{stream_id}",
                    "author": item.get("owner_name") or str(owner_id),
                    "game": "VK.com Live",
                    "viewers": viewers,
                    "image": preview_url,
                    "avatar": avatar,
                    "description": item.get("description", "")
                })
        return streams

    @staticmethod
    async def get_live_status(
        screen_name: str
    ) -> Optional[Dict[str, Any]]:
        """Проверяет статус стрима через новый API vkvideo.ru/vklive."""
        from modules_utils.net.http_client import HttpClient
        safe_name = quote(str(screen_name).strip(), safe="")
        url = f"https://api.{VKAPI.BASE_URL_VK_LIVE}/v1/channel/{safe_name}/stream/all/"
        headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": "application/json"
        }
        
        data = await HttpClient.get(url, headers=headers, timeout=getattr(VKAPI, "TIMEOUT", 30))
        if data and isinstance(data, dict):
            return data
        return None
