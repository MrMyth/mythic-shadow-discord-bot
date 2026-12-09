#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Canonical localization loader for the bot."""
from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

_STRINGS_CACHE: Dict[str, Any] = {}

_LOAD_ERROR_TEMPLATES: Dict[str, str] = {
    "en": "[Localization] Error loading strings from {path}: {error}",
    "eng": "[Localization] Error loading strings from {path}: {error}",
    "english": "[Localization] Error loading strings from {path}: {error}",
    "ru": "[Localization] Ошибка загрузки строк из {path}: {error}",
    "rus": "[Localization] Ошибка загрузки строк из {path}: {error}",
    "russian": "[Localization] Ошибка загрузки строк из {path}: {error}",
}


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _normalize_lang(lang: str) -> str:
    value = (lang or "ru").strip().lower()
    if value in ("en", "eng", "english"):
        return "en"
    if value in ("ru", "rus", "russian"):
        return "ru"
    return value


def get_lang_file_path(lang: str = "ru") -> str:
    """Return the canonical locale file path."""
    normalized = _normalize_lang(lang)
    if normalized not in ("ru", "en"):
        normalized = "ru"
    return os.path.join(_project_root(), "lang", f"strings_{normalized}.json")


def _configured_lang(lang: Optional[str]) -> str:
    if lang:
        return _normalize_lang(lang)
    try:
        from settings.config import Config
        return _normalize_lang(getattr(Config, "LOCALE", None) or "ru")
    except Exception:
        return _normalize_lang(os.getenv("LOCALE") or "ru")


def _read_strings(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def load_strings(lang: Optional[str] = None) -> Dict[str, Any]:
    """Load the selected locale, falling back to Russian if it is missing or invalid."""
    global _STRINGS_CACHE
    target_lang = _configured_lang(lang)
    path = get_lang_file_path(target_lang)
    try:
        _STRINGS_CACHE = _read_strings(path)
        return _STRINGS_CACHE
    except Exception as error:
        lang_key = str(target_lang).lower()
        template = _LOAD_ERROR_TEMPLATES.get(lang_key, _LOAD_ERROR_TEMPLATES["ru"])
        print(template.format(path=path, error=error))

    fallback_path = get_lang_file_path("ru")
    try:
        _STRINGS_CACHE = _read_strings(fallback_path)
    except Exception as error:
        _STRINGS_CACHE = {}
        print(_LOAD_ERROR_TEMPLATES["ru"].format(path=fallback_path, error=error))
    return _STRINGS_CACHE


class _SafeFormatDict(dict):
    def __missing__(self, key):
        return "{" + str(key) + "}"


def get_string_sync(key: str, default: Optional[Any] = None, **kwargs) -> Any:
    """Synchronous localized lookup with safe placeholder formatting."""
    global _STRINGS_CACHE
    if not _STRINGS_CACHE:
        load_strings()

    template = _STRINGS_CACHE.get(key, default if default is not None else key)
    if not isinstance(template, str):
        return template
    if kwargs:
        try:
            return template.format_map(_SafeFormatDict(kwargs))
        except (ValueError, IndexError):
            return template
    return template


def _plural_form(count: int, lang: str) -> str:
    if lang == "ru":
        number = abs(count) % 100
        if 11 <= number <= 14:
            return "MANY"
        number %= 10
        if number == 1:
            return "ONE"
        if 2 <= number <= 4:
            return "FEW"
        return "MANY"
    return "ONE" if count == 1 else "MANY"


def get_plural_sync(
    key_base: str,
    count: int,
    default: Optional[Any] = None,
    lang: Optional[str] = None,
    **kwargs,
) -> Any:
    """Resolve <KEY>_ONE/_FEW/_MANY for the configured language."""
    form = _plural_form(int(count), _configured_lang(lang))
    value = get_string_sync(f"{key_base}_{form}", default=default, **kwargs)
    if value == f"{key_base}_{form}" and default is not None:
        return default
    return value


load_strings()
