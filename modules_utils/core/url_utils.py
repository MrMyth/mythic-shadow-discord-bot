# modules_utils/core/url_utils.py
from __future__ import annotations

import os
import re
import html
import urllib.parse
from typing import Any, Optional, Union
from modules_utils.core.suppressed_log import log_suppressed_exception


def normalize_url(url: Optional[Union[str, Any]]) -> Optional[str]:
    """
    Централизованная нормализация и валидация URL:
    - Удаляет окружающие пробелы, переводы строк и zero-width символы.
    - Декодирует JSON-экранирование: сначала \\\\/ -> /, затем \\/ -> / (иначе \\\\/ остаётся \\/), \\" -> ", unicode-эскейпы (\\u0026 -> &, etc.).
    - Декодирует HTML-сущности (&amp; -> &, &#38; -> &, &quot; -> ", etc.).
    - Нормализует относительные протоколы (//cdn... -> https://cdn...).
    - Исправляет опечатки в схемах (http:/ -> http://, https:/ -> https://).
    - Валидирует схему (строго http или https) и наличие валидного сетевого хоста (netloc).
    - Кодирует IDN (кириллические домены) в Punycode (xn--...).
    - Экранирует пробелы (%20) и Unicode-символы в path/query/fragment согласно RFC 3986,
      предотвращая двойное экранирование уже корректных последовательностей (%XX).
    - Проверяет длину (<= 2048 символов, лимит Discord) и отсутствие управляющих символов.
    Возвращает очищенный валидный HTTP/HTTPS URL или None.
    """
    if not url:
        return None
    if not isinstance(url, (str, bytes)):
        return None
    if isinstance(url, bytes):
        try:
            val = url.decode("utf-8", errors="ignore")
        except Exception:
            return None
    else:
        val = str(url)

    # 1. Очистка от пробелов, переводов строк и zero-width символов
    val = val.strip().strip("\u200b\u200c\u200d\ufeff\r\n\t ")
    if not val:
        return None

    # 2. JSON-экранирование: unicode escapes (\u0026 -> &, \u002f -> /) и слеши
    #    (сначала \\/ -> /, затем \/ -> /: обратный порядок оставляет \\/ как \/)
    if r"\u" in val or r"\U" in val:
        try:
            val = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), val)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:normalize_url")
    val = val.replace(r"\\/", "/").replace(r"\/", "/").replace(r'\"', '"')

    # 3. HTML-сущности (&amp; -> &, &#38; -> &, etc.) с защитой от двойного экранирования
    for _ in range(3):
        if "&" in val:
            new_val = html.unescape(val)
            if new_val == val:
                break
            val = new_val
        else:
            break

    # Повторный strip на случай, если сущности содержали пробельные символы
    val = val.strip().strip("\u200b\u200c\u200d\ufeff\r\n\t ")
    if not val:
        return None

    # 4. Протокольно-относительные ссылки (//cdn...) и опечатки в схемах
    if val.startswith("//"):
        val = "https:" + val
    elif re.match(r"^https?:/+[^\s/]", val):
        val = re.sub(r"^(https?):/+", r"\1://", val)

    # 5. Парсинг компонентов URL через urllib.parse.urlsplit
    try:
        parts = urllib.parse.urlsplit(val)
    except Exception:
        return None

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if not parts.netloc:
        return None

    # 6. Нормализация netloc (IDN / Punycode для не-ASCII доменов)
    netloc = parts.netloc
    try:
        host, sep, port = netloc.rpartition(":") if (":" in netloc and not netloc.endswith("]")) else (netloc, "", "")
        if not (host.startswith("[") and host.endswith("]")):
            host = host.encode("idna").decode("ascii")
        netloc = f"{host}:{port}" if sep else host
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:normalize_url")

    # 7. Нормализация path, query, fragment:
    # Защита от двойного экранирования (unquote перед quote) и кодирование пробелов/Unicode
    safe_path = "/:@!$&'()*+,;=-_.~"
    safe_query = "&/?=:@!$'()*+,;-_.~"
    safe_fragment = "?/:@!$&'()*+,;=-_.~"

    try:
        path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe=safe_path)
        query = urllib.parse.quote(urllib.parse.unquote(parts.query), safe=safe_query) if parts.query else ""
        fragment = urllib.parse.quote(urllib.parse.unquote(parts.fragment), safe=safe_fragment) if parts.fragment else ""
        normalized = urllib.parse.urlunsplit((scheme, netloc, path, query, fragment))
    except Exception:
        return None

    # 8. Проверка длины и отсутствия управляющих символов
    if len(normalized) > 2048:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in normalized):
        return None

    return normalized


def _is_http_url_loose(url: Any) -> bool:
    """Мягкая проверка: http(s) с сетевым хостом, без ограничения длины (лимит Discord 2048)."""
    if not url or not isinstance(url, str):
        return False
    val = url.strip()
    if not val.startswith(("http://", "https://")):
        return False
    try:
        return bool(urllib.parse.urlsplit(val).netloc)
    except Exception:
        return False


def _log_embed_url_stripped(field_type: str, url: str) -> None:
    """Логирует ошибку, когда URL изображения эмбеда отброшен как невалидный."""
    try:
        from modules_utils.core.async_utils import safe_create_task
        from log_system.logger_helper import send_to_any_log
        from constants.strings import BotStrings
        from constants.emojis import LogEmojis
        safe_create_task(send_to_any_log(
            "error",
            BotStrings.LOG_EMBED_IMG_STRIPPED.format(field=field_type, url=url),
            emoji=LogEmojis.ERROR,
        ))
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:_log_embed_url_stripped")


def clean_embed_urls(embed: Any) -> Any:
    """
    Централизованно проверяет и нормализует все URL в discord.Embed:
    - embed.image (url)
    - embed.thumbnail (url)
    - embed.author (icon_url, url)
    - embed.footer (icon_url)
    Исправляет HTML/JSON экранирование (&amp;, \\u0026, \\/), схемы (//cdn... -> https://),
    пробелы (%20) и Unicode. Удаляет невалидные ссылки, предотвращая ошибки Discord.
    """
    if not embed or not hasattr(embed, "to_dict"):
        return embed

    # 1. embed.image
    # is not None: пустая строка "" должна отбрасываться, а не уходить в API (50035).
    if hasattr(embed, "image") and embed.image and getattr(embed.image, "url", None) is not None:
        img_url = str(embed.image.url).strip()
        if not img_url.startswith("attachment://") and not img_url.startswith("data:"):
            # Если это локальный путь или существующий файл на диске, сохраняем его:
            candidate = img_url.lstrip("./").lstrip("/")
            if os.path.isfile(img_url) or os.path.isfile(candidate) or img_url.startswith(("assets/", "./assets/", "data/", "./data/")):
                pass
            else:
                norm = normalize_url(img_url)
                if norm:
                    embed.set_image(url=norm)
                elif _is_http_url_loose(img_url):
                    # Длинный, но валидный http(s) URL: оставляем, чтобы отправитель
                    # скачал картинку и приложил её файлом (Discord не сможет сам).
                    embed.set_image(url=img_url)
                else:
                    _log_embed_url_stripped("image", img_url)
                    embed._image = {}
                    if hasattr(embed, "remove_image"):
                        embed.remove_image()

    # 2. embed.thumbnail
    if hasattr(embed, "thumbnail") and embed.thumbnail and getattr(embed.thumbnail, "url", None) is not None:
        thumb_url = str(embed.thumbnail.url).strip()
        if not thumb_url.startswith("attachment://") and not thumb_url.startswith("data:"):
            candidate = thumb_url.lstrip("./").lstrip("/")
            if os.path.isfile(thumb_url) or os.path.isfile(candidate) or thumb_url.startswith(("assets/", "./assets/", "data/", "./data/")):
                pass
            else:
                norm = normalize_url(thumb_url)
                if norm:
                    embed.set_thumbnail(url=norm)
                elif _is_http_url_loose(thumb_url):
                    embed.set_thumbnail(url=thumb_url)
                else:
                    _log_embed_url_stripped("thumbnail", thumb_url)
                    embed._thumbnail = {}
                    if hasattr(embed, "remove_thumbnail"):
                        embed.remove_thumbnail()

    # 3. embed.author
    if hasattr(embed, "author") and embed.author:
        author_icon = getattr(embed.author, "icon_url", None)
        author_url = getattr(embed.author, "url", None)
        raw_author_name = getattr(embed.author, "name", "")
        author_name = str(raw_author_name).strip() if raw_author_name is not None else ""

        norm_icon = None
        if author_icon:
            icon_str = str(author_icon).strip()
            if icon_str.startswith("attachment://") or icon_str.startswith("data:"):
                norm_icon = icon_str
            else:
                norm_icon = normalize_url(icon_str)
                if not norm_icon:
                    try:
                        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
                        cdn_url = DiscordAssetStorage.get_asset_url(icon_str)
                        if cdn_url:
                            norm_icon = normalize_url(cdn_url) or cdn_url
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:clean_embed_urls")
                if not norm_icon:
                    candidate = icon_str.lstrip("./").lstrip("/")
                    if os.path.isfile(icon_str) or os.path.isfile(candidate) or icon_str.startswith(("assets/", "./assets/", "data/", "./data/")):
                        norm_icon = icon_str

        norm_url = None
        if author_url:
            url_str = str(author_url).strip()
            norm_url = normalize_url(url_str)

        if not author_name and (norm_icon or norm_url):
            author_name = "\u200b"

        if author_name:
            embed.set_author(name=author_name, url=norm_url, icon_url=norm_icon)
        else:
            embed._author = {}

    # 4. embed.footer
    if hasattr(embed, "footer") and embed.footer:
        footer_icon = getattr(embed.footer, "icon_url", None)
        raw_footer_text = getattr(embed.footer, "text", "")
        footer_text = str(raw_footer_text).strip() if raw_footer_text is not None else ""

        norm_footer_icon = None
        if footer_icon:
            f_str = str(footer_icon).strip()
            if f_str.startswith("attachment://") or f_str.startswith("data:"):
                norm_footer_icon = f_str
            else:
                norm_footer_icon = normalize_url(f_str)
                if not norm_footer_icon:
                    try:
                        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
                        cdn_url = DiscordAssetStorage.get_asset_url(f_str)
                        if cdn_url:
                            norm_footer_icon = normalize_url(cdn_url) or cdn_url
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:clean_embed_urls")
                if not norm_footer_icon:
                    candidate = f_str.lstrip("./").lstrip("/")
                    if os.path.isfile(f_str) or os.path.isfile(candidate) or f_str.startswith(("assets/", "./assets/", "data/", "./data/")):
                        norm_footer_icon = f_str

        if not footer_text and norm_footer_icon:
            footer_text = "\u200b"

        if footer_text:
            embed.set_footer(text=footer_text, icon_url=norm_footer_icon)
        else:
            embed._footer = {}

    return embed


def get_best_photo_url(photo: Optional[dict]) -> Optional[str]:
    """
    Извлекает лучший URL фотографии из объекта VK Photo.
    Учитывает ширину и типы размеров (w > z > y > x > m > s).
    Нормализует полученный URL перед возвратом.
    """
    if not photo or not isinstance(photo, dict):
        return None
    
    sizes = photo.get("sizes", [])
    if not sizes:
        return None

    # Порядок типов размеров от лучшего к худшему
    type_priority = {"w": 6, "z": 5, "y": 4, "x": 3, "m": 2, "s": 1}

    def sort_key(size):
        width = size.get("width", 0)
        height = size.get("height", 0)
        if width > 0 or height > 0:
            return (1, width * height)
        size_type = size.get("type", "s")
        return (0, type_priority.get(size_type, 0))

    try:
        sorted_sizes = sorted(sizes, key=sort_key, reverse=True)
        best_size = sorted_sizes[0]
        url = best_size.get("url")
        if url:
            norm_url = normalize_url(url)
            if norm_url:
                return norm_url
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/url_utils.py:get_best_photo_url")

    # Последний шанс: просто первый URL
    for size in sizes:
        url = size.get("url")
        if url:
            norm_url = normalize_url(url)
            if norm_url:
                return norm_url
            
    return None


__all__ = [
    "normalize_url",
    "clean_embed_urls",
    "get_best_photo_url",
]
