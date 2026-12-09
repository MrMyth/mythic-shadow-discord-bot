# modules/discord_features/management/auto_publish/publisher.py
from __future__ import annotations
import asyncio
import time
from collections import defaultdict
from typing import Dict, Any, List, Optional

import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import Emojis, LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_utils import is_message_already_published, mark_message_as_published
from modules.discord_features.management.auto_publish.database import AutoPublishDatabase
from modules_utils.core.suppressed_log import log_suppressed_exception


class MessagePublisher:
    """
    Выполняет проверку прав, валидацию условий, rate-limiting и безопасную публикацию
    (crosspost) сообщений Discord с логированием и установкой реакций.
    """

    def __init__(self, bot: discord.Client, db: AutoPublishDatabase):
        self.bot = bot
        self.db = db
        # channel_id -> list of timestamps
        self._publish_timestamps: Dict[int, List[float]] = defaultdict(list)
        self._processing_message_ids: set[int] = set()
        # Доставленные публикации, чьи DB/cache-записи ещё не подтверждены.
        # Pending никогда не вызывает повторный message.publish().
        self._pending_records: Dict[int, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        # Защищает последовательность DB insert -> cache increment: два
        # одновременных события не должны дважды посчитать одну публикацию.
        self._record_lock = asyncio.Lock()

    async def reserve_message(self, message_id: int) -> bool:
        async with self._lock:
            if message_id in self._processing_message_ids:
                return False
            self._processing_message_ids.add(message_id)
            return True

    async def release_message(self, message_id: int) -> None:
        async with self._lock:
            self._processing_message_ids.discard(message_id)

    def is_channel_eligible(self, channel: discord.abc.GuildChannel, module_config: Dict[str, Any]) -> bool:
        """Проверяет, подлежит ли канал автопубликации по текущим правилам."""
        if not hasattr(channel, "id"):
            return False

        ignored_channels = module_config.get("ignored_channel_ids", [])
        if channel.id in ignored_channels:
            return False

        mode = module_config.get("mode", "all_news_channels")
        whitelisted_channels = module_config.get("channel_ids", [])

        news_channel = getattr(channel, "parent", None) if isinstance(channel, discord.Thread) else channel
        is_news_type = getattr(news_channel, "type", None) == discord.ChannelType.news
        is_news_func = getattr(news_channel, "is_news", None)
        is_news = is_news_type or (callable(is_news_func) and is_news_func())
        if not is_news:
            return False

        # Если канал явно в белом списке — разрешено
        if channel.id in whitelisted_channels:
            return True

        if mode == "whitelisted_channels":
            return False

        return True

    @staticmethod
    def _max_published_per_hour(module_config: Dict[str, Any]) -> int:
        raw_max = module_config.get("max_published_per_channel_per_hour", 10)
        try:
            max_allowed = int(raw_max)
        except (TypeError, ValueError):
            max_allowed = 10
        if max_allowed <= 0:
            max_allowed = 10
        return max_allowed

    def check_rate_limit(self, channel_id: int, module_config: Dict[str, Any]) -> bool:
        """
        Проверяет ограничение на количество публикаций в канале за последний час.
        Возвращает True если лимит НЕ превышен.
        """
        now = time.time()
        one_hour_ago = now - 3600
        self._publish_timestamps[channel_id] = [
            ts for ts in self._publish_timestamps[channel_id] if ts > one_hour_ago
        ]

        max_allowed = self._max_published_per_hour(module_config)
        if len(self._publish_timestamps[channel_id]) >= max_allowed:
            return False

        return True

    def try_reserve_slot(self, channel_id: int, module_config: Dict[str, Any]) -> Optional[float]:
        """Атомарно проверяет лимит и резервирует слот прямо перед публикацией.

        should_publish() проверяет лимит ДО задержки delay_seconds, поэтому без
        этого вызова пачка сообщений проходит проверку одновременно, а затем все
        публикуются после сна — лимит превышается и Discord отвечает 429.
        """
        now = time.time()
        one_hour_ago = now - 3600
        timestamps = self._publish_timestamps[channel_id]
        timestamps[:] = [ts for ts in timestamps if ts > one_hour_ago]
        if len(timestamps) >= self._max_published_per_hour(module_config):
            return None
        timestamps.append(now)
        return now

    def _release_slot(self, channel_id: int, reserved: Optional[float]) -> None:
        """Откатывает бронь, если публикация не удалась."""
        if reserved is None:
            return
        timestamps = self._publish_timestamps.get(channel_id)
        if timestamps and reserved in timestamps:
            timestamps.remove(reserved)

    async def should_publish(self, message: discord.Message, module_config: Dict[str, Any]) -> bool:
        """Проверяет все условия фильтрации сообщения перед публикацией."""
        # 1. Быстрые проверки
        if not module_config.get("enabled", True):
            return False

        if not message.guild or not message.channel:
            return False

        # 2. Не публикуем сообщения, отправленные самим этим ботом напрямую
        if self.bot.user and message.author.id == self.bot.user.id:
            return False

        # 3. Проверка: уже опубликовано ли сообщение или находится в процессе обработки?
        if await is_message_already_published(message.id):
            return False

        if await self.db.has_published_message(message.id):
            await mark_message_as_published(message.id)
            return False

        if getattr(getattr(message, "flags", None), "crossposted", False):
            await mark_message_as_published(message.id)
            return False

        msg_type = getattr(message, "type", None)
        allowed_types = {discord.MessageType.default}
        reply_type = getattr(discord.MessageType, "reply", None)
        if reply_type is not None:
            allowed_types.add(reply_type)
        if msg_type is not None and msg_type not in allowed_types:
            return False
        if callable(getattr(message, "is_system", None)) and message.is_system():
            return False

        # 4. Проверка канала
        if not self.is_channel_eligible(message.channel, module_config):
            return False

        # 5. Проверка типа автора
        if message.webhook_id:
            if not module_config.get("publish_webhook_messages", True):
                return False
        elif message.author.bot:
            if not module_config.get("publish_bot_messages", False):
                return False
        else:
            if not module_config.get("publish_user_messages", True):
                return False

        # 6. Проверка на префиксы команд
        content = (message.content or "").strip()
        prefixes = module_config.get("ignore_command_prefixes", ["!", "/", ".", "$", "%", "?"])
        if content and prefixes and not message.attachments and not message.embeds:
            for p in prefixes:
                if content.startswith(p):
                    return False

        # 7. Проверка лимитов на канал
        if not self.check_rate_limit(message.channel.id, module_config):
            await send_to_any_log(
                "warning",
                BotStrings.LOG_AUTOPUB_AUTOPUBLISH_CHANNEL_EXCEEDED_RATE_LIMIT_HR.format(v0=message.channel.name, v1=self._max_published_per_hour(module_config)),
                emoji=LogEmojis.WARNING
            )
            return False

        return True

    def _queue_record(
        self, message: discord.Message, module_config: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        record = self._pending_records.get(message.id)
        if record is None:
            record = {"message": message, "module_config": {}, "db_recorded": False}
            self._pending_records[message.id] = record
        if module_config is not None:
            record["module_config"] = module_config
        return record

    async def _record_success(
        self,
        message: discord.Message,
        module_config: Dict[str, Any],
        cache: Dict[str, Any],
        save_cache_coro,
    ) -> bool:
        """Сохраняет уже доставленную публикацию; False оставляет её в pending."""
        async with self._record_lock:
            return await self._record_success_locked(
                message, module_config, cache, save_cache_coro
            )

    async def _record_success_locked(
        self,
        message: discord.Message,
        module_config: Dict[str, Any],
        cache: Dict[str, Any],
        save_cache_coro,
    ) -> bool:
        record = self._queue_record(message, module_config)
        if not record["db_recorded"]:
            try:
                inserted = await self.db.record_published_message(
                    message_id=message.id,
                    channel_id=message.channel.id,
                    author_id=message.author.id if message.author else None,
                    author_name=str(message.author) if message.author else None,
                    is_webhook=bool(message.webhook_id),
                )
            except Exception as exc:
                log_suppressed_exception(exc, "auto_publish:publisher:record_published_message")
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_AUTOPUB_DB_RECORD_PENDING.format(message_id=message.id),
                    emoji=LogEmojis.ERROR,
                )
                return False
            if not inserted:
                self._pending_records.pop(message.id, None)
                return True
            record["db_recorded"] = True

        async with self._lock:
            previous_total = cache.get("total_published_count", 0)
            ch_id_str = str(message.channel.id)
            previous_stats = dict(cache.get("channel_stats", {}))
            cache["total_published_count"] = previous_total + 1
            cache["channel_stats"] = {
                **previous_stats,
                ch_id_str: previous_stats.get(ch_id_str, 0) + 1,
            }
            try:
                result = await save_cache_coro()
            except Exception as exc:
                log_suppressed_exception(exc, "auto_publish:publisher:save_cache")
                result = False
            if result is False:
                cache["total_published_count"] = previous_total
                cache["channel_stats"] = previous_stats
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_AUTOPUB_CACHE_STATS_PENDING.format(message_id=message.id),
                    emoji=LogEmojis.WARNING,
                )
                return False

        self._pending_records.pop(message.id, None)
        safe_create_task(self.post_publish_actions(message, module_config))
        return True

    async def flush_pending_records(
        self,
        cache: Dict[str, Any],
        save_cache_coro,
    ) -> int:
        """Ретраит только состояние доставленных публикаций, без crosspost."""
        for message_id, record in list(self._pending_records.items()):
            await self._record_success(
                record["message"], record["module_config"], cache, save_cache_coro
            )
        return len(self._pending_records)

    async def publish_message_safely(
        self,
        message: discord.Message,
        module_config: Dict[str, Any],
        cache: Dict[str, Any],
        save_cache_coro
    ):
        """Безопасная публикация сообщения с обработкой всех кодов ошибок Discord."""
        reserved: Optional[float] = None
        published = False
        try:
            if message.id in self._pending_records:
                # Повторное событие для уже доставленного ID только ретраит
                # запись состояния и никогда не публикует сообщение заново.
                await self.flush_pending_records(cache, save_cache_coro)
                return
            await self.flush_pending_records(cache, save_cache_coro)
            if await is_message_already_published(message.id):
                return

            if await self.db.has_published_message(message.id):
                await mark_message_as_published(message.id)
                return

            if getattr(getattr(message, "flags", None), "crossposted", False):
                await mark_message_as_published(message.id)
                return

            if hasattr(message, "publish") and callable(message.publish):
                # Повторная проверка и бронь слота прямо перед запросом:
                # should_publish() проверяла лимит до задержки delay_seconds.
                reserved = self.try_reserve_slot(message.channel.id, module_config)
                if reserved is None:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_AUTOPUB_AUTOPUBLISH_CHANNEL_EXCEEDED_RATE_LIMIT_HR.format(
                            v0=getattr(message.channel, "name", message.channel.id),
                            v1=self._max_published_per_hour(module_config),
                        ),
                        emoji=LogEmojis.WARNING
                    )
                    return
                await message.publish()
                published = True
                self._queue_record(message)
                await mark_message_as_published(message.id)
                if not await self._record_success(message, module_config, cache, save_cache_coro):
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_AUTOPUB_RECORDING_DEFERRED.format(message_id=message.id),
                        emoji=LogEmojis.WARNING,
                    )

        except discord.Forbidden:
            # Forbidden — подкласс HTTPException, поэтому эта ветка должна стоять
            # раньше, иначе она недостижима.
            ch_name = getattr(message.channel, 'name', message.channel.id)
            ch_id = getattr(message.channel, 'id', str(BotStrings.VALUE_UNKNOWN))
            await send_to_any_log(
                "error",
                BotStrings.LOG_AUTOPUB_AUTOPUBLISH_FORBIDDEN_MANAGE_MESSAGES.format(ch_name=ch_name, ch_id=ch_id),
                emoji=LogEmojis.ERROR,
                targets=["console", "file", "discord"]
            )
        except discord.HTTPException as e:
            if getattr(e, "code", None) in (40033, 40060):
                await mark_message_as_published(message.id)
                return
            if getattr(e, "code", None) in (50024, 10008, 50068):
                return
            ch_name = getattr(message.channel, 'name', message.channel.id)
            ch_id = getattr(message.channel, 'id', str(BotStrings.VALUE_UNKNOWN))
            if getattr(e, "status", None) == 403 or getattr(e, "code", None) == 50013:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_AUTOPUB_AUTOPUBLISH_MANAGE_MESSAGES.format(ch_name=ch_name, ch_id=ch_id),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file", "discord"]
                )
            elif getattr(e, "status", None) == 429:
                retry_after = min(max(float(getattr(e, "retry_after", 1.5)), 0.5), 5.0)
                await asyncio.sleep(retry_after)
                try:
                    if hasattr(message, "publish") and callable(message.publish):
                        await message.publish()
                        published = True
                        self._queue_record(message)
                        await mark_message_as_published(message.id)
                        if not await self._record_success(message, module_config, cache, save_cache_coro):
                            await send_to_any_log(
                                "warning",
                                BotStrings.LOG_AUTOPUB_RECORDING_DEFERRED.format(message_id=message.id),
                                emoji=LogEmojis.WARNING,
                            )
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/management/auto_publish/publisher.py:publish_message_safely")
            else:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_AUTOPUB_AUTOPUBLISH_DISCORD_API_HTTP.format(ch_name=ch_name, ch_id=ch_id, e_status=e.status, e_code=e.code, e_text=e.text),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file", "discord"]
                )
        except Exception as e:
            ch_name = getattr(message.channel, 'name', message.channel.id)
            ch_id = getattr(message.channel, 'id', str(BotStrings.VALUE_UNKNOWN))
            await send_to_any_log(
                "error",
                BotStrings.LOG_AUTOPUB_AUTOPUBLISH_CC17.format(ch_name=ch_name, ch_id=ch_id, e=e),
                emoji=LogEmojis.ERROR,
                targets=["console", "file", "discord"]
            )
        finally:
            # Если публикация не состоялась — возвращаем слот, иначе следующий
            # запрос был бы ошибочно отклонён лимитом.
            if not published:
                self._release_slot(message.channel.id, reserved)

    async def post_publish_actions(self, message: discord.Message, module_config: Dict[str, Any]):
        """Фоновое добавление реакции и лога после успешного crosspost в модуле AutoPublish."""
        try:
            # 1. Реакция на сообщение с защитой от 429 RateLimit
            should_react = module_config.get("add_reaction", True)
            if should_react:
                reaction_emoji = module_config.get("reaction_emoji", Emojis.AUTO_PUBLISH_REACTION)
                try:
                    await message.add_reaction(reaction_emoji)
                except (discord.RateLimited, discord.HTTPException) as err:
                    if getattr(err, "status", None) == 429:
                        retry_after = min(max(float(getattr(err, "retry_after", 1.0)), 0.5), 3.0)
                        await asyncio.sleep(retry_after)
                        try:
                            await message.add_reaction(reaction_emoji)
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/management/auto_publish/publisher.py:post_publish_actions")
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/management/auto_publish/publisher.py:post_publish_actions")

            author_name = str(message.author)
            ch_name = getattr(message.channel, "name", str(message.channel.id))
            ch_display = f"<#{message.channel.id}>"
            msg_preview = (message.clean_content[:50] + "...") if message.clean_content else str(BotStrings.AUTOPUB_ATTACHMENT_PREVIEW)

            # 2. Логирование в консоль и файл
            if module_config.get("log_publications", True):
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_AUTOPUB_AUTOPUBLISH_CABE.format(author_name=author_name, ch_name=ch_name, msg_preview=msg_preview),
                    emoji=LogEmojis.AUTO_PUBLISH,
                    targets=["console", "file"]
                )

            # 3. Логирование в Discord канал логов
            should_discord_log = module_config.get("discord_log", True)
            if should_discord_log:
                try:
                    from log_system.discord_logger import DiscordLogger
                    guild_id = str(message.guild.id) if message.guild else ""
                    msg_link = f"https://discord.com/channels/{guild_id}/{message.channel.id}/{message.id}" if guild_id else None
                    link_repr = f"[`{message.id}`]({msg_link})" if msg_link else f"`{message.id}`"
                    author_disp = f"**{author_name}**" if message.webhook_id else f"{message.author.mention}"
                    log_content = BotStrings.LOG_AUTOPUB_DISCORD_CHANNEL.format(
                        emoji="📢",
                        channel=ch_display,
                        author_suffix=f": {author_disp}",
                        link=link_repr,
                    )
                    await DiscordLogger.send_to_channel(content=log_content)
                except Exception as ex:
                    await send_to_any_log("warning", BotStrings.LOG_AUTOPUB_AUTOPUBLISH_DISCORD.format(ex=ex), targets=["console", "file"])
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/management/auto_publish/publisher.py:post_publish_actions")
