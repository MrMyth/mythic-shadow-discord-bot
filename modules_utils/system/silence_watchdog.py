# modules_utils/system/silence_watchdog.py
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config


@dataclass
class ModuleActivity:
    name: str
    last_activity: float = field(default_factory=time.monotonic)
    last_alert: float = 0.0
    alerting: bool = False
    threshold_seconds: int = 3600
    enabled: bool = True


class SilenceWatchdog:
    """Tracks module liveness and alerts when enabled modules go silent."""

    _instance: Optional["SilenceWatchdog"] = None

    def __init__(self):
        self._modules: Dict[str, ModuleActivity] = {}
        self._task: Optional[asyncio.Task] = None
        self._started_at = time.monotonic()

    @classmethod
    def get(cls) -> "SilenceWatchdog":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def register(self, module_id: str, display_name: str, threshold_seconds: int, enabled: bool = True) -> None:
        if not module_id:
            return
        threshold = max(60, int(threshold_seconds or 3600))
        entry = self._modules.get(module_id)
        now = time.monotonic()
        if entry is None:
            self._modules[module_id] = ModuleActivity(
                name=display_name or module_id,
                last_activity=now,
                threshold_seconds=threshold,
                enabled=bool(enabled),
            )
            return
        entry.name = display_name or entry.name
        entry.threshold_seconds = threshold
        entry.enabled = bool(enabled)

    def unregister(self, module_id: str) -> None:
        self._modules.pop(module_id, None)

    def mark_activity(self, module_id: str, display_name: Optional[str] = None) -> None:
        if not module_id:
            return
        now = time.monotonic()
        entry = self._modules.get(module_id)
        if entry is None:
            self._modules[module_id] = ModuleActivity(
                name=display_name or module_id,
                last_activity=now,
                threshold_seconds=self.default_threshold_seconds(),
                enabled=True,
            )
            return
        entry.last_activity = now
        if display_name:
            entry.name = display_name
        if entry.alerting:
            entry.alerting = False
            try:
                safe_create_task(
                    send_to_any_log(
                        "success",
                        BotStrings.LOG_SILENCE_WATCHDOG_RECOVERED.format(
                            module=entry.name,
                            age=0,
                        ),
                        emoji=LogEmojis.SUCCESS,
                        targets=["console", "file"],
                    )
                )
            except Exception:
                pass

    @staticmethod
    def default_threshold_seconds() -> int:
        minutes = getattr(Config, "SILENCE_WATCHDOG_DEFAULT_MINUTES", 120)
        try:
            minutes = int(minutes)
        except Exception:
            minutes = 120
        return max(60, minutes * 60)

    @staticmethod
    def check_interval_seconds() -> int:
        sec = getattr(Config, "SILENCE_WATCHDOG_CHECK_INTERVAL_SECONDS", 300)
        try:
            sec = int(sec)
        except Exception:
            sec = 300
        return max(30, sec)

    @staticmethod
    def alert_cooldown_seconds() -> int:
        sec = getattr(Config, "SILENCE_WATCHDOG_ALERT_COOLDOWN_SECONDS", 1800)
        try:
            sec = int(sec)
        except Exception:
            sec = 1800
        return max(60, sec)

    def start(self) -> None:
        if not getattr(Config, "ENABLE_SILENCE_WATCHDOG", True):
            return
        if self._task and not self._task.done():
            return
        self._task = safe_create_task(self._loop())
        safe_create_task(
            send_to_any_log(
                "info",
                BotStrings.LOG_SILENCE_WATCHDOG_STARTED.format(
                    interval=self.check_interval_seconds(),
                    threshold=self.default_threshold_seconds() // 60,
                ),
                emoji=LogEmojis.INFO,
                targets=["console", "file"],
            )
        )

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None

    def snapshot(self) -> Dict[str, Dict[str, object]]:
        now = time.monotonic()
        out: Dict[str, Dict[str, object]] = {}
        for key, m in self._modules.items():
            age = max(0, int(now - m.last_activity))
            out[key] = {
                "name": m.name,
                "enabled": m.enabled,
                "age_seconds": age,
                "threshold_seconds": m.threshold_seconds,
                "alerting": m.alerting,
                "healthy": (not m.enabled) or age < m.threshold_seconds,
            }
        return out

    async def _loop(self) -> None:
        # Grace period after startup/restart to avoid false positives.
        startup_grace = getattr(Config, "SILENCE_WATCHDOG_STARTUP_GRACE_SECONDS", 600)
        try:
            startup_grace = max(0, int(startup_grace))
        except Exception:
            startup_grace = 600
        await asyncio.sleep(min(startup_grace, 60))
        while True:
            try:
                await self._check_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_SILENCE_WATCHDOG_ERROR.format(error=e),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file"],
                )
            await asyncio.sleep(self.check_interval_seconds())

    async def _check_once(self) -> None:
        now = time.monotonic()
        if now - self._started_at < float(getattr(Config, "SILENCE_WATCHDOG_STARTUP_GRACE_SECONDS", 600) or 0):
            return
        cooldown = self.alert_cooldown_seconds()
        for module_id, m in list(self._modules.items()):
            if not m.enabled:
                m.alerting = False
                continue
            age = now - m.last_activity
            if age >= m.threshold_seconds:
                if not m.alerting or (now - m.last_alert) >= cooldown:
                    m.alerting = True
                    m.last_alert = now
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_SILENCE_WATCHDOG_ALERT.format(
                            module=m.name,
                            age=int(age // 60),
                            threshold=int(m.threshold_seconds // 60),
                        ),
                        emoji=LogEmojis.WARNING,
                    )
            elif m.alerting:
                m.alerting = False
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_SILENCE_WATCHDOG_RECOVERED.format(
                        module=m.name,
                        age=int(age // 60),
                    ),
                    emoji=LogEmojis.SUCCESS,
                    targets=["console", "file"],
                )


def get_silence_watchdog() -> SilenceWatchdog:
    return SilenceWatchdog.get()
