# modules/gaming/game_schedule/notifier.py
from __future__ import annotations
import asyncio
from datetime import datetime
from typing import Dict, Any, Optional, List, Tuple

import discord

from constants.emojis import LogEmojis, ScheduleEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules.gaming.game_schedule.embeds import ScheduleEmbedBuilder
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.discord.discord_utils import get_embed_visual


class ScheduleNotifier:
    """Отправка уведомлений о событиях расписания в Discord (Webhook / Канал)."""

    def __init__(self, bot: Any, config_manager: Any):
        self.bot = bot
        self.config_manager = config_manager

    async def send_event_notification(
        self,
        item: Dict[str, Any],
        target_dt: Optional[datetime] = None
    ) -> bool:
        """
        Отправляет уведомление о событии через Webhook или Discord канал с поддержкой локальных файлов и аватарок.
        Механика (вебхук → фоллбэк) — в modules_utils.discord.notification_dispatcher.
        """
        cfg = self.config_manager.config
        channel_id = item.get("channel_id") or self.config_manager.get_target_channel_id()
        per_item_destination = bool(item.get("channel_id") or item.get("thread_id"))
        per_item_webhook = bool(item.get("webhook_url") or item.get("webhook_id"))
        send_cfg = dict(cfg)
        send_cfg["channel_id"] = channel_id
        if "thread_id" in item:
            send_cfg["thread_id"] = item.get("thread_id")
        elif item.get("channel_id"):
            send_cfg["thread_id"] = None
        send_cfg["webhook_url"] = item.get("webhook_url") or self.config_manager.get_webhook_url()
        send_cfg["webhook_id"] = item.get("webhook_id") or cfg.get("webhook_id")
        webhook_url = send_cfg.get("webhook_url")
        if not webhook_url and channel_id and self.bot.is_ready():
            try:
                if per_item_destination or per_item_webhook:
                    from modules_utils.discord.webhook_manager import WebhookManager
                    webhook_url = await WebhookManager.ensure_config_webhook(self.bot, send_cfg)
                else:
                    webhook_url = await self.config_manager.ensure_webhook(self.bot)
                    send_cfg["webhook_url"] = webhook_url
                    send_cfg["webhook_id"] = cfg.get("webhook_id")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/game_schedule/notifier.py:send_event_notification")

        role_id = item.get("ping_role_id") or cfg.get("ping_role_id")

        role_ping = f"<@&{role_id}>" if role_id else ""
        content_template = item.get("content_template") or cfg.get("content_template", "{role_ping}")
        embed, files = ScheduleEmbedBuilder.build_event_embed_and_files(
            cfg, item, target_dt, resolve_file_fn=self.config_manager.resolve_file
        )
        event_title = embed.title or ScheduleEmbedBuilder.format_event_title(cfg, item, target_dt)

        fmt_content = {
            "role_ping": role_ping,
            "title": event_title,
            "emoji_reset": ScheduleEmojis.RESET,
            "emoji_trophy": ScheduleEmojis.TROPHY,
            "emoji_college": ScheduleEmojis.COLLEGE,
            "emoji_container": ScheduleEmojis.CONTAINER,
            "emoji_gear": ScheduleEmojis.GEAR,
            "emoji_link": ScheduleEmojis.LINK,
        }
        try:
            content = content_template.format(**fmt_content).strip()
        except Exception:
            content = str(content_template)
            for k, v in fmt_content.items():
                content = content.replace(f"{{{k}}}", str(v))
            content = content.strip()

        if webhook_url:
            username = get_embed_visual(item, "webhook_username") or get_embed_visual(cfg, "webhook_username") or str(BotStrings.SCHEDULE_DEFAULT_USERNAME)
            avatar_url = get_embed_visual(item, "webhook_avatar_url") or get_embed_visual(cfg, "webhook_avatar_url")
        else:
            username = None
            avatar_url = None

        if channel_id:
            no_destination_message = str(BotStrings.LOG_GAME_SCHEDULE_CHANNEL_UNAVAILABLE).format(channel_id=channel_id)
        else:
            no_destination_message = str(BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK_URL_CHANNEL_ID)

        # Авто-создание темы под событие в общем форуме, если темы ещё нет.
        auto_create = bool(item.get("auto_create_thread", send_cfg.get("auto_create_thread", True)))
        if auto_create and not send_cfg.get("thread_id") and channel_id and self.bot.is_ready():
            created = await self._create_forum_topic_and_send(
                channel_id,
                item=item,
                name=event_title or str(item.get("name") or item.get("id") or "event"),
                content=content if content else None,
                embed=embed,
                files=files,
                webhook_url=webhook_url,
                send_cfg=send_cfg,
                username=username,
                avatar_url=avatar_url,
            )
            if created:
                return created

        from modules_utils.discord.notification_dispatcher import dispatch_webhook_or_channel
        success = await dispatch_webhook_or_channel(
            self.bot,
            webhook_url=webhook_url,
            channel_id=channel_id,
            cfg=send_cfg,
            config_file=None if per_item_destination or per_item_webhook else self.config_manager.config_file,
            content=content if content else None,
            embed=embed,
            files=files,
            username=username,
            avatar_url=avatar_url,
            context="game_schedule",
            log_success_webhook=lambda: send_to_any_log(
                "success", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK.format(event_title=event_title), emoji=LogEmojis.SUCCESS),
            log_success_channel=lambda channel: send_to_any_log(
                "success", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_96A0.format(event_title=event_title, channel_name=channel.name), emoji=LogEmojis.SUCCESS),
            log_fallback_warning=lambda: send_to_any_log(
                "warning", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK_5014.format(event_title=event_title), emoji=LogEmojis.WARNING),
            log_fallback_disabled=lambda: send_to_any_log(
                "error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK_ENABLE_WEBHOOK_FALLBACK_B.format(event_title=event_title), emoji=LogEmojis.ERROR),
            log_webhook_error=lambda e: send_to_any_log(
                "error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK_348B.format(e=e), emoji=LogEmojis.ERROR),
            log_channel_error=lambda e: send_to_any_log(
                "error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_0ECC.format(channel_id=channel_id, e=e), emoji=LogEmojis.ERROR),
            log_no_destination=lambda: send_to_any_log(
                "warning", no_destination_message, emoji=LogEmojis.WARNING),
        )

        if per_item_destination or per_item_webhook:
            webhook_changed = False
            updated_url = send_cfg.get("webhook_url")
            updated_id = send_cfg.get("webhook_id")
            if updated_url and item.get("webhook_url") != updated_url:
                item["webhook_url"] = updated_url
                webhook_changed = True
            if updated_id and str(item.get("webhook_id") or "") != str(updated_id):
                item["webhook_id"] = str(updated_id)
                webhook_changed = True
            if webhook_changed:
                await self.config_manager.save_module_config_async()

        return success

    async def _create_forum_topic_and_send(
        self,
        channel_id: Any,
        *,
        item: Dict[str, Any],
        name: str,
        content: Optional[str],
        embed: discord.Embed,
        files: Optional[List[Any]],
        webhook_url: Optional[str],
        send_cfg: Dict[str, Any],
        username: Optional[str],
        avatar_url: Optional[str],
    ) -> bool:
        """Создаёт тему в общем `discord.ForumChannel` (один раз) и постит уведомление внутри.

        Без дубля: начальное сообщение темы — само уведомление. Полученный
        `thread_id` сохраняется обратно в правило (item) через save_module_config_async.
        Теги форума (`applied_tags` / `forum_tag_ids`, id или имя) назначаются, если заданы.
        Возвращает True, если тема создана (уведомление уже внутри); после успешного
        `create_thread` НЕ откатываемся на отдельную отправку, чтобы не получить дубль.
        """
        thread_created = False
        try:
            from modules_utils.discord.discord_utils import resolve_discord_channel, refresh_discord_files

            manager = getattr(getattr(self.bot, "app", None), "discord_bot", None) or getattr(self.bot, "discord_bot", None)
            client = getattr(manager, "bot", None) or manager or self.bot

            channel = await resolve_discord_channel(client, channel_id)
            if not isinstance(channel, discord.ForumChannel):
                return False

            topic_name = (str(name).strip() or str(item.get("id") or "event")).strip()[:100] or "event"

            kwargs: Dict[str, Any] = {
                "name": topic_name,
                "content": content or None,
                "embed": embed,
                "reason": str(BotStrings.SCHEDULE_FORUM_TOPIC_REASON),
            }
            applied_tags = self._collect_applied_tags(channel, item, send_cfg)
            if applied_tags:
                kwargs["applied_tags"] = applied_tags
            prepared = list(files or [])
            try:
                from modules_utils.discord.discord_utils import collect_embed_media_files, prepare_embed_local_files
                prepared += await collect_embed_media_files(embed, context="game_schedule")
                prepared += prepare_embed_local_files(embed)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/game_schedule/notifier.py:_create_forum_topic_and_send:media")
            if prepared:
                kwargs["files"] = refresh_discord_files(prepared)

            created = await channel.create_thread(**kwargs)
            thread_created = True
            thread = getattr(created, "thread", created) or created
            sent_msg = getattr(created, "message", None)
            thread_id = getattr(thread, "id", None)

            # сохраняем тему в конфиге события, чтобы не создавать повторно (best-effort)
            if thread_id is not None:
                prev_thread_marker = object()
                prev_thread = item.get("thread_id", prev_thread_marker)
                prev_channel_marker = object()
                prev_channel = item.get("channel_id", prev_channel_marker)
                item["thread_id"] = thread_id
                item.setdefault("channel_id", channel.id)
                saved = False
                try:
                    saved = bool(await self.config_manager.save_module_config_async())
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/gaming/game_schedule/notifier.py:_create_forum_topic_and_send:save")
                if not saved:
                    # Тема создана, уведомление отправлено; JSON не обновился.
                    # In-memory thread_id оставляем, чтобы не создавать повторную тему в этом процессе.
                    safe_create_task(send_to_any_log(
                        "warning",
                        f"game_schedule: тема форума создана (thread_id={thread_id}), но сохранение JSON не удалось; "
                        f"предыдущие значения thread_id={None if prev_thread is prev_thread_marker else prev_thread}, "
                        f"channel_id={None if prev_channel is prev_channel_marker else prev_channel}",
                        emoji=LogEmojis.WARNING,
                    ))

            # auto-publish, если модуль умеет
            try:
                from modules_utils.discord.notification_dispatcher import _auto_publish, _get_discord_manager
                if sent_msg is not None:
                    await _auto_publish(_get_discord_manager(self.bot), sent_msg, thread, send_cfg)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/game_schedule/notifier.py:_create_forum_topic_and_send:auto_publish")

            safe_create_task(send_to_any_log(
                "success",
                f"game_schedule: создана тема форума '{topic_name}' (thread_id={thread_id}) в #{channel.id}",
                emoji=LogEmojis.SUCCESS,
            ))
            return True
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/gaming/game_schedule/notifier.py:_create_forum_topic_and_send")
            # Если тема+уведомление уже созданы — не дублируем через fallback.
            return bool(thread_created)

    @staticmethod
    def _collect_applied_tags(channel: Any, item: Dict[str, Any], send_cfg: Dict[str, Any]) -> List[Any]:
        """Подбирает `applied_tags` (list[discord.ForumTag]) по id/имени из конфига."""
        raw = (
            item.get("applied_tags")
            or item.get("forum_tag_ids")
            or send_cfg.get("applied_tags")
            or send_cfg.get("forum_tag_ids")
            or []
        )
        if isinstance(raw, (str, int)):
            raw = [raw]
        if not isinstance(raw, (list, tuple, set)):
            return []
        available = list(getattr(channel, "available_tags", None) or [])
        if not available:
            return []
        wanted_ids = {str(x).strip() for x in raw if str(x).strip()}
        wanted_names = {str(x).strip().lower() for x in raw if str(x).strip()}
        selected = []
        for tag in available:
            tag_id = str(getattr(tag, "id", "") or "").strip()
            tag_name = str(getattr(tag, "name", "") or "").strip().lower()
            if tag_id in wanted_ids or tag_name in wanted_names or (tag_name in wanted_ids):
                selected.append(tag)
        return selected

    async def send_week_schedule(self, delay_seconds: float = 3.0) -> Tuple[int, int, List[str]]:
        """
        Отправляет все активные (enabled=True) события расписания подряд,
        с задержкой между отправками во избежание рейтлимита вебхука.
        Возвращает (успешно_отправлено, всего_активных, список_названий_с_ошибкой).
        """
        cfg = self.config_manager.config
        schedule = cfg.get("schedule", [])
        enabled_items = [item for item in schedule if item.get("enabled", True)]

        sent_count = 0
        failed_titles: List[str] = []

        for idx, item in enumerate(enabled_items):
            success = await self.send_event_notification(item)
            if success:
                sent_count += 1
            else:
                failed_titles.append(ScheduleEmbedBuilder.format_event_title(cfg, item))

            if idx < len(enabled_items) - 1:
                await asyncio.sleep(delay_seconds)

        return sent_count, len(enabled_items), failed_titles
