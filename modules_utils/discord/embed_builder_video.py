# modules_utils/discord/embed_builder_video.py
import discord
from typing import Dict, Any, Optional
from constants.emojis import Emojis, EmojisFields, LiveEmojis, LogEmojis
from constants.base import VKAPI
from constants.strings import BotStrings
from settings.config import Config
from settings.data_files import Files
from modules_utils.net.vk_api_client import VKApiClient
from modules_utils.core.random_resolver import resolve_random_value
from modules_utils.core.url_utils import get_best_photo_url
from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.core.async_utils import safe_create_task
from modules_utils.system.group_cache import get_cached_id, cache_id
from log_system.logger_helper import send_to_any_log
from modules_utils.core.suppressed_log import log_suppressed_exception
from constants.base import BROWSER_USER_AGENT

# Внешние URL и таймауты запросов, которые раньше были разбросаны по телу
# методов. Вынесены сюда, чтобы не править constants/* и settings/*.
IVR_TWITCH_USER_URL = "https://api.ivr.fi/v2/twitch/user?login={login}"
GOOGLE_YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_CHANNEL_URL = "https://www.youtube.com/channel/{channel_id}"
YOUTUBE_HANDLE_URL = "https://www.youtube.com/@{handle}"
GG_CHANNEL_API_URL = "https://goodgame.ru/api/4/channels/{channel_id}"
GG_SITE_URL = "https://goodgame.ru{path}"
VK_VIDEO_URL = "https://{domain}/video{owner_id}_{video_id}"
VKVIDEO_VIDEO_URL = "https://vkvideo.ru/video{owner_id}_{video_id}"
VK_LIVE_AUTHOR_URL = "https://{domain}/{platform_id}"
AVATAR_REQUEST_TIMEOUT = 5


class EmbedBuilderVideo:
    """Универсальный билдер эмбедов для видео и стримов."""

    # mtime-кэш default_embeds_config.json (см. _load_default_embeds_config)
    _default_embeds_cache: Dict[str, Any] = {}
    _default_embeds_mtime: float = 0.0

    @classmethod
    def _get_platform_suffixes(cls) -> Dict[str, str]:
        bot_suffixes = BotStrings.get("PLATFORM_SUFFIXES")
        return bot_suffixes if isinstance(bot_suffixes, dict) else {}

    @staticmethod
    def _is_valid_url(url: str) -> bool:
        """Проверяет валидность URL или локального пути."""
        if not url or not isinstance(url, str):
            return False
        u_str = url.strip()
        if not u_str:
            return False
        # Разрешаем локальные пути, вложения и base64
        if u_str.startswith(('assets/', './assets/', 'data/', './data/', 'attachment://', 'data:')):
            return True
        import os
        candidate = u_str.lstrip('./').lstrip('/')
        if os.path.isfile(u_str) or os.path.isfile(candidate):
            return True
        from modules_utils.core.url_utils import normalize_url
        if normalize_url(u_str) is not None:
            return True
        # Длинные CDN-ссылки (например, VK с подписью) допустимы: бот скачает их
        # и приложит файлом, поэтому не отбрасываем их на этапе выбора превью.
        if u_str.startswith(('http://', 'https://')):
            try:
                import urllib.parse
                return bool(urllib.parse.urlsplit(u_str).netloc)
            except Exception:
                return False
        return False

    @staticmethod
    def _load_default_embeds_config() -> Dict[str, Any]:
        """
        Кэш default_embeds_config.json по mtime. Раньше файл перечитывался с диска
        при каждом _get_text_val — одна сборка уведомления делала 10-20 чтений.
        """
        import json
        import os
        path = Files.DEFAULT_EMBEDS_CONFIG_PATH
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            EmbedBuilderVideo._default_embeds_cache = {}
            EmbedBuilderVideo._default_embeds_mtime = 0.0
            return {}
        if getattr(EmbedBuilderVideo, "_default_embeds_mtime", 0.0) != mtime:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    EmbedBuilderVideo._default_embeds_cache = json.load(f)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_EMBED_BUILDER_VIDEO_EMBEDBUILDERVIDEO.format(key="default_embeds_config.json", e=e), emoji=LogEmojis.ERROR))
                EmbedBuilderVideo._default_embeds_cache = {}
            EmbedBuilderVideo._default_embeds_mtime = mtime
        return getattr(EmbedBuilderVideo, "_default_embeds_cache", {})

    @staticmethod
    def _get_text_val(config: Dict[str, Any], key: str, hardcoded_default: Any) -> Any:
        """
        Универсальный помощник для получения текстового значения.
        Проверяет индивидуальный JSON конфига группы/канала, затем общий default_embeds_config.json,
        и наконец возвращает hardcoded_default.
        """
        if config and key in config:
            return config[key]

        try:
            base_data = EmbedBuilderVideo._load_default_embeds_config()
            if key in base_data:
                return base_data[key]
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_EMBED_BUILDER_VIDEO_EMBEDBUILDERVIDEO.format(key=key, e=e), emoji=LogEmojis.ERROR))

        return hardcoded_default

    @staticmethod
    def _get_info_message(config: Dict[str, Any], context: str) -> Optional[str]:
        """
        Возвращает информационный текст для указанного контекста.
        Учитывает переопределения в индивидуальном конфиге, базовом конфиге и коде.
        """
        if config:
            info_text = config.get("info_field_text") or config.get("base_info_text") or config.get("custom_info_text")
            if info_text:
                return info_text

            info_messages = config.get("info_messages")
            if isinstance(info_messages, dict) and context in info_messages:
                return info_messages[context]

        try:
            base_data = EmbedBuilderVideo._load_default_embeds_config()
            info_messages = base_data.get("info_messages")
            if isinstance(info_messages, dict) and context in info_messages:
                return info_messages[context]
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_EMBED_BUILDER_VIDEO_EMBEDBUILDERVIDEO_EC65.format(context=context, e=e), emoji=LogEmojis.ERROR))

        bot_info = BotStrings.get("INFO_MESSAGES")
        if isinstance(bot_info, dict) and context in bot_info:
            return bot_info[context]

        return None

    @staticmethod
    def _get_platform_suffix(config: Dict[str, Any], context: str) -> str:
        """Определяет суффикс платформы для ссылок."""
        ctx = context.lower()
        
        # Сначала проверим в конфиге источника
        if config:
            suffixes = config.get("platform_suffixes")
            if isinstance(suffixes, dict):
                for key in sorted(suffixes.keys(), key=len, reverse=True):
                    if key in ctx:
                        return suffixes[key]
                if ctx == "live_stream" and "vk" in suffixes:
                    return suffixes["vk"]
        
        # Затем проверим в JSON (default_embeds_config.json, через mtime-кэш)
        try:
            base_data = EmbedBuilderVideo._load_default_embeds_config()
            suffixes = base_data.get("platform_suffixes")
            if isinstance(suffixes, dict):
                for key in sorted(suffixes.keys(), key=len, reverse=True):
                    if key in ctx:
                        return suffixes[key]
                # Если context равен 'live_stream', то по умолчанию это vk
                if ctx == "live_stream" and "vk" in suffixes:
                    return suffixes["vk"]
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_EMBED_BUILDER_VIDEO_EMBEDBUILDERVIDEO_49DC.format(e=e), emoji=LogEmojis.ERROR))

        suffixes = EmbedBuilderVideo._get_platform_suffixes()
        for platform_key in sorted(suffixes.keys(), key=len, reverse=True):
            if platform_key != "default" and platform_key in ctx:
                return suffixes[platform_key]
        if "vk" in ctx or ctx == "live_stream":
            return suffixes.get("vk", "")
        return ""

    @staticmethod
    def _get_best_image_url(image_data: Any) -> Optional[str]:
        """Извлекает лучший URL из различных форматов изображений VK/YouTube/Rutube."""
        if not image_data:
            return None
        
        # Если это строка, проверяем на валидность
        if isinstance(image_data, str):
            return image_data if EmbedBuilderVideo._is_valid_url(image_data) else None
            
        # Если это список (как в VK)
        if isinstance(image_data, list):
            # Используем наш универсальный хелпер, обернув список в объект photo
            return get_best_photo_url({"sizes": image_data})
        
        # Если это словарь (как в VK Photo)
        if isinstance(image_data, dict):
            return get_best_photo_url(image_data)
        
        return None

    @staticmethod
    def _get_preview_url(video_data: Dict[str, Any], config: Dict[str, Any], is_live: bool = False) -> Optional[str]:
        """
        Универсальный метод для выбора URL превью видео/стрима согласно preview_mode:
        - "auto" (по умолчанию): сначала пробует платформу, при отсутствии - берет из конфига (JSON)
        - "platform_only": только с платформы (без фоллбэка на конфиг)
        - "local_only": только из конфига (JSON), игнорируя платформу
        """
        video_preview = None
        preview_mode = str(config.get("preview_mode", "auto")).lower().strip()

        if preview_mode not in ("local_only", "config_only", "config", "local"):
            # 1. Пробуем достать из полей VK (photo_2560, photo_1920, photo_1280, photo_800 и т.д.)
            vk_photo_fields = ["photo_2560", "photo_1920", "photo_1280", "photo_800", "photo_640", "photo_320", "photo_130", "photo_max"]
            for field in vk_photo_fields:
                url = video_data.get(field)
                if url and EmbedBuilderVideo._is_valid_url(str(url)):
                    video_preview = str(url)
                    break
            
            # 2. Если не нашли, пробуем из списков image или images (VK Video / YouTube)
            if not video_preview:
                for field in ["image", "images"]:
                    url = EmbedBuilderVideo._get_best_image_url(video_data.get(field))
                    if url:
                        video_preview = url
                        break
            
            # 3. Если всё еще нет, пробуем поля thumbnail, preview, preview_url, cover и т.д.
            if not video_preview:
                for field in ["thumbnail", "thumbnail_url", "preview", "preview_url", "cover", "cover_url"]:
                    url = video_data.get(field)
                    if url and EmbedBuilderVideo._is_valid_url(str(url)):
                        video_preview = str(url)
                        break

        # Если режим platform_only — не делаем фоллбэк на JSON
        if preview_mode in ("platform_only", "platform"):
            return video_preview
        
        # 4. Если в режиме auto превью с платформы не найдено, либо режим local_only — пробуем из конфига
        if not video_preview:
            raw_preview = get_embed_visual(config, "image_url")
            if not raw_preview and is_live:
                raw_preview = config.get("event_image")
            if not raw_preview:
                raw_preview = get_embed_visual(config, "thumbnail_url")
            
            if raw_preview:
                resolved = resolve_random_value(raw_preview)
                if resolved:
                    video_preview = resolve_asset_url(str(resolved).strip())
        
        return video_preview

    @staticmethod
    async def _get_avatar_url(
        raw_value: Any, 
        config: Dict[str, Any], 
        video_data: Optional[Dict[str, Any]] = None,
        field_type: str = "author"
    ) -> Optional[str]:
        """
        Универсальный метод для получения аватара (для автора, футера или thumbnail).
        - Для field_type == "author":
            1. Если в JSON (raw_value) явно задан путь к ассету или URL (и это не "platform"/"dynamic"),
               разрешает и возвращает его.
            2. Если в JSON пусто / None / "platform", и разрешена платформа (preview_mode != "local_only"),
               получает аватар из video_data или запрашивает через API платформы.
        - Для field_type in ("thumbnail", "footer"):
            1. Если в JSON (raw_value) явно задано значение, разрешает и возвращает его.
            2. Если в JSON пусто (или не указано "platform"), возвращает None.
        """
        preview_mode = str(config.get("preview_mode", "auto")).lower().strip()
        
        # 1. Проверяем значение из JSON конфига (raw_value)
        raw_str = ""
        if raw_value is not None:
            resolved = resolve_random_value(raw_value)
            if resolved:
                raw_str = str(resolved).strip()

        # Если в JSON явно задан URL или путь к ассету (и это не служебный маркер "platform"/"dynamic"/"none"/"null")
        if raw_str and raw_str.lower() not in ("platform", "dynamic", "none", "null"):
            json_url = resolve_asset_url(raw_str)
            if json_url:
                return json_url

        # Для thumbnail и footer: если в JSON пусто (и не запрошена платформа явно), не подставляем лицо стримера
        if field_type in ("thumbnail", "footer") and raw_str.lower() != "platform":
            return None

        # 2. Если для автора в JSON не задан свой ассет (или указано "platform") и разрешена платформа:
        if preview_mode not in ("local_only", "config_only", "config", "local"):
            from modules_utils.core.url_utils import normalize_url

            # А. Проверяем поля переданного словаря video_data
            if video_data and isinstance(video_data, dict):
                avatar_fields = [
                    "avatar", "author_avatar", "user_avatar", "profile_image_url",
                    "channel_avatar", "avatar_url", "owner_avatar", "icon_url", "logo"
                ]
                for field in avatar_fields:
                    val = video_data.get(field)
                    if val:
                        norm_val = normalize_url(str(val))
                        if norm_val:
                            return norm_val

            # Б. Если в video_data нет аватара, пробуем запросить через API соответствующей платформы
            plat_name = str(config.get("platform") or config.get("platform_name") or "").lower()
            plat_id = config.get("platform_id") or config.get("id") or config.get("group_id")

            # Twitch
            if plat_id and ("twitch" in plat_name or "twitch" in str(config.get("name", "")).lower()):
                cache_key = f"twitch_{str(plat_id).lower()}"
                cached = get_cached_id(cache_key, namespace="avatar")
                if cached:
                    norm_cached = normalize_url(str(cached))
                    if norm_cached:
                        return norm_cached
                try:
                    from modules_utils.net.http_client import HttpClient
                    ivr_data = await HttpClient.get(
                        IVR_TWITCH_USER_URL.format(login=plat_id),
                        timeout=AVATAR_REQUEST_TIMEOUT,
                        suppress_errors=True,
                    )
                    if ivr_data and isinstance(ivr_data, list) and len(ivr_data) > 0:
                        logo = ivr_data[0].get("logo")
                        if logo:
                            norm_logo = normalize_url(logo)
                            if norm_logo:
                                cache_id(cache_key, norm_logo, namespace="avatar")
                                return norm_logo
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:_get_avatar_url")

            # VK / VK Video / VK Live
            if plat_id and any(k in plat_name for k in ("vk", "vkvideo", "vk_com", "vk_play", "vk_live")):
                try:
                    avatar = await VKApiClient.get_group_avatar(plat_id, token=config.get("vk_token"))
                    if avatar:
                        norm_avatar = normalize_url(avatar)
                        if norm_avatar:
                            return norm_avatar
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:_get_avatar_url")

            # YouTube
            if plat_id and "youtube" in plat_name:
                cache_key = f"youtube_{str(plat_id)}"
                cached = get_cached_id(cache_key, namespace="avatar")
                if cached:
                    norm_cached = normalize_url(str(cached))
                    if norm_cached:
                        return norm_cached

                from modules_utils.net.http_client import HttpClient
                yt_key = getattr(Config, "YOUTUBE_API_KEY", "")

                # 1. Попытка через официальный YouTube Data API v3 (если задан ключ)
                if yt_key:
                    try:
                        str_id = str(plat_id).strip()
                        api_params = {"part": "snippet", "key": yt_key}
                        if str_id.startswith("UC") and len(str_id) == 24:
                            api_params["id"] = str_id
                        elif str_id.startswith("@"):
                            api_params["forHandle"] = str_id
                        else:
                            api_params["forUsername"] = str_id

                        yt_data = await HttpClient.get(
                            GOOGLE_YOUTUBE_CHANNELS_URL,
                            params=api_params,
                            timeout=AVATAR_REQUEST_TIMEOUT,
                            suppress_errors=True
                        )
                        if yt_data and isinstance(yt_data, dict) and yt_data.get("items"):
                            thumbs = yt_data["items"][0].get("snippet", {}).get("thumbnails", {})
                            for q in ["high", "medium", "default"]:
                                if q in thumbs and thumbs[q].get("url"):
                                    avatar_url = thumbs[q]["url"]
                                    norm_avatar = normalize_url(avatar_url)
                                    if norm_avatar:
                                        cache_id(cache_key, norm_avatar, namespace="avatar")
                                        return norm_avatar
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:_get_avatar_url")

                # 2. Резервный метод без API ключа (по Handle / Channel ID / Username)
                try:
                    str_id = str(plat_id).strip()
                    if str_id.startswith("http"):
                        yt_channel_url = str_id
                    elif str_id.startswith("UC") and len(str_id) == 24:
                        yt_channel_url = YOUTUBE_CHANNEL_URL.format(channel_id=str_id)
                    elif str_id.startswith("@"):
                        yt_channel_url = YOUTUBE_HANDLE_URL.format(handle=str_id.lstrip("@"))
                    else:
                        yt_channel_url = YOUTUBE_HANDLE_URL.format(handle=str_id)

                    headers = {
                        "User-Agent": BROWSER_USER_AGENT,
                        "Accept-Language": "en-US,en;q=0.9"
                    }
                    html = await HttpClient.get(yt_channel_url, headers=headers, timeout=AVATAR_REQUEST_TIMEOUT, suppress_errors=True)
                    if html and isinstance(html, str):
                        import re
                        m = re.search(r"<meta\s+(?:property|name)=[\"\']og:image[\"\']\s+content=[\"\']([^\s\"\']+)[\"\']", html, re.I)
                        if not m:
                            m = re.search(r"<meta\s+content=[\"\']([^\s\"\']+)[\"\']\s+(?:property|name)=[\"\']og:image[\"\']", html, re.I)
                        avatar_url = None
                        if m:
                            avatar_url = m.group(1)
                        else:
                            m2 = re.search(r'\"avatar\":\{\"thumbnails\":\[\{\"url\":\"([^\"]+)\"', html)
                            if m2:
                                avatar_url = m2.group(1)

                        if avatar_url:
                            norm_avatar = normalize_url(avatar_url)
                            if norm_avatar:
                                cache_id(cache_key, norm_avatar, namespace="avatar")
                                return norm_avatar
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:_get_avatar_url")

            # GoodGame
            if plat_id and "goodgame" in plat_name:
                cache_key = f"goodgame_{str(plat_id)}"
                cached = get_cached_id(cache_key, namespace="avatar")
                if cached:
                    norm_cached = normalize_url(str(cached))
                    if norm_cached:
                        return norm_cached
                try:
                    from modules_utils.net.http_client import HttpClient
                    gg_data = await HttpClient.get(
                        GG_CHANNEL_API_URL.format(channel_id=plat_id),
                        timeout=AVATAR_REQUEST_TIMEOUT,
                        suppress_errors=True,
                    )
                    if gg_data and isinstance(gg_data, dict):
                        gg_avatar = gg_data.get("avatar") or gg_data.get("thumb") or gg_data.get("img")
                        if gg_avatar:
                            raw_gg = str(gg_avatar).strip()
                            if raw_gg.startswith("/") and not raw_gg.startswith("//"):
                                raw_gg = GG_SITE_URL.format(path=raw_gg)
                            norm_gg = normalize_url(raw_gg)
                            if norm_gg:
                                cache_id(cache_key, norm_gg, namespace="avatar")
                                return norm_gg
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:_get_avatar_url")

        return None

    @staticmethod
    async def create_video_embed(
        video_data: Dict[str, Any],
        config: Dict[str, Any],
        is_live: bool = False,
        index: Optional[int] = None,
        total: Optional[int] = None,
        context: str = "wall_post"
    ) -> discord.Embed:
        embed = discord.Embed()
        suffix = BotStrings.EMBED_VIDEO_INDEX_SUFFIX.format(index=index, total=total) if total and total > 1 and index else ""

        owner_id = video_data.get("owner_id", "")
        video_id = video_data.get("id", "")
        raw_video_url = video_data.get("url")
        
        if raw_video_url and EmbedBuilderVideo._is_valid_url(str(raw_video_url)):
            video_url = str(raw_video_url)
        else:
            # Если это VK Video
            if owner_id and video_id:
                # Оптимизация для предпросмотра: если включено, используем альтернативные домены
                video_url = VK_VIDEO_URL.format(domain=VKAPI.DOMAIN, owner_id=owner_id, video_id=video_id)
                
                # Фишка: иногда Discord лучше встраивает мобильные или специальные ссылки
                if config.get("use_vkvideo_long_links", False):
                    video_url = VKVIDEO_VIDEO_URL.format(owner_id=owner_id, video_id=video_id)
            else:
                # Если это внешняя ссылка (например YouTube/Rutube) — ищем в источнике
                video_url = None

        # Проверка кастомных превью-ссылок для Rutube
        if video_url and "rutube.ru" in video_url and config.get("use_rutube_embed_fix", False):
            # Заменяем rutube.ru/video/ID/ на rutube.ru/play/embed/ID (часто помогает с Embed)
            if "/video/" in video_url:
                video_url = video_url.replace("/video/", "/play/embed/")

        # Эмодзи: поддержка рандома
        emoji = resolve_random_value(config.get("emoji", Emojis.VIDEO))

        # Названия заголовков по умолчанию и из конфига
        default_stream_title_val = EmbedBuilderVideo._get_text_val(config, "default_stream_title", BotStrings.DEFAULT_STREAM_TITLE)
        default_video_title_val = EmbedBuilderVideo._get_text_val(config, "default_video_title", BotStrings.VIDEO_WITHOUT_TITLE)
        
        if is_live:
            # `or default`: ключ со значением None раньше давал заголовок "None"
            # и value=None в add_field (ошибка Discord API)
            title = video_data.get("title") or default_stream_title_val
            embed.title = f"{emoji} {title}{suffix}"
        else:
            title = video_data.get("title") or default_video_title_val
            embed.title = f"{emoji} {title}{suffix}"

        embed.url = video_url if EmbedBuilderVideo._is_valid_url(video_url) else None
        
        field_title_name = EmbedBuilderVideo._get_text_val(config, "field_title_name", f"{EmojisFields.TITLE} {BotStrings.FIELD_TITLE_NAME}")
        embed.add_field(name=field_title_name, value=title, inline=False)

        duration = video_data.get("duration", 0)
        if duration and not is_live:
            minutes = duration // 60
            seconds = duration % 60
            field_duration_name = EmbedBuilderVideo._get_text_val(config, "field_duration_name", f"{EmojisFields.DURATION} {BotStrings.FIELD_DURATION_NAME}")
            embed.add_field(
                name=field_duration_name,
                value=f"{minutes}:{seconds:02d}",
                inline=True
            )

        # (key or ""): явный None в описании раньше падал на .strip()
        description = (video_data.get("description") or "").strip()
        if description:
            embed.description = description[:4096]

        # Выбираем URL превью через универсальный метод
        video_preview = EmbedBuilderVideo._get_preview_url(video_data, config, is_live)

        if video_preview:
            # Сохраняем превью стрима локально в save_stream_preview.
            # Раньше вызов происходил при каждой сборке эмбеда, в том числе для
            # уже локального пути и когда сохранение отключено конфигом.
            if (
                config.get("save_stream_preview", True)
                and str(video_preview).startswith(("http://", "https://"))
                and (is_live or "stream" in context.lower() or video_data.get("is_live") or video_data.get("stream_id"))
            ):
                from modules_utils.streams.stream_preview_saver import save_stream_preview_image
                stream_id = video_data.get("stream_id") or video_data.get("id") or video_data.get("video_id")
                platform = config.get("platform") or config.get("platform_name") or video_data.get("platform")
                video_preview = await save_stream_preview_image(video_preview, stream_id=stream_id, platform=platform)
            try:
                embed.set_image(url=video_preview)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_EMBED_BUILDER_VIDEO_EMBEDBUILDERVIDEO_84A1.format(e=e), emoji=LogEmojis.ERROR))

        if is_live:
            field_status_name = EmbedBuilderVideo._get_text_val(config, "field_status_name", f"{LiveEmojis.STREAM_START} {BotStrings.FIELD_STATUS_NAME}")
            field_status_value = EmbedBuilderVideo._get_text_val(config, "field_status_value", BotStrings.FIELD_STATUS_VALUE_LIVE)
            embed.add_field(
                name=field_status_name,
                value=field_status_value,
                inline=True
            )

            # Относительные временные метки Discord (Timestamps)
            start_ts = video_data.get("start_timestamp") if video_data else None
            if not start_ts and video_data and video_data.get("start_time"):
                try:
                    st = video_data["start_time"]
                    if isinstance(st, (int, float)):
                        start_ts = int(st)
                    elif hasattr(st, "timestamp"):
                        start_ts = int(st.timestamp())
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:create_video_embed")
            if not start_ts:
                import time
                start_ts = int(time.time())

            try:
                from datetime import datetime, timezone
                embed.timestamp = datetime.fromtimestamp(start_ts, tz=timezone.utc)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:create_video_embed")

            if config.get("show_relative_time", getattr(Config, "ENABLE_RELATIVE_TIMESTAMPS", True)):
                field_started_name = EmbedBuilderVideo._get_text_val(config, "field_started_name", f"{LiveEmojis.DURATION} {BotStrings.FIELD_STARTED_NAME}")
                embed.add_field(
                    name=field_started_name,
                    value=f"<t:{start_ts}:t> (<t:{start_ts}:R>)",
                    inline=True
                )

            # Проверяем, скрывать ли текстовое поле ссылки при включенных Discord Buttons
            hide_link = config.get("hide_link_field_if_buttons", False) and config.get("use_action_buttons", getattr(Config, "USE_ACTION_BUTTONS", True))
            if not hide_link and video_url and EmbedBuilderVideo._is_valid_url(video_url):
                # Определяем платформу для Ссылки
                plat_suffix = EmbedBuilderVideo._get_platform_suffix(config, context)
                
                field_link_name = EmbedBuilderVideo._get_text_val(config, "field_link_name", f"{LiveEmojis.LINK} {BotStrings.FIELD_LINK_NAME}")
                
                link_template = EmbedBuilderVideo._get_text_val(config, "field_link_value_template", None)
                if link_template:
                    link_value = link_template.replace("{platform}", plat_suffix).replace("{url}", video_url)
                else:
                    link_value = BotStrings.FIELD_LINK_VALUE_TEMPLATE.format(platform=plat_suffix, url=video_url)
                    
                embed.add_field(
                    name=field_link_name,
                    value=link_value,
                    inline=True
                )

        raw_color = config.get("color")
        color_val = resolve_random_value(raw_color)
        default_color = parse_color_to_int(Config.EMBED_COLOR, 0x0099FF)
        if color_val is not None:
            if isinstance(color_val, int):
                embed.color = color_val
            else:
                embed.color = parse_color_to_int(str(color_val), default_color)
        else:
            embed.color = default_color

        author_name = get_embed_visual(config, "author_name") or config.get("name") or (video_data.get("author") if video_data else None)
        if author_name:
            author_icon_url = await EmbedBuilderVideo._get_avatar_url(
                get_embed_visual(config, "author_icon_url"),
                config,
                video_data=video_data,
                field_type="author"
            )
            
            raw_author_url = get_embed_visual(config, "author_url")
            author_url = resolve_random_value(raw_author_url)
            if not author_url:
                author_url = video_data.get("url")
                if not author_url and config.get("platform_id"):
                    author_url = VK_LIVE_AUTHOR_URL.format(
                        domain=VKAPI.BASE_URL_VK_LIVE,
                        platform_id=config.get("platform_id"),
                    )
            
            embed.set_author(
                name=author_name,
                icon_url=str(author_icon_url) if author_icon_url else None,
                url=str(author_url) if author_url else None,
            )

        thumb_url = await EmbedBuilderVideo._get_avatar_url(
            get_embed_visual(config, "thumbnail_url"),
            config,
            video_data=video_data,
            field_type="thumbnail"
        )
        if thumb_url:
            thumb_url_str = str(thumb_url).strip()
            # Убираем проверку _is_valid_url, так как DiscordBotManager сам разберется
            # аттачмент это или ссылка. Главное, чтобы строка была не пустой.
            embed.set_thumbnail(url=thumb_url_str)

        if config.get("use_base_info_field", True):
            info_text = EmbedBuilderVideo._get_info_message(config, context)
            if info_text:
                field_info_name = EmbedBuilderVideo._get_text_val(config, "field_info_name", f"{EmojisFields.INFO} {BotStrings.FIELD_INFO_NAME}")
                embed.add_field(
                    name=field_info_name,
                    value=info_text,
                    inline=False
                )

        footer_text = get_embed_visual(config, "footer_text")
        if footer_text:
            footer_icon_url = await EmbedBuilderVideo._get_avatar_url(
                get_embed_visual(config, "footer_icon_url"),
                config,
                video_data=video_data,
                field_type="footer"
            )
            embed.set_footer(
                text=footer_text,
                icon_url=str(footer_icon_url) if footer_icon_url else None
            )

        from modules_utils.core.url_utils import clean_embed_urls
        clean_embed_urls(embed)
        return embed

    @staticmethod
    async def add_stream_fields(embed: discord.Embed, stream_info: Dict[str, Any], config: Dict[str, Any]):
        game = stream_info.get("game", "")
        if game:
            field_game_name = EmbedBuilderVideo._get_text_val(config, "field_game_name", f"{LiveEmojis.STREAM_TITLE} {BotStrings.FIELD_GAME_NAME}")
            embed.add_field(name=field_game_name, value=game, inline=True)

        viewers = stream_info.get("viewers")
        if viewers is not None:
            field_viewers_name = EmbedBuilderVideo._get_text_val(config, "field_viewers_name", f"{LiveEmojis.VIEWERS} {BotStrings.FIELD_VIEWERS_NAME}")
            embed.add_field(
                name=field_viewers_name, 
                value=str(viewers), 
                inline=True
            )

        if config.get("embed_show_streamer", True) and config.get("streamer_id"):
            field_streamer_name = EmbedBuilderVideo._get_text_val(config, "field_streamer_name", f"{LiveEmojis.STREAMER} {BotStrings.FIELD_STREAMER_NAME}")
            streamer_label = None
            try:
                from clients.bot_instance import bot as discord_client
                from modules_utils.discord.live_role_helper import LiveRoleHelper
                streamer_label = await LiveRoleHelper.resolve_streamer_label(discord_client, config)
            except Exception:
                streamer_label = None
            if not streamer_label:
                fallback = config.get("role_name") or config.get("name")
                streamer_label = f"@{fallback}" if fallback else None
            if streamer_label:
                embed.add_field(
                    name=field_streamer_name,
                    value=streamer_label,
                    inline=True
                )

        if config.get("custom_fields"):
            for field in config["custom_fields"]:
                embed.add_field(
                    name=field.get("name", ""),
                    value=field.get("value", ""),
                    inline=field.get("inline", True)
                )

        # Добавляем зеркала стрима (мультитрансляции), если они настроены
        await EmbedBuilderVideo.add_mirrors_field(embed, config, is_video=False, game=game)

    @staticmethod
    async def add_mirrors_field(embed: discord.Embed, config: Dict[str, Any], is_video: bool = False, game: Optional[str] = None):
        """Добавляет в embed поле со списком зеркал (других платформ), если они настроены
        для данного типа контента (стрим/видео) и, при наличии переопределения, для игры."""
        from modules_utils.streams.mirrors_resolver import resolve_mirrors
        mirrors_list = resolve_mirrors(config, is_video=is_video, game=game)
        if not mirrors_list:
            return

        # Если включен режим кнопок и скрытие текстового поля зеркал
        use_buttons = config.get("use_action_buttons", getattr(Config, "USE_ACTION_BUTTONS", True))
        hide_mirrors = config.get("hide_mirrors_field_if_buttons", getattr(Config, "HIDE_MIRRORS_FIELD_IF_BUTTONS", True))
        if use_buttons and hide_mirrors:
            return

        # Сначала проверим в конфиге источника, затем загрузим из JSON
        platform_emojis = {}
        if config:
            emojis = config.get("platform_emojis")
            if isinstance(emojis, dict):
                platform_emojis = emojis

        if not platform_emojis:
            try:
                base_data = EmbedBuilderVideo._load_default_embeds_config()
                emojis = base_data.get("platform_emojis")
                if isinstance(emojis, dict):
                    platform_emojis = emojis
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/discord/embed_builder_video.py:add_mirrors_field")

        if not isinstance(platform_emojis, dict):
            # Пустой dict → для всех платформ берётся дефолтный Emojis.GLOBE ниже.
            platform_emojis = {}

        mirror_lines = []
        default_label = BotStrings.FIELD_MIRRORS_LABEL_VIDEO if is_video else BotStrings.FIELD_MIRRORS_LABEL_STREAM
        config_label_key = "field_mirrors_label_video" if is_video else "field_mirrors_label_stream"
        link_label = EmbedBuilderVideo._get_text_val(config, config_label_key, default_label)
        
        for plat, url in mirrors_list:
            plat_lower = plat.lower()
            emoji = Emojis.GLOBE
            for key, val in platform_emojis.items():
                if key in plat_lower:
                    emoji = val
                    break
            mirror_lines.append(f"{emoji} **{plat}**: [{link_label}]({url})")

        if mirror_lines:
            field_mirrors_name = EmbedBuilderVideo._get_text_val(config, "field_mirrors_name", BotStrings.FIELD_MIRRORS_NAME)
            embed.add_field(
                name=field_mirrors_name,
                value="\n".join(mirror_lines),
                inline=False
            )

    @staticmethod
    async def set_footer(embed: discord.Embed, config: Dict[str, Any], video_data: Optional[Dict[str, Any]] = None) -> None:
        footer_text = get_embed_visual(config, "footer_text")
        if footer_text:
            icon_url = await EmbedBuilderVideo._get_avatar_url(
                get_embed_visual(config, "footer_icon_url"),
                config,
                video_data=video_data,
                field_type="footer"
            )
            embed.set_footer(
                text=footer_text,
                icon_url=str(icon_url) if icon_url else None
            )
        elif "name" in config:
            footer_template = EmbedBuilderVideo._get_text_val(config, "footer_channel_template", BotStrings.FOOTER_CHANNEL_TEMPLATE)
            embed.set_footer(text=footer_template.format(name=config['name']))
        from modules_utils.core.url_utils import clean_embed_urls
        clean_embed_urls(embed)