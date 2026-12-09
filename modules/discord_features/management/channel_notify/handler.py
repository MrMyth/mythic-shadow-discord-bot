# modules/discord_features/management/channel_notify/handler.py
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import discord

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.async_utils import safe_create_task


class ChannelNotifyHandler:
    """Фильтрует источники, подбирает цепочки и организует дебаунс сообщений."""

    def __init__(self, cog: Any):
        self.cog = cog

    async def handle_message(self, message: discord.Message) -> None:
        if not self.cog.is_running or not self.cog.module_config.get("enabled", True):
            return
        if not message.guild or not message.channel:
            return
        if self.cog.bot.user and message.author.id == self.cog.bot.user.id:
            return

        # Сначала дешёвый lookup канала. Для несвязанных каналов не выполняем
        # ни persistent dedup, ни классификацию источников.
        matching_chains = self.cog._channel_chains.get(message.channel.id, [])
        if not matching_chains:
            return

        if message.id in self.cog._sent_notification_ids:
            return
        if await self.cog._is_runtime_dedup_seen("channel_notify:sent", message.id):
            self.cog._mark_sent_notification_local(message.id)
            return

        is_bot = bool(message.author.bot)
        is_webhook = bool(message.webhook_id)
        is_crosspost = bool(
            getattr(getattr(message, "flags", None), "crossposted", False)
            or getattr(getattr(message, "flags", None), "is_crossposted", False)
            or getattr(message, "type", None) in (
                getattr(discord.MessageType, "news_sub_server", None),
                getattr(discord.MessageType, "channel_follow_add", None),
            )
        )
        is_user = not is_bot and not is_webhook and not is_crosspost

        eligible: List[Tuple[Dict[str, Any], str]] = []
        for chain in matching_chains:
            if not chain.get("enabled", True):
                continue
            reason = ""
            if is_crosspost and chain.get("trigger_on_news", True):
                reason = str(BotStrings.LOG_CHANNEL_NOTIFY_TRIGGER_NEWS)
            elif is_webhook and chain.get("trigger_on_webhook", True):
                reason = BotStrings.LOG_CHANNEL_NOTIFY_TRIGGER_WEBHOOK.format(name=message.author.name)
            elif is_bot and chain.get("trigger_on_bot", True):
                reason = BotStrings.LOG_CHANNEL_NOTIFY_TRIGGER_BOT.format(name=message.author.name)
            elif is_user and chain.get("trigger_on_user", False):
                reason = BotStrings.LOG_CHANNEL_NOTIFY_TRIGGER_USER.format(name=message.author.name)
            if reason:
                eligible.append((chain, reason))

        for chain, trigger_reason in eligible:
            chain_id = str(chain.get("id", "default"))
            # Состояние доставки проверяется отдельно для каждой цепочки и
            # пока не отмечается как успешная отправка.
            if not await self.cog.should_process_chain_message(chain_id, message.id):
                continue

            key = f"{chain_id}:{message.channel.id}"
            now = time.time()
            if key in self.cog._debounce_tasks:
                self.cog._debounce_messages[key] = message
                self.cog._debounce_message_ids.setdefault(key, []).append(message.id)
                self.cog._debounce_latest_times[key] = now
                continue

            try:
                cooldown = int(chain.get("cooldown_seconds", 0))
            except (TypeError, ValueError):
                cooldown = 0
            cooldown = max(0, cooldown)
            if cooldown > 0:
                last_time = self.cog._last_trigger_times.get(chain_id, 0.0)
                if now - last_time < cooldown:
                    continue

            try:
                debounce = float(chain.get("debounce_seconds", 0))
            except (TypeError, ValueError):
                debounce = 0.0
            debounce = max(0.0, debounce)
            if debounce > 0:
                self.cog._debounce_messages[key] = message
                self.cog._debounce_message_ids[key] = [message.id]
                self.cog._debounce_latest_times[key] = now
                self.cog._debounce_tasks[key] = safe_create_task(
                    self.debounce_worker(chain, message, trigger_reason)
                )
            else:
                sent = await self.cog.dispatcher.dispatch_notification(chain, message, trigger_reason)
                if not sent:
                    safe_create_task(self._retry_dispatch(chain, message, trigger_reason))

    async def _retry_dispatch(
        self,
        chain: Dict[str, Any],
        trigger_message: discord.Message,
        trigger_reason: str,
        batch_message_ids: Optional[List[int]] = None,
    ) -> None:
        """Ограниченные фоновые повторы; успешная отправка закрывает dedup-state."""
        for delay in (1, 2, 4):
            if not self.cog.is_running or not self.cog.module_config.get("enabled", True):
                return
            await asyncio.sleep(delay)
            if not self.cog.is_running:
                return
            sent = await self.cog.dispatcher.dispatch_notification(
                chain,
                trigger_message,
                trigger_reason,
                batch_message_ids=batch_message_ids,
            )
            if sent:
                return

    async def debounce_worker(
        self,
        chain: Dict[str, Any],
        initial_message: discord.Message,
        trigger_reason: str,
    ) -> None:
        """Собирает пакет и фиксирует все его ID только после успешной доставки."""
        chain_id = str(chain.get("id", "default"))
        key = f"{chain_id}:{initial_message.channel.id}"
        try:
            debounce = float(chain.get("debounce_seconds", 0))
        except (TypeError, ValueError):
            debounce = 0.0
        debounce = max(0.1, debounce)
        max_wait = max(debounce * 5, 60)
        start_time = time.time()
        batch_ids: List[int] = []
        target_msg = initial_message

        try:
            while self.cog.is_running:
                latest_time = self.cog._debounce_latest_times.get(key, start_time)
                now = time.time()
                remaining = (latest_time + debounce) - now
                if now - start_time >= max_wait or remaining <= 0:
                    break
                await asyncio.sleep(min(remaining, 1.0))

            if not self.cog.is_running or not self.cog.module_config.get("enabled", True):
                return

            target_msg = self.cog._debounce_messages.get(key, initial_message)
            batch_ids = list(dict.fromkeys(self.cog._debounce_message_ids.pop(key, [])))
            if not batch_ids:
                batch_ids = [initial_message.id]
            sent = await self.cog.dispatcher.dispatch_notification(
                chain,
                target_msg,
                trigger_reason,
                batch_message_ids=batch_ids,
            )
            if not sent:
                safe_create_task(
                    self._retry_dispatch(chain, target_msg, trigger_reason, batch_ids)
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_suppressed_exception(
                exc,
                f"modules/discord_features/management/channel_notify/handler.py:debounce_worker:{chain_id}",
            )
        finally:
            # Сообщения, пришедшие во время отправки, образуют следующий пакет.
            next_msg = self.cog._debounce_messages.pop(key, None)
            next_ids = self.cog._debounce_message_ids.pop(key, [])
            self.cog._debounce_latest_times.pop(key, None)
            self.cog._debounce_tasks.pop(key, None)
            if next_msg is not None and next_ids and self.cog.is_running:
                self.cog._debounce_messages[key] = next_msg
                self.cog._debounce_message_ids[key] = next_ids
                self.cog._debounce_latest_times[key] = time.time()
                self.cog._debounce_tasks[key] = safe_create_task(
                    self.debounce_worker(chain, next_msg, trigger_reason)
                )
