# clients/discord_client.py
import asyncio
import time
import discord
from discord.ext import commands
from typing import Dict, Any, Optional, List, Union
from log_system.logger_helper import send_to_any_log
from constants.emojis import Emojis, LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_utils import mark_message_as_published, is_message_already_published
from modules_utils.core.suppressed_log import log_suppressed_exception


class _PendingSendsView:
    """Совместимый с asyncio.Queue.qsize() вид на счётчик активных отправок.

    stats_manager читает discord_bot._message_queue.qsize(); настоящая очередь
    здесь не нужна (параллелизм уже ограничивает _send_sem), поэтому раньше
    в неё клали None просто как счётчик. Теперь qsize() читает явный счётчик.
    """

    def __init__(self, owner: "DiscordBotManager"):
        self._owner = owner

    def qsize(self) -> int:
        return self._owner._pending_sends


class DiscordBotManager:
    """Менеджер для взаимодействия с Discord API и отправки сообщений."""

    def __init__(self, bot: commands.Bot, group_mappings: Optional[Dict[str, int]] = None):
        self.bot = bot
        self.group_mappings = group_mappings if group_mappings is not None else {}
        # Явный счётчик вместо queue.put(None); _message_queue оставлен как
        # совместимый view для stats_manager, который читает qsize().
        self._pending_sends = 0
        self._message_queue = _PendingSendsView(self)
        self._send_sem = asyncio.Semaphore(max(1, int(getattr(Config, "DISCORD_SEND_CONCURRENCY", 3) or 3)))
        self._last_send = 0.0

    @classmethod
    async def _bg_post_publish_actions(
        cls,
        target_msg: Any,
        target_channel: Optional[Any],
        msg_id: Any,
        config: Optional[Dict[str, Any]],
        ch_display: str
    ):
        """Фоновая обработка реакций и логов после успешной автопубликации."""
        settings = config if isinstance(config, dict) else {}
        # 1. Добавление реакции (эмоции) с защитой от Rate Limit
        if settings.get("add_reaction", True):
            reaction_emoji = settings.get("reaction_emoji") or Emojis.AUTO_PUBLISH_REACTION
            try:
                if hasattr(target_msg, "add_reaction"):
                    try:
                        await target_msg.add_reaction(reaction_emoji)
                    except (discord.RateLimited, discord.HTTPException) as err:
                        if getattr(err, "status", None) == 429:
                            retry_after = min(max(float(getattr(err, "retry_after", 1.0)), 0.5), 3.0)
                            await asyncio.sleep(retry_after)
                            try:
                                await target_msg.add_reaction(reaction_emoji)
                            except Exception as _exc:
                                log_suppressed_exception(_exc, "clients/discord_client.py:_bg_post_publish_actions")
                elif target_channel and hasattr(target_channel, "get_partial_message") and msg_id:
                    partial = target_channel.get_partial_message(int(msg_id))
                    try:
                        await partial.add_reaction(reaction_emoji)
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "clients/discord_client.py:_bg_post_publish_actions")
            except Exception as _exc:
                log_suppressed_exception(_exc, "clients/discord_client.py:_bg_post_publish_actions")

        # 2. Лог в консоль и файл
        await send_to_any_log(
            "success",
            BotStrings.LOG_DISCORD_MSG_PUBLISHED.format(message_id=msg_id or ''),
            emoji=LogEmojis.AUTO_PUBLISH,
            targets=["console", "file"]
        )

        # 3. Лог в канал Discord согласно настройкам источника
        if settings.get("discord_log", True):
            try:
                from log_system.discord_logger import DiscordLogger
                guild_id = ""
                if target_channel and hasattr(target_channel, "guild") and target_channel.guild:
                    guild_id = str(target_channel.guild.id)
                ch_id_str = str(getattr(target_channel, "id", ""))
                msg_link = f"https://discord.com/channels/{guild_id}/{ch_id_str}/{msg_id}" if (guild_id and ch_id_str and msg_id) else None
                link_repr = f"[`{msg_id}`]({msg_link})" if msg_link else f"`{msg_id}`"

                wh_name = (config.get("webhook_username") or config.get("name")) if config else None
                author_suffix = f" (**{wh_name}**)" if wh_name else ""
                log_discord_msg = BotStrings.LOG_AUTOPUB_DISCORD_CHANNEL.format(
                    emoji="📢",
                    channel=ch_display,
                    author_suffix=author_suffix,
                    link=link_repr,
                )
                await DiscordLogger.send_to_channel(content=log_discord_msg)
            except Exception as ex:
                await send_to_any_log("warning", BotStrings.LOG_DISCORD_DISCORD_974B.format(ex=ex), targets=["console", "file"])

    async def _handle_auto_publish(self, message: Any, channel: Optional[Any], config: Optional[Dict[str, Any]] = None):
        """Автоматическая публикация (crosspost) сообщения в новостных каналах (Announcement / News channels)."""
        if not message:
            return

        if not isinstance(config, dict) or not config.get("auto_publish", False):
            return

        target_channel = channel or getattr(message, "channel", None)
        msg_id = getattr(message, "id", None)
        ch_display = f"<#{target_channel.id}>" if hasattr(target_channel, "id") else (f"#{getattr(target_channel, 'name', '')}" if target_channel else str(BotStrings.CHANNEL_FALLBACK_NAME))

        if msg_id and await is_message_already_published(msg_id):
            return

        # Если канал не является Announcement/News каналом, Discord API не поддерживает crosspost/publish (вызовет 50024)
        if target_channel:
            is_news_type = getattr(target_channel, "type", None) == discord.ChannelType.news
            is_news_func = getattr(target_channel, "is_news", None)
            is_news = is_news_type or (callable(is_news_func) and is_news_func())
            # Если канал точно известен и не news, то публикация не применима
            if not is_news and hasattr(target_channel, "type") and target_channel.type != discord.ChannelType.news:
                return

        published = False
        msg_obj = None

        try:
            # 1. Если у нас есть объект канала бота, пытаемся опубликовать через fetch_message
            if target_channel and hasattr(target_channel, "fetch_message") and msg_id:
                try:
                    msg_obj = await target_channel.fetch_message(int(msg_id))
                    if msg_obj and hasattr(msg_obj, "publish") and callable(msg_obj.publish):
                        await msg_obj.publish()
                        published = True
                except discord.HTTPException as http_err:
                    if getattr(http_err, "code", None) in (40033, 40060, 50024, 10008, 50068):
                        # 40033 / 40060: Already published/crossposted, 50024: Not a news channel, 50068: Invalid message type
                        published = (getattr(http_err, "code", None) in (40033, 40060))
                    elif getattr(http_err, "status", None) == 403 or getattr(http_err, "code", None) == 50013:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_CROSSPOST_MANAGE_MESSAGES_CB74.format(msg_id=msg_id, ch_display=ch_display),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        return
                    elif getattr(http_err, "status", None) == 429:
                        # Rate limit на crosspost
                        retry_after = min(max(float(getattr(http_err, "retry_after", 1.5)), 0.5), 5.0)
                        await asyncio.sleep(retry_after)
                        try:
                            if msg_obj and hasattr(msg_obj, "publish"):
                                await msg_obj.publish()
                                published = True
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "clients/discord_client.py:_handle_auto_publish")
                    else:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_CROSSPOST_HTTP.format(msg_id=msg_id, ch_display=ch_display, http_err_status=http_err.status, http_err_code=http_err.code, http_err_text=http_err.text),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        return
                except Exception as e:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_DISCORD_MSG_A057.format(msg_id=msg_id, ch_display=ch_display, e=e),
                        emoji=LogEmojis.ERROR,
                        targets=["console", "file", "discord"]
                    )
                    return

            # 2. Прямой вызов publish на объекте сообщения если еще не опубликовано
            if not published and hasattr(message, "publish") and callable(message.publish):
                try:
                    await message.publish()
                    published = True
                    msg_obj = message
                except discord.HTTPException as http_err:
                    if getattr(http_err, "code", None) in (40033, 40060, 50024, 10008, 50068):
                        published = (getattr(http_err, "code", None) in (40033, 40060))
                    elif getattr(http_err, "status", None) == 403 or getattr(http_err, "code", None) == 50013:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_CROSSPOST_MANAGE_MESSAGES_CB742.format(msg_id=msg_id, ch_display=ch_display),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        return
                    elif getattr(http_err, "status", None) == 429:
                        retry_after = min(max(float(getattr(http_err, "retry_after", 1.5)), 0.5), 5.0)
                        await asyncio.sleep(retry_after)
                        try:
                            await message.publish()
                            published = True
                            msg_obj = message
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "clients/discord_client.py:_handle_auto_publish")
                    else:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_CROSSPOST_HTTP_7CDE.format(msg_id=msg_id, ch_display=ch_display, http_err_status=http_err.status, http_err_code=http_err.code, http_err_text=http_err.text),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        return
                # except discord.Forbidden удалён: Forbidden — подкласс HTTPException,
                # ветка была недостижима; 403 обрабатывается выше (status==403 / 50013).
                except Exception as e:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_DISCORD_MSG_A0572.format(msg_id=msg_id, ch_display=ch_display, e=e),
                        emoji=LogEmojis.ERROR,
                        targets=["console", "file", "discord"]
                    )
                    return

            if published:
                if msg_id:
                    await mark_message_as_published(msg_id)
                # Асинхронно в фоне запускаем установку реакции и лог в канал Discord, не блокируя вызывающий поток
                safe_create_task(
                    self._bg_post_publish_actions(
                        target_msg=msg_obj or message,
                        target_channel=target_channel,
                        msg_id=msg_id,
                        config=config,
                        ch_display=ch_display
                    )
                )

        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_DISCORD_MSG_0C20.format(msg_id=msg_id, ch_display=ch_display, e=e),
                emoji=LogEmojis.ERROR,
                targets=["console", "file", "discord"]
            )

    async def send_message_async(
        self,
        screen_name: Optional[str] = None,
        message_data: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
        override_channel_id: Optional[Union[int, str]] = None,
        config: Optional[Dict[str, Any]] = None,
        return_message: bool = False,
        **kwargs
    ) -> Union[bool, Optional[discord.Message], List[Any]]:
        self._pending_sends += 1
        try:
            async with self._send_sem:
                throttle = float(getattr(Config, "DISCORD_SEND_THROTTLE_SEC", 0.5) or 0)
                if throttle > 0 and self._last_send:
                    wait = throttle - (time.monotonic() - self._last_send)
                    if wait > 0:
                        await asyncio.sleep(wait)
                try:
                    return await self._send_message_async_body(
                        screen_name=screen_name,
                        message_data=message_data,
                        override_channel_id=override_channel_id,
                        config=config,
                        return_message=return_message,
                        **kwargs
                    )
                finally:
                    self._last_send = time.monotonic()
        finally:
            self._pending_sends -= 1

    async def _send_message_async_body(
        self,
        screen_name: Optional[str] = None,
        message_data: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
        override_channel_id: Optional[Union[int, str]] = None,
        config: Optional[Dict[str, Any]] = None,
        return_message: bool = False,
        **kwargs
    ) -> Union[bool, Optional[discord.Message], List[Any]]:
        """
        Асинхронно отправляет форматированное сообщение (или список сообщений) в Discord.
        Поддерживает отправку через обычные каналы, треды и Webhook.
        При return_message=True возвращает объект отправленного сообщения (или список).
        """
        # Поддержка прямых параметров через kwargs (например, channel_id, content, embed, embeds, file, files, view)
        if not message_data and ("content" in kwargs or "embed" in kwargs or "embeds" in kwargs):
            message_data = [{
                "content": kwargs.get("content"),
                "embed": kwargs.get("embed"),
                "embeds": kwargs.get("embeds"),
                "file": kwargs.get("file"),
                "files": kwargs.get("files"),
                "view": kwargs.get("view")
            }]
            if not override_channel_id and "channel_id" in kwargs:
                override_channel_id = kwargs.get("channel_id")

        if not message_data:
            return [] if return_message and isinstance(message_data, list) else (None if return_message else False)

        config = config or {}
        channel_id = override_channel_id or kwargs.get("channel_id") or config.get("discord_channel_id")
        if not channel_id and screen_name:
            channel_id = self.group_mappings.get(screen_name)

        if channel_id and (
            str(channel_id) != str(config.get("discord_channel_id"))
            or not config.get("discord_channel_id")
        ):
            config = dict(config)
            config["discord_channel_id"] = channel_id
            config["thread_id"] = None

        from modules_utils.discord.discord_utils import resolve_discord_channel

        target_channel = None
        if channel_id:
            try:
                target_channel = await resolve_discord_channel(self.bot, channel_id)
            except (TypeError, ValueError):
                target_channel = None
            except Exception as _exc:
                log_suppressed_exception(_exc, "clients/discord_client.py:_send_message_async_body:resolve_channel")

        # Явно заданный thread должен быть разрешён до любого webhook/fallback.
        # Иначе при ошибке fetch сообщение ушло бы в parent-канал.
        configured_thread_id = config.get("thread_id")
        if configured_thread_id:
            try:
                thread_id_int = int(configured_thread_id)
                if target_channel is None:
                    raise ValueError(str(BotStrings.ERR_DISCORD_PARENT_NOT_RESOLVED))
                if isinstance(target_channel, discord.Thread) and target_channel.id == thread_id_int:
                    resolved_thread = target_channel
                else:
                    parent = target_channel.parent if isinstance(target_channel, discord.Thread) else target_channel
                    resolved_thread = target_channel.get_thread(thread_id_int)
                    if not resolved_thread:
                        resolved_thread = await self.bot.fetch_channel(thread_id_int)
                    expected_parent_id = getattr(parent, "parent_id", None) or getattr(parent, "id", None)
                    if (
                        not isinstance(resolved_thread, discord.Thread)
                        or str(getattr(resolved_thread, "parent_id", None)) != str(expected_parent_id)
                    ):
                        raise ValueError(str(BotStrings.ERR_DISCORD_THREAD_WRONG_PARENT))
                target_channel = resolved_thread
            except (TypeError, ValueError) as th_err:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_DISCORD_THREAD_FETCH_FAILED.format(thread_id=configured_thread_id, error=th_err),
                    emoji=LogEmojis.WARNING,
                )
                return [] if return_message and isinstance(message_data, list) else (None if return_message else False)
            except Exception as th_err:
                log_suppressed_exception(th_err, "clients/discord_client.py:_send_message_async_body:resolve_thread")
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_DISCORD_THREAD_FETCH_FAILED.format(thread_id=configured_thread_id, error=th_err),
                    emoji=LogEmojis.WARNING,
                )
                return [] if return_message and isinstance(message_data, list) else (None if return_message else False)

        # Проверяем webhook_url в конфигурации подписки
        webhook_url = config.get("webhook_url") or config.get("webhook")
        if not webhook_url and channel_id and self.bot.is_ready():
            try:
                from modules_utils.discord.webhook_manager import WebhookManager
                webhook_url = await WebhookManager.ensure_config_webhook(self.bot, config)
            except Exception as _exc:
                log_suppressed_exception(_exc, "clients/discord_client.py:_send_message_async_body")

        messages_list = message_data if isinstance(message_data, list) else [message_data]
        all_success = True
        sent_messages = []

        from modules_utils.discord.discord_utils import refresh_discord_files

        for item in messages_list:
            if not isinstance(item, dict):
                continue

            content = item.get("content")
            embeds = item.get("embeds")
            embed = item.get("embed")
            files = item.get("files")
            file = item.get("file")
            view = item.get("view")

            if embed and not embeds:
                embeds = [embed]
            if file and not files:
                files = [file]

            # Автоматическая санитизация URL и подготовка локальных файлов/вложений из Embed
            from modules_utils.discord.discord_utils import prepare_embed_local_files, collect_embed_media_files
            if embeds:
                extra_files = []
                media_ctx = config.get("name") or config.get("platform_id") or screen_name or "embed"
                media_files = await collect_embed_media_files(embeds, context=media_ctx)
                if media_files:
                    extra_files.extend(media_files)
                for emb in embeds:
                    if isinstance(emb, discord.Embed):
                        emb_files = prepare_embed_local_files(emb)
                        if emb_files:
                            extra_files.extend(emb_files)
                if extra_files:
                    files = (files or []) + extra_files

            # 1. Отправка через Webhook
            if webhook_url:
                try:
                    from modules_utils.discord.webhook_manager import WebhookManager
                    thread_id = target_channel.id if isinstance(target_channel, discord.Thread) else config.get("thread_id")
                    thread_obj = discord.Object(id=int(thread_id)) if thread_id else discord.utils.MISSING

                    from modules_utils.discord.discord_utils import get_embed_visual
                    raw_username = (
                        get_embed_visual(config, "webhook_username")
                        or config.get("name")
                        or config.get("platform_id")
                    )
                    if raw_username and len(str(raw_username)) > 80:
                        raw_username = str(raw_username)[:80]

                    raw_avatar = (
                        get_embed_visual(config, "webhook_avatar_url")
                        or get_embed_visual(config, "author_icon_url")
                        or config.get("avatar_url")
                    )
                    sent_msg, updated_url = await WebhookManager.send_webhook_safely(
                        bot=self.bot,
                        webhook_url=webhook_url,
                        config=config,
                        content=content,
                        embeds=embeds or discord.utils.MISSING,
                        files=files or discord.utils.MISSING,
                        view=view or discord.utils.MISSING,
                        username=raw_username or discord.utils.MISSING,
                        avatar_url=raw_avatar or discord.utils.MISSING,
                        thread=thread_obj
                    )
                    if updated_url:
                        webhook_url = updated_url

                    if sent_msg:
                        sent_messages.append(sent_msg)
                        await self._handle_auto_publish(sent_msg, target_channel, config)
                        continue
                    else:
                        ch_display = f"<#{channel_id}>" if channel_id else str(BotStrings.VALUE_NOT_SET)
                        src_display = screen_name or config.get("name") or config.get("platform_id") or str(BotStrings.VALUE_UNKNOWN)
                        fallback_enabled = getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)
                        if fallback_enabled:
                            await send_to_any_log(
                                "warning",
                                BotStrings.LOG_DISCORD_WEBHOOK.format(src_display=src_display, ch_display=ch_display),
                                emoji=LogEmojis.WARNING,
                                targets=["console", "file", "discord"]
                            )
                            files = refresh_discord_files(files)
                        else:
                            await send_to_any_log(
                                "error",
                                BotStrings.LOG_DISCORD_WEBHOOK_ENABLE_WEBHOOK_FALLBACK_BOT_FALSE.format(src_display=src_display, ch_display=ch_display),
                                emoji=LogEmojis.ERROR,
                                targets=["console", "file", "discord"]
                            )
                            all_success = False
                            continue
                except Exception as wh_err:
                    ch_display = f"<#{channel_id}>" if channel_id else str(BotStrings.VALUE_NOT_SET)
                    src_display = screen_name or config.get("name") or config.get("platform_id") or str(BotStrings.VALUE_UNKNOWN)
                    fallback_enabled = getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)
                    if fallback_enabled:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_WEBHOOK_A36D.format(src_display=src_display, ch_display=ch_display, wh_err=wh_err),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        files = refresh_discord_files(files)
                    else:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_WEBHOOK_ENABLE_WEBHOOK_FALLBACK_BOT_FALSE_0756.format(src_display=src_display, ch_display=ch_display, wh_err=wh_err),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file", "discord"]
                        )
                        all_success = False
                        continue

            # 2. Отправка через канал бота
            if not channel_id:
                await send_to_any_log("error", BotStrings.LOG_DISCORD_NO_CHANNEL_ID.format(screen_name=screen_name), emoji=LogEmojis.ERROR)
                all_success = False
                continue

            try:
                target_id = int(channel_id)
                channel = target_channel
                if channel is None:
                    from modules_utils.discord.discord_utils import resolve_discord_channel
                    channel = await resolve_discord_channel(self.bot, target_id)

                if not channel:
                    await send_to_any_log("error", BotStrings.LOG_DISCORD_CHANNEL_NOT_FOUND.format(channel_id=target_id), emoji=LogEmojis.ERROR)
                    all_success = False
                    continue

                thread_id = config.get("thread_id")
                target_dest = channel
                if thread_id and not isinstance(channel, discord.Thread):
                    try:
                        thread_obj = channel.get_thread(int(thread_id))
                        if not thread_obj:
                            thread_obj = await self.bot.fetch_channel(int(thread_id))
                        if not isinstance(thread_obj, discord.Thread):
                            raise ValueError(str(BotStrings.ERR_DISCORD_DESTINATION_NOT_THREAD))
                        target_dest = thread_obj
                    except Exception as th_err:
                        await send_to_any_log("warning", BotStrings.LOG_DISCORD_THREAD_FETCH_FAILED.format(thread_id=thread_id, error=th_err), emoji=LogEmojis.WARNING)
                        all_success = False
                        continue

                channel_files = refresh_discord_files(files)
                sent_msg = await target_dest.send(
                    content=content,
                    embeds=embeds,
                    files=channel_files,
                    view=view
                )
                if sent_msg:
                    sent_messages.append(sent_msg)
                    await self._handle_auto_publish(sent_msg, target_dest, config)

            except discord.Forbidden as f_err:
                await send_to_any_log("critical", BotStrings.LOG_DISCORD_SEND_FORBIDDEN.format(channel_id=channel_id, error=f_err), emoji=LogEmojis.CRITICAL)
                all_success = False
            except discord.HTTPException as h_err:
                await send_to_any_log("error", BotStrings.LOG_DISCORD_SEND_HTTP_ERROR.format(channel_id=channel_id, error=h_err), emoji=LogEmojis.ERROR)
                all_success = False
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_DISCORD_SEND_UNEXPECTED_ERROR.format(channel_id=channel_id, error=e), emoji=LogEmojis.ERROR)
                all_success = False

        if return_message:
            if isinstance(message_data, list):
                return sent_messages
            return sent_messages[0] if sent_messages else None

        return all_success

    async def edit_message_async(
        self,
        channel_id: Union[int, str],
        message_id: Union[int, str],
        notification_data: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
        screen_name: Optional[str] = None
    ) -> bool:
        """
        Редактирует уже существующее сообщение в Discord (In-place update).
        Поддерживает редактирование как через Webhook, так и напрямую через бота.
        """
        if not message_id or not channel_id:
            return False

        config = config or {}
        if str(config.get("discord_channel_id") or config.get("channel_id")) != str(channel_id):
            config = dict(config)
            config["discord_channel_id"] = channel_id
            config["channel_id"] = channel_id
            config["thread_id"] = None
        content = notification_data.get("content")
        embed = notification_data.get("embed")
        embeds = notification_data.get("embeds")
        if not embeds and embed:
            embeds = [embed]
        view = notification_data.get("view")

        webhook_url = config.get("webhook_url") or config.get("webhook")
        if not webhook_url and channel_id and self.bot.is_ready():
            try:
                from modules_utils.discord.webhook_manager import WebhookManager
                webhook_url = await WebhookManager.ensure_config_webhook(self.bot, config)
            except Exception as _exc:
                log_suppressed_exception(_exc, "clients/discord_client.py:edit_message_async")

        if webhook_url:
            from modules_utils.discord.webhook_manager import WebhookManager
            success = await WebhookManager.edit_webhook_message_safely(
                bot=self.bot,
                webhook_url=webhook_url,
                message_id=int(message_id),
                config=config,
                content=content,
                embeds=embeds,
                view=view
            )
            if success:
                return True
            # Резервный переход на бота при ошибке вебхука
            if not getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True):
                return False

        # Прямое редактирование через Bot API
        try:
            target_id = int(channel_id)
            from modules_utils.discord.discord_utils import resolve_discord_channel
            channel = await resolve_discord_channel(self.bot, target_id)

            if not channel:
                return False

            target_dest = channel
            thread_id = config.get("thread_id")
            if thread_id:
                try:
                    thread_id_int = int(thread_id)
                    if isinstance(channel, discord.Thread) and channel.id == thread_id_int:
                        resolved_thread = channel
                    else:
                        parent = channel.parent if isinstance(channel, discord.Thread) else channel
                        resolved_thread = channel.get_thread(thread_id_int)
                        if not resolved_thread:
                            resolved_thread = await self.bot.fetch_channel(thread_id_int)
                        expected_parent_id = getattr(parent, "parent_id", None) or getattr(parent, "id", None)
                        if (
                            not isinstance(resolved_thread, discord.Thread)
                            or str(getattr(resolved_thread, "parent_id", None)) != str(expected_parent_id)
                        ):
                            raise ValueError(str(BotStrings.ERR_DISCORD_THREAD_WRONG_PARENT))
                    target_dest = resolved_thread
                except Exception as exc:
                    log_suppressed_exception(exc, "clients/discord_client.py:edit_message_async")
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_DISCORD_THREAD_FETCH_FAILED.format(thread_id=thread_id, error=exc),
                        emoji=LogEmojis.WARNING,
                    )
                    return False

            msg = await target_dest.fetch_message(int(message_id))
            if not msg:
                return False

            await msg.edit(
                content=content,
                embeds=embeds or [],
                view=view
            )
            return True
        except discord.NotFound:
            return False
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_DISCORD_DISCORD.format(message_id=message_id, channel_id=channel_id, e=e), emoji=LogEmojis.ERROR)
            return False
