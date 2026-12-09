# modules_utils/system/restart_scheduler.py
# Управление автоматическим перезапуском бота по расписанию из JSON-конфигурации.

import asyncio
import contextlib
import copy
import json
import os
import pytz
from datetime import datetime, time, timedelta
from typing import Dict, Any, List, Optional, Tuple

from settings.data_files import Files
from settings.config import Config
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.time_utils import get_human_timezone
from modules_utils.core.cache_utils import _atomic_write

_DEFAULT_TZ = getattr(Config, "TIMEZONE_REGION", "Europe/Moscow") or "Europe/Moscow"

DEFAULT_RESTART_SCHEDULE: Dict[str, Any] = {
    "enabled": False,
    "timezone": _DEFAULT_TZ,
    "times": ["04:00"],
    "days_of_week": [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday"
    ],
    "warning_seconds_before": 60,
    "comment": str(BotStrings.RESTART_SCHEDULE_COMMENT)
}

_DAY_NAME_TO_INT = {
    "monday": 0, "mon": 0, "пн": 0, "понедельник": 0,
    "tuesday": 1, "tue": 1, "вт": 1, "вторник": 1,
    "wednesday": 2, "wed": 2, "ср": 2, "среда": 2,
    "thursday": 3, "thu": 3, "чт": 3, "четверг": 3,
    "friday": 4, "fri": 4, "пт": 4, "пятница": 4,
    "saturday": 5, "sat": 5, "сб": 5, "суббота": 5,
    "sunday": 6, "sun": 6, "вс": 6, "воскресенье": 6
}


class RestartScheduleManager:
    """Управляет загрузкой конфигурации расписания перезапусков и фоновым планировщиком."""

    _task: Optional[asyncio.Task] = None
    _cached_config: Optional[Dict[str, Any]] = None

    @classmethod
    def load_config(cls, force_reload: bool = False) -> Dict[str, Any]:
        """Загружает или создает конфигурацию расписания перезапуска."""
        if cls._cached_config is not None and not force_reload:
            return cls._cached_config

        config_path = getattr(Files, "RESTART_SCHEDULE_CONFIG_PATH", None)
        if not config_path:
            return copy.deepcopy(DEFAULT_RESTART_SCHEDULE)

        if not os.path.isfile(config_path):
            try:
                _atomic_write(config_path, DEFAULT_RESTART_SCHEDULE)
                cls._cached_config = copy.deepcopy(DEFAULT_RESTART_SCHEDULE)
                return cls._cached_config
            except Exception as e:
                print(BotStrings.LOG_RESTART_RESTARTSCHEDULER_87D8.format(config_path=config_path, e=e))
                cls._cached_config = copy.deepcopy(DEFAULT_RESTART_SCHEDULE)
                return cls._cached_config

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    merged = copy.deepcopy(DEFAULT_RESTART_SCHEDULE)
                    merged.update(data)
                    cls._cached_config = merged
                    return cls._cached_config
        except Exception as e:
            print(BotStrings.LOG_RESTART_RESTARTSCHEDULER.format(config_path=config_path, e=e))

        cls._cached_config = copy.deepcopy(DEFAULT_RESTART_SCHEDULE)
        return cls._cached_config

    @classmethod
    def is_enabled(cls) -> bool:
        """Проверяет, включен ли режим перезапуска по расписанию."""
        cfg = cls.load_config()
        return bool(cfg.get("enabled", False))

    @classmethod
    def get_info_display(cls) -> str:
        """Возвращает строку с описанием настроенного расписания для логов и статуса."""
        cfg = cls.load_config()
        if not cfg.get("enabled", False):
            return str(BotStrings.RESTART_SCHEDULE_DISABLED)

        tz_name = cfg.get("timezone") or _DEFAULT_TZ
        times = cfg.get("times", ["04:00"])
        times_str = ", ".join(times) if isinstance(times, list) else str(times)
        return f"{times_str} ({get_human_timezone(tz_name)})"

    @classmethod
    def calculate_next_restart(cls, now_dt: Optional[datetime] = None) -> Optional[Tuple[datetime, float]]:
        """
        Вычисляет ближайший момент перезапуска на основе конфигурации.
        Возвращает кортеж (target_datetime, seconds_until_restart) или None.
        """
        cfg = cls.load_config()
        if not cfg.get("enabled", False):
            return None

        tz_str = cfg.get("timezone") or _DEFAULT_TZ
        try:
            tz = pytz.timezone(tz_str)
        except Exception:
            tz = pytz.timezone(_DEFAULT_TZ)

        if now_dt is None:
            now_dt = datetime.now(tz)
        elif now_dt.tzinfo is None:
            now_dt = tz.localize(now_dt)

        times_list = cfg.get("times", [])
        if isinstance(times_list, str):
            times_list = [times_list]

        parsed_times = []
        for t_str in times_list:
            try:
                parts = t_str.strip().split(":")
                hour = int(parts[0])
                minute = int(parts[1]) if len(parts) > 1 else 0
                second = int(parts[2]) if len(parts) > 2 else 0
                parsed_times.append(time(hour=hour, minute=minute, second=second))
            except Exception:
                continue

        if not parsed_times:
            return None

        days_of_week = cfg.get("days_of_week", [])
        allowed_days = set()
        for d in days_of_week:
            d_norm = str(d).strip().lower()
            if d_norm in _DAY_NAME_TO_INT:
                allowed_days.add(_DAY_NAME_TO_INT[d_norm])

        if not allowed_days:
            allowed_days = set(range(7))  # Каждый день

        # Ищем ближайший таймслот в пределах 8 дней
        candidates: List[datetime] = []
        for day_offset in range(8):
            test_date = (now_dt + timedelta(days=day_offset)).date()
            if test_date.weekday() not in allowed_days:
                continue

            for t in parsed_times:
                candidate_dt = tz.localize(datetime.combine(test_date, t))
                diff = (candidate_dt - now_dt).total_seconds()
                # Если перезапуск должен быть прямо сейчас или в будущем (минимум через 5 секунд)
                if diff > 5:
                    candidates.append(candidate_dt)

        if not candidates:
            return None

        candidates.sort()
        next_dt = candidates[0]
        delay = (next_dt - now_dt).total_seconds()
        return next_dt, delay

    @staticmethod
    def _schedule_signature(cfg: Dict[str, Any]) -> tuple:
        """Подпись всех параметров, влияющих на уже установленную цель."""
        times = cfg.get("times", [])
        if isinstance(times, str):
            times = [times]
        days = cfg.get("days_of_week", [])
        if isinstance(days, str):
            days = [days]
        return (
            tuple(str(x) for x in times),
            tuple(str(x) for x in days),
            str(cfg.get("timezone") or _DEFAULT_TZ),
            str(cfg.get("warning_seconds_before", 60)),
        )

    @classmethod
    async def start(cls, bot_instance):
        """Запускает фонового наблюдателя за расписанием перезапуска."""
        if cls._task and not cls._task.done():
            return

        cls._task = safe_create_task(cls._worker(bot_instance))

    @classmethod
    async def stop(cls):
        """Останавливает планировщик."""
        if cls._task and not cls._task.done():
            cls._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cls._task
            cls._task = None

    @classmethod
    async def _worker(cls, bot_instance):
        """Основной цикл ожидания и выполнения запланированного перезапуска."""
        while True:
            try:
                # Перечитываем конфиг на каждой итерации (файловый ввод — вне event loop)
                cfg = await asyncio.to_thread(cls.load_config, True)
                if not cfg.get("enabled", False):
                    await asyncio.sleep(60)
                    continue
                schedule_signature = cls._schedule_signature(cfg)

                next_info = cls.calculate_next_restart()
                if not next_info:
                    await asyncio.sleep(60)
                    continue

                target_dt, delay_seconds = next_info
                tz_str = cfg.get("timezone") or _DEFAULT_TZ
                target_str = target_dt.strftime("%d.%m.%Y %H:%M:%S")

                await send_to_any_log(
                    "info",
                    BotStrings.LOG_RESTART_SCHEDULE_ARMED.format(
                        target_time=target_str,
                        tz_display=get_human_timezone(tz_str),
                        hours=int(delay_seconds // 3600),
                        minutes=int((delay_seconds % 3600) // 60)
                    ),
                    emoji=LogEmojis.INFO,
                    targets=["console", "file"]
                )

                warning_raw = cfg.get("warning_seconds_before", 60)
                if warning_raw is None:
                    warning_raw = 60
                try:
                    warning_sec = int(warning_raw)
                except (TypeError, ValueError, OverflowError):
                    warning_sec = 60
                if warning_sec < 0 or warning_sec > 86400:
                    warning_sec = 60

                # Если до перезапуска больше времени, чем задержка предупреждения.
                # Спим порциями по 60с с перечитыванием конфига: изменение
                # расписания не должно ждать срабатывания старой цели.
                if delay_seconds > warning_sec:
                    target = delay_seconds - warning_sec
                    waited = 0.0
                    reschedule = False
                    while waited < target:
                        step = min(60.0, target - waited)
                        await asyncio.sleep(step)
                        waited += step
                        cfg_check = await asyncio.to_thread(cls.load_config, True)
                        if not cfg_check.get("enabled", False):
                            reschedule = True
                            break
                        # Изменились параметры расписания — пересчитываем цель.
                        if cls._schedule_signature(cfg_check) != schedule_signature:
                            reschedule = True
                            break

                    if reschedule:
                        continue

                    # Проверяем, не отключили ли / не изменили ли за это время
                    cfg_check = await asyncio.to_thread(cls.load_config, True)
                    if not cfg_check.get("enabled", False):
                        continue
                    if cls._schedule_signature(cfg_check) != schedule_signature:
                        continue

                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_RESTART_SCHEDULE_WARNING.format(
                            seconds=warning_sec,
                            target_time=target_str
                        ),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
                    warning_remaining = float(warning_sec)
                    reschedule = False
                    while warning_remaining > 0:
                        step = min(60.0, warning_remaining)
                        await asyncio.sleep(step)
                        warning_remaining -= step
                        cfg_check = await asyncio.to_thread(cls.load_config, True)
                        if not cfg_check.get("enabled", False):
                            reschedule = True
                            break
                        if cls._schedule_signature(cfg_check) != schedule_signature:
                            reschedule = True
                            break
                    if reschedule:
                        continue
                else:
                    await asyncio.sleep(max(1.0, delay_seconds))

                # Финальная проверка перед перезапуском
                cfg_final = await asyncio.to_thread(cls.load_config, True)
                if not cfg_final.get("enabled", False):
                    continue
                if cls._schedule_signature(cfg_final) != schedule_signature:
                    continue

                reason = BotStrings.LOG_RESTART_SCHEDULE_REASON.format(
                    target_time=target_str,
                    tz_display=get_human_timezone(tz_str)
                )

                await send_to_any_log("info", reason, emoji=LogEmojis.INFO, targets=["console", "file"])
                await bot_instance.request_graceful_restart(reason, delay=0.0)
                break

            except asyncio.CancelledError:
                break
            except Exception as e:
                print(BotStrings.LOG_RESTART_RESTARTSCHEDULER_3913.format(e=e))
                await asyncio.sleep(60)
