# modules_utils/system/gateway_watchdog.py
import asyncio
import math
import time
from typing import Optional

from settings.config import Config
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.presence_manager import PresenceManager
from modules_utils.core.suppressed_log import log_suppressed_exception


class GatewayWatchdog:
    _task: Optional[asyncio.Task] = None
    _presence_task: Optional[asyncio.Task] = None
    _bot = None
    _disconnected_since: Optional[float] = None
    _last_reconnect_log: float = 0.0

    @classmethod
    def start(cls, bot_instance):
        cls._bot = bot_instance
        if cls._is_gateway_up():
            cls._disconnected_since = None
        if cls._task and not cls._task.done():
            cls._task.cancel()
        cls._task = None
        if not getattr(Config, "ENABLE_GATEWAY_WATCHDOG", True):
            return
        cls._task = safe_create_task(cls._loop())
        interval = cls._positive_int(Config.GATEWAY_WATCHDOG_CHECK_INTERVAL_SECONDS, 30)
        minutes = cls._positive_int(Config.GATEWAY_WATCHDOG_DOWN_MINUTES, 5)
        safe_create_task(send_to_any_log(
            "info",
            BotStrings.LOG_GATEWAY_WATCHDOG_STARTED.format(interval=interval, minutes=minutes),
            emoji=LogEmojis.INFO,
            targets=["console", "file"],
        ))

    @classmethod
    def stop(cls):
        if cls._task and not cls._task.done():
            cls._task.cancel()
        if cls._presence_task and not cls._presence_task.done():
            cls._presence_task.cancel()
        cls._task = None
        cls._presence_task = None
        cls._bot = None
        cls._disconnected_since = None

    @classmethod
    def mark_disconnected(cls):
        if cls._disconnected_since is None:
            cls._disconnected_since = time.monotonic()

    @classmethod
    def notify_reconnected(cls, client):
        cls._disconnected_since = None
        cls.schedule_presence(client)
        now = time.monotonic()
        if now - cls._last_reconnect_log < 5:
            return
        cls._last_reconnect_log = now
        safe_create_task(send_to_any_log(
            "success",
            BotStrings.LOG_GATEWAY_RECONNECTED,
            emoji=LogEmojis.SUCCESS,
            targets=["console", "file"],
        ))

    @classmethod
    def schedule_presence(cls, client):
        if not getattr(Config, "ENABLE_PRESENCE_ON_RECONNECT", True):
            return
        if cls._presence_task and not cls._presence_task.done():
            cls._presence_task.cancel()
        cls._presence_task = safe_create_task(cls._reapply_presence(client))

    @staticmethod
    def _positive_int(value, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return parsed if parsed > 0 else default

    @classmethod
    def _is_gateway_up(cls) -> bool:
        bot = cls._bot
        if bot is None:
            return False
        client = getattr(bot, "discord_client", None)
        if client is None or client.is_closed() or not client.is_ready():
            return False
        if getattr(client, "ws", None) is None:
            return False
        try:
            latency = client.latency
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/system/gateway_watchdog.py:_is_gateway_up")
            return False
        if latency is None:
            return False
        try:
            if not math.isfinite(float(latency)):
                return False
        except (TypeError, ValueError):
            return False
        return True

    @classmethod
    async def _reapply_presence(cls, client):
        delay = getattr(Config, "PRESENCE_ON_RECONNECT_DELAY_SECONDS", 2)
        try:
            wait_sec = float(delay) if delay is not None else 0.0
        except (TypeError, ValueError):
            wait_sec = 2.0
        if wait_sec > 0:
            await asyncio.sleep(wait_sec)
        if not client or client.is_closed() or not client.is_ready():
            return
        try:
            await PresenceManager.apply_presence(client)
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_GATEWAY_PRESENCE_REAPPLY_FAILED.format(e=e),
                emoji=LogEmojis.ERROR,
                targets=["console", "file"],
            )

    @classmethod
    async def _loop(cls):
        interval = cls._positive_int(Config.GATEWAY_WATCHDOG_CHECK_INTERVAL_SECONDS, 30)
        down_minutes = cls._positive_int(Config.GATEWAY_WATCHDOG_DOWN_MINUTES, 5)
        down_seconds = down_minutes * 60
        restart_delay = getattr(Config, "GATEWAY_WATCHDOG_RESTART_DELAY_SECONDS", 10)
        try:
            restart_delay = float(restart_delay)
        except (TypeError, ValueError):
            restart_delay = 10.0
        if restart_delay < 0:
            restart_delay = 10.0

        while True:
            await asyncio.sleep(interval)
            bot = cls._bot
            if bot is None or getattr(bot, "_graceful_exit_in_progress", False):
                continue
            try:
                if cls._is_gateway_up():
                    cls._disconnected_since = None
                    continue
                if cls._disconnected_since is None:
                    cls._disconnected_since = time.monotonic()
                    continue
                elapsed = time.monotonic() - cls._disconnected_since
                if elapsed < down_seconds:
                    continue
                minutes = max(down_minutes, int(elapsed // 60))
                reason = str(BotStrings.LOG_GATEWAY_WATCHDOG_RESTART.format(minutes=minutes))
                await send_to_any_log(
                    "critical",
                    reason,
                    emoji=LogEmojis.CRITICAL,
                    targets=["console", "file"],
                )
                await bot.request_graceful_restart(reason, delay=restart_delay)
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_GATEWAY_WATCHDOG_ERROR.format(e=e),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file"],
                )
