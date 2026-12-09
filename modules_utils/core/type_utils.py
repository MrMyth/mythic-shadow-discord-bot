# modules_utils/core/type_utils.py
from __future__ import annotations

import logging
import math
import os
import re
from typing import Any, List, Optional

from constants.strings import BotStrings


_config_logger = logging.getLogger(__name__)


def _warn_invalid(env_name: str, expected: str, default: Any) -> None:
    """Warn without importing Config-dependent logging during Config import."""
    _config_logger.warning(
        str(BotStrings.CONFIG_INVALID_VALUE).format(
            expected=expected,
            env_name=env_name,
            default=default,
        )
    )


def _clean_value(value: Optional[str]) -> Optional[str]:
    """Удаляет внешние кавычки и пробелы."""
    if isinstance(value, str):
        return value.strip().strip("'\"")
    return value


def _str_to_bool(value: Optional[str], default: bool, env_name: str = "value") -> bool:
    """Преобразует строку в bool с поддержкой 'да/нет', 'yes/no'."""
    if not value:
        return default
    v = value.strip().lower()
    true_values = {"true", "1", "yes", "да", "on"}
    false_values = {"false", "0", "no", "нет", "off"}
    if v in true_values:
        return True
    elif v in false_values:
        return False
    _warn_invalid(env_name, "boolean", default)
    return default


def _get_str(env_name: str, default: str) -> str:
    """Получает строку из env с очисткой. Пустое значение = не задано.

    Иначе скопированный .env.example с пустыми значениями давал
    DATA_FOLDER='' / LOG_FILE_NAME='' и БД с логами писались в корень проекта
    вместо data/..., хотя комментарий в шаблоне обещал дефолты из config.py.
    """
    value = _clean_value(os.getenv(env_name))
    if value is None or value == "":
        return default
    return value


def resolve_env_reference(value):
    """Resolve a single env:VAR_NAME reference without exposing missing values."""
    cleaned = _clean_value(value)
    if isinstance(cleaned, str) and cleaned.startswith("env:"):
        return _clean_value(os.getenv(cleaned[4:].strip())) or ""
    return cleaned


def _get_secret(env_name: str, default: str = "") -> str:
    return resolve_env_reference(_get_str(env_name, default))


def _get_bool(env_name: str, default: bool) -> bool:
    """Получает bool из env."""
    value = _clean_value(os.getenv(env_name))
    return _str_to_bool(value, default, env_name)


def _get_int_or_none(env_name: str, default: Optional[int] = None) -> Optional[int]:
    """Получает int или None. Поддерживает отрицательные числа."""
    value = _clean_value(os.getenv(env_name))
    if value:
        try:
            return int(value)
        except (ValueError, TypeError):
            _warn_invalid(env_name, "integer", default)
    return default


def _get_int(env_name: str, default: int) -> int:
    """Получает целое число из env."""
    value = _clean_value(os.getenv(env_name))
    if value:
        try:
            return int(value)
        except (ValueError, TypeError):
            _warn_invalid(env_name, "integer", default)
    return default


def _get_float(env_name: str, default: float) -> float:
    """Получает вещественное число из env."""
    value = _clean_value(os.getenv(env_name))
    if value:
        try:
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("non-finite float")
            return parsed
        except (ValueError, TypeError):
            _warn_invalid(env_name, "finite float", default)
    return default


def _get_int_list(env_name: str, default: List[int]) -> List[int]:
    """Получает список целых чисел из env (разделенные запятой)."""
    value = _clean_value(os.getenv(env_name))
    if not value:
        return default
    try:
        parsed = [int(x.strip()) for x in value.split(",") if x.strip()]
        if not parsed:
            raise ValueError("empty integer list")
        return parsed
    except (ValueError, TypeError):
        _warn_invalid(env_name, "comma-separated integer list", default)
        return default


def _get_str_tuple(env_name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Получает нормализованный кортеж строк, разделённых запятой."""
    value = _get_str(env_name, "")
    if not value:
        return tuple(default)
    parsed = tuple(item.strip().lower() for item in value.split(",") if item.strip())
    if not parsed:
        _warn_invalid(env_name, "comma-separated string list", default)
        return tuple(default)
    return parsed


def clean_vk_token(token: Optional[str]) -> Optional[str]:
    """
    Извлекает чистый токен доступа VK из любой переданной строки (чистый токен, ссылка, фрагмент).
    """
    if not token or not isinstance(token, str):
        return token
    token_str = token.strip().strip("'\"")
    match = re.search(r"access_token=([^&'\"]+)", token_str)
    if match:
        return match.group(1).strip()
    return token_str


def get_vk_token_description(token: Optional[str]) -> str:
    """
    Возвращает понятное текстовое описание типа токена VK без его раскрытия.
    """
    cleaned = clean_vk_token(token)
    if not cleaned:
        return str(BotStrings.VK_TOKEN_MISSING)

    if cleaned.startswith("vk1.a."):
        token_type = str(BotStrings.VK_TOKEN_TYPE_USER)
    elif all(c in "0123456789abcdefABCDEF" for c in cleaned) and len(cleaned) >= 32:
        token_type = BotStrings.VK_TOKEN_TYPE_SERVICE_HEX.format(length=len(cleaned))
    elif len(cleaned) == 85 and cleaned.startswith("vk1.s."):
        token_type = str(BotStrings.VK_TOKEN_TYPE_SERVICE_VK1S)
    else:
        if len(cleaned) > 40:
            token_type = BotStrings.VK_TOKEN_TYPE_LONG.format(length=len(cleaned))
        else:
            token_type = BotStrings.VK_TOKEN_TYPE_SHORT.format(length=len(cleaned))

    return str(token_type)


__all__ = [
    "_clean_value",
    "_str_to_bool",
    "_get_str",
    "_get_bool",
    "_get_int_or_none",
    "_get_int",
    "_get_float",
    "_get_int_list",
    "_get_str_tuple",
    "clean_vk_token",
    "get_vk_token_description",
]
