# modules_utils/system/heartbeat_manager.py
import asyncio
import os
import time
import psutil
from datetime import datetime, timedelta
from typing import Optional, List

from settings.config import Config
from constants.emojis import LogEmojis, StartupEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from log_system.discord_logger import DiscordLogger
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.time_utils import format_uptime


class HeartbeatManager:
    _task: Optional[asyncio.Task] = None
    _bot = None
    _message_id: Optional[str] = None

    @classmethod
    def start(cls, bot_instance):
        """Запуск единого сервиса сердцебиения и мониторинга."""
        if cls._task and not cls._task.done():
            cls._task.cancel()

        cls._bot = bot_instance
        cls._message_id = None
        cls._task = safe_create_task(cls._loop())
        pid = os.getpid()
        safe_create_task(send_to_any_log(
            "info",
            BotStrings.LOG_HEARTBEAT_MSG.format(pid=pid),
            emoji=LogEmojis.INFO,
            targets=["console", "file"]
        ))

    @classmethod
    def stop(cls):
        """Остановка сервиса сердцебиения."""
        if cls._task and not cls._task.done():
            cls._task.cancel()
        cls._task = None
        cls._bot = None
        cls._message_id = None

    @staticmethod
    def _format_last_edit() -> str:
        try:
            import pytz
            from constants.locale_mappings import MONTHS_RU, MONTHS_EN
            tz_str = getattr(Config, "TIMEZONE_REGION", "Europe/Moscow") or "Europe/Moscow"
            now = datetime.now(pytz.timezone(tz_str))
            locale = (getattr(Config, "LOCALE", "ru") or "ru").lower()
            months = MONTHS_EN if locale.startswith("en") else MONTHS_RU
            month_name = months[now.month - 1] if 0 <= now.month - 1 < len(months) else str(now.month)
            return f"{now.day} {month_name} {now.year} {now.strftime('%H:%M')}"
        except Exception:
            return datetime.now().strftime("%d.%m.%Y %H:%M")

    @classmethod
    def _build_embed(cls, pid: int, uptime_str: str, active_modules: int, total_modules: int, queue_size: int, memory_str: str, stopped_tasks: List[str]):
        import discord
        from modules_utils.core.color_utils import parse_color_to_int

        color = parse_color_to_int(Config.EMBED_COLOR, 0x4568DC)
        if stopped_tasks:
            color = 0xED4245

        title = str(BotStrings.HEARTBEAT_DISCORD_TITLE.format(emoji=StartupEmojis.SYSTEM, pid=pid)).replace("**", "")
        embed = discord.Embed(title=title, color=color)
        embed.add_field(name=str(BotStrings.HEARTBEAT_EMBED_FIELD_UPTIME), value=f"`{uptime_str}`", inline=True)
        embed.add_field(name=str(BotStrings.HEARTBEAT_EMBED_FIELD_MODULES), value=f"`{active_modules}/{total_modules}`", inline=True)
        embed.add_field(name=str(BotStrings.HEARTBEAT_EMBED_FIELD_QUEUE), value=f"`{queue_size}`", inline=True)
        embed.add_field(name=str(BotStrings.HEARTBEAT_EMBED_FIELD_MEMORY), value=f"`{memory_str} MB`", inline=True)
        if stopped_tasks:
            embed.add_field(
                name=str(BotStrings.HEARTBEAT_EMBED_FIELD_STOPPED),
                value=f"`{', '.join(stopped_tasks)}`",
                inline=False,
            )
        embed.add_field(
            name="\u200b",
            value=BotStrings.HEARTBEAT_EMBED_LAST_EDIT.format(datetime=cls._format_last_edit()),
            inline=False,
        )
        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        from settings.data_files import Files
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=True,
        )
        return embed

    @classmethod
    async def _publish_discord(cls, content_discord: str, embed) -> None:
        if getattr(Config, "ENABLE_HEARTBEAT_EDIT", False):
            if cls._message_id:
                edited = await DiscordLogger.edit_channel_message(
                    message_id=cls._message_id,
                    content="",
                    embeds=[embed],
                )
                if edited:
                    return
                cls._message_id = None
            sent_id = await DiscordLogger.send_to_channel(content="", embeds=[embed], return_id=True)
            if sent_id:
                cls._message_id = str(sent_id)
            return
        await DiscordLogger.send_to_channel(content=content_discord)

    @classmethod
    async def _loop(cls):
        interval = getattr(Config, "HEARTBEAT_INTERVAL", 900)
        if interval is None or interval <= 0:
            interval = 900
        loop = asyncio.get_running_loop()
        pid = os.getpid()

        next_heartbeat = loop.time() + interval

        while True:
            now = loop.time()
            sleep_time = max(0.0, next_heartbeat - now)
            await asyncio.sleep(sleep_time)
            next_heartbeat += interval

            try:
                def _get_memory_mb() -> float:
                    return psutil.Process(pid).memory_info().rss / 1024 / 1024

                try:
                    memory_info = await asyncio.to_thread(_get_memory_mb)
                except Exception:
                    memory_info = 0.0

                from modules_utils.system.stats_manager import stats_manager
                from modules_utils.system.task_scheduler import scheduler
                # get_stats читает 6+ JSON блокирующе — уводим с event loop
                stats = await asyncio.to_thread(stats_manager.get_stats)
                active_modules = stats.get("active_modules", 0)
                total_modules = stats.get("total_modules", 0)

                stopped_tasks = []
                # list(): словарь мутируется параллельно (add/remove_monitor)
                for name, t in list(scheduler.tasks.items()):
                    if t.done():
                        stopped_tasks.append(name)

                uptime_str = str(BotStrings.HEARTBEAT_UPTIME_UNKNOWN)
                if cls._bot and getattr(cls._bot, "start_time", None):
                    bot_st = cls._bot.start_time
                    if isinstance(bot_st, datetime):
                        now_dt = datetime.now(bot_st.tzinfo) if bot_st.tzinfo else datetime.now()
                        uptime = now_dt - bot_st
                    else:
                        uptime = timedelta(seconds=int(time.time() - float(bot_st)))
                    uptime_str = format_uptime(uptime)

                queue_size = 0
                if cls._bot:
                    mgr = getattr(cls._bot, "discord_bot", None)
                    q = getattr(mgr, "_message_queue", None) if mgr is not None else None
                    if q is not None and hasattr(q, "qsize"):
                        queue_size = q.qsize()

                memory_str = f"{memory_info:.1f}"
                diag_info = BotStrings.HEARTBEAT_DIAG.format(
                    uptime=uptime_str,
                    active=active_modules,
                    total=total_modules,
                    queue=queue_size,
                    memory=memory_str,
                    pid=pid,
                )
                if stopped_tasks:
                    diag_info += BotStrings.HEARTBEAT_DIAG_STOPPED.format(
                        emoji=LogEmojis.WARNING,
                        tasks=", ".join(stopped_tasks),
                    )

                use_embed = getattr(Config, "ENABLE_HEARTBEAT_EDIT", False)
                embed = None
                if use_embed:
                    # В embed-режиме текстовый content не используется — не тратим
                    # ресурсы на его сборку.
                    content_discord = ""
                    embed = cls._build_embed(
                        pid, uptime_str, active_modules, total_modules, queue_size, memory_str, stopped_tasks
                    )
                else:
                    content_discord = (
                        BotStrings.HEARTBEAT_DISCORD_TITLE.format(emoji=StartupEmojis.SYSTEM, pid=pid) + "\n"
                        + BotStrings.HEARTBEAT_DISCORD_UPTIME.format(emoji=StartupEmojis.BLUE_DIAMOND, uptime=uptime_str) + "\n"
                        + BotStrings.HEARTBEAT_DISCORD_MODULES.format(emoji=StartupEmojis.BLUE_DIAMOND, active=active_modules, total=total_modules) + "\n"
                        + BotStrings.HEARTBEAT_DISCORD_QUEUE.format(emoji=StartupEmojis.BLUE_DIAMOND, queue=queue_size) + "\n"
                        + BotStrings.HEARTBEAT_DISCORD_MEMORY.format(emoji=StartupEmojis.BLUE_DIAMOND, memory=memory_str)
                    )
                    if stopped_tasks:
                        content_discord += "\n" + BotStrings.HEARTBEAT_DISCORD_STOPPED.format(
                            emoji=StartupEmojis.WARNING,
                            tasks=", ".join(stopped_tasks),
                        )
                await cls._publish_discord(content_discord, embed)

                await send_to_any_log("info", BotStrings.LOG_HEARTBEAT_HEARTBEAT.format(diag_info=diag_info), emoji=LogEmojis.INFO, targets=["console", "file"])

                if stopped_tasks:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_HEARTBEAT_MSG_BE87.format(v0=', '.join(stopped_tasks), pid=pid),
                        emoji=LogEmojis.WARNING
                    )

            except Exception as e:
                try:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_HEARTBEAT_HEARTBEAT_2F7B.format(pid=pid, e=e),
                        emoji=LogEmojis.ERROR,
                        targets=["console", "file"]
                    )
                except Exception:
                    print(BotStrings.LOG_HEARTBEAT_HEARTBEAT_0FC8.format(e=e))
