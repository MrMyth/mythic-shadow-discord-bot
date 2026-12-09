# modules/discord_features/management/channel_notify/dispatcher.py
from __future__ import annotations
import asyncio
from typing import Any, Dict, List, Optional

import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules.discord_features.management.channel_notify.embeds import format_notification_text
from modules_utils.core.suppressed_log import log_suppressed_exception


class ChannelNotifyDispatcher:
    """
    Отвечает за непосредственную отправку уведомлений в канал Discord (reply или send),
    автоматическое удаление сообщений (delete_after) и аудит/логирование.
    """

    def __init__(self, cog: Any):
        self.cog = cog

    async def auto_delete_message(self, msg: discord.Message, delay: int):
        """Фоновое удаление сообщения с задержкой."""
        try:
            await asyncio.sleep(delay)
            await msg.delete()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/management/channel_notify/dispatcher.py:auto_delete_message")

    async def dispatch_notification(
        self,
        chain: Dict[str, Any],
        trigger_message: discord.Message,
        trigger_reason: str,
        batch_message_ids: Optional[List[int]] = None,
    ) -> Optional[discord.Message]:
        """Отправляет уведомление и фиксирует dedup только после успеха."""
        if not self.cog.is_running or not self.cog.module_config.get("enabled", True):
            return None

        chain_id = str(chain.get("id", "default"))
        final_text = format_notification_text(chain, trigger_message)
        if not final_text:
            return None

        import time

        # Сериализация повторов и новых событий устраняет гонку «проверили
        # dedup -> отправили дважды». Повторная проверка выполняется уже в lock.
        async with self.cog.get_chain_dispatch_lock(chain_id):
            if not await self.cog.should_process_chain_message(chain_id, trigger_message.id):
                return None

            try:
                cooldown = max(0, int(chain.get("cooldown_seconds", 0)))
            except (TypeError, ValueError):
                cooldown = 0
            last_trigger = self.cog._last_trigger_times.get(chain_id, 0.0)
            if cooldown > 0 and time.time() - last_trigger < cooldown:
                return None

            reply_to_msg = chain.get("reply_to_message", True)
            delete_after = chain.get("delete_after_seconds")
            allowed_mentions = discord.AllowedMentions(roles=True, users=True, everyone=True)
            sent_msg = None
            try:
                if reply_to_msg:
                    try:
                        sent_msg = await trigger_message.reply(
                            content=final_text,
                            mention_author=False,
                            allowed_mentions=allowed_mentions,
                        )
                    except Exception:
                        sent_msg = None
                    if not sent_msg:
                        sent_msg = await trigger_message.channel.send(
                            content=final_text,
                            allowed_mentions=allowed_mentions,
                        )
                else:
                    sent_msg = await trigger_message.channel.send(
                        content=final_text,
                        allowed_mentions=allowed_mentions,
                    )
            except Exception as send_err:
                safe_create_task(send_to_any_log(
                    "error",
                    BotStrings.LOG_CHANNEL_NOTIFY_CHANNELNOTIFY_D4FC.format(
                        v0=getattr(trigger_message.channel, "name", trigger_message.channel.id),
                        send_err=send_err,
                    ),
                    emoji=LogEmojis.ERROR,
                ))
                return None

            if not sent_msg:
                return None

            # Ниже — только post-send действия. Их ошибки не превращают уже
            # доставленное уведомление в неуспешное и не запускают дубликат.
            self.cog._last_trigger_times[chain_id] = time.time()
            self.cog.notifications_sent_count += 1
            try:
                await self.cog.should_track_sent_notification(sent_msg.id)
            except Exception as exc:
                log_suppressed_exception(
                    exc,
                    "modules/discord_features/management/channel_notify/dispatcher.py:track_sent",
                )

            message_ids = batch_message_ids or [trigger_message.id]
            for msg_id in dict.fromkeys(message_ids):
                try:
                    await self.cog.mark_chain_message_delivered(chain_id, msg_id)
                except Exception as exc:
                    log_suppressed_exception(
                        exc,
                        "modules/discord_features/management/channel_notify/dispatcher.py:mark_delivered",
                    )

            try:
                delete_after_sec = int(delete_after) if delete_after else 0
            except (TypeError, ValueError):
                delete_after_sec = 0
            if delete_after_sec > 0:
                safe_create_task(self.auto_delete_message(sent_msg, delete_after_sec))

            if self.cog.module_config.get("discord_log", True):
                chain_name = chain.get("name", chain_id)
                channel_mention = f"<#{trigger_message.channel.id}>"
                safe_create_task(send_to_any_log(
                    "success",
                    BotStrings.LOG_CHANNEL_NOTIFY_CHANNELNOTIFY_EC23.format(
                        chain_name=chain_name,
                        channel_mention=channel_mention,
                        trigger_reason=trigger_reason,
                    ),
                    emoji=LogEmojis.CHANNEL_NOTIFY,
                ))
            return sent_msg
