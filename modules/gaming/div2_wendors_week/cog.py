# modules/gaming/div2_wendors_week/cog.py
from __future__ import annotations
import asyncio
import os
from typing import Any, Dict

from discord.ext import commands

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules.gaming.div2_wendors_week.config import VendorsWeekConfigManager
from modules.gaming.div2_wendors_week.parser import VendorsWeekParser
from modules.gaming.div2_wendors_week.notifier import VendorsWeekNotifier
from modules.gaming.div2_wendors_week.database import VendorsWeekDatabase
from modules_utils.core.suppressed_log import log_suppressed_exception


class Div2WendorsWeekModule(commands.Cog):
    """
    Мониторинг страницы The Division Weekly Vendor Reset.
    Шлёт уведомление только при смене Last updated:.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.running: bool = False
        self.task = None
        self.config_manager = VendorsWeekConfigManager(Files.DIV2_WENDORS_WEEK_CONFIG_FILE)
        self.db = VendorsWeekDatabase()
        self.parser = VendorsWeekParser()
        self.notifier = VendorsWeekNotifier(bot, self.config_manager)
        self.config_watcher = None
        self._pending_dates: Dict[str, Dict[str, Any]] = {}

    @property
    def module_config(self) -> dict:
        return self.config_manager.module_config

    def get_target_channel_id(self):
        return self.config_manager.get_target_channel_id()

    async def retry_pending_dates(self) -> None:
        """Повторяет только запись дат уже доставленных уведомлений."""
        for date_key, payload in list(self._pending_dates.items()):
            if await self.db.add_date(date_key=date_key, **payload):
                self._pending_dates.pop(date_key, None)
            else:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_DIV2_WW_DATE_PENDING.format(date_key=date_key),
                    emoji=LogEmojis.ERROR,
                )

    async def _save_delivered_date(self, date_key: str, url: str, current_date: str) -> None:
        self._pending_dates[date_key] = {
            "source_url": url,
            "update_date": current_date,
        }
        await self.retry_pending_dates()

    async def check_update(self):
        await self.retry_pending_dates()
        cfg = self.config_manager.module_config
        url = self.config_manager.get_page_url()
        if not url:
            return

        current_date = await self.parser.get_last_updated_date(url)
        if not current_date:
            return

        from modules_utils.core.text_filter import TextFilter
        name = cfg.get("name", url)
        if TextFilter.should_skip(current_date, cfg, context=f"Div2WendorsWeek:{name}"):
            return

        date_key = f"{url}_{current_date}"
        # Даже если retry_pending_dates() выше не смог записать доставленную
        # дату, она остаётся в pending и не должна отправиться повторно.
        if date_key in self._pending_dates:
            return
        known = await self.db.has_date(date_key)
        if known is None:
            return
        if known:
            return

        known_count = await self.db.count_dates()
        if known_count is None:
            return
        if known_count == 0:
            seeded = await self.db.add_date(date_key=date_key, source_url=url, update_date=current_date)
            if seeded:
                await send_to_any_log(
                    "success",
                    BotStrings.DIV2_WW_FIRST_RUN_SEEDED.format(date=current_date),
                    emoji=LogEmojis.SUCCESS,
                )
            return

        await send_to_any_log(
            "info",
            BotStrings.DIV2_WW_UPDATE_DETECTED.format(url=url, date=current_date),
            emoji=LogEmojis.INFO,
        )

        success = await self.notifier.send_notification(current_date, cfg)
        if success:
            await self._save_delivered_date(date_key, url, current_date)
            try:
                from modules_utils.system.stats_manager import stats_manager
                stats_manager.log_post("div2_wendors_week")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/div2_wendors_week/cog.py:check_update")

    async def run_monitor(self):
        await send_to_any_log("info", BotStrings.DIV2_WW_MONITOR_STARTED, emoji=LogEmojis.STARTUP)

        while self.running:
            try:
                await send_to_any_log(
                    "info",
                    BotStrings.DIV2_WW_MONITOR_CHECK_START,
                    emoji=LogEmojis.INFO,
                    targets=["console", "file"],
                )
                await self.check_update()
                interval = self.config_manager.get_check_interval()
                await asyncio.sleep(interval)
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.DIV2_WW_LOOP_ERROR.format(error=e),
                    emoji=LogEmojis.ERROR,
                )
                await asyncio.sleep(60)

    async def reload_config(self):
        await self.config_manager.reload_config_async()
        await send_to_any_log(
            "success",
            BotStrings.DIV2_WW_MONITOR_CONFIG_RELOADED,
            emoji=LogEmojis.SUCCESS,
        )

    async def start(self):
        if self.running:
            return
        self.running = True
        await self.db.init_db()
        await self.config_manager.reload_config_async()

        if self.bot and self.bot.is_ready():
            try:
                await self.config_manager.ensure_webhook(self.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/div2_wendors_week/cog.py:start")

        try:
            from modules_utils.system.config_watcher import ConfigWatcher
            self.config_watcher = ConfigWatcher()
            config_dir = os.path.dirname(self.config_manager.config_file)
            self.config_watcher.watch_directory(
                config_dir,
                self.reload_config,
                target_files=[os.path.basename(self.config_manager.config_file)],
            )
            self.config_watcher.start()
        except Exception as e:
            await send_to_any_log(
                "warning",
                BotStrings.DIV2_WW_CONFIG_WATCHER_ERROR.format(error=e),
                emoji=LogEmojis.WARNING,
            )

        from modules_utils.system.task_scheduler import scheduler
        await scheduler.add_monitor("Div2WendorsWeek", self.run_monitor(), restart_factory=self.run_monitor)
        self.task = scheduler.tasks.get("Div2WendorsWeek")

    async def stop(self):
        self.running = False
        await self.retry_pending_dates()
        from modules_utils.system.task_scheduler import scheduler
        await scheduler.remove_monitor("Div2WendorsWeek")
        self.task = None
        if self.config_watcher:
            try:
                self.config_watcher.stop()
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/div2_wendors_week/cog.py:stop")
        await send_to_any_log("info", BotStrings.DIV2_WW_MONITOR_STOPPED, emoji=LogEmojis.INFO)

    async def cog_unload(self):
        await self.stop()


async def setup(bot: commands.Bot):
    cog = Div2WendorsWeekModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, "app"):
        bot.app.div2_wendors_week_module = cog
