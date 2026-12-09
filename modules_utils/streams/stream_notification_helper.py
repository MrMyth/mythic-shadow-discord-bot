# modules_utils/streams/stream_notification_helper.py
import time
from datetime import datetime, timezone
import discord
from typing import Dict, Any, Optional
from settings.config import Config
from constants.emojis import LiveEmojis
from constants.strings import BotStrings
from modules_utils.discord.embed_builder_video import EmbedBuilderVideo
from modules_utils.discord.discord_ui_helper import DiscordUIHelper
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from modules_utils.core.suppressed_log import log_suppressed_exception


class StreamNotificationHelper:
    """Универсальный хелпер для создания уведомлений о стримах."""
    
    @staticmethod
    def _get_platform_name(config: Dict[str, Any], context: str = "live_stream") -> str:
        """Определяет понятное название базовой платформы."""
        if config.get("platform_name"):
            return config["platform_name"]
            
        ctx = context.lower()

        # Сначала проверим в конфиге источника
        if config:
            names = config.get("platform_names")
            if isinstance(names, dict):
                for key in sorted(names.keys(), key=len, reverse=True):
                    if key in ctx:
                        return names[key]
                if ctx == "live_stream" and "vk" in names:
                    return names["vk"]
        
        # Затем проверим в JSON (default_embeds_config.json) через кэширующий
        # загрузчик EmbedBuilderVideo: раньше файл читался блокирующим open()
        # при каждом формировании уведомления.
        try:
            base_data = EmbedBuilderVideo._load_default_embeds_config()
            names = base_data.get("platform_names")
            if isinstance(names, dict):
                for key in sorted(names.keys(), key=len, reverse=True):
                    if key in ctx:
                        return names[key]
                # Если context равен 'live_stream', то по умолчанию это vk
                if ctx == "live_stream" and "vk" in names:
                    return names["vk"]
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/streams/stream_notification_helper.py:_get_platform_name")
            
        if "vk_com" in ctx:
            return "VK.com"
        if "goodgame" in ctx:
            return "GoodGame"
        if "twitch" in ctx:
            return "Twitch"
        if "kick" in ctx:
            return "Kick"
        if "rutube" in ctx:
            return "Rutube"
        if "youtube" in ctx:
            return "YouTube"
        if "vk" in ctx or ctx == "live_stream":
            return "VK Play Live"
            
        return "VK Play Live"

    @staticmethod
    def _get_formatted_mirrors(config: Dict[str, Any], is_video: bool = False, game: Optional[str] = None) -> str:
        """Возвращает форматированную строку зеркал с кликабельными ссылками."""
        from modules_utils.streams.mirrors_resolver import resolve_mirrors
        mirrors_list = resolve_mirrors(config, is_video=is_video, game=game)

        if mirrors_list:
            return ", ".join(f"[{plat_name}]({plat_url})" for plat_name, plat_url in mirrors_list)
        return ""

    @staticmethod
    def _format_template(template: str, placeholders: Dict[str, Any]) -> str:
        """Форматирует шаблон сообщения, заменяя плейсхолдеры."""
        result = template
        for key, val in placeholders.items():
            placeholder = f"{{{key}}}"
            if placeholder in result:
                result = result.replace(placeholder, str(val) if val is not None else "")
        return result

    @staticmethod
    def _get_notification_content(
        config: Dict[str, Any], 
        notification_type: str, 
        stream_info: Optional[Dict[str, Any]] = None,
        context: str = "live_stream"
    ) -> str:
        """Возвращает контент для уведомления (упоминание роли отдельной строкой + кастомный шаблон или дефолт)."""
        role_id = (
            config.get("notification_role_id") or 
            config.get("role_id") or 
            Config.DEFAULT_LIVE_PING_ROLE_ID
        )
        
        is_video = notification_type == "video" or "video" in context.lower()
        notif_type = "video" if is_video else notification_type

        # 1. Формируем упоминание роли в начале (пингуем роль отдельной строкой для старта/видео)
        ping_prefix = ""
        if notif_type in ("start", "video") and role_id and config.get("use_mention", True):
            ping_prefix = f"<@&{role_id}>\n"

        # Author/streamer name for template text
        author_name = config.get("role_name") or config.get("name") or str(BotStrings.DEFAULT_AUTHOR_STREAMER)

        if notif_type == "video":
            template_key = "video_template"
        elif notif_type == "start":
            template_key = "start_template"
        else:
            template_key = "end_template"

        custom_template = config.get(template_key)
        if not custom_template:
            custom_template = EmbedBuilderVideo._get_text_val(config, template_key, None)
        
        # Default template for video if custom is not set anywhere
        if not custom_template and notif_type == "video":
            custom_template = BotStrings.STREAM_VIDEO_TEMPLATE.format(
                video=LiveEmojis.VIDEO,
                clap=LiveEmojis.CLAPPER,
                title_name=BotStrings.FIELD_TITLE_NAME,
                link=LiveEmojis.LINK,
            )

        if custom_template:
            title = ""
            game = ""
            url = ""
            viewers = "0"
            
            if stream_info:
                title = stream_info.get("title") or (str(BotStrings.VIDEO_WITHOUT_TITLE) if is_video else str(BotStrings.STREAM_WITHOUT_TITLE))
                game = stream_info.get("game", "")
                viewers = str(stream_info.get("viewers", 0))
                
                url = stream_info.get("url")
                if not url or url == "#":
                    platform_id = config.get("platform_id")
                    if platform_id:
                        from constants.base import VKAPI
                        url = f"https://{VKAPI.BASE_URL_VK_LIVE}/{platform_id}"
                    else:
                        url = ""

            platform_name = StreamNotificationHelper._get_platform_name(config, context)
            formatted_mirrors = StreamNotificationHelper._get_formatted_mirrors(config, is_video=is_video, game=game)
            
            default_ping_role_id = Config.DEFAULT_LIVE_PING_ROLE_ID
            ping_role_str = f"<@&{default_ping_role_id}>" if default_ping_role_id else (f"<@&{role_id}>" if role_id else "")

            live_role_id = config.get("live_role_id")
            live_role_str = f"<@&{live_role_id}>" if live_role_id else ""

            # Оба значения идентичны: подстановки "{role}"/"{author}" в шаблоне
            # означают, что имя уже подставлено шаблоном — без жирного выделения.
            role_display = author_name if ("**{role}**" in custom_template or "**{author}**" in custom_template) else f"**{author_name}**"
            author_display = role_display

            now_ts = int(time.time())
            start_ts = stream_info.get("start_timestamp") if stream_info else None
            if not start_ts and stream_info and stream_info.get("start_time"):
                try:
                    st = stream_info["start_time"]
                    if isinstance(st, (int, float)):
                        start_ts = int(st)
                    elif hasattr(st, "timestamp"):
                        start_ts = int(st.timestamp())
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/streams/stream_notification_helper.py:_get_notification_content")
            if not start_ts:
                start_ts = now_ts

            placeholders = {
                "role": role_display,
                "role_mention": f"<@&{role_id}>" if role_id else "",
                "role_name": author_name,
                "role_id": str(role_id) if role_id else "",
                "ping_role": ping_role_str,
                "live_role": live_role_str,
                "author": author_display,
                "name": author_name,
                "title": title,
                "game": game,
                "url": url,
                "viewers": viewers,
                "platform": platform_name,
                "mirrors": formatted_mirrors,
                "start_time": f"<t:{start_ts}:t>",
                "start_date": f"<t:{start_ts}:d>",
                "relative_time": f"<t:{start_ts}:R>",
                "timestamp": f"<t:{start_ts}:t>",
                "full_timestamp": f"<t:{start_ts}:F>",
                "end_time": f"<t:{now_ts}:t>",
                "relative_end": f"<t:{now_ts}:R>"
            }
            
            formatted_text = StreamNotificationHelper._format_template(custom_template, placeholders)
            return f"{ping_prefix}{formatted_text}".strip()
            
        if ping_prefix:
            alert = LiveEmojis.VIDEO if notif_type == "video" else (LiveEmojis.ALERT if notif_type == "start" else "")
            return f"{ping_prefix.strip()} {alert}"
        return ""

    @staticmethod
    async def build_stream_start_notification(
        stream_info: Dict[str, Any], 
        config: Dict[str, Any], 
        context: str = "live_stream"
    ) -> Optional[dict]:
        """Creates an embed notification for stream start or video publication."""
        try:
            use_embed = config.get("use_embed", True)
            is_live_stream = "video" not in context.lower()
            notif_type = "start" if is_live_stream else "video"

            if not use_embed:
                await send_to_any_log("debug", BotStrings.LOG_STREAM_NOTIF_MSG_6A1D.format(notif_type=notif_type), emoji=LogEmojis.INFO)
                return StreamNotificationHelper._build_text_notification(stream_info, config, notif_type, context)

            embed = await EmbedBuilderVideo.create_video_embed(
                video_data=stream_info,
                config=config,
                is_live=is_live_stream,
                context=context
            )
            game = stream_info.get("game") if stream_info else None
            if is_live_stream:
                await EmbedBuilderVideo.add_stream_fields(embed, stream_info, config)
            else:
                await EmbedBuilderVideo.add_mirrors_field(embed, config, is_video=True, game=game)
            await EmbedBuilderVideo.set_footer(embed, config, video_data=stream_info)

            content = StreamNotificationHelper._get_notification_content(config, notif_type, stream_info, context)

            formatted_mirrors = StreamNotificationHelper._get_formatted_mirrors(config, is_video=not is_live_stream, game=game)
            if formatted_mirrors:
                template_key = "start_template" if is_live_stream else "video_template"
                custom_template = config.get(template_key)
                has_mirrors_placeholder = custom_template and "{mirrors}" in custom_template

                if not has_mirrors_placeholder:
                    label = BotStrings.STREAM_MIRROR_STREAM_LABEL if is_live_stream else BotStrings.STREAM_MIRROR_VIDEO_LABEL
                    text_line = f"\n{LiveEmojis.TV} *{label}:* {formatted_mirrors}"
                    if text_line not in content:
                        if content:
                            content += text_line
                        else:
                            content = text_line

            view = DiscordUIHelper.build_stream_view(
                config=config,
                stream_info=stream_info,
                is_video=not is_live_stream,
                is_ended=False,
                context=context
            )

            await send_to_any_log("debug", BotStrings.LOG_STREAM_NOTIF_MSG.format(notif_type=notif_type), emoji=LogEmojis.INFO)
            return {
                "content": content,
                "embeds": [embed],
                "view": view
            }
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_STREAM_NOTIF_MSG_FD33.format(notif_type=notif_type, e=e), emoji=LogEmojis.ERROR)
            return None

    @staticmethod
    async def build_stream_end_notification(
        stream_info: Dict[str, Any], 
        config: Dict[str, Any],
        context: str = "live_stream"
    ) -> Optional[dict]:
        """Creates a notification for stream end."""
        try:
            use_embed = config.get("use_embed_end", config.get("use_embed", True))

            if not use_embed:
                await send_to_any_log("debug", BotStrings.LOG_STREAM_NOTIF_MSG_6EB3, emoji=LogEmojis.INFO)
                return StreamNotificationHelper._build_text_notification(stream_info, config, "end", context)

            stream_url = stream_info.get("url")
            if not stream_url or stream_url == "#":
                platform_id = config.get("platform_id")
                if platform_id:
                    from constants.base import VKAPI
                    stream_url = f"https://{VKAPI.BASE_URL_VK_LIVE}/{platform_id}"
                else:
                    stream_url = None

            from modules_utils.core.random_resolver import resolve_random_value
            from modules_utils.core.color_utils import parse_color_to_int
            
            raw_color = config.get("color_end") or config.get("end_color") or config.get("color")
            color_val = resolve_random_value(raw_color)
            default_color = parse_color_to_int(Config.EMBED_COLOR, 0xFF0000)
            if color_val is not None:
                if isinstance(color_val, int):
                    embed_color = color_val
                else:
                    embed_color = parse_color_to_int(str(color_val), default_color)
            else:
                embed_color = default_color

            raw_end_title = config.get("embed_end_title") or config.get("end_title")
            if raw_end_title:
                resolved_title = resolve_random_value(raw_end_title)
                end_title_str = str(resolved_title).strip()
            else:
                end_title_str = str(BotStrings.STREAM_END_TITLE)

            if LiveEmojis.STREAM_END not in end_title_str:
                embed_title = f"{LiveEmojis.STREAM_END} {end_title_str}"
            else:
                embed_title = end_title_str

            stream_title = stream_info.get("title") or BotStrings.STREAM_WITHOUT_TITLE

            embed = discord.Embed(
                title=embed_title,
                description=f"**{stream_title}**",
                color=embed_color,
                url=stream_url
            )

            if stream_info.get("viewers"):
                raw_viewers_name = config.get("field_final_viewers_name") or config.get("final_viewers_name")
                if raw_viewers_name:
                    resolved_viewers_name = str(resolve_random_value(raw_viewers_name)).strip()
                else:
                    resolved_viewers_name = f"{LiveEmojis.VIEWERS} {BotStrings.FIELD_FINAL_VIEWERS_NAME}"

                embed.add_field(
                    name=resolved_viewers_name,
                    value=f"{stream_info['viewers']}",
                    inline=True
                )

            from modules_utils.discord.discord_utils import get_embed_visual
            end_image = (
                config.get("end_image_url")
                or config.get("offline_image_url")
                or config.get("end_image")
                or get_embed_visual(config, "image_url")
                or config.get("event_image")
            )
            if end_image:
                from modules_utils.core.random_resolver import resolve_random_value
                from modules_utils.discord.discord_utils import resolve_asset_url
                resolved_end_img = resolve_asset_url(str(resolve_random_value(end_image)).strip())
                if resolved_end_img and EmbedBuilderVideo._is_valid_url(resolved_end_img):
                    # Не сохраняем локальные пути/data URI и respects config flag.
                    if (
                        config.get("save_stream_preview", True)
                        and str(resolved_end_img).startswith(("http://", "https://"))
                    ):
                        from modules_utils.streams.stream_preview_saver import save_stream_preview_image
                        stream_id = stream_info.get("stream_id") or stream_info.get("id")
                        platform = config.get("platform") or config.get("platform_name")
                        resolved_end_img = await save_stream_preview_image(resolved_end_img, stream_id=stream_id, platform=platform)
                    embed.set_image(url=resolved_end_img)

            end_thumb = (
                config.get("end_thumbnail_url")
                or get_embed_visual(config, "thumbnail_url")
            )
            if end_thumb:
                from modules_utils.core.random_resolver import resolve_random_value
                from modules_utils.discord.discord_utils import resolve_asset_url
                resolved_thumb = resolve_asset_url(str(resolve_random_value(end_thumb)).strip())
                if resolved_thumb and EmbedBuilderVideo._is_valid_url(resolved_thumb):
                    embed.set_thumbnail(url=resolved_thumb)

            author_name = get_embed_visual(config, "author_name") or config.get("name") or (stream_info.get("author") if stream_info else None)
            if author_name:
                author_icon_url = await EmbedBuilderVideo._get_avatar_url(
                    get_embed_visual(config, "author_icon_url"),
                    config,
                    video_data=stream_info,
                    field_type="author"
                )
                raw_author_url = get_embed_visual(config, "author_url")
                author_url = resolve_random_value(raw_author_url)
                if not author_url:
                    author_url = stream_info.get("url")
                embed.set_author(
                    name=author_name,
                    icon_url=str(author_icon_url) if author_icon_url else None,
                    url=str(author_url) if author_url else None
                )

            footer_text = get_embed_visual(config, "footer_text")
            if footer_text:
                footer_icon_url = await EmbedBuilderVideo._get_avatar_url(
                    get_embed_visual(config, "footer_icon_url"),
                    config,
                    video_data=stream_info,
                    field_type="footer"
                )
                embed.set_footer(
                    text=footer_text,
                    icon_url=str(footer_icon_url) if footer_icon_url else None
                )

            # Относительные временные метки Discord (Timestamps) и длительность
            now_ts = int(time.time())
            start_ts = stream_info.get("start_timestamp") if stream_info else None
            if not start_ts and stream_info and stream_info.get("start_time"):
                try:
                    st = stream_info["start_time"]
                    if isinstance(st, (int, float)):
                        start_ts = int(st)
                    elif hasattr(st, "timestamp"):
                        start_ts = int(st.timestamp())
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/streams/stream_notification_helper.py:build_stream_end_notification")

            try:
                embed.timestamp = datetime.fromtimestamp(now_ts, tz=timezone.utc)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/streams/stream_notification_helper.py:build_stream_end_notification")

            if config.get("show_relative_time", getattr(Config, "ENABLE_RELATIVE_TIMESTAMPS", True)):
                if start_ts and start_ts < now_ts:
                    dur_seconds = now_ts - start_ts
                    hours = dur_seconds // 3600
                    minutes = (dur_seconds % 3600) // 60
                    if hours > 0:
                        dur_str = BotStrings.TIME_HOURS_MIN.format(hours=hours, minutes=minutes)
                    else:
                        dur_str = BotStrings.TIME_MIN.format(minutes=max(1, minutes))

                    raw_dur_name = config.get("field_duration_name") or f"{LiveEmojis.DURATION} {BotStrings.FIELD_DURATION_NAME}"
                    embed.add_field(
                        name=str(resolve_random_value(raw_dur_name)).strip(),
                        value=f"{dur_str} (<t:{start_ts}:t> — <t:{now_ts}:t>)",
                        inline=True
                    )

                raw_ended_name = config.get("field_ended_name") or f"{LiveEmojis.STREAM_END} {BotStrings.FIELD_ENDED_NAME}"
                embed.add_field(
                    name=str(resolve_random_value(raw_ended_name)).strip(),
                    value=f"<t:{now_ts}:t> (<t:{now_ts}:R>)",
                    inline=True
                )

            view = DiscordUIHelper.build_stream_view(
                config=config,
                stream_info=stream_info,
                is_video=False,
                is_ended=True,
                record_url=stream_info.get("record_url") or stream_info.get("vod_url"),
                context=context
            )

            await send_to_any_log("debug", BotStrings.LOG_STREAM_NOTIF_MSG_FAF1, emoji=LogEmojis.INFO)
            return {
                "content": StreamNotificationHelper._get_notification_content(config, "end", stream_info, context),
                "embeds": [embed],
                "view": view
            }
            
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_STREAM_NOTIF_MSG_74C5.format(e=e), emoji=LogEmojis.ERROR)
            return None

    @staticmethod
    def _build_text_notification(
        stream_info: Dict[str, Any], 
        config: Dict[str, Any], 
        notification_type: str,
        context: str = "live_stream"
    ) -> dict:
        """Создаёт текстовое уведомление (без использования Embed)."""
        is_video = "video" in context.lower() or notification_type == "video"
        notif_type = "video" if is_video else notification_type

        # Если задан пользовательский шаблон, используем его
        if notif_type == "video":
            template_key = "video_template"
        elif notif_type == "start":
            template_key = "start_template"
        else:
            template_key = "end_template"

        if config.get(template_key) or is_video:
            content = StreamNotificationHelper._get_notification_content(config, notif_type, stream_info, context)
            
            # Дописываем зеркала, если они заданы для стрима/видео и не упомянуты в шаблоне
            if notif_type in ("start", "video"):
                game = stream_info.get("game") if stream_info else None
                formatted_mirrors = StreamNotificationHelper._get_formatted_mirrors(config, is_video=is_video, game=game)
                if formatted_mirrors:
                    has_mirrors_placeholder = config.get(template_key) and "{mirrors}" in config.get(template_key)
                    
                    if not has_mirrors_placeholder:
                        mirrors_label = BotStrings.FIELD_MIRRORS_LABEL_VIDEO if is_video else BotStrings.FIELD_MIRRORS_LABEL_STREAM
                        mirrors_line = f"\n{LiveEmojis.TV} *{mirrors_label}:* {formatted_mirrors}"
                        if mirrors_line not in content:
                            content += mirrors_line
            return {
                "content": content,
                "embeds": []
            }

        # Дефолтное текстовое оформление
        content_parts = []
        platform_name = StreamNotificationHelper._get_platform_name(config, context)
        
        role_id = (
            config.get("notification_role_id") or 
            config.get("role_id") or 
            Config.DEFAULT_LIVE_PING_ROLE_ID
        )
        if role_id:
            alert = LiveEmojis.VIDEO if is_video else (LiveEmojis.ALERT if notif_type == "start" else "")
            if config.get("use_mention", True):
                role_mention = f"<@&{role_id}>"
                content_parts.append(f"{role_mention} {alert}")
            else:
                role_text = config.get("role_name") or str(BotStrings.DEFAULT_AUTHOR_STREAMER)
                content_parts.append(f"**{role_text}** {alert}")

        game_part = BotStrings.STREAM_PLAYING_GAME.format(game=stream_info.get("game", "")) if stream_info.get("game") else ""
        
        if is_video:
            stream_url = stream_info.get('url')
            video_title = stream_info.get("title") or str(BotStrings.VIDEO_WITHOUT_TITLE)
            message = f"{LiveEmojis.VIDEO} **{video_title}**"
            if stream_url:
                watch_label = BotStrings.STREAM_WATCH_VIDEO_ON.format(platform=platform_name)
                message += f"\n{LiveEmojis.LINK} [{watch_label}]({stream_url})"

            formatted_mirrors = StreamNotificationHelper._get_formatted_mirrors(config, is_video=True, game=stream_info.get("game"))
            if formatted_mirrors:
                message += f"\n{LiveEmojis.TV} *{BotStrings.FIELD_MIRRORS_LABEL_VIDEO}:* {formatted_mirrors}"
        elif notif_type == "start":
            stream_url = stream_info.get('url')
            if not stream_url or stream_url == "#":
                platform_id = config.get("platform_id")
                if platform_id:
                    from constants.base import VKAPI
                    stream_url = f"https://{VKAPI.BASE_URL_VK_LIVE}/{platform_id}"
                else:
                    stream_url = ""

            stream_title = stream_info.get("title") or str(BotStrings.STREAM_WITHOUT_TITLE)
            message = f"{LiveEmojis.STREAM_START} **{stream_title}**{game_part}"
            if stream_url:
                watch_label = BotStrings.STREAM_WATCH_STREAM_ON.format(platform=platform_name)
                message += f"\n{LiveEmojis.LINK} [{watch_label}]({stream_url})"

            formatted_mirrors = StreamNotificationHelper._get_formatted_mirrors(config, is_video=False, game=stream_info.get("game"))
            if formatted_mirrors:
                message += f"\n{LiveEmojis.TV} *{BotStrings.FIELD_MIRRORS_LABEL_STREAM}:* {formatted_mirrors}"
        else:
            stream_title_val = stream_info.get('title') or BotStrings.STREAM_WITHOUT_TITLE
            message = BotStrings.STREAM_END_TEMPLATE.format(title=stream_title_val, platform=platform_name)

        content_parts.append(message)
        content = "\n".join(content_parts)

        view = DiscordUIHelper.build_stream_view(
            config=config,
            stream_info=stream_info,
            is_video=is_video,
            is_ended=(notif_type == "end"),
            record_url=stream_info.get("record_url") or stream_info.get("vod_url") if notif_type == "end" else None,
            context=context
        )

        return {
            "content": content,
            "embeds": [],
            "view": view
        }

