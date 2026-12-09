# modules/gaming/game_schedule/rotation.py
from __future__ import annotations
from datetime import datetime, timedelta, date, time as dtime
from zoneinfo import ZoneInfo
from typing import Optional, List
from constants.strings import BotStrings
from settings.config import Config

try:
    MSK_TZ = ZoneInfo(getattr(Config, "TIMEZONE_REGION", "Europe/Moscow") or "Europe/Moscow")
except Exception:
    MSK_TZ = ZoneInfo("Europe/Moscow")
DAYS_RU = BotStrings.get("SCHEDULE_DAYS_RU")

# Единая опорная дата еженедельной ротации (вторник 11:00 MSK). Используется
# всеми модулями game_schedule; переопределяется через legendary_reference_date.
DEFAULT_REFERENCE_DATE = "2026-07-28"

DEFAULT_LEGENDARY_ROTATION = [
    str(BotStrings.SCHEDULE_LEGENDARY_1),
    str(BotStrings.SCHEDULE_LEGENDARY_2),
    str(BotStrings.SCHEDULE_LEGENDARY_3),
    str(BotStrings.SCHEDULE_LEGENDARY_4),
    str(BotStrings.SCHEDULE_LEGENDARY_5),
]


def get_current_reset_tuesday(now: Optional[datetime] = None) -> date:
    """
    Возвращает дату (date) того вторника (11:00 МСК), к которому относится текущий момент времени.
    """
    if now is None:
        now = datetime.now(MSK_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=MSK_TZ)

    days_since_tuesday = (now.weekday() - 1) % 7
    last_tuesday_date = now.date() - timedelta(days=days_since_tuesday)
    last_tuesday_reset_dt = datetime.combine(last_tuesday_date, dtime(11, 0), tzinfo=MSK_TZ)

    if now < last_tuesday_reset_dt:
        return last_tuesday_date - timedelta(days=7)
    return last_tuesday_date


def get_current_legendary_mission(
    rotation: Optional[List[str]] = None,
    ref_date_str: str = DEFAULT_REFERENCE_DATE,
    start_index: int = 0,
    target_dt: Optional[datetime] = None,
    override: Optional[str] = None
) -> str:
    """
    Вычисляет ротацию легендарной миссии на основе опорного вторника или возвращает ручной оверрайд.
    Ротация меняется каждый вторник в 11:00 МСК.
    """
    if override and str(override).strip():
        return str(override).strip()

    if not rotation:
        rotation = DEFAULT_LEGENDARY_ROTATION

    if target_dt is None:
        target_dt = datetime.now(MSK_TZ)
    elif target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=MSK_TZ)

    try:
        ref_date = date.fromisoformat(ref_date_str)
    except Exception:
        ref_date = date.fromisoformat(DEFAULT_REFERENCE_DATE)

    ref_dt = datetime.combine(ref_date, dtime(11, 0), tzinfo=MSK_TZ)

    if target_dt < ref_dt:
        diff_weeks = 0
    else:
        diff_seconds = (target_dt - ref_dt).total_seconds()
        diff_weeks = int(diff_seconds // (7 * 86400))

    index = (start_index + diff_weeks) % len(rotation)
    return rotation[index]


def calculate_rotation_preview(
    rotation: List[str],
    matched_idx: int,
    reset_tuesday: date
) -> str:
    """Генерирует форматированный список предпросмотра будущих недель ротации."""
    preview_lines = []
    for w in range(len(rotation)):
        idx = (matched_idx + w) % len(rotation)
        m_name = rotation[idx]
        w_date = reset_tuesday + timedelta(days=7 * w)
        w_str = w_date.strftime("%d.%m.%Y")
        if w == 0:
            preview_lines.append(BotStrings.SCHEDULE_ROTATION_WEEK_CURRENT.format(date=w_str, mission=m_name))
        else:
            preview_lines.append(BotStrings.SCHEDULE_ROTATION_WEEK_FUTURE.format(date=w_str, mission=m_name))
    return "\n".join(preview_lines)
