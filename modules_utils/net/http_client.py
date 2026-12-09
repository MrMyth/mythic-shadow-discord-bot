# modules_utils/net/http_client.py
import aiohttp
import asyncio
import json
import socket
from typing import Optional, Union, Dict, Any
from urllib.parse import urljoin, urlsplit
from log_system.logger_helper import send_to_any_log
from log_system.redaction import sanitize_text
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.net.url_safety import (
    HostnameResolutionError,
    UnsafeURLError,
    _validate_resolved_addresses,
    validate_url,
)
from constants.base import BROWSER_USER_AGENT


_DEFAULT_ACCEPT_LANGUAGE = "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 5
_READ_CHUNK_SIZE = 64 * 1024


class _SafeConnector(aiohttp.TCPConnector):
    """Validate the exact addresses selected for a connection, including IP literals."""

    def __init__(self, allow_private_hosts: bool, **kwargs):
        super().__init__(**kwargs)
        self._allow_private_hosts = allow_private_hosts

    async def _resolve_host(self, host: str, port: int, traces=None):
        addresses = await super()._resolve_host(host, port, traces=traces)
        if not self._allow_private_hosts:
            _validate_resolved_addresses(addresses)
        return addresses


def _sanitize_err(msg: str) -> str:
    """Apply the central sanitizer before an exception reaches any log."""
    return sanitize_text(msg)


def _mask_url_tokens(url: str) -> str:
    """Mask secrets while retaining ordinary URL/query information."""
    return sanitize_text(url)


def _accept_language() -> str:
    """The single configured language used by HTTP clients and Selenium."""
    from settings.config import Config
    value = getattr(Config, "HTTP_ACCEPT_LANGUAGE", None)
    if not isinstance(value, str) or not value.strip():
        return _DEFAULT_ACCEPT_LANGUAGE
    return value.strip()


def _response_limit() -> int:
    from settings.config import Config
    try:
        limit = int(getattr(Config, "HTTP_MAX_RESPONSE_BYTES", 10 * 1024 * 1024))
    except (TypeError, ValueError):
        return 10 * 1024 * 1024
    return limit if limit > 0 else 10 * 1024 * 1024


def _origin(url: str) -> tuple[str, Optional[int], str]:
    parsed = urlsplit(url)
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return parsed.scheme.lower(), port, (parsed.hostname or "").lower()


def _display_url(url: str, kwargs: Dict[str, Any]) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    if host in {"lp.vk.ru", "lp.vk.com"}:
        return "https://lp.vk.ru/whp/..."
    display = _mask_url_tokens(url)
    params = kwargs.get("params")
    if isinstance(params, dict) and any(
        str(key).lower() in {
            "access_token", "access_token_vk", "token", "api_key", "apikey",
            "key", "secret", "password", "passwd", "pwd", "client_secret",
            "signature", "sig",
        }
        for key in params
    ):
        display += "?[params_masked]"
    return display


async def _read_response_text(response: aiohttp.ClientResponse) -> tuple[Optional[str], Optional[str]]:
    """Read a successful response without allowing it to exceed the hard cap."""
    limit = _response_limit()
    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            declared = int(content_length)
            if declared < 0:
                raise ValueError("negative Content-Length")
        except (TypeError, ValueError):
            return None, "invalid Content-Length"
        if declared > limit:
            return None, "declared size exceeds the limit"

    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(_READ_CHUNK_SIZE):
        total += len(chunk)
        if total > limit:
            return None, "streamed size exceeds the limit"
        chunks.append(chunk)

    encoding = response.get_encoding() or "utf-8"
    try:
        return b"".join(chunks).decode(encoding, errors="replace"), None
    except LookupError:
        return b"".join(chunks).decode("utf-8", errors="replace"), None

class HttpClient:
    _session: Optional[aiohttp.ClientSession] = None
    _session_lock: Optional[asyncio.Lock] = None
    # asyncio.Lock._loop в 3.14 остаётся None до первого contention, поэтому
    # привязку к loop храним явно — иначе lock пересоздавался бы каждый раз.
    _session_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    @classmethod
    async def _get_session_lock(cls) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if cls._session_lock is None or cls._session_lock_loop is not loop:
            cls._session_lock = asyncio.Lock()
            cls._session_lock_loop = loop
        return cls._session_lock

    @classmethod
    async def get_session(cls) -> aiohttp.ClientSession:
        """Возвращает глобальную сессию aiohttp (thread-safe инициализация)."""
        loop = asyncio.get_running_loop()

        async with await cls._get_session_lock():
            if cls._session is not None:
                # Проверяем, совпадает ли loop у сессии с текущим запущенным loop-ом
                session_loop = getattr(cls._session, "_loop", None)
                if session_loop is None or session_loop.is_closed() or session_loop is not loop:
                    try:
                        await cls._session.close()
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/net/http_client.py:get_session")
                    cls._session = None

            if cls._session is None or cls._session.closed:
                from settings.config import Config
                import ssl
                total_timeout = Config.HTTP_TIMEOUT_TOTAL
                if total_timeout is None or total_timeout <= 0:
                    total_timeout = 45
                connect_timeout = Config.HTTP_TIMEOUT_CONNECT
                if connect_timeout is None or connect_timeout <= 0:
                    connect_timeout = 10
                timeout = aiohttp.ClientTimeout(
                    total=total_timeout,
                    connect=connect_timeout
                )
                
                # Настройка SSL в зависимости от конфигурации
                verify_ssl = getattr(Config, "HTTP_VERIFY_SSL", True)
                
                allow_private_hosts = bool(getattr(Config, "HTTP_ALLOW_PRIVATE_HOSTS", False))
                connector_kwargs = {
                    "family": socket.AF_INET,
                    "ttl_dns_cache": 300,
                }
                
                if not verify_ssl:
                    connector_kwargs["ssl"] = False
                else:
                     try:
                         import certifi
                         connector_kwargs["ssl"] = ssl.create_default_context(cafile=certifi.where())
                     except Exception as _exc:
                         log_suppressed_exception(_exc, "modules_utils/net/http_client.py:get_session")
                         
                connector = _SafeConnector(allow_private_hosts, **connector_kwargs)
                # С прокси DNS цели разрешает прокси, поэтому connector-level
                # проверка уже не гарантирует безопасность. Обычный режим работает напрямую.
                cls._session = aiohttp.ClientSession(
                    timeout=timeout, connector=connector, trust_env=allow_private_hosts
                )
        return cls._session

    @classmethod
    async def close_session(cls):
        """Закрывает глобальную сессию под тем же локом, что и создание."""
        async with await cls._get_session_lock():
            if cls._session is not None:
                try:
                    if not cls._session.closed:
                        await cls._session.close()
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/net/http_client.py:close_session")
                finally:
                    cls._session = None
        # Кэш вебхуков живёт отдельно и очищается только централизованным
        # shutdown: закрытие сессии из-за ошибки одного запроса не должно
        # инвалидировать все валидные вебхуки.

    @classmethod
    async def request(
        cls,
        method: str,
        url: str,
        max_retries: int = 3,
        backoff_factor: float = 1.5,
        **kwargs
    ) -> Optional[Union[Dict[str, Any], str]]:
        """Универсальный метод выполнения запроса с повторами и SSRF-проверкой."""
        from settings.config import Config

        error_level = kwargs.pop("error_level", "error")
        suppress_errors = kwargs.pop("suppress_errors", False)
        allow_private_hosts = bool(getattr(Config, "HTTP_ALLOW_PRIVATE_HOSTS", False))

        emoji_map = {
            "error": LogEmojis.ERROR,
            "warning": LogEmojis.WARNING,
            "info": LogEmojis.INFO,
            "success": LogEmojis.SUCCESS
        }
        err_emoji = emoji_map.get(error_level, LogEmojis.ERROR)

        request_kwargs = dict(kwargs)
        request_method = str(method).upper()
        request_url = url
        display_url = _display_url(request_url, request_kwargs)

        if request_kwargs.get("proxy") and not allow_private_hosts:
            if not suppress_errors:
                await send_to_any_log(
                    "warning",
                    str(BotStrings.LOG_HTTP_PROXY_BLOCKED),
                    emoji=LogEmojis.WARNING,
                )
            return None

        session = await cls.get_session()
        try:
            max_retries = max(1, int(max_retries))
        except (ValueError, TypeError):
            max_retries = 3

        for attempt in range(max_retries):
            try:
                # Revalidate on retries so a changed DNS answer cannot bypass
                # the check performed before the first attempt.
                await validate_url(request_url, allow_private_hosts=allow_private_hosts)

                req_headers = request_kwargs.get("headers", {})
                req_headers = dict(req_headers) if req_headers else {}
                header_names = {str(key).lower() for key in req_headers}
                host = _origin(request_url)[2]
                if "user-agent" not in header_names and host != "discord.com" and not host.endswith(".discord.com"):
                    req_headers["User-Agent"] = BROWSER_USER_AGENT
                if "accept-language" not in header_names:
                    req_headers["Accept-Language"] = _accept_language()
                request_kwargs["headers"] = req_headers
                # Redirects are handled below so every target is validated
                # before aiohttp sends a request to it.
                request_kwargs["allow_redirects"] = False

                redirects = 0
                retry_delay: Optional[float] = None
                while True:
                    async with session.request(request_method, request_url, **request_kwargs) as response:
                        if response.status in _REDIRECT_STATUSES:
                            location = response.headers.get("Location")
                            if not location or redirects >= _MAX_REDIRECTS:
                                if not suppress_errors:
                                    await send_to_any_log(
                                        "warning",
                                        BotStrings.LOG_HTTP_REDIRECT_REJECTED.format(url=display_url),
                                        emoji=LogEmojis.WARNING,
                                    )
                                return None

                            next_url = urljoin(str(response.url or request_url), location)
                            next_display = _display_url(next_url, request_kwargs)
                            try:
                                await validate_url(next_url, allow_private_hosts=allow_private_hosts)
                            except HostnameResolutionError as resolution_error:
                                if not suppress_errors:
                                    await send_to_any_log(
                                        error_level,
                                        BotStrings.LOG_HTTP_HOSTNAME_RESOLUTION_ERROR.format(
                                            url=next_display, error=_sanitize_err(str(resolution_error))
                                        ),
                                        emoji=err_emoji,
                                        exc_info=False,
                                    )
                                return None
                            except UnsafeURLError as safety_error:
                                if not suppress_errors:
                                    await send_to_any_log(
                                        "warning",
                                        BotStrings.LOG_HTTP_UNSAFE_REDIRECT_BLOCKED.format(
                                            url=next_display, error=safety_error
                                        ),
                                        emoji=LogEmojis.WARNING,
                                    )
                                return None

                            if _origin(request_url) != _origin(next_url):
                                for header_name in (
                                    "authorization", "proxy-authorization", "cookie",
                                    "x-api-key", "api-key", "host",
                                ):
                                    for key in list(req_headers):
                                        if str(key).lower() == header_name:
                                            req_headers.pop(key, None)

                            if (
                                (response.status == 303 and request_method != "HEAD")
                                or (response.status in {301, 302} and request_method == "POST")
                            ):
                                request_method = "GET"
                                request_kwargs.pop("data", None)
                                request_kwargs.pop("json", None)
                                for key in list(req_headers):
                                    if str(key).lower() in {"content-length", "content-type", "transfer-encoding"}:
                                        req_headers.pop(key, None)

                            request_kwargs.pop("params", None)
                            request_url = next_url
                            display_url = next_display
                            redirects += 1
                            continue

                        if response.status == 429:
                            retry_after_header = response.headers.get("Retry-After")
                            retry_delay = backoff_factor ** attempt
                            try:
                                if retry_after_header:
                                    retry_delay = max(retry_delay, float(retry_after_header))
                            except (TypeError, ValueError):
                                pass
                            if not suppress_errors:
                                await send_to_any_log("warning", BotStrings.LOG_HTTP_HTTP_1476.format(display_url=display_url, v0=attempt + 1, max_retries=max_retries, delay=retry_delay), emoji=LogEmojis.WARNING)
                            break

                        if response.status >= 500:
                            retry_delay = backoff_factor ** (attempt + 1)
                            if not suppress_errors:
                                await send_to_any_log("warning", BotStrings.LOG_HTTP_HTTP_0AF6.format(response_status=response.status, display_url=display_url, v0=attempt + 1, max_retries=max_retries, delay=retry_delay), emoji=LogEmojis.WARNING)
                            break

                        if 200 <= response.status < 300:
                            content_type = response.headers.get("Content-Type", "").lower()
                            text, read_error = await _read_response_text(response)
                            if read_error is not None:
                                if not suppress_errors:
                                    await send_to_any_log(
                                        "warning",
                                        BotStrings.LOG_HTTP_RESPONSE_REJECTED.format(
                                            error=read_error,
                                            url=display_url,
                                            limit=_response_limit(),
                                        ),
                                        emoji=LogEmojis.WARNING,
                                    )
                                return None
                            assert text is not None

                            if "application/json" in content_type:
                                try:
                                    return json.loads(text)
                                except Exception as _exc:
                                    log_suppressed_exception(_exc, "modules_utils/net/http_client.py:request")

                            stripped_text = text.strip()
                            if (stripped_text.startswith("{") and stripped_text.endswith("}")) or (stripped_text.startswith("[") and stripped_text.endswith("]")):
                                try:
                                    return json.loads(stripped_text)
                                except Exception as _exc:
                                    log_suppressed_exception(_exc, "modules_utils/net/http_client.py:request")
                            return text

                        if not suppress_errors:
                            await send_to_any_log(error_level, BotStrings.LOG_HTTP_HTTP.format(response_status=response.status, display_url=display_url), emoji=err_emoji)
                        return None

                if retry_delay is not None:
                    if attempt < max_retries - 1:
                        await asyncio.sleep(retry_delay)
                        continue
                    return None

            except HostnameResolutionError as resolution_error:
                if attempt < max_retries - 1:
                    await asyncio.sleep(backoff_factor ** attempt)
                    continue
                if not suppress_errors:
                    await send_to_any_log(
                        error_level,
                        BotStrings.LOG_HTTP_HOSTNAME_RESOLUTION_ERROR.format(
                            url=display_url, error=_sanitize_err(str(resolution_error))
                        ),
                        emoji=err_emoji,
                        exc_info=False,
                    )
                return None
            except UnsafeURLError as safety_error:
                if not suppress_errors:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_HTTP_UNSAFE_URL_BLOCKED.format(
                            url=display_url, error=safety_error
                        ),
                        emoji=LogEmojis.WARNING,
                    )
                return None
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if attempt < max_retries - 1:
                    await asyncio.sleep(backoff_factor ** attempt)
                    continue
                raw = str(e) if str(e) else str(
                    BotStrings.HTTP_ERROR_TIMEOUT
                    if isinstance(e, asyncio.TimeoutError)
                    else BotStrings.HTTP_ERROR_CONNECTION
                )
                err_msg = _sanitize_err(raw)
                if not suppress_errors:
                    await send_to_any_log(error_level, BotStrings.LOG_HTTP_REQUEST_ERROR.format(url=display_url, error=err_msg), emoji=err_emoji, exc_info=False)
            except Exception as e:
                raw = str(e) if str(e) else str(BotStrings.HTTP_ERROR_UNKNOWN)
                err_msg = _sanitize_err(raw)
                if not suppress_errors:
                    await send_to_any_log(error_level, BotStrings.LOG_HTTP_CRITICAL_ERROR.format(url=display_url, error=err_msg), emoji=err_emoji)
                break

        return None

    @classmethod
    async def get(cls, url: str, params: Optional[Dict[str, Any]] = None, **kwargs) -> Optional[Any]:
        """GET запрос."""
        return await cls.request("GET", url, params=params, **kwargs)

    @classmethod
    async def post(cls, url: str, data: Optional[Any] = None, json: Optional[Dict[str, Any]] = None, **kwargs) -> Optional[Any]:
        """POST запрос."""
        return await cls.request("POST", url, data=data, json=json, **kwargs)
