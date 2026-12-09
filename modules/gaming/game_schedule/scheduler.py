# modules/gaming/game_schedule/scheduler.py
from __future__ import annotations
import asyncio
from datetime import datetime, time as dtime, timedelta
from typing import Any, Optional, Dict, List, Tuple

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules.gaming.game_schedule.rotation import MSK_TZ


class ScheduleRunner:
    """Фоновый цикл проверки наступления времени для событий расписания."""

    def __init__(self, cog: Any):
        self.cog = cog
        self.is_running = False
        self.task: Optional[asyncio.Task] = None
        self._fired_event_keys: Dict[str, str] = {}
        self._pending_dedup: Dict[str, Tuple[str, Optional[int]]] = {}
        self._next_minute: Optional[datetime] = None
        self._state_loaded = False
        self._retry_after: Optional[datetime] = None
        self._retry_delay_seconds = 30

    async def start(self):
        """Запускает фоновый цикл проверки событий."""
        if self.is_running:
            return
        self.is_running = True

        try:
            if self.cog.bot and self.cog.bot.is_ready():
                await self.cog.config_manager.ensure_webhook(self.cog.bot)
                # Очистка «мёртвых» Discord-ID из game_schedule-конфигов (управляется env PROTECTION_PRUNE_DEAD_IDS)
                try:
                    from settings.config import Config
                    if getattr(Config, "PROTECTION_PRUNE_DEAD_IDS", True):
                        await self.cog.config_manager.prune_dead_ids_async(self.cog.bot)
                except Exception as _exc:
                    from modules_utils.core.suppressed_log import log_suppressed_exception
                    log_suppressed_exception(_exc, "modules/gaming/game_schedule/scheduler.py:start:prune_dead_ids")

            webhook_url = self.cog.config_manager.get_webhook_url()
            channel_id = self.cog.config_manager.get_target_channel_id()

            log_msg = str(BotStrings.GAME_SCHEDULE_LOOP_STARTED)
            if webhook_url:
                log_msg += BotStrings.GAME_SCHEDULE_DELIVERY_WEBHOOK.format(url="configured")
            elif channel_id:
                log_msg += BotStrings.GAME_SCHEDULE_DELIVERY_CHANNEL.format(channel_id=channel_id)
            else:
                log_msg += str(BotStrings.GAME_SCHEDULE_CHANNEL_NOT_SET)

            await send_to_any_log("info", log_msg, emoji=LogEmojis.SYSTEM)
            from modules_utils.system.task_scheduler import scheduler
            await scheduler.add_monitor(
                "GameSchedule",
                self._schedule_loop(),
                restart_factory=self._schedule_loop,
            )
            self.task = scheduler.tasks.get("GameSchedule")
        except Exception:
            self.is_running = False
            self.task = None
            raise

    async def stop(self):
        """Останавливает цикл проверки."""
        self.is_running = False
        from modules_utils.system.task_scheduler import scheduler
        await scheduler.remove_monitor("GameSchedule")
        self.task = None
        await send_to_any_log("info", BotStrings.GAME_SCHEDULE_MODULE_STOPPED, emoji=LogEmojis.SYSTEM)

    @staticmethod
    def _minute(value: datetime) -> datetime:
        return value.astimezone(MSK_TZ).replace(second=0, microsecond=0)

    async def _load_state(self) -> None:
        await self.cog.db.init_db()
        db_sent_events = await self.cog.db.get_sent_events()
        cached = self.cog.config_manager.cache.get("sent_events", {})
        if not isinstance(cached, dict):
            cached = {}
            self.cog.config_manager.cache["sent_events"] = cached
        for ev_id, ev_key in db_sent_events.items():
            cur = cached.get(ev_id)
            if cur is None or str(ev_key)[:10] > str(cur)[:10]:
                cached[ev_id] = ev_key
        self._fired_event_keys.update(cached)

        runner_state = await self.cog.config_manager.load_runner_state_async()
        now_minute = self._minute(datetime.now(MSK_TZ))
        raw_next = runner_state.get("next_minute")
        next_minute: Optional[datetime] = None
        if isinstance(raw_next, str) and raw_next:
            try:
                parsed = datetime.fromisoformat(raw_next)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=MSK_TZ)
                next_minute = self._minute(parsed)
            except (TypeError, ValueError, OverflowError):
                next_minute = None

        # Первый запуск начинает с текущей минуты, а не с истории событий.
        # Последующие перезапуски продолжают с сохранённого минутного окна.
        if next_minute is None or next_minute > now_minute + timedelta(minutes=1):
            next_minute = now_minute
            if not await self.cog.config_manager.save_runner_state_async(next_minute.isoformat()):
                return

        self._next_minute = next_minute
        self._state_loaded = True

    @staticmethod
    def _parse_target_time(item: Dict[str, Any]) -> Optional[dtime]:
        try:
            hour, minute = (int(part) for part in str(item.get("time", "11:00")).split(":", 1))
            return dtime(hour=hour, minute=minute)
        except (TypeError, ValueError):
            return None

    def _due_items_by_minute(self, now_minute: datetime) -> Dict[datetime, List[Dict[str, Any]]]:
        due: Dict[datetime, List[Dict[str, Any]]] = {}
        if self._next_minute is None:
            return due
        schedule = self.cog.config_manager.config.get("schedule", [])
        if not isinstance(schedule, list):
            return due

        current_date = self._next_minute.date()
        end_date = now_minute.date()
        while current_date <= end_date:
            for item in schedule:
                if not isinstance(item, dict) or not item.get("enabled", True):
                    continue
                event_id = item.get("id")
                target_days = item.get("days", [])
                target_time = self._parse_target_time(item)
                if not event_id or target_time is None:
                    continue
                if not isinstance(target_days, (list, tuple, set)) or current_date.weekday() not in target_days:
                    continue
                target_dt = datetime.combine(current_date, target_time, tzinfo=MSK_TZ)
                if self._next_minute <= target_dt <= now_minute:
                    due.setdefault(target_dt, []).append(item)
            current_date += timedelta(days=1)
        return due

    async def _advance_cursor(self, next_minute: datetime) -> bool:
        if not await self.cog.config_manager.save_runner_state_async(next_minute.isoformat()):
            return False
        self._next_minute = next_minute
        return True

    async def _flush_pending_dedup(self) -> bool:
        """Повторно сохраняет уже подтверждённые отправки, не отправляя их заново."""
        if not self._pending_dedup:
            return True

        cache_saved = await self.cog.config_manager.save_cache_async()
        remaining: Dict[str, Tuple[str, Optional[int]]] = {}
        for event_id, (event_key, channel_id) in self._pending_dedup.items():
            saved = await self.cog.db.save_sent_event(
                event_id=event_id,
                event_key=event_key,
                channel_id=channel_id,
            )
            if not cache_saved and not saved:
                remaining[event_id] = (event_key, channel_id)

        if cache_saved:
            self._pending_dedup.clear()
        else:
            self._pending_dedup = remaining
        return not self._pending_dedup

    async def _record_confirmed_delivery(
        self,
        event_id: str,
        event_key: str,
        channel_id: Optional[int],
    ) -> bool:
        # Эти поля меняются только после положительного результата доставки.
        self._fired_event_keys[event_id] = event_key
        self.cog.config_manager.cache.setdefault("sent_events", {})[event_id] = event_key
        self._pending_dedup[event_id] = (event_key, channel_id)
        return await self._flush_pending_dedup()

    def _defer_retry(self, now: datetime) -> bool:
        self._retry_after = now + timedelta(seconds=self._retry_delay_seconds)
        self._retry_delay_seconds = min(self._retry_delay_seconds * 2, 300)
        return False

    async def _process_due_windows(self, now: datetime) -> bool:
        if self._retry_after is not None:
            if now < self._retry_after:
                return True
            self._retry_after = None

        if not await self._flush_pending_dedup():
            return self._defer_retry(now)

        now_minute = self._minute(now)
        due_by_minute = self._due_items_by_minute(now_minute)
        for target_dt in sorted(due_by_minute):
            for item in due_by_minute[target_dt]:
                event_id = str(item.get("id"))
                target_time = str(item.get("time", "11:00"))
                event_key = f"{target_dt:%Y-%m-%d}_{event_id}_{target_time}"
                if self._fired_event_keys.get(event_id) == event_key:
                    continue
                if self.cog.config_manager.cache.get("sent_events", {}).get(event_id) == event_key:
                    self._fired_event_keys[event_id] = event_key
                    continue

                success = await self.cog.notifier.send_event_notification(item, target_dt)
                if not success:
                    return self._defer_retry(now)

                channel_id = item.get("channel_id") or self.cog.config_manager.get_target_channel_id()
                if not await self._record_confirmed_delivery(event_id, event_key, channel_id):
                    return self._defer_retry(now)

            if not await self._advance_cursor(target_dt + timedelta(minutes=1)):
                return self._defer_retry(now)

        if self._next_minute is not None and self._next_minute <= now_minute:
            if not await self._advance_cursor(now_minute + timedelta(minutes=1)):
                return self._defer_retry(now)
        self._retry_delay_seconds = 30
        return True

    async def _schedule_loop(self):
        """Фоновый цикл проверки наступления времени для событий расписания."""
        await asyncio.sleep(5)

        while self.is_running:
            try:
                if not self._state_loaded:
                    await self._load_state()

                if self._state_loaded:
                    now = datetime.now(MSK_TZ)
                    if self.cog.config_manager.config.get("auto_publish", True):
                        await self._process_due_windows(now)
                    elif self._next_minute is not None and self._next_minute <= self._minute(now):
                        if await self._flush_pending_dedup():
                            await self._advance_cursor(self._minute(now) + timedelta(minutes=1))

            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_2CFF.format(e=e), emoji=LogEmojis.ERROR)

            for _ in range(30):
                if not self.is_running:
                    break
                await asyncio.sleep(1)
