# modules_utils/discord/discord_utils.py
from __future__ import annotations

import os
import io
import json
import hashlib
import asyncio
import aiohttp
import ipaddress
import socket
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import urljoin, urlsplit

import discord

from modules_utils.core.url_utils import normalize_url
from modules_utils.core.suppressed_log import log_from_thread, log_suppressed_exception
from constants.base import BROWSER_USER_AGENT

_custom_assets_cache: Dict[str, str] = {}
_custom_assets_mtime_ns: int = 0
_custom_assets_missing_warned = False


async def resolve_discord_channel(client: Any, channel_id: Any) -> Optional[Any]:
    if not client or not channel_id:
        return None
    resolved_id = int(channel_id)
    get_channel = getattr(client, "get_channel", None)
    channel = get_channel(resolved_id) if callable(get_channel) else None
    if not channel:
        fetch_channel = getattr(client, "fetch_channel", None)
        if callable(fetch_channel):
            channel = await fetch_channel(resolved_id)
    return channel


def get_custom_asset_url(key: str) -> Optional[str]:
    """
    Возвращает прямой URL для ассета из custom_assets_urls.json, если настроен.
    """
    global _custom_assets_cache, _custom_assets_mtime_ns, _custom_assets_missing_warned
    if not key:
        return None

    try:
        from settings.data_files import Files
        config_path = getattr(Files, "CUSTOM_ASSETS_URLS_FILE", None)
        if not config_path or not os.path.exists(config_path):
            if not _custom_assets_missing_warned:
                _custom_assets_missing_warned = True
                from constants.strings import BotStrings
                missing_path = config_path or os.path.join(
                    Files.GLOBAL_CONFIGS_FOLDER, "custom_assets_urls.json"
                )
                log_from_thread(
                    str(BotStrings.LOG_CONFIG_CUSTOM_ASSETS_MISSING).format(path=missing_path)
                )
            return None

        _custom_assets_missing_warned = False
        mtime_ns = os.stat(config_path).st_mtime_ns
        if mtime_ns != _custom_assets_mtime_ns:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    _custom_assets_cache = data
                else:
                    _custom_assets_cache = {}
            _custom_assets_mtime_ns = mtime_ns

        clean_key = str(key).strip().lstrip('./').lstrip('/')
        variants = [
            str(key).strip(),
            clean_key,
            f"assets/{clean_key}" if not clean_key.startswith("assets/") else clean_key[len("assets/"):],
            os.path.basename(clean_key)
        ]

        for v in variants:
            val = _custom_assets_cache.get(v)
            if val and isinstance(val, str):
                norm_val = normalize_url(val)
                if norm_val:
                    return norm_val
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:get_custom_asset_url")

    return None


def resolve_asset_url(path: Optional[str]) -> Optional[str]:
    """
    Разрешает путь к ассету согласно режиму ASSETS_STORAGE_MODE ("local", "remote", "custom").
    1. Если передан веб-URL (включая //cdn..., экранированные URL, пробелы/Юникод), нормализует его.
    2. В режиме 'custom': сначала проверяет прямые ссылки из custom_assets_urls.json.
    3. В режиме 'local': возвращает ссылку Discord CDN из DiscordAssetStorage (если есть) или локальный путь.
    4. В режиме 'remote': возвращает ссылку Discord CDN или конкатенирует ASSETS_BASE_URL + относительный путь.
    """
    if not path or not isinstance(path, (str, bytes)):
        return path
    
    # Если байты, возвращаем как есть (например, для иконок)
    if isinstance(path, bytes):
        return path

    path_str = str(path).strip()
    if not path_str:
        return path_str

    # Если передан прямой веб-URL (и это не существующий локальный файл на диске)
    if not (path_str.startswith(('assets/', './assets/')) and os.path.isfile(path_str)):
        norm_incoming = normalize_url(path_str)
        if norm_incoming:
            if 'assets/' in norm_incoming:
                rel_path = 'assets/' + norm_incoming.split('assets/', 1)[1]
                if os.path.isfile(rel_path):
                    return rel_path
            return norm_incoming

    from settings.config import Config
    mode = getattr(Config, "ASSETS_STORAGE_MODE", "remote").lower().strip()

    # 1. Режим "custom" (прямые URL для каждого изображения)
    if mode in ("custom", "direct", "urls"):
        custom_url = get_custom_asset_url(path_str)
        if custom_url:
            return normalize_url(custom_url) or custom_url
        norm_url = normalize_url(path_str)
        if norm_url:
            return norm_url
        # Фоллбэк на base_url или DiscordAssetStorage, если для этого ассета нет прямой ссылки
        base_url = getattr(Config, "ASSETS_BASE_URL", "").strip()
        if base_url:
            base_url = base_url.rstrip('/')
            clean_path = path_str.lstrip('./').lstrip('/')
            full_remote = f"{base_url}/{clean_path}"
            return normalize_url(full_remote) or full_remote

    # 2. Режим "remote" (удаленный сайт / веб-сервер через ASSETS_BASE_URL)
    if mode == "remote":
        norm_url = normalize_url(path_str)
        if norm_url:
            return norm_url
        base_url = getattr(Config, "ASSETS_BASE_URL", "").strip()
        if base_url:
            base_url = base_url.rstrip('/')
            clean_path = path_str.lstrip('./').lstrip('/')
            full_remote = f"{base_url}/{clean_path}"
            return normalize_url(full_remote) or full_remote

    # 3. Режим "local" (локальные файлы из assets/ или служебный канал Discord)
    try:
        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
        discord_cdn_url = DiscordAssetStorage.get_asset_url(path_str)
        if discord_cdn_url:
            return normalize_url(discord_cdn_url) or discord_cdn_url
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:resolve_asset_url")

    norm_url = normalize_url(path_str)
    if norm_url:
        if 'assets/' in norm_url:
            rel_path = 'assets/' + norm_url.split('assets/', 1)[1]
            if os.path.isfile(rel_path):
                return rel_path
        return norm_url

    return path_str


def get_embed_visual(config: Optional[Dict[str, Any]], key: str, *extra_keys: str) -> Optional[Any]:
    """Возвращает первое непустое значение канонического поля эмбеда."""
    if not isinstance(config, dict):
        return None
    keys = [key]
    for extra in extra_keys:
        if extra not in keys:
            keys.append(extra)
    for k in keys:
        val = config.get(k)
        if val is None:
            continue
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                return stripped
            continue
        return val
    return None


def apply_embed_visuals(
    embed: "discord.Embed",
    config: Optional[Dict[str, Any]],
    *,
    keep_footer_text: bool = False,
) -> "discord.Embed":
    """Ставит author/thumbnail/image/footer из канонических полей JSON."""
    from modules_utils.core.url_utils import clean_embed_urls

    cfg = config or {}
    nested = cfg.get("embed")
    if isinstance(nested, dict):
        cfg = nested

    author_name = get_embed_visual(cfg, "author_name")
    if author_name:
        raw_icon = get_embed_visual(cfg, "author_icon_url") or ""
        author_icon = resolve_asset_url(raw_icon) if raw_icon else None
        author_url = get_embed_visual(cfg, "author_url")
        embed.set_author(
            name=author_name,
            icon_url=author_icon or None,
            url=author_url or None,
        )

    raw_thumb = get_embed_visual(cfg, "thumbnail_url")
    if raw_thumb:
        thumb = resolve_asset_url(raw_thumb)
        if thumb:
            embed.set_thumbnail(url=thumb)

    raw_image = get_embed_visual(cfg, "image_url")
    if raw_image:
        image = resolve_asset_url(raw_image)
        if image:
            embed.set_image(url=image)

    footer_icon_raw = get_embed_visual(cfg, "footer_icon_url") or ""
    footer_icon = resolve_asset_url(footer_icon_raw) if footer_icon_raw else None
    existing_footer = embed.footer.text if embed.footer else None
    footer_text = existing_footer if keep_footer_text and existing_footer else get_embed_visual(cfg, "footer_text")
    if not footer_text and keep_footer_text:
        footer_text = existing_footer
    if footer_text:
        embed.set_footer(text=footer_text, icon_url=footer_icon or None)
    elif footer_icon and existing_footer:
        embed.set_footer(text=existing_footer, icon_url=footer_icon)

    clean_embed_urls(embed)
    return embed


def load_embed_visual_config(path: Optional[str], nested_key: str = "embed") -> Dict[str, Any]:
    """Читает visual-поля эмбеда из JSON; пустой dict если файла нет."""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        nested = data.get(nested_key) if nested_key else None
        if isinstance(nested, dict):
            return nested
        return data
    except Exception:
        return {}


def _embed_image_extension(url: str) -> str:
    """Определяет расширение файла изображения из URL (по умолчанию .jpg)."""
    path = str(url).split("?", 1)[0]
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return ext
    return ".jpg"


def _is_discord_hosted_url(url: str) -> bool:
    """True, если URL уже размещён на CDN Discord (скачивать не нужно)."""
    if not url:
        return False
    return any(host in url for host in (
        "cdn.discordapp.com",
        "media.discordapp.net",
        "images-ext-",
        "discordapp.com/assets",
        "discord.com/assets",
    ))


class MediaDownloadError(ValueError):
    """Base error for rejected remote media downloads."""


class MediaSizeError(MediaDownloadError):
    """Raised when declared or streamed media exceeds the configured limit."""


class MediaUrlError(MediaDownloadError):
    """Raised when a remote media URL cannot be safely validated."""


_DEFAULT_MEDIA_MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
_MEDIA_READ_CHUNK_BYTES = 64 * 1024
_MAX_MEDIA_REDIRECTS = 5


def media_max_download_bytes() -> int:
    """Returns the positive process-wide limit for media kept in memory."""
    from settings.config import Config

    try:
        value = int(getattr(Config, "MEDIA_MAX_DOWNLOAD_BYTES", _DEFAULT_MEDIA_MAX_DOWNLOAD_BYTES))
    except (TypeError, ValueError):
        value = _DEFAULT_MEDIA_MAX_DOWNLOAD_BYTES
    return value if value > 0 else _DEFAULT_MEDIA_MAX_DOWNLOAD_BYTES


async def _validate_media_url_fallback(url: str) -> str:
    """Validates HTTP(S) media URLs while the shared url_safety helper is unavailable."""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port or (443 if scheme == "https" else 80)
    except (TypeError, ValueError) as exc:
        raise MediaUrlError("invalid media URL") from exc

    if scheme not in ("http", "https") or not parts.netloc or not host:
        raise MediaUrlError("media URL must use HTTP or HTTPS")
    if parts.username is not None or parts.password is not None:
        raise MediaUrlError("media URL credentials are not allowed")
    if "\\" in parts.netloc or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise MediaUrlError("invalid media URL")
    if any(ch.isspace() for ch in raw):
        raise MediaUrlError("media URL contains whitespace")

    host_key = host.rstrip(".").lower()
    if host_key == "localhost" or host_key.endswith((
        ".localhost", ".local", ".internal", ".home.arpa",
    )):
        raise MediaUrlError("local media URLs are not allowed")

    try:
        addresses = [ipaddress.ip_address(host_key)]
    except ValueError:
        try:
            resolved = await asyncio.to_thread(
                socket.getaddrinfo, host, port, type=socket.SOCK_STREAM
            )
            addresses = [ipaddress.ip_address(item[4][0]) for item in resolved]
        except (OSError, ValueError, IndexError) as exc:
            raise MediaUrlError("media URL host could not be resolved") from exc

    if not addresses or any(not address.is_global for address in addresses):
        raise MediaUrlError("non-public media URLs are not allowed")
    return raw


async def validate_media_url(url: str) -> str:
    """Uses the shared URL-safety helper when present, otherwise a local fallback."""
    try:
        from modules_utils.net import url_safety
    except ImportError:
        return await _validate_media_url_fallback(url)

    validator = getattr(url_safety, "validate_url", None)
    if validator is None:
        validator = getattr(url_safety, "validate_public_url", None)
    if validator is None:
        return await _validate_media_url_fallback(url)

    from settings.config import Config

    try:
        # validate_url returns None on success; some compatible helpers return a
        # normalized URL. Both are accepted, while False explicitly rejects.
        result = validator(
            url,
            allow_private_hosts=bool(getattr(Config, "HTTP_ALLOW_PRIVATE_HOSTS", False)),
        )
        if hasattr(result, "__await__"):
            result = await result
    except Exception as exc:
        raise MediaUrlError(str(exc) or "media URL was rejected") from exc
    if result is False:
        raise MediaUrlError("media URL was rejected")
    return result if isinstance(result, str) else url


async def _read_media_response(resp: Any, max_bytes: int) -> bytes:
    """Reads a response without trusting Content-Length or buffering past the limit."""
    content_length = resp.headers.get("Content-Length")
    if content_length is not None:
        try:
            declared_size = int(str(content_length).strip())
        except (TypeError, ValueError) as exc:
            raise MediaDownloadError("invalid media Content-Length") from exc
        if declared_size < 0:
            raise MediaDownloadError("invalid media Content-Length")
        if declared_size > max_bytes:
            raise MediaSizeError(f"media exceeds {max_bytes} bytes")

    content = bytearray()
    async for chunk in resp.content.iter_chunked(_MEDIA_READ_CHUNK_BYTES):
        if not chunk:
            continue
        if len(content) + len(chunk) > max_bytes:
            raise MediaSizeError(f"media exceeds {max_bytes} bytes")
        content.extend(chunk)
    return bytes(content)


async def download_media_bytes(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    attempts: int = 1,
) -> Tuple[Optional[bytes], Optional[int], Optional[Any]]:
    """Downloads bounded media, validating every redirect target.

    Returns (data, status, error). No bytes are returned unless the complete body
    fits within Config.MEDIA_MAX_DOWNLOAD_BYTES.
    """
    from modules_utils.net.http_client import HttpClient
    from settings.config import Config

    max_bytes = media_max_download_bytes()
    try:
        total_timeout = max(1, int(getattr(Config, "HTTP_TIMEOUT_TOTAL", 45)))
    except (TypeError, ValueError):
        total_timeout = 45
    try:
        attempt_count = max(1, min(3, int(attempts)))
    except (TypeError, ValueError):
        attempt_count = 1

    request_headers = {"User-Agent": BROWSER_USER_AGENT}
    if headers:
        request_headers.update(headers)
    timeout = aiohttp.ClientTimeout(total=total_timeout)
    last_status: Optional[int] = None
    last_err: Optional[Any] = None

    for attempt in range(attempt_count):
        current_url = str(url)
        try:
            session = await HttpClient.get_session()
            for redirect_count in range(_MAX_MEDIA_REDIRECTS + 1):
                current_url = await validate_media_url(current_url)
                async with session.get(
                    current_url,
                    headers=request_headers,
                    timeout=timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        location = resp.headers.get("Location")
                        if not location:
                            last_status, last_err = resp.status, f"HTTP {resp.status}"
                            break
                        if redirect_count >= _MAX_MEDIA_REDIRECTS:
                            last_status, last_err = resp.status, "too many redirects"
                            break
                        current_url = urljoin(current_url, location)
                        continue
                    if resp.status != 200:
                        last_status, last_err = resp.status, f"HTTP {resp.status}"
                        break
                    data = await _read_media_response(resp, max_bytes)
                    if not data:
                        last_status, last_err = resp.status, "empty response"
                        break
                    return data, resp.status, None
        except (MediaSizeError, MediaUrlError) as exc:
            last_status, last_err = None, exc
            break
        except Exception as exc:
            last_status, last_err = None, exc
        if attempt + 1 < attempt_count:
            await asyncio.sleep(1.0)

    return None, last_status, last_err


def _read_local_media_file_sync(path: str, max_bytes: int) -> bytes:
    """Reads a local media file with the same hard limit as remote media."""
    try:
        if os.path.getsize(path) > max_bytes:
            raise MediaSizeError(f"media exceeds {max_bytes} bytes")
    except OSError:
        raise
    content = bytearray()
    with open(path, "rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(_MEDIA_READ_CHUNK_BYTES), b""):
            if len(content) + len(chunk) > max_bytes:
                raise MediaSizeError(f"media exceeds {max_bytes} bytes")
            content.extend(chunk)
    return bytes(content)


async def read_local_media_file(path: str) -> bytes:
    """Reads a local image without blocking the event loop or exceeding the media limit."""
    return await asyncio.to_thread(
        _read_local_media_file_sync, path, media_max_download_bytes()
    )


async def _fetch_image_bytes(url: str):
    """Скачивает изображение. Возвращает (data, status, error).

    До трёх попыток: VK/CDN иногда отдают разовый сбой (403/5xx/таймаут) — без ретрая
    картинка оставалась внешней ссылкой и потом «не прогружалась»/была размытой.
    """
    return await download_media_bytes(url, attempts=3)


async def download_embed_images(embed: Any, context: str = "") -> List[discord.File]:
    """
    Скачивает внешние изображения эмбеда на стороне бота и подменяет их на attachment://.
    Нужно для окружений, где серверы Discord не могут скачать исходный URL
    (например, VK/российские CDN), из-за чего картинка отображается пустой или размытой.
    Любой случай, когда картинка не была доставлена, логируется как ошибка.
    """
    files: List[discord.File] = []
    if not embed or not hasattr(embed, "to_dict"):
        return files

    from modules_utils.core.url_utils import normalize_url
    from constants.emojis import LogEmojis
    from constants.strings import BotStrings
    from log_system.logger_helper import send_to_any_log
    from constants.base import DiscordLimits

    ctx = context or "-"

    async def _process(url_val, setter, clearer, label: str):
        if not url_val:
            return
        raw = str(url_val).strip()
        if not raw or raw.startswith("attachment://") or raw.startswith("data:"):
            return
        if not (raw.startswith("http://") or raw.startswith("https://")):
            return
        if _is_discord_hosted_url(raw):
            return

        norm = normalize_url(raw) or raw
        data, status, err = await _fetch_image_bytes(norm)
        if not data:
            await send_to_any_log(
                "error",
                BotStrings.LOG_EMBED_IMG_FETCH_ERROR.format(
                    url=norm, context=ctx, status=status, error=err
                ),
                emoji=LogEmojis.ERROR,
            )
            if (isinstance(err, (MediaSizeError, MediaUrlError)) or len(raw) > 2048) and clearer:
                try:
                    clearer()
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:_process")
            return

        if len(data) > DiscordLimits.MAX_FILE_SIZE:
            await send_to_any_log(
                "error",
                BotStrings.LOG_EMBED_IMG_TOO_LARGE.format(
                    url=norm, context=ctx,
                    max_mb=DiscordLimits.MAX_FILE_SIZE // (1024 * 1024)
                ),
                emoji=LogEmojis.ERROR,
            )
            if clearer:
                try:
                    clearer()
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:_process")
            return

        ext = _embed_image_extension(norm)
        fname = f"embed_{label}_{hashlib.md5(norm.encode('utf-8')).hexdigest()[:10]}{ext}"
        try:
            f = discord.File(io.BytesIO(data), filename=fname)
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_EMBED_IMG_ATTACH_ERROR.format(url=norm, context=ctx, error=e),
                emoji=LogEmojis.ERROR,
            )
            return

        try:
            setter(url=f"attachment://{fname}")
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_EMBED_IMG_ATTACH_ERROR.format(url=norm, context=ctx, error=e),
                emoji=LogEmojis.ERROR,
            )
            return
        files.append(f)

    image = getattr(embed, "image", None)
    await _process(
        getattr(image, "url", None) if image else None,
        embed.set_image,
        getattr(embed, "remove_image", None),
        "img",
    )

    thumbnail = getattr(embed, "thumbnail", None)
    await _process(
        getattr(thumbnail, "url", None) if thumbnail else None,
        embed.set_thumbnail,
        getattr(embed, "remove_thumbnail", None),
        "thumb",
    )

    author = getattr(embed, "author", None)
    if author and getattr(author, "icon_url", None):
        author_name = author.name
        author_url = getattr(author, "url", None)

        def _set_author_icon(url):
            embed.set_author(name=author_name, url=author_url, icon_url=url)

        def _clear_author_icon():
            embed.set_author(name=author_name, url=author_url)

        await _process(author.icon_url, _set_author_icon, _clear_author_icon, "author")

    footer = getattr(embed, "footer", None)
    if footer and getattr(footer, "icon_url", None):
        footer_text = footer.text
        if not footer_text:
            footer_text = "\u200b"

        def _set_footer_icon(url):
            embed.set_footer(text=footer_text, icon_url=url)

        def _clear_footer_icon():
            embed.set_footer(text=footer_text)

        await _process(footer.icon_url, _set_footer_icon, _clear_footer_icon, "footer")

    return files


async def collect_embed_media_files(embeds: Any, context: str = "") -> List[discord.File]:
    """Скачивает внешние картинки для списка эмбедов и возвращает вложения для отправки."""
    result: List[discord.File] = []
    if not embeds:
        return result
    if isinstance(embeds, discord.Embed):
        embeds = [embeds]
    from constants.emojis import LogEmojis
    from constants.strings import BotStrings
    from log_system.logger_helper import send_to_any_log

    ctx = context or "-"
    for emb in embeds:
        if isinstance(emb, discord.Embed):
            try:
                result.extend(await download_embed_images(emb, context=context))
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_EMBED_IMG_COLLECT_ERROR.format(context=ctx, error=e),
                    emoji=LogEmojis.ERROR,
                )
    return result


async def resolve_webhook_avatar_url(bot: Any, avatar_setting: Any, context: str = "") -> Optional[str]:
    """
    Готовит avatar_url вебхука так, чтобы Discord мог его скачать:
    локальные файлы и внешние URL (VK/РФ CDN) рехостятся на Discord CDN.
    Discord API не принимает attachment:// для avatar_url.
    """
    from constants.emojis import LogEmojis
    from constants.strings import BotStrings
    from log_system.logger_helper import send_to_any_log
    from constants.base import DiscordLimits
    from settings.config import Config

    if getattr(Config, "DONT_CHANGE_AVATARS_WEBHOOK", False):
        return None
    if not avatar_setting or avatar_setting is discord.utils.MISSING:
        return None

    raw = str(avatar_setting).strip()
    if not raw:
        return None
    ctx = context or "-"

    if raw.startswith("attachment://") or raw.startswith("data:"):
        return None

    if _is_discord_hosted_url(raw):
        return normalize_url(raw) or raw

    try:
        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
    except Exception:
        DiscordAssetStorage = None

    local_path = None
    if not raw.startswith(("http://", "https://")):
        resolved = resolve_asset_url(raw)
        if resolved and _is_discord_hosted_url(str(resolved)):
            return normalize_url(str(resolved)) or str(resolved)
        candidates = [
            raw,
            raw.lstrip("./").lstrip("/"),
            os.path.join("assets", os.path.basename(raw)),
        ]
        if resolved and not str(resolved).startswith(("http://", "https://")):
            candidates.insert(0, str(resolved))
        for cand in candidates:
            if cand and os.path.isfile(cand):
                local_path = cand
                break
        if local_path and DiscordAssetStorage and bot:
            try:
                cdn = await DiscordAssetStorage.get_or_upload_asset(bot, local_path)
                if cdn:
                    return normalize_url(cdn) or cdn
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_WEBHOOK_AVATAR_REHOST_ERROR.format(url=local_path, context=ctx, error=e),
                    emoji=LogEmojis.ERROR,
                )
        return None

    fetch_url = normalize_url(raw) or raw
    cache_key = f"rehost/avatar_{hashlib.md5(fetch_url.encode('utf-8')).hexdigest()[:16]}{_embed_image_extension(fetch_url)}"
    if DiscordAssetStorage:
        cached = DiscordAssetStorage.get_asset_url(cache_key)
        if cached and not DiscordAssetStorage.is_url_expired_or_near(cached):
            return normalize_url(cached) or cached

    data, status, err = await _fetch_image_bytes(fetch_url)
    if not data:
        await send_to_any_log(
            "error",
            BotStrings.LOG_WEBHOOK_AVATAR_REHOST_ERROR.format(
                url=fetch_url, context=ctx, error=f"status={status} {err}"
            ),
            emoji=LogEmojis.ERROR,
        )
        return None
    if len(data) > DiscordLimits.MAX_FILE_SIZE:
        await send_to_any_log(
            "error",
            BotStrings.LOG_EMBED_IMG_TOO_LARGE.format(
                url=fetch_url, context=ctx,
                max_mb=DiscordLimits.MAX_FILE_SIZE // (1024 * 1024),
            ),
            emoji=LogEmojis.ERROR,
        )
        return None

    if DiscordAssetStorage and bot:
        try:
            fname = os.path.basename(cache_key)
            cdn = await DiscordAssetStorage.upload_bytes(bot, data, fname, asset_key=cache_key)
            if cdn:
                return normalize_url(cdn) or cdn
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_WEBHOOK_AVATAR_REHOST_ERROR.format(url=fetch_url, context=ctx, error=e),
                emoji=LogEmojis.ERROR,
            )
            return None

    await send_to_any_log(
        "error",
        BotStrings.LOG_WEBHOOK_AVATAR_REHOST_ERROR.format(
            url=fetch_url, context=ctx, error="assets storage unavailable"
        ),
        emoji=LogEmojis.ERROR,
    )
    return None


def prepare_embed_local_files(embed: Any) -> List[discord.File]:
    """
    Сканирует discord.Embed на наличие локальных путей к файлам ассетов или невалидных URL.
    1. Проверяет custom_assets_urls.json (в режиме custom).
    2. Проверяет наличие ссылки в DiscordAssetStorage (если есть, подставляет https:// CDN ссылку).
    3. Если ссылки нет:
       - Для embed.image и embed.thumbnail создаёт discord.File и заменяет на attachment://filename.
       - Для embed.author.icon_url и embed.footer.icon_url внешние URL конвертируются
         в attachment://-вложения (передаются в files), как и для основного изображения.
    Возвращает список созданных discord.File для передачи в send(embed=embed, files=files).
    """
    files: List[discord.File] = []
    attached_filenames = set()

    def sanitize_and_resolve_url(url_val: Optional[str], allow_attachment: bool = True) -> Tuple[Optional[str], Optional[discord.File], bool]:
        """
        Возвращает (нормализованный_url_или_none, файл_или_none, валиден_ли_url).
        """
        if url_val is None:
            return None, None, True
        if not isinstance(url_val, str):
            return None, None, False
            
        u_str = url_val.strip()
        if not u_str:
            return None, None, False

        # Валидные URL-схемы для Discord (HTTP/HTTPS после нормализации)
        norm_http = normalize_url(u_str)
        if norm_http:
            return norm_http, None, True

        if u_str.startswith('data:'):
            return u_str, None, True
        if u_str.startswith('attachment://'):
            return (u_str, None, True) if allow_attachment else (None, None, False)

        # 0. Проверяем Custom URLs (если режим custom)
        from settings.config import Config
        mode = getattr(Config, "ASSETS_STORAGE_MODE", "remote").lower().strip()
        if mode in ("custom", "direct", "urls"):
            custom_url = get_custom_asset_url(u_str)
            if custom_url:
                norm_c = normalize_url(custom_url) or custom_url
                return norm_c, None, True

        # 1. Проверяем DiscordAssetStorage на наличие Discord CDN URL
        try:
            from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
            discord_cdn_url = DiscordAssetStorage.get_asset_url(u_str)
            if discord_cdn_url:
                norm_d = normalize_url(discord_cdn_url) or discord_cdn_url
                return norm_d, None, True
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:sanitize_and_resolve_url")

        # 2. Проверяем локальные файлы (только если разрешен attachment)
        if allow_attachment:
            candidate = u_str.lstrip('./').lstrip('/')
            file_path = None
            if os.path.isfile(candidate):
                file_path = candidate
            elif os.path.isfile(u_str):
                file_path = u_str

            if file_path:
                if os.path.getsize(file_path) > media_max_download_bytes():
                    return None, None, False
                fname = os.path.basename(file_path)
                if fname in attached_filenames:
                    return f"attachment://{fname}", None, True
                try:
                    f = discord.File(file_path, filename=fname)
                    attached_filenames.add(fname)
                    return f"attachment://{fname}", f, True
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:sanitize_and_resolve_url")

        return None, None, False

    # 1. embed.image поддерживает attachment://
    # is not None: пустая строка "" тоже должна попадать в санитизацию,
    # иначе {"url": ""} уходит в API и Discord отвечает 50035.
    if hasattr(embed, 'image') and embed.image and getattr(embed.image, 'url', None) is not None:
        new_url, f, is_valid = sanitize_and_resolve_url(embed.image.url, allow_attachment=True)
        if f:
            files.append(f)
        if new_url:
            embed.set_image(url=new_url)
        elif not is_valid or not new_url:
            embed._image = {}
            if hasattr(embed, 'remove_image'):
                embed.remove_image()

    # 2. embed.thumbnail поддерживает attachment://
    if hasattr(embed, 'thumbnail') and embed.thumbnail and getattr(embed.thumbnail, 'url', None) is not None:
        new_url, f, is_valid = sanitize_and_resolve_url(embed.thumbnail.url, allow_attachment=True)
        if f:
            files.append(f)
        if new_url:
            embed.set_thumbnail(url=new_url)
        elif not is_valid or not new_url:
            embed._thumbnail = {}
            if hasattr(embed, 'remove_thumbnail'):
                embed.remove_thumbnail()

    # 3. embed.author.icon_url поддерживает HTTP(S) и attachment://
    if hasattr(embed, 'author') and embed.author:
        new_url = None
        if getattr(embed.author, 'icon_url', None):
            new_url, f, is_valid = sanitize_and_resolve_url(embed.author.icon_url, allow_attachment=True)
            if f:
                files.append(f)
        
        author_url = getattr(embed.author, 'url', None)
        norm_author_url = normalize_url(author_url) if author_url else None
        
        raw_name = getattr(embed.author, 'name', None)
        author_name = str(raw_name).strip() if raw_name is not None else ""
        if not author_name and (new_url or norm_author_url):
            author_name = "\u200b"

        if author_name:
            embed.set_author(name=author_name, url=norm_author_url, icon_url=new_url)
        else:
            embed._author = {}

    # 4. embed.footer.icon_url поддерживает HTTP(S) и attachment://
    if hasattr(embed, 'footer') and embed.footer:
        new_url = None
        if getattr(embed.footer, 'icon_url', None):
            new_url, f, is_valid = sanitize_and_resolve_url(embed.footer.icon_url, allow_attachment=True)
            if f:
                files.append(f)
        
        raw_footer_text = getattr(embed.footer, 'text', None)
        footer_text = str(raw_footer_text).strip() if raw_footer_text is not None else ""
        if not footer_text and new_url:
            footer_text = "\u200b"
            
        if footer_text:
            embed.set_footer(text=footer_text, icon_url=new_url)
        else:
            embed._footer = {}

    return files


def refresh_discord_files(files: Optional[Union[Any, Sequence[Any]]]) -> Optional[List[Any]]:
    """
    Гарантирует, что все объекты discord.File в списке открыты, сброшены в начало (seek(0))
    и готовы к отправке или повторной отправке.
    """
    if files is None or files is discord.utils.MISSING:
        return None

    if isinstance(files, discord.File):
        file_list = [files]
    elif isinstance(files, (list, tuple, set)):
        file_list = list(files)
    else:
        file_list = [files]

    refreshed: List[Any] = []

    for f in file_list:
        if isinstance(f, discord.File):
            fp = getattr(f, "fp", None)
            is_closed = getattr(fp, "closed", False) if fp is not None else True

            if is_closed:
                fp_name = getattr(fp, "name", None)
                if fp_name and isinstance(fp_name, (str, bytes, os.PathLike)) and os.path.exists(fp_name):
                    try:
                        new_file = discord.File(
                            fp_name,
                            filename=getattr(f, "_filename", None) or getattr(f, "filename", None),
                            spoiler=getattr(f, "spoiler", False),
                            description=getattr(f, "description", None)
                        )
                        refreshed.append(new_file)
                        continue
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:refresh_discord_files")
                continue
            else:
                try:
                    if hasattr(f, "reset") and callable(f.reset):
                        f.reset()
                    elif hasattr(fp, "seek") and callable(fp.seek):
                        fp.seek(getattr(f, "_original_pos", 0))
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:refresh_discord_files")
                refreshed.append(f)
        elif isinstance(f, (str, bytes, os.PathLike)) and isinstance(f, (str, os.PathLike)) and os.path.exists(f):
            try:
                refreshed.append(discord.File(f))
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:refresh_discord_files")
        else:
            refreshed.append(f)

    return refreshed if refreshed else None


_PUBLISHED_MESSAGE_IDS: Dict[int, float] = {}
_MAX_PUBLISHED_CACHE: int = 2000
_PUBLISHED_TTL_SECONDS: int = 7200
_PUBLISHED_NS = "discord:crosspost:published"
_published_cache_loaded = False
_published_cache_lock: Optional[asyncio.Lock] = None


def _get_published_cache_lock() -> asyncio.Lock:
    global _published_cache_lock
    if _published_cache_lock is None:
        _published_cache_lock = asyncio.Lock()
    return _published_cache_lock


async def _ensure_published_cache_loaded() -> None:
    """Ленивая подгрузка свежих ID из runtime_state после рестарта."""
    global _published_cache_loaded
    if _published_cache_loaded:
        return
    async with _get_published_cache_lock():
        if _published_cache_loaded:
            return
        try:
            from modules_utils.system.runtime_state import get_runtime_state_store
            store = get_runtime_state_store()
            await store.init_db()
            async with store._connect() as db:
                now_ts = int(datetime.now().timestamp())
                cur = await db.execute(
                    "SELECT dedup_key, expires_at FROM runtime_dedup WHERE namespace = ? AND expires_at > ?",
                    (_PUBLISHED_NS, now_ts),
                )
                rows = await cur.fetchall()
            for key, expires_at in rows:
                try:
                    _PUBLISHED_MESSAGE_IDS[int(key)] = float(expires_at - _PUBLISHED_TTL_SECONDS)
                except Exception:
                    continue
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:_ensure_published_cache_loaded")
            return
        _published_cache_loaded = True


def _trim_published_cache() -> None:
    if len(_PUBLISHED_MESSAGE_IDS) <= _MAX_PUBLISHED_CACHE:
        return
    now = datetime.now().timestamp()
    expired = [k for k, v in _PUBLISHED_MESSAGE_IDS.items() if now - v > _PUBLISHED_TTL_SECONDS]
    for k in expired:
        _PUBLISHED_MESSAGE_IDS.pop(k, None)
    if len(_PUBLISHED_MESSAGE_IDS) > _MAX_PUBLISHED_CACHE:
        for k in list(_PUBLISHED_MESSAGE_IDS.keys())[:500]:
            _PUBLISHED_MESSAGE_IDS.pop(k, None)


async def mark_message_as_published(msg_id: Any) -> None:
    """Регистрирует идентификатор сообщения как опубликованного (память + SQLite TTL)."""
    if not msg_id:
        return
    try:
        m_id = int(msg_id)
        _PUBLISHED_MESSAGE_IDS[m_id] = datetime.now().timestamp()
        _trim_published_cache()
        try:
            from modules_utils.system.runtime_state import get_runtime_state_store
            store = get_runtime_state_store()
            await store.init_db()
            await store.mark_seen(_PUBLISHED_NS, str(m_id), _PUBLISHED_TTL_SECONDS)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:mark_message_as_published:persist")
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:mark_message_as_published")


async def is_message_already_published(msg_id: Any) -> bool:
    """Проверяет, было ли данное сообщение уже опубликовано/обработано."""
    if not msg_id:
        return False
    try:
        m_id = int(msg_id)
    except Exception:
        return False
    if m_id in _PUBLISHED_MESSAGE_IDS:
        return True
    await _ensure_published_cache_loaded()
    if m_id in _PUBLISHED_MESSAGE_IDS:
        return True
    try:
        from modules_utils.system.runtime_state import get_runtime_state_store
        store = get_runtime_state_store()
        await store.init_db()
        seen = await store.has_seen(_PUBLISHED_NS, str(m_id))
        if seen:
            _PUBLISHED_MESSAGE_IDS[m_id] = datetime.now().timestamp()
            _trim_published_cache()
        return seen
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/discord/discord_utils.py:is_message_already_published")
        return False


__all__ = [
    "get_custom_asset_url",
    "resolve_asset_url",
    "get_embed_visual",
    "apply_embed_visuals",
    "load_embed_visual_config",
    "download_embed_images",
    "collect_embed_media_files",
    "resolve_webhook_avatar_url",
    "prepare_embed_local_files",
    "refresh_discord_files",
    "_PUBLISHED_MESSAGE_IDS",
    "_MAX_PUBLISHED_CACHE",
    "mark_message_as_published",
    "is_message_already_published",
]
