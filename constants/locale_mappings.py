# constants/locale_mappings.py
import json
import os
from modules_utils.core.suppressed_log import log_suppressed_exception

LOCALE_MAPPINGS = {}


def _load_timezones() -> dict:
    try:
        from settings.data_files import Files
        path = getattr(Files, "TIMEZONES_CONFIG_PATH", None)
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception as _exc:
        log_suppressed_exception(_exc, "constants/locale_mappings.py:_load_timezones")
    return {"UTC": "UTC (Universal Coordinated Time)"}


def _load_date_names() -> dict:
    try:
        from settings.data_files import Files
        path = getattr(Files, "DATE_NAMES_CONFIG_PATH", None)
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception as _exc:
        log_suppressed_exception(_exc, "constants/locale_mappings.py:_load_date_names")
    return {
        "months_ru": [
            "января", "февраля", "марта", "апреля", "мая", "июня",
            "июля", "августа", "сентября", "октября", "ноября", "декабря"
        ],
        "days_ru": ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"],
        "months_en": [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December"
        ],
        "days_en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    }


TIMEZONE_DISPLAY = _load_timezones()
_date_data = _load_date_names()
MONTHS_RU = _date_data.get("months_ru", [])
MONTHS_EN = _date_data.get("months_en", [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
])
DAYS_RU = _date_data.get("days_ru", [])
DAYS_EN = _date_data.get("days_en", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
