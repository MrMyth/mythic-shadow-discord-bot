# modules_utils/discord/discord_ui_helper.py
import discord
from typing import Dict, Any, Optional
from constants.emojis import LiveEmojis, Emojis
from constants.strings import BotStrings
from settings.config import Config


class DiscordUIHelper:
    """Хелпер для создания интерактивных Discord UI компонентов (кнопок, ActionRow)."""

    @staticmethod
    def _is_valid_button_url(url: Optional[str]) -> bool:
        """Проверяет валидность URL для Discord Link Button (только http/https)."""
        if not url or not isinstance(url, str):
            return False
        clean = url.strip()
        return clean.startswith("http://") or clean.startswith("https://")

    @staticmethod
    def _get_platform_emoji(plat_name: str, config: Optional[Dict[str, Any]] = None) -> str:
        """Определяет эмодзи для платформы."""
        plat_lower = plat_name.lower().strip()
        emojis: Dict[str, str] = {}
        if config:
            custom_emojis = config.get("platform_emojis")
            if isinstance(custom_emojis, dict):
                emojis.update(custom_emojis)

        if not emojis or not isinstance(emojis, dict):
            # getattr(BotStrings, ...) здесь не работает: метакласс BotStrings
            # превращает обращение к любому атрибуту в _StringKey, поэтому
            # нужен именно get(), который читает JSON и возвращает dict.
            try:
                raw_emojis = BotStrings.get("PLATFORM_EMOJIS", {})
            except Exception:
                raw_emojis = {}
            if not isinstance(raw_emojis, dict):
                try:
                    from modules_utils.core.localization import get_string_sync
                    raw_emojis = get_string_sync("PLATFORM_EMOJIS") or {}
                except Exception:
                    raw_emojis = {}
            emojis = raw_emojis if isinstance(raw_emojis, dict) else {}

        if isinstance(emojis, dict):
            for key, emoji in emojis.items():
                if key in plat_lower:
                    return emoji

        # Дефолтные fallback эмодзи
        if "twitch" in plat_lower:
            return "🟣"
        if "youtube" in plat_lower:
            return "🔴"
        if "kick" in plat_lower:
            return "🟢"
        if "rutube" in plat_lower:
            return "🟠"
        if "vk" in plat_lower or "vkplay" in plat_lower:
            return "🔵"
        if "goodgame" in plat_lower:
            return "🧡"

        return Emojis.GLOBE

    @classmethod
    def build_stream_view(
        cls,
        config: Dict[str, Any],
        stream_info: Optional[Dict[str, Any]] = None,
        is_video: bool = False,
        is_ended: bool = False,
        record_url: Optional[str] = None,
        context: str = "live_stream"
    ) -> Optional[discord.ui.View]:
        """
        Создаёт интерактивный discord.ui.View с кнопками для стрима или видео:
        - Кнопка перехода к трансляции / видео
        - Кнопки для зеркал мультитрансляции
        - Кнопка записи (VOD) или неактивная кнопка завершения при окончании стрима
        """
        if not getattr(Config, "USE_ACTION_BUTTONS", True):
            return None

        # Проверка флага в конфиге (по умолчанию True)
        if not config.get("use_action_buttons", config.get("use_buttons", True)):
            return None

        view = discord.ui.View(timeout=None)
        stream_data = stream_info or {}
        added_urls = set()

        stream_url = stream_data.get("url")
        if not cls._is_valid_button_url(stream_url):
            # Попытка восстановить из platform_id для VK Live
            plat_id = config.get("platform_id")
            if plat_id and "vk" in context.lower():
                from constants.base import VKAPI
                stream_url = f"https://{VKAPI.BASE_URL_VK_LIVE}/{plat_id}"
            else:
                stream_url = None

        platform_name = config.get("platform_name") or config.get("platform") or "Stream"

        if is_ended:
            # 1. Стрим завершён: кнопка записи или завершения
            target_record_url = record_url or stream_data.get("record_url") or stream_data.get("vod_url")
            if cls._is_valid_button_url(target_record_url):
                label = str(config.get("button_record_label") or BotStrings.BTN_WATCH_RECORD)[:80]
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=label,
                    url=target_record_url,
                    emoji=LiveEmojis.VIDEO
                ))
                added_urls.add(target_record_url)
            elif cls._is_valid_button_url(stream_url):
                # Кнопка перехода на канал/страницу стримера
                label = str(config.get("button_ended_label") or BotStrings.BTN_STREAM_ENDED)[:80]
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=label,
                    url=stream_url,
                    emoji=LiveEmojis.STREAM_END
                ))
                added_urls.add(stream_url)
            else:
                # Неактивная кнопка (Disabled)
                label = str(config.get("button_ended_label") or BotStrings.BTN_STREAM_ENDED)[:80]
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.secondary,
                    label=label,
                    disabled=True,
                    emoji=LiveEmojis.STREAM_END
                ))

            # Если есть ссылка на канал/группу автора, добавим её
            from modules_utils.discord.discord_utils import get_embed_visual
            author_url = get_embed_visual(config, "author_url")
            if cls._is_valid_button_url(author_url) and author_url not in added_urls and len(view.children) < 5:
                chan_label = str(config.get("button_channel_label") or BotStrings.BTN_CHANNEL)[:80]
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=chan_label,
                    url=author_url,
                    emoji=LiveEmojis.TV
                ))
                added_urls.add(author_url)

        else:
            # 2. Активный стрим или видео
            if cls._is_valid_button_url(stream_url):
                if is_video:
                    label = str(config.get("button_watch_label") or BotStrings.BTN_WATCH_VIDEO)[:80]
                    emoji = LiveEmojis.VIDEO
                else:
                    custom_label = config.get("button_watch_label")
                    if custom_label:
                        label = str(custom_label)[:80]
                    else:
                        plat_clean = str(platform_name).strip()
                        default_lbl = str(BotStrings.BTN_WATCH_STREAM)
                        label = f"{default_lbl} ({plat_clean})" if plat_clean and plat_clean != "Stream" else default_lbl
                        label = label[:80]
                    emoji = cls._get_platform_emoji(platform_name, config)

                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=label,
                    url=stream_url,
                    emoji=emoji
                ))
                added_urls.add(stream_url)

            # Добавляем кнопки зеркал (мультитрансляции)
            from modules_utils.streams.mirrors_resolver import resolve_mirrors
            game = stream_data.get("game")
            mirrors_list = resolve_mirrors(config, is_video=is_video, game=game)

            for plat, m_url in mirrors_list:
                if len(view.children) >= 25:
                    break
                if not cls._is_valid_button_url(m_url) or m_url in added_urls:
                    continue

                m_emoji = cls._get_platform_emoji(plat, config)
                m_label = f"{plat}"[:80]
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=m_label,
                    url=m_url,
                    emoji=m_emoji
                ))
                added_urls.add(m_url)

        if not view.children:
            return None

        return view
