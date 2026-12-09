# modules/gaming/secret_vendors/scheduler.py
from __future__ import annotations
import asyncio
from typing import Any, Optional

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules.gaming.secret_vendors.rotation import get_vendor_schedule_info


class VendorsRunner:
    """
    Фоновый цикл проверки и планирования оповещений о смене статуса секретных торговцев.
    """

    def __init__(self, cog: Any):
        self.cog = cog
        self.is_running = False
        self.loop_task: Optional[asyncio.Task] = None

    async def start(self):
        """Запускает фоновую проверку расписания торговцев."""
        if self.is_running:
            return

        self.is_running = True
        if self.cog.bot and self.cog.bot.is_ready():
            await self.cog.config_manager.ensure_webhook(self.cog.bot)

        webhook_url = self.cog.config_manager.get_webhook_url()
        channel_id = self.cog.config_manager.get_target_channel_id()

        log_msg = str(BotStrings.SECRET_VENDORS_MODULE_STARTED)
        if webhook_url:
            log_msg += BotStrings.SECRET_VENDORS_DELIVERY_WEBHOOK.format(url="configured")
        elif channel_id:
            channel = self.cog.bot.get_channel(channel_id) if self.cog.bot else None
            ch_name = f"'{channel.name}'" if channel else str(channel_id)
            log_msg += BotStrings.SECRET_VENDORS_DELIVERY_CHANNEL.format(channel=ch_name)
        else:
            log_msg += str(BotStrings.SECRET_VENDORS_CHANNEL_NOT_SET)

        await send_to_any_log("info", log_msg, emoji=LogEmojis.STARTUP)
        from modules_utils.system.task_scheduler import scheduler
        await scheduler.add_monitor("SecretVendors", self._schedule_loop(), restart_factory=self._schedule_loop)
        self.loop_task = scheduler.tasks.get("SecretVendors")

    async def stop(self):
        """Останавливает модуль."""
        self.is_running = False
        from modules_utils.system.task_scheduler import scheduler
        await scheduler.remove_monitor("SecretVendors")
        self.loop_task = None
        await self.cog.notifier.retry_pending_states()
        await self.cog.config_manager.save_cache()
        await send_to_any_log("info", BotStrings.SECRET_VENDORS_MODULE_STOPPED, emoji=LogEmojis.INFO)

    async def _schedule_loop(self):
        """Фоновый цикл проверки наступления события открытия/закрытия торговцев."""
        await asyncio.sleep(5)
        await self.cog.db.init_db()
        db_state = await self.cog.db.get_state()
        if db_state:
            for k, v in db_state.items():
                if k not in self.cog.config_manager.cache:
                    self.cog.config_manager.cache[k] = v

        while self.is_running:
            try:
                await self.cog.notifier.retry_pending_states()
                info = get_vendor_schedule_info()
                last_event_key = info["last_event_key"]
                cached_event = self.cog.config_manager.cache.get("last_triggered_event")

                if cached_event is None:
                    await send_to_any_log(
                        "info",
                        BotStrings.LOG_SECRET_VENDORS_MSG_1A05.format(last_event_key=last_event_key),
                        emoji=LogEmojis.INFO
                    )
                    await self.cog.notifier.post_status_notification(info)
                elif cached_event != last_event_key:
                    await send_to_any_log(
                        "info",
                        BotStrings.LOG_SECRET_VENDORS_MSG_8C4A.format(cached_event=cached_event, last_event_key=last_event_key),
                        emoji=LogEmojis.INFO
                    )
                    await self.cog.notifier.post_status_notification(info)

            except asyncio.CancelledError:
                break
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_SECRET_VENDORS_MSG_DF97.format(e=e), emoji=LogEmojis.ERROR)

            for _ in range(15):
                if not self.is_running:
                    break
                await asyncio.sleep(1)
