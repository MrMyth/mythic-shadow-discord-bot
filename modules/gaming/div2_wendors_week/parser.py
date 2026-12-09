# modules/gaming/div2_wendors_week/parser.py
from __future__ import annotations
import re
from typing import Optional
import aiohttp
from bs4 import BeautifulSoup

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception
from constants.base import BROWSER_USER_AGENT

# Подпись даты может меняться в зависимости от локали/вёрстки сайта.
# Внешний API parse_date_from_html остаётся прежним: возвращаем строку даты.
_LAST_UPDATED_RE = re.compile(
    r"(?:last\s+updat(?:ed|e)|updated|обновлено)\s*[:：\-–—]?\s*([^\n\r<]{1,120})",
    re.IGNORECASE,
)
# get_text(" ", strip=True) склеивает страницу в одну строку, поэтому захват
# после метки нужно дополнительно сужать до самой даты, иначе в date_key
# попадёт весь соседний текст страницы и каждый чих сайта станет «обновлением».
_DATE_VALUE_RE = re.compile(
    r"(\d{1,4}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+[^\W\d_]{3,}\s*,?\s*\d{4}"
    r"|[^\W\d_]{3,}\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4})",
    re.IGNORECASE,
)


class VendorsWeekParser:
    """
    Получает страницу еженедельного сброса торговцев и извлекает дату Last updated:.
    Только HTTP; без Selenium.
    """

    @staticmethod
    def parse_date_from_html(html: str) -> Optional[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            # Сначала пробуем регулярку: она покрывает "Last updated:", "Updated:" и
            # русский вариант "Обновлено:" без привязки к регистру и пунктуации.
            match = _LAST_UPDATED_RE.search(soup.get_text(" ", strip=True))
            if match:
                value = match.group(1).strip(" \t\r\n-–—:")
                date_match = _DATE_VALUE_RE.search(value)
                if date_match:
                    return date_match.group(1).strip()
                # Явной даты нет — не возвращаем «хвост» страницы, идём к
                # точному поиску по текстовым узлам ниже.

            # Fallback на исходный точный вариант (если текст разбит тегами).
            for tag in soup.find_all(string=lambda t: t and "Last updated:" in t):
                text = tag.strip()
                if "Last updated:" in text:
                    return text.split("Last updated:")[-1].strip()
            for el in soup.find_all(True):
                if el.string and "Last updated:" in el.string:
                    return el.string.split("Last updated:")[-1].strip()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/gaming/div2_wendors_week/parser.py:parse_date_from_html")
        return None

    @classmethod
    async def get_last_updated_date(cls, url: str) -> Optional[str]:
        html = None
        try:
            from modules_utils.net.http_client import HttpClient
            headers = {"User-Agent": BROWSER_USER_AGENT}
            result = await HttpClient.get(
                url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
                suppress_errors=False,
            )
            if isinstance(result, str):
                html = result
        except Exception as e:
            await send_to_any_log(
                "warning",
                BotStrings.DIV2_WW_FETCH_ERROR.format(url=url, error=e),
                emoji=LogEmojis.WARNING,
            )
            return None

        if not html:
            await send_to_any_log(
                "warning",
                BotStrings.DIV2_WW_FETCH_ERROR.format(url=url, error="empty response"),
                emoji=LogEmojis.WARNING,
            )
            return None
        return cls.parse_date_from_html(html)
