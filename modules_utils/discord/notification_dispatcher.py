# modules_utils/discord/notification_dispatcher.py
"""Единая механика отправки уведомлений gaming-модулей: Webhook → канал/тема.

Этот сценарий раньше был скопирован в 4 notifier'а (game_schedule, secret_vendors,
twitch_drops, div2_wendors_week) с расхождениями — одно из них дало P1-баг потери
событий (return False при исключении вебхука вместо фоллбэка). Теперь механика одна:

  1. Webhook-путь: send_webhook_safely → auto_publish → on_sent (специфика модуля).
  2. sent_msg пуст: fallback_enabled? → warning + продолжить : error + False.
  3. Исключение вебхука: fallback_enabled? → error + продолжить : error + False.
  4. Канальный фоллбэк: get/fetch channel → media files → send → auto_publish → on_sent.
  5. Нет channel_id/канала → лог + False.

Лог-сообщения у модулей свои — передаются колбэками (уже отформатированные строки
или корутины). Специфика после отправки — через on_sent(sent_msg, channel).
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, List, Optional

import discord

from settings.config import Config
from modules_utils.core.suppressed_log import log_suppressed_exception


def _get_discord_manager(bot: Any) -> Optional[Any]:
    return getattr(getattr(bot, "app", None), "discord_bot", None) or getattr(bot, "discord_bot", None)


def _get_discord_client(bot: Any) -> Any:
    manager = _get_discord_manager(bot)
    return getattr(manager, "bot", None) or manager or bot


async def _maybe_call(cb: Any) -> None:
    """Колбэк лога: фабрика корутины, готовая корутина или None."""
    if cb is None:
        return
    if hasattr(cb, "__await__"):
        # Уже созданная корутина/future: её нельзя вызывать как функцию.
        await cb
        return
    result = cb() if callable(cb) else cb
    if result is not None and hasattr(result, "__await__"):
        await result


async def _resolve_channel(client: Any, channel_id: Any) -> Optional[Any]:
    """Получает канал через Discord-клиент (а не через app-обёртку)."""
    from modules_utils.discord.discord_utils import resolve_discord_channel

    return await resolve_discord_channel(client, channel_id)


async def _find_existing_forum_thread(forum: Any, name: str) -> Optional[Any]:
    """Find an already-created forum topic by name, without creating anything.

    Searches active threads first, then recently archived public/private threads.
    Conservative matching: exact name or trimmed/casefold equality.
    """
    wanted = (name or "").strip().casefold()
    if not wanted:
        return None

    def _matches(thread: Any) -> bool:
        thread_name = str(getattr(thread, "name", "") or "").strip().casefold()
        return thread_name == wanted

    for thread in list(getattr(forum, "threads", None) or []):
        if _matches(thread):
            return thread

    fetch_archived = getattr(forum, "fetch_archived_threads", None)
    if callable(fetch_archived):
        try:
            async for thread in fetch_archived(limit=100):
                if _matches(thread):
                    return thread
        except Exception as _exc:
            log_suppressed_exception(_exc, "notification_dispatcher:find_existing_forum_thread")
    return None


async def _resolve_destination(client: Any, channel_id: Any, thread_id: Any) -> Optional[Any]:
    destination = await _resolve_channel(client, channel_id)
    if not thread_id or destination is None:
        return destination

    thread = await _resolve_channel(client, thread_id)
    if not isinstance(thread, discord.Thread):
        return None
    if isinstance(destination, discord.Thread):
        expected_parent_id = getattr(destination, "parent_id", None)
    else:
        expected_parent_id = getattr(destination, "id", None)
    thread_parent_id = getattr(thread, "parent_id", None)
    if str(thread_parent_id) != str(expected_parent_id):
        return None
    return thread


async def _auto_publish(client: Any, message: Any, channel: Optional[Any], cfg: Any) -> None:
    """Вызывает auto-publish, предпочитая публичный API клиента."""
    if not client or not message:
        return
    handler = None
    for name in ("auto_publish", "handle_auto_publish", "_handle_auto_publish"):
        candidate = getattr(client, name, None)
        if callable(candidate):
            handler = candidate
            break
    if handler is None:
        return
    try:
        result = handler(message, channel, cfg)
        if result is not None and hasattr(result, "__await__"):
            await result
    except Exception as _exc:
        log_suppressed_exception(_exc, "notification_dispatcher:auto_publish")


async def dispatch_webhook_or_channel(
    bot: Any,
    *,
    webhook_url: Optional[str],
    channel_id: Optional[Any],
    cfg: Any,
    config_file: Optional[str],
    content: Optional[str],
    embed: discord.Embed,
    files: Optional[List[Any]],
    username: Optional[str],
    avatar_url: Optional[str],
    context: str,
    log_success_webhook: Callable[[], Any],
    log_success_channel: Callable[[discord.abc.Messageable], Any],
    log_fallback_warning: Callable[[], Any],
    log_fallback_disabled: Callable[[], Any],
    log_webhook_error: Callable[[Exception], Any],
    log_channel_error: Callable[[Exception], Any],
    log_no_destination: Callable[[], Any],
    on_sent: Optional[Callable[[Any, Any], Awaitable[None]]] = None,
    refresh_files_on_fallback: bool = False,
    on_webhook_url_updated: Optional[Callable[[str], None]] = None,
) -> bool:
    """Отправляет уведомление через вебхук с фоллбэком на канал. Возвращает успех."""
    from modules_utils.discord.discord_utils import refresh_discord_files

    discord_manager = _get_discord_manager(bot)
    discord_client = _get_discord_client(bot)
    send_cfg = cfg
    configured_channel_id = (cfg.get("discord_channel_id") or cfg.get("channel_id")) if isinstance(cfg, dict) else None
    if channel_id and str(configured_channel_id) != str(channel_id):
        send_cfg = dict(cfg) if isinstance(cfg, dict) else {}
        send_cfg["discord_channel_id"] = channel_id
        send_cfg["channel_id"] = channel_id
        send_cfg["thread_id"] = None

    configured_thread_id = send_cfg.get("thread_id") if isinstance(send_cfg, dict) else None
    target_channel = None
    if channel_id:
        try:
            target_channel = await _resolve_destination(discord_client, channel_id, configured_thread_id)
        except (TypeError, ValueError):
            target_channel = None
        except Exception as _exc:
            log_suppressed_exception(_exc, f"notification_dispatcher:{context}:resolve_channel")

    webhook_kwargs = {}
    if isinstance(target_channel, discord.Thread):
        webhook_kwargs["thread"] = discord.Object(id=target_channel.id)

    # 1. Webhook-путь
    webhook_failed = False
    if webhook_url:
        try:
            from modules_utils.discord.webhook_manager import WebhookManager
            sent_msg, updated_url = await WebhookManager.send_webhook_safely(
                bot=discord_client,
                webhook_url=webhook_url,
                config=send_cfg,
                config_file=config_file,
                content=content,
                embed=embed,
                files=files,
                username=username,
                avatar_url=avatar_url,
                **webhook_kwargs,
            )
            if updated_url and on_webhook_url_updated:
                on_webhook_url_updated(updated_url)

            if sent_msg:
                if discord_manager:
                    await _auto_publish(discord_manager, sent_msg, target_channel, send_cfg)

                await _maybe_call(log_success_webhook)
                if on_sent:
                    try:
                        await on_sent(sent_msg, None)
                    except Exception as _exc:
                        # Доставка уже подтверждена: ошибка post-send состояния не
                        # должна запускать fallback и отправлять дубль.
                        log_suppressed_exception(_exc, f"notification_dispatcher:{context}:on_sent")
                return True

            # 2. sent_msg пуст
            fallback_enabled = getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)
            if fallback_enabled:
                webhook_failed = True
                if refresh_files_on_fallback:
                    files = refresh_discord_files(files)
            else:
                await _maybe_call(log_fallback_disabled)
                return False
        except Exception as e:
            # 3. Исключение вебхука: при включённом фоллбэке НЕ выходим — иначе
            # уведомление теряется навсегда (источник P1-бага game_schedule)
            fallback_enabled = getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)
            if fallback_enabled:
                webhook_failed = True
                await _maybe_call(log_webhook_error(e))
                if refresh_files_on_fallback:
                    files = refresh_discord_files(files)
            else:
                await _maybe_call(log_fallback_disabled)
                return False

    # 4. Канальный фоллбэк
    if not channel_id:
        await _maybe_call(log_no_destination)
        return False

    channel = target_channel
    if channel is None:
        try:
            channel = await _resolve_destination(discord_client, channel_id, configured_thread_id)
        except (TypeError, ValueError):
            channel = None
        except Exception as _exc:
            log_suppressed_exception(_exc, f"notification_dispatcher:{context}:resolve_channel")
            channel = None

    if not channel:
        await _maybe_call(log_no_destination)
        return False

    if webhook_failed:
        await _maybe_call(log_fallback_warning)

    try:
        from modules_utils.discord.discord_utils import collect_embed_media_files
        media_files = await collect_embed_media_files(embed, context=context)
        all_files = (files or []) + media_files
        channel_files = refresh_discord_files(all_files)

        if isinstance(channel, discord.ForumChannel):
            # Discord forums are containers; messages must go to an existing topic
            # (`discord.Thread`) or a newly created one. Reuse an already-created
            # topic by name when no explicit `thread_id` was configured.
            send_cfg_local = cfg if isinstance(cfg, dict) else {}
            topic_name = str(
                send_cfg_local.get("forum_topic_name")
                or send_cfg_local.get("thread_name")
                or send_cfg_local.get("topic_name")
                or send_cfg_local.get("name")
                or send_cfg_local.get("title")
                or send_cfg_local.get("id")
                or context
                or "notification"
            ).strip()[:100]
            existing_thread = await _find_existing_forum_thread(channel, topic_name)
            if existing_thread is None:
                await _maybe_call(log_channel_error(RuntimeError(
                    "ForumChannel has no send(); set thread_id/channel_id to an existing topic "
                    f"or enable auto_create_thread; no existing forum topic named {topic_name!r}"
                )))
                return False
            channel = existing_thread

        sent_msg = await channel.send(
            content=content if content else None,
            embed=embed,
            files=channel_files or discord.utils.MISSING,
        )
        if sent_msg:
            if discord_manager:
                await _auto_publish(discord_manager, sent_msg, channel, cfg)

            await _maybe_call(log_success_channel(channel))
            if on_sent:
                try:
                    await on_sent(sent_msg, channel)
                except Exception as _exc:
                    log_suppressed_exception(_exc, f"notification_dispatcher:{context}:on_sent")
        return bool(sent_msg)
    except Exception as e:
        await _maybe_call(log_channel_error(e))
        return False
