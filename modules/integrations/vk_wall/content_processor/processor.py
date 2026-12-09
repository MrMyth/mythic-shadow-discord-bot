# modules/integrations/vk_wall/content_processor/processor.py
from typing import Optional, Dict, Any, List
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis, LiveEmojis
from constants.strings import BotStrings
from modules.integrations.vk_wall.content_processor.embed_builder import EmbedBuilder
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_utils import get_embed_visual
from modules_utils.streams.stream_notification_helper import StreamNotificationHelper

# Центральные константы
from constants.base import (
    DiscordLimits,
    ContentTypes,
    VKAPI
)

# Внутренние модули модуля vk_wall
from modules.integrations.vk_wall.content_processor.config_resolver import ConfigResolver
from modules.integrations.vk_wall.content_processor.post_filter import PostFilter
from modules.integrations.vk_wall.content_processor.link_fixer import LinkFixer
from modules.integrations.vk_wall.content_processor.repost_processor import RepostProcessor
from modules.integrations.vk_wall.content_processor.photo_group_processor import PhotoGroupProcessor
from modules.integrations.vk_wall.content_processor.attachment_processor import AttachmentProcessor

# Для проверки стримов
from modules_utils.net.vk_api_client import VKApiClient


class ContentProcessor:
    # Маркер: пост намеренно отложен из-за активного стрима на стене (skip_live_posts=true).
    # Отличается от None (нет данных для отправки / фильтр отклонил пост), чтобы вызывающий
    # код (monitor.py) не считал это ошибкой отправки и не удалял пост из очереди повторов.
    SKIP_LIVE_POST = object()

    def __init__(self, bot):
        self.bot = bot

    def get_edit_config(self, group_config: Dict[str, Any]) -> dict:
        return ConfigResolver.get_edit_config(group_config)

    def mustbe_condition_passed(self, post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        return PostFilter.mustbe_condition_passed(post, group_config)

    def skip_if_only_condition_passed(self, post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        return PostFilter.skip_if_only_condition_passed(post, group_config)

    def should_skip_post(self, post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        return PostFilter.should_skip_post(post, group_config)
    
    def passes_all_filters(self, post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        """
        Проверяет, проходит ли пост все фильтры:
        - mustbe
        - skip_if_only
        - should_skip_post (закреп, реклама, репосты и т.д.)
        
        Возвращает True, если пост прошёл все фильтры.
        """
        # 1. Check mustbe
        if not self.mustbe_condition_passed(post, group_config):
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_SKIPPED_DOES_NOT_SATISFY.format(LogEmojis_INFO=LogEmojis.INFO, v0=post['id'])))
            return False

        # 2. Check skip_if_only
        if self.skip_if_only_condition_passed(post, group_config):
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_SKIPPED_CONTAINS_ONLY_SPECIFIED.format(LogEmojis_INFO=LogEmojis.INFO, v0=post['id'])))
            return False

        # 3. Check other filters
        if self.should_skip_post(post, group_config):
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_SKIPPED_MATCHED_OTHER_FILTER.format(LogEmojis_INFO=LogEmojis.INFO, v0=post['id'])))
            return False

        return True

    def _split_text_into_chunks(self, text: str, max_len: int = 1800) -> List[str]:
        """Разбивает текст на части, не ломая предложения и строки по возможности."""
        if not text:
            return []
        if len(text) <= max_len:
            return [text]

        chunks = []
        current_chunk = []
        current_len = 0
        
        # Разделяем по строкам
        lines = text.split("\n")
        for line in lines:
            line_len = len(line) + 1  # учитываем символ новой строки
            if current_len + line_len <= max_len:
                current_chunk.append(line)
                current_len += line_len
            else:
                # Если текущий чанк пуст, но строчка превышает лимит, делим её по словам
                if not current_chunk:
                    sub_chunks = []
                    words = line.split(" ")
                    sub_current = []
                    sub_len = 0
                    for word in words:
                        word_len = len(word) + 1
                        if sub_len + word_len <= max_len:
                            sub_current.append(word)
                            sub_len += word_len
                        else:
                            if sub_current:
                                sub_chunks.append(" ".join(sub_current))
                            sub_current = [word]
                            sub_len = word_len
                    if sub_current:
                        sub_chunks.append(" ".join(sub_current))
                    
                    if sub_chunks:
                        chunks.append(sub_chunks[0])
                        for sc in sub_chunks[1:]:
                            chunks.append(sc)
                    current_chunk = []
                    current_len = 0
                else:
                    # Записываем накопленное
                    chunks.append("\n".join(current_chunk))
                    current_chunk = [line]
                    current_len = line_len
                    
        if current_chunk:
            chunks.append("\n".join(current_chunk))
            
        return [c for c in chunks if c.strip()]

    async def build_edit_notification(
        self,
        post: Dict[str, Any],
        group: Dict[str, Any],
        text_changed: bool,
        attachments_changed: bool,
        added_text: str = ""
    ) -> Optional[dict]:
        """Создаёт сообщение для уведомления о редактировании поста."""
        config = self.get_edit_config(group)
        if not config["enabled"]:
            return None

        post_url = f"https://{VKAPI.DOMAIN}/wall{post['owner_id']}_{post['id']}"
        embed = await EmbedBuilder._create_base_embed(group, 'edit', config)
        embed.color = config["color"]
        embed.title = f"{config['emoji']} {BotStrings.POST_EDITED_TITLE}"
        embed.description = f"[{BotStrings.WATCH_POST_IN_VK}]({post_url})"

        if text_changed:
            text_config = ConfigResolver.get_attachment_config(group, "text")
            emoji = text_config["emoji"]
            if added_text:
                # Показываем добавленный текст, соблюдая лимит Discord на значение поля
                display_added = added_text
                if len(display_added) > DiscordLimits.MAX_FIELD_VALUE - 3:
                    display_added = display_added[:DiscordLimits.MAX_FIELD_VALUE - 3] + "..."
                embed.add_field(
                    name=f"{emoji} {BotStrings.TEXT_ADDED}",
                    value=display_added,
                    inline=False
                )
            else:
                embed.add_field(
                    name=f"{emoji} {BotStrings.TEXT_CHANGED}",
                    value="‎",
                    inline=False
                )

        if attachments_changed:
            embed.add_field(
                name=f"{Emojis.ATTACHMENTS} {BotStrings.ATTACHMENTS_CHANGED}",
                value="‎",
                inline=False
            )

        preview_url = get_embed_visual(config, "image_url") or get_embed_visual(group, "image_url")
        if preview_url:
            embed.set_image(url=preview_url)

        content = ""
        separate_notification = bool(group.get("separate_notification", False))
        if group.get("role_id") and not separate_notification:
            content = f"<@&{group['role_id']}>"

        return {
            "content": content,
            "embeds": [embed]
        }
    
    async def _build_stream_embed(
        self,
        post: Dict[str, Any],
        video: Dict[str, Any],
        group_config: Dict[str, Any]
    ) -> List[dict]:
        """
        Строит embed для активного стрима, опубликованного на стене группы.
        Использует универсальные компоненты.
        Возвращает список payload сообщений.
        """

        # Подготавливаем данные стрима
        stream_info = video.copy()
        stream_info["url"] = f"https://{VKAPI.DOMAIN}/wall{post['owner_id']}_{post['id']}"
        stream_info["title"] = video.get("title") or str(BotStrings.FIELD_STATUS_VALUE_LIVE)
        
        # Создаем уведомление через универсальный хелпер
        notification = await StreamNotificationHelper.build_stream_start_notification(
            stream_info, 
            group_config, 
            context="wall_post"
        )
        
        if not notification:
            return []

        return [notification]

    async def build_discord_message(
        self,
        post: Dict[str, Any],
        group_config: Dict[str, Any],
        extra_text: str = ""
    ) -> Optional[List[dict]]:
        if not isinstance(post, dict):
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_EXPECTED_DICT_GOT.format(LogEmojis_ERROR=LogEmojis.ERROR, v0=type(post)))
            return None

        if not self.passes_all_filters(post, group_config):
            return None

        # Save original text BEFORE filtering
        original_text = post.get("text", "").strip()
        # Process links and get filtered text
        # fix_vk_links уже вызывает _restore_cut_links внутри — повторный вызов
        # делал лишний regex-скан всего текста.
        text = LinkFixer.fix_vk_links(original_text)

        post_url = f"https://{VKAPI.DOMAIN}/wall{post['owner_id']}_{post['id']}"

        attachment_types = [att["type"] for att in (post.get("attachments") or [])]
        main_type = attachment_types[0] if attachment_types else None

        type_names = {
            ContentTypes.PHOTO: str(BotStrings.CONTENT_TYPE_PHOTO),
            ContentTypes.VIDEO: str(BotStrings.CONTENT_TYPE_VIDEO),
            ContentTypes.CLIP: str(BotStrings.CONTENT_TYPE_CLIP),
            ContentTypes.DOC: str(BotStrings.CONTENT_TYPE_DOC),
            ContentTypes.AUDIO: str(BotStrings.CONTENT_TYPE_AUDIO),
            ContentTypes.ARTICLE: str(BotStrings.CONTENT_TYPE_ARTICLE),
            ContentTypes.LINK: str(BotStrings.CONTENT_TYPE_LINK),
            ContentTypes.POLL: str(BotStrings.CONTENT_TYPE_POLL),
            ContentTypes.MAP: str(BotStrings.CONTENT_TYPE_MAP),
            ContentTypes.MARKET: str(BotStrings.CONTENT_TYPE_MARKET)
        }

        # Check: is this an active live stream?
        if main_type == ContentTypes.VIDEO:
            video = post["attachments"][0]["video"]
            video_owner_id = video.get("owner_id")
            video_id = video.get("id")

            if video_owner_id and video_id:
                is_live = video.get("is_live") or (video.get("live") == 1) or (video.get("live_status") == "started")
                if not is_live and (group_config.get("detect_stream", False) or group_config.get("skip_live_posts", False)):
                    is_live = await VKApiClient.is_live_video(video_owner_id, video_id)

                if is_live:
                    if group_config.get("skip_live_posts", False):
                        await send_to_any_log("info", BotStrings.LOG_VK_WALL_DEFERRING_POST_ACTIVE_STREAM_GROUP.format(Emojis_PROHIBITED=Emojis.PROHIBITED, v0=video.get('title', 'Untitled')), emoji=LogEmojis.INFO)
                        return ContentProcessor.SKIP_LIVE_POST
                    elif group_config.get("detect_stream", False):
                        group_id = group_config.get("id")
                        if group_id and video_owner_id == -abs(group_id):
                            await send_to_any_log("info", BotStrings.LOG_VK_WALL_DETECTED_ACTIVE_STREAM_GROUP_WALL.format(LiveEmojis_STREAM_START=LiveEmojis.STREAM_START, v0=video.get('title', 'Untitled')))
                            return await self._build_stream_embed(post, video, group_config)

        if not text and main_type:
            if not original_text.strip():
                config = ConfigResolver.get_attachment_config(group_config, main_type)
                emoji = config["emoji"]
                type_name = type_names.get(main_type, str(main_type).capitalize())
                
                # Поиск специализированного ключа (например, PHOTO_WITHOUT_TEXT) или общего шаблона
                specific_key = f"{str(main_type).upper()}_WITHOUT_TEXT"
                default_tmpl = str(BotStrings.ATTACHMENT_WITHOUT_TEXT)
                fmt_template = BotStrings.get(specific_key, default_tmpl)
                try:
                    text = str(fmt_template).format(emoji=emoji, type_name=type_name)
                except Exception:
                    text = str(BotStrings.ATTACHMENT_WITHOUT_TEXT).format(emoji=emoji, type_name=type_name)

        text_chunks = []
        if text:
            limit = DiscordLimits.MAX_TEXT_LENGTH - 180
            text_chunks = self._split_text_into_chunks(text, max_len=limit)

        content_parts = []
        separate_notification = bool(group_config.get("separate_notification", False))
        if group_config.get("custom_message"):
            content_parts.append(group_config["custom_message"])
        if group_config.get("role_id") and not separate_notification:
            content_parts.append(f"<@&{group_config['role_id']}>")
        if text_chunks:
            content_parts.append(text_chunks[0])
        if extra_text:
            content_parts.append(extra_text)

        base_content = "\n".join(content_parts).strip() if content_parts else None
        attachments = post.get("attachments") or []
        other_attachments = []
        all_photos = []
        embeds = []

        history = post.get("copy_history")
        if isinstance(history, list) and history:
            repost_config = ConfigResolver.get_attachment_config(group_config, "repost")
            if repost_config["enabled"]:
                repost_embed = await RepostProcessor.create_repost_embed(
                    history[0], group_config, repost_config, post_url
                )
                if repost_embed:
                    embeds.append(repost_embed)

        for att in attachments:
            try:
                if not isinstance(att, dict):
                    await send_to_any_log("warning", BotStrings.LOG_VK_WALL_ATTACHMENT_NOT_DICT_SKIPPED.format(LogEmojis_WARNING=LogEmojis.WARNING, v0=str(att)[:80]))
                    continue
                att_type = att["type"]
                config = ConfigResolver.get_attachment_config(group_config, att_type)
                if not config["enabled"]:
                    continue
                if att_type == ContentTypes.PHOTO:
                    all_photos.append(att["photo"])
                else:
                    other_attachments.append(att)
            except Exception as e:
                att_type_safe = att.get('type', 'unknown') if isinstance(att, dict) else type(att).__name__
                await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_PROCESSING_ATTACHMENT.format(LogEmojis_ERROR=LogEmojis.ERROR, att_type_safe=att_type_safe, v0=str(e)))

        # Обработка не-фото вложений via AttachmentProcessor
        other_embeds, messages_to_send = await AttachmentProcessor.process_other_attachments(
            other_attachments, all_photos, group_config, post_url
        )
        embeds.extend(other_embeds)

        # Обработка фото via PhotoGroupProcessor
        if all_photos:
            photo_messages = await PhotoGroupProcessor.process_photos(
                all_photos, group_config, post_url, base_content, embeds
            )
            messages_to_send.extend(photo_messages)
        else:
            if base_content or embeds:
                final_content = base_content
                
                # Добавляем post_url, если его нет
                if not final_content:
                    final_content = post_url
                elif post_url not in final_content:
                    new_content = f"{final_content}\n{post_url}"
                    if len(new_content) > DiscordLimits.MAX_TEXT_LENGTH:
                        max_content_length = DiscordLimits.MAX_TEXT_LENGTH - len(post_url) - 4
                        final_content = f"{final_content[:max_content_length]}...\n{post_url}"
                    else:
                        final_content = new_content

                if final_content and len(final_content) > DiscordLimits.MAX_TEXT_LENGTH:
                    final_content = final_content[:DiscordLimits.MAX_TEXT_LENGTH - 3] + "..."

                message = {
                    "content": final_content,
                    "embeds": embeds[:DiscordLimits.MAX_EMBEDS] if embeds else [],
                    "files": []
                }
                messages_to_send.append(message)

        if messages_to_send and len(text_chunks) > 1:
            for idx, chunk in enumerate(text_chunks[1:], start=2):
                messages_to_send.append({
                    "content": f"{BotStrings.TEXT_PART_LABEL.format(index=idx, total=len(text_chunks))}\n{chunk}",
                    "embeds": [],
                    "files": []
                })

        return messages_to_send if messages_to_send else None
