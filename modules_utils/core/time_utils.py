# modules_utils/core/time_utils.py
from __future__ import annotations

import pytz
from datetime import datetime, timedelta
from typing import Any
from constants.locale_mappings import TIMEZONE_DISPLAY
from constants.strings import BotStrings
from constants.emojis import LogEmojis
from modules_utils.core.async_utils import safe_create_task


def _get_config_tz():
    """Часовой пояс из Config.TIMEZONE_REGION с безопасным Europe/Moscow fallback."""
    from settings.config import Config
    tz_str = getattr(Config, "TIMEZONE_REGION", "Europe/Moscow") or "Europe/Moscow"
    try:
        return pytz.timezone(tz_str)
    except Exception:
        return pytz.timezone("Europe/Moscow")


def get_human_timezone(timezone_region: str) -> str:
    """Возвращает локализованное, понятное человеку название часового пояса."""
    if timezone_region in TIMEZONE_DISPLAY:
        return TIMEZONE_DISPLAY[timezone_region]
    try:
        tz = pytz.timezone(timezone_region)
        now = datetime.now(tz)
        offset = now.utcoffset()
        if offset is None:
            return timezone_region
        total_minutes = int(offset.total_seconds() // 60)
        sign = "-" if total_minutes < 0 else "+"
        hours, minutes = divmod(abs(total_minutes), 60)
        if minutes:
            offset_str = f"{sign}{hours}:{minutes:02d}"
        else:
            offset_str = f"{sign}{hours}"
        city = timezone_region.split("/")[-1].replace("_", " ")
        return f"{city} (UTC{offset_str})"
    except Exception:
        return timezone_region


def get_full_local_time() -> str:
    """Возвращает время с учётом часового пояса в формате ДД.ММ.ГГГГ ЧЧ:ММ:СС."""
    try:
        now = datetime.now(_get_config_tz())
        return now.strftime("%d.%m.%Y %H:%M:%S")
    except Exception as e:
        from log_system.logger_helper import send_to_any_log
        safe_create_task(send_to_any_log("error", BotStrings.LOG_TIME_UTILS_UTILS.format(e=e), emoji=LogEmojis.ERROR))
        try:
            return datetime.now(_get_config_tz()).strftime("%d.%m.%Y %H:%M:%S")
        except Exception:
            return datetime.now().strftime("%d.%m.%Y %H:%M:%S")


def format_uptime(td: timedelta) -> str:
    total_seconds = int(td.total_seconds())
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if days > 0:
        parts.append(BotStrings.UPTIME_DAY.format(n=days))
    if hours > 0:
        parts.append(BotStrings.UPTIME_HOUR.format(n=hours))
    if minutes > 0:
        parts.append(BotStrings.UPTIME_MINUTE.format(n=minutes))
    if seconds > 0 or not parts:
        parts.append(BotStrings.UPTIME_SECOND.format(n=seconds))
    return " ".join(parts)


def format_uptime_seconds(seconds: float) -> str:
    """Форматирует секунды в читаемый вид."""
    return format_uptime(timedelta(seconds=seconds))


def format_timestamp_local(ts: Any, format_str: str = "%Y-%m-%d %H:%M:%S") -> str:
    """Форматирует unix timestamp, datetime или строку в дату/время с учётом часового пояса бота."""
    try:
        tz = _get_config_tz()

        if isinstance(ts, datetime):
            if ts.tzinfo is None:
                dt = pytz.utc.localize(ts).astimezone(tz)
            else:
                dt = ts.astimezone(tz)
            return dt.strftime(format_str)

        if isinstance(ts, str):
            try:
                val = float(ts)
                dt_utc = datetime.fromtimestamp(val, tz=pytz.utc)
                return dt_utc.astimezone(tz).strftime(format_str)
            except ValueError:
                parsed_dt = datetime.fromisoformat(ts)
                if parsed_dt.tzinfo is None:
                    dt = pytz.utc.localize(parsed_dt).astimezone(tz)
                else:
                    dt = parsed_dt.astimezone(tz)
                return dt.strftime(format_str)

        val = float(ts)
        dt_utc = datetime.fromtimestamp(val, tz=pytz.utc)
        return dt_utc.astimezone(tz).strftime(format_str)
    except Exception:
        try:
            return datetime.fromtimestamp(float(ts), tz=_get_config_tz()).strftime(format_str)
        except Exception:
            return str(ts)


__all__ = [
    "get_human_timezone",
    "get_full_local_time",
    "format_uptime",
    "format_uptime_seconds",
    "format_timestamp_local",
]
