# modules/integrations/vk_wall/content_processor/embed_builder.py
import discord
from typing import Optional, Dict, Any
from constants.base import ContentTypes, VKAPI
from constants.emojis import StartupEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules_utils.net.vk_api_client import VKApiClient
from modules_utils.discord.embed_builder_video import EmbedBuilderVideo
from modules_utils.core.random_resolver import resolve_random_value
from modules_utils.core.url_utils import get_best_photo_url
from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
from modules_utils.core.color_utils import parse_color_to_int

class EmbedBuilder:
    """
    Статический класс для создания объектов discord.Embed для различных типов контента.
    НЕ должен импортировать ContentProcessor.
    """

    @staticmethod
    def _get_preview_url(platform_url: Optional[str], config: Dict[str, Any], group_config: Dict[str, Any]) -> Optional[str]:
        """
        Универсальный метод для выбора URL превью согласно preview_mode:
        - "auto" (по умолчанию): пробует платформу, если нет - берет из JSON конфига
        - "platform_only": только с платформы (без фоллбэка на JSON)
        - "local_only": только из JSON конфига (игнорируя платформу)
        """
        preview_mode = str(config.get("preview_mode") or group_config.get("preview_mode", "auto")).lower().strip()
        from modules_utils.core.url_utils import normalize_url

        if preview_mode in ("platform_only", "platform"):
            return normalize_url(platform_url) if platform_url else None

        raw_image = get_embed_visual(config, "image_url") or get_embed_visual(group_config, "image_url")

        if preview_mode in ("local_only", "config_only", "config", "local"):
            if raw_image:
                resolved = resolve_random_value(raw_image)
                if resolved:
                    return resolve_asset_url(str(resolved).strip())
            return None

        # Режим "auto" (по умолчанию)
        if platform_url:
            norm_plat = normalize_url(platform_url)
            if norm_plat:
                return norm_plat
            
        if raw_image:
            resolved = resolve_random_value(raw_image)
            if resolved:
                return resolve_asset_url(str(resolved).strip())
        return None

    @staticmethod
    async def _get_avatar_url(raw_value: Any, group_config: Dict[str, Any], field_type: str = "author") -> Optional[str]:
        """
        Универсальный метод для получения аватара (для автора, футера или thumbnail).
        """
        group_id = group_config.get("id")
        
        raw_str = ""
        if raw_value is not None:
            resolved_json = resolve_random_value(raw_value)
            if resolved_json:
                raw_str = str(resolved_json).strip()

        if raw_str and raw_str.lower() not in ("platform", "dynamic", "none", "null"):
            json_url = resolve_asset_url(raw_str)
            if json_url:
                return json_url

        if field_type in ("thumbnail", "footer") and raw_str.lower() != "platform":
            return None

        preview_mode = str(group_config.get("preview_mode", "auto")).lower().strip()
        if preview_mode not in ("local_only", "config_only", "config", "local") and group_id:
            raw_av = await VKApiClient.get_group_avatar(group_id, token=group_config.get("vk_token"))
            if raw_av:
                from modules_utils.core.url_utils import normalize_url
                return normalize_url(raw_av) or raw_av
            
        return None

    @staticmethod
    def _resolve_author_url(group_config: Dict[str, Any]) -> Optional[str]:
        author_url = resolve_random_value(get_embed_visual(group_config, "author_url"))
        if author_url:
            return str(author_url)
        group_id = group_config.get("id")
        if group_id is not None:
            if group_id < 0:
                return f"https://{VKAPI.DOMAIN}/club{abs(group_id)}"
            return f"https://{VKAPI.DOMAIN}/id{group_id}"
        screen_name = group_config.get("platform_id")
        if screen_name:
            return f"https://{VKAPI.DOMAIN}/{screen_name}"
        return None

    @staticmethod
    async def _create_base_embed(group_config: Dict[str, Any], content_type: str, config: Dict[str, Any]) -> discord.Embed:
        # === Цвет ===
        raw_color = config.get("color")
        color_val = resolve_random_value(raw_color)
        default_color = parse_color_to_int(Config.EMBED_COLOR, 0x0099FF)
        if color_val is not None:
            if isinstance(color_val, int):
                color = color_val
            else:
                color = parse_color_to_int(str(color_val), default_color)
        else:
            color = default_color

        embed = discord.Embed(color=color)

        # === Автор ===
        author_name = get_embed_visual(group_config, "author_name") or group_config.get("name")
        if author_name:
            
            # Логика аватара автора
            author_icon_url = await EmbedBuilder._get_avatar_url(
                get_embed_visual(group_config, "author_icon_url"),
                group_config,
                field_type="author"
            )
            
            author_url = EmbedBuilder._resolve_author_url(group_config)
            
            if author_url and author_icon_url:
                embed.set_author(name=author_name, icon_url=str(author_icon_url), url=str(author_url))
            elif author_url:
                embed.set_author(name=author_name, url=str(author_url))
            elif author_icon_url:
                embed.set_author(name=author_name, icon_url=str(author_icon_url))
            else:
                embed.set_author(name=author_name)

        # === Информационное поле ===
        use_base_field = group_config.get("use_base_info_field", True)
        if use_base_field:
            field_info_name = EmbedBuilderVideo._get_text_val(group_config, "field_info_name", BotStrings.FIELD_INFO_NAME)
            info_text = EmbedBuilderVideo._get_text_val(group_config, "field_info_value", BotStrings.FIELD_INFO_VALUE)
            embed.add_field(
                name=field_info_name,
                value=info_text,
                inline=False
            )

        # === THUMBNAIL ===
        # Приоритет: config (типа) -> group_config -> платформа
        thumbnail_url = await EmbedBuilder._get_avatar_url(
            get_embed_visual(config, "thumbnail_url") or get_embed_visual(group_config, "thumbnail_url"),
            group_config,
            field_type="thumbnail"
        )

        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)

        # === Футер ===
        footer_text = get_embed_visual(group_config, "footer_text") or BotStrings.DEFAULT_FOOTER_TEXT
        
        # Логика иконки футера
        footer_icon_url = await EmbedBuilder._get_avatar_url(
            get_embed_visual(group_config, "footer_icon_url"),
            group_config,
            field_type="footer"
        )
        
        if footer_icon_url:
            embed.set_footer(text=footer_text, icon_url=str(footer_icon_url))
        else:
            embed.set_footer(text=footer_text)

        from modules_utils.core.url_utils import clean_embed_urls
        clean_embed_urls(embed)

        return embed

    @staticmethod
    async def _create_photo_embed(
        photo: Dict[str, Any],
        group_config: Dict[str, Any],
        config: Dict[str, Any],
        post_url: str,
        index: int,
        total: int
    ) -> discord.Embed:
        embed = await EmbedBuilder._create_base_embed(group_config, "photo", config)
        emoji = resolve_random_value(config["emoji"])
        title_suffix = BotStrings.EMBED_VIDEO_INDEX_SUFFIX.format(index=index + 1, total=total) if total > 1 else ""
        embed.title = f"{emoji} {BotStrings.CONTENT_TYPE_NAMES['photo']}{title_suffix}"
        embed.url = post_url
        
        image_url = get_best_photo_url(photo)
        
        final_url = EmbedBuilder._get_preview_url(image_url, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    async def _create_embed_for_type(
        att: Dict[str, Any],
        group_config: Dict[str, Any],
        config: Dict[str, Any],
        post_url: str,
        index: Optional[int] = None,
        total: Optional[int] = None
    ) -> Optional[discord.Embed]:
        att_type = att["type"]

        base_name = BotStrings.CONTENT_TYPE_NAMES.get(att_type, BotStrings.CONTENT_TYPE_NAMES["fallback"])
        # index приходит 1-based из get_attachment_index_info — без +1 (раньше первое вложение показывало "2/N")
        title_suffix = BotStrings.EMBED_VIDEO_INDEX_SUFFIX.format(index=index, total=total) if total and total > 1 and index is not None else ""

        if att_type == ContentTypes.VIDEO:
            video_data = att["video"]
            owner_id = video_data.get("owner_id", "")
            video_id = video_data.get("id", "")
            video_url = f"https://{VKAPI.DOMAIN}/video{owner_id}_{video_id}"
            video_data["url"] = video_url

            is_live = bool(video_data.get("is_live")) or (video_data.get("duration") == 0 and video_data.get("views") is not None)

            # Подготавливаем конфиг для EmbedBuilderVideo
            video_config = {
                "id": group_config.get("id"),
                "emoji": config.get("emoji", StartupEmojis.STREAMERS),
                "color": config["color"],
                "image_url": get_embed_visual(config, "image_url") or get_embed_visual(group_config, "image_url"),
                "event_image": config.get("event_image") or group_config.get("event_image"),
                "author_name": group_config.get("name"),
                "author_url": EmbedBuilder._resolve_author_url(group_config),
                "author_icon_url": get_embed_visual(group_config, "author_icon_url"),
                "thumbnail_url": get_embed_visual(config, "thumbnail_url") or get_embed_visual(group_config, "thumbnail_url"),
                "footer_text": get_embed_visual(group_config, "footer_text") or "VK → Discord Bot",
                "footer_icon_url": get_embed_visual(group_config, "footer_icon_url"),
                "use_base_info_field": group_config.get("use_base_info_field", True),
                "preview_mode": config.get("preview_mode") or group_config.get("preview_mode", "auto")
            }

            embed = await EmbedBuilderVideo.create_video_embed(
                video_data=video_data,
                config=video_config,
                is_live=is_live,
                index=index if index is not None else None,
                total=total,
                context="wall_post"
            )

            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed

        elif att_type == ContentTypes.CLIP:
            clip_data = att["clip"]
            owner_id = clip_data.get("owner_id", "")
            clip_id = clip_data.get("id", "")
            clip_url = f"https://vk.com/clip{owner_id}_{clip_id}"
            clip_data["url"] = clip_url

            clip_config = {
                "id": group_config.get("id"),
                "emoji": config.get("emoji", StartupEmojis.STREAMERS),
                "color": config["color"],
                "image_url": get_embed_visual(config, "image_url") or get_embed_visual(group_config, "image_url"),
                "event_image": config.get("event_image") or group_config.get("event_image"),
                "author_name": group_config.get("name"),
                "author_url": EmbedBuilder._resolve_author_url(group_config),
                "author_icon_url": get_embed_visual(group_config, "author_icon_url"),
                "thumbnail_url": get_embed_visual(config, "thumbnail_url") or get_embed_visual(group_config, "thumbnail_url"),
                "footer_text": get_embed_visual(group_config, "footer_text") or "VK → Discord Bot",
                "footer_icon_url": get_embed_visual(group_config, "footer_icon_url"),
                "use_base_info_field": group_config.get("use_base_info_field", True),
                "preview_mode": config.get("preview_mode") or group_config.get("preview_mode", "auto")
            }

            embed = await EmbedBuilderVideo.create_video_embed(
                video_data=clip_data,
                config=clip_config,
                is_live=False,
                index=index if index is not None else None,
                total=total,
                context="wall_post"
            )

            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed

        elif att_type == ContentTypes.ARTICLE:
            embed = await EmbedBuilder._create_article_embed(att["article"], group_config, config, post_url, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.POLL:
            embed = await EmbedBuilder._create_poll_embed(att["poll"], group_config, config, post_url, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.AUDIO:
            embed = await EmbedBuilder._create_audio_embed(att["audio"], group_config, config, post_url, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.DOC:
            embed = await EmbedBuilder._create_doc_embed(att["doc"], group_config, config, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.LINK:
            embed = await EmbedBuilder._create_link_embed(att["link"], group_config, config, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.MAP:
            embed = await EmbedBuilder._create_map_embed(att["map"], group_config, config, post_url, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        elif att_type == ContentTypes.MARKET:
            embed = await EmbedBuilder._create_market_embed(att["market"], group_config, config, post_url, index, total)
            emoji = resolve_random_value(config["emoji"])
            embed.title = f"{emoji} {base_name}{title_suffix}"
            return embed
        else:
            return None

    @staticmethod
    async def _create_article_embed(article: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], post_url: str, index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.ARTICLE, config)
        title = article.get("title", BotStrings.CONTENT_TYPE_NAMES["article"])
        raw_url = article.get("url")
        url = str(raw_url) if raw_url and str(raw_url).startswith("http") else None
        embed.url = url
        field_title_name = EmbedBuilderVideo._get_text_val(group_config, "field_title_name", BotStrings.FIELD_TITLE_NAME)
        embed.add_field(name=field_title_name, value=title, inline=False)
        description = article.get("description") or article.get("subtitle")
        if description:
            embed.description = description[:4096]
            
        platform_image = None
        photo_data = article.get("photo")
        if photo_data:
            platform_image = get_best_photo_url(photo_data)

        final_url = EmbedBuilder._get_preview_url(platform_image, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    async def _create_poll_embed(poll: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], post_url: str, index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        from modules.integrations.vk_wall.content_processor.poll_processor import PollProcessor
        return await PollProcessor.create_poll_embed(poll, group_config, config, post_url, index, total)

    @staticmethod
    async def _create_audio_embed(audio: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], post_url: str, index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.AUDIO, config)
        artist = audio.get("artist", BotStrings.UNKNOWN_ARTIST)
        title = audio.get("title", BotStrings.UNKNOWN_TRACK)
        embed.url = post_url
        field_artist_name = EmbedBuilderVideo._get_text_val(group_config, "field_artist_name", BotStrings.FIELD_ARTIST_NAME)
        field_title_name = EmbedBuilderVideo._get_text_val(group_config, "field_title_name", BotStrings.FIELD_TITLE_NAME)
        embed.add_field(name=field_artist_name, value=artist, inline=True)
        embed.add_field(name=field_title_name, value=title, inline=True)
        duration = audio.get("duration")
        if duration:
            minutes = duration // 60
            seconds = duration % 60
            field_duration_name = EmbedBuilderVideo._get_text_val(group_config, "field_duration_name", BotStrings.FIELD_DURATION_NAME)
            embed.add_field(name=field_duration_name, value=f"{minutes}:{seconds:02d}", inline=True)
            
        final_url = EmbedBuilder._get_preview_url(None, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    async def _create_doc_embed(doc: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.DOC, config)
        title = doc.get("title", BotStrings.CONTENT_TYPE_NAMES["doc"])
        size = doc.get("size", 0)
        ext = doc.get("ext", "unknown")
        raw_url = doc.get("url")
        url = str(raw_url) if raw_url and str(raw_url).startswith("http") else None
        embed.url = url
        field_title_name = EmbedBuilderVideo._get_text_val(group_config, "field_title_name", BotStrings.FIELD_TITLE_NAME)
        embed.add_field(name=field_title_name, value=title, inline=False)
        if size >= 1024 * 1024:
            size_str = f"{size / (1024 * 1024):.1f} {BotStrings.UNIT_MB}"
        else:
            size_str = f"{size / 1024:.1f} {BotStrings.UNIT_KB}"
        field_size_name = EmbedBuilderVideo._get_text_val(group_config, "field_size_name", BotStrings.FIELD_SIZE_NAME)
        field_format_name = EmbedBuilderVideo._get_text_val(group_config, "field_format_name", BotStrings.FIELD_FORMAT_NAME)
        embed.add_field(name=field_size_name, value=size_str, inline=True)
        embed.add_field(name=field_format_name, value=ext.upper(), inline=True)
        
        final_url = EmbedBuilder._get_preview_url(None, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    def _localize_vk_link_description(description: str) -> str:
        names = BotStrings.CONTENT_TYPE_NAMES
        if not isinstance(names, dict) or not description:
            return description
        key = description.strip().lower()
        if key == "product":
            key = "market"
        if key == "document":
            key = "doc"
        localized = names.get(key)
        return localized if localized else description

    @staticmethod
    async def _create_link_embed(link: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.LINK, config)
        description = link.get("description", "")
        description = EmbedBuilder._localize_vk_link_description(description)
        raw_url = link.get("url")
        url = str(raw_url) if raw_url and str(raw_url).startswith("http") else None
        embed.url = url
        if description:
            embed.description = description[:4096]
            
        platform_photo = None
        if "photo" in link:
            platform_photo = get_best_photo_url(link["photo"])
            
        final_url = EmbedBuilder._get_preview_url(platform_photo, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    async def _create_map_embed(
        map_: Dict[str, Any],
        group_config: Dict[str, Any],
        config: Dict[str, Any],
        post_url: str,
        index: int = 1,
        total: int = 1
    ) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.MAP, config)
        latitude = map_.get("latitude")
        longitude = map_.get("longitude")
        if not latitude or not longitude:
            return None
        coords = f"{latitude:.5f}, {longitude:.5f}"
        base_name = BotStrings.CONTENT_TYPE_NAMES["map"]
        title_suffix = BotStrings.EMBED_VIDEO_INDEX_SUFFIX.format(index=index, total=total) if total > 1 else ""
        emoji = resolve_random_value(config["emoji"])
        embed.title = f"{emoji} {base_name}{title_suffix}"
        embed.url = post_url
        field_coords_name = EmbedBuilderVideo._get_text_val(group_config, "field_coords_name", BotStrings.FIELD_COORDS_NAME)
        embed.add_field(name=field_coords_name, value=f"`{coords}`", inline=False)
        field_map_link_name = EmbedBuilderVideo._get_text_val(group_config, "field_map_link_name", BotStrings.FIELD_MAP_LINK_NAME)
        map_link_template = EmbedBuilderVideo._get_text_val(group_config, "field_map_link_value_template", BotStrings.FIELD_MAP_LINK_VALUE_TEMPLATE)
        map_url = f"https://www.google.com/maps?q={latitude},{longitude}"
        embed.add_field(name=field_map_link_name, value=map_link_template.replace("{url}", map_url), inline=False)
        
        final_url = EmbedBuilder._get_preview_url(None, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed

    @staticmethod
    async def _create_market_embed(market: Dict[str, Any], group_config: Dict[str, Any], config: Dict[str, Any], post_url: str, index: int = 1, total: int = 1) -> Optional[discord.Embed]:
        embed = await EmbedBuilder._create_base_embed(group_config, ContentTypes.MARKET, config)
        title = market.get("title", BotStrings.CONTENT_TYPE_NAMES["market"])
        base_name = BotStrings.CONTENT_TYPE_NAMES["market"]
        title_suffix = BotStrings.EMBED_VIDEO_INDEX_SUFFIX.format(index=index, total=total) if total > 1 else ""
        emoji = resolve_random_value(config["emoji"])
        embed.title = f"{emoji} {base_name}{title_suffix}"
        embed.url = post_url
        field_title_name = EmbedBuilderVideo._get_text_val(group_config, "field_title_name", BotStrings.FIELD_TITLE_NAME)
        embed.add_field(name=field_title_name, value=title, inline=False)
        price_info = market.get("price", {})
        if price_info:
            amount = price_info.get("amount", 0) / 100
            currency = price_info.get("currency", {}).get("name", "RUB")
            field_price_name = EmbedBuilderVideo._get_text_val(group_config, "field_price_name", BotStrings.FIELD_PRICE_NAME)
            embed.add_field(name=field_price_name, value=f"{amount} {currency}", inline=True)
        description = market.get("description", "")
        if description:
            embed.description = description[:4096]
            
        platform_photo = market.get("thumb_photo")
        
        final_url = EmbedBuilder._get_preview_url(platform_photo, config, group_config)
        if final_url:
            embed.set_image(url=final_url)
        return embed
