# modules/gaming/secret_vendors/rotation.py
from __future__ import annotations
import pytz
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple

from constants.strings import BotStrings
from settings.config import Config

try:
    MSK_TZ = pytz.timezone(getattr(Config, "TIMEZONE_REGION", "Europe/Moscow") or "Europe/Moscow")
except Exception:
    MSK_TZ = pytz.timezone("Europe/Moscow")

RU_DAYS = {
    i: day for i, day in enumerate(BotStrings.get("VENDOR_DAYS_RU"))
}

RU_DAYS_SHORT = {
    i: day for i, day in enumerate(BotStrings.get("VENDOR_DAYS_SHORT_RU"))
}

# Расписание работы секретных торговцев в МСК (день недели 0..6, час, минута, статус):
# 0 = Понедельник, 1 = Вторник, 2 = Среда, 3 = Четверг, 4 = Пятница, 5 = Суббота, 6 = Воскресенье
# Работают 24ч, отдыхают 32ч
SCHEDULE_EVENTS: List[Tuple[int, int, int, str]] = [
    (0, 3, 0, "OPEN"),     # Пн 03:00 МСК — Открываются
    (1, 3, 0, "CLOSED"),   # Вт 03:00 МСК — Закрываются
    (2, 11, 0, "OPEN"),    # Ср 11:00 МСК — Открываются
    (3, 11, 0, "CLOSED"),  # Чт 11:00 МСК — Закрываются
    (4, 19, 0, "OPEN"),    # Пт 19:00 МСК — Открываются
    (5, 19, 0, "CLOSED"),  # Сб 19:00 МСК — Закрываются
]


def get_vendor_schedule_info(now_dt_msk: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Вычисляет текущий статус секретных торговцев (Дэнни и Кэйси),
    прошедшее событие и следующее изменение статуса.
    """
    if now_dt_msk is None:
        now_dt_msk = datetime.now(MSK_TZ)
    elif now_dt_msk.tzinfo is None:
        now_dt_msk = MSK_TZ.localize(now_dt_msk)

    current_monday = (now_dt_msk.date() - timedelta(days=now_dt_msk.weekday()))

    all_events: List[Tuple[datetime, str]] = []
    for week_offset in [-1, 0, 1]:
        monday_date = current_monday + timedelta(weeks=week_offset)
        for day_offset, hour, minute, status in SCHEDULE_EVENTS:
            event_date = monday_date + timedelta(days=day_offset)
            event_naive = datetime(event_date.year, event_date.month, event_date.day, hour, minute, 0)
            event_dt = MSK_TZ.localize(event_naive)
            all_events.append((event_dt, status))

    all_events.sort(key=lambda x: x[0])

    last_event_dt = None
    last_status = "CLOSED"
    for ev_dt, status in all_events:
        if ev_dt <= now_dt_msk:
            last_event_dt = ev_dt
            last_status = status
        else:
            break

    next_event_dt = None
    next_status = "OPEN"
    for ev_dt, status in all_events:
        if ev_dt > now_dt_msk:
            next_event_dt = ev_dt
            next_status = status
            break

    time_until_next = next_event_dt - now_dt_msk if next_event_dt else timedelta(0)
    total_seconds = max(0, int(time_until_next.total_seconds()))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60

    if hours > 0:
        formatted_remaining = BotStrings.TIME_HOURS_MIN.format(hours=hours, minutes=minutes)
    else:
        formatted_remaining = BotStrings.TIME_MIN.format(minutes=minutes)

    event_key = f"{last_event_dt.strftime('%Y-%m-%d_%H:%M')}_{last_status}" if last_event_dt else "INIT"

    return {
        "status": last_status,
        "is_open": (last_status == "OPEN"),
        "last_event_dt": last_event_dt,
        "last_event_key": event_key,
        "next_event_dt": next_event_dt,
        "next_status": next_status,
        "time_until_next": time_until_next,
        "formatted_remaining": formatted_remaining,
        "now_dt_msk": now_dt_msk,
    }
