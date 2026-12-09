# modules_utils/core/color_utils.py
from __future__ import annotations

import re
from typing import Any
from modules_utils.core.suppressed_log import log_suppressed_exception


def universal_color_parser(color_val: Any, default: int) -> int:
    """
    Универсальный парсер цвета. Корректно определяет:
    - RGB hex-коды: '#FFB300', '0xFFB300', 'FFB300', '#FFF', 'FFF', 'f00', 'aabbccff', etc.
    - Названия цветов на русском и английском (содержит "зеленый"/"зелёный", "красный", "red" и т. д.)
    - Целочисленные (decimal) значения цветов: 16757504, '16757504'
    """
    if color_val is None:
        return default

    # Если уже целое число (и не bool)
    if isinstance(color_val, int) and not isinstance(color_val, bool):
        return color_val

    # Приводим к строке и очищаем
    val_str = str(color_val).strip()
    if not val_str:
        return default

    # Попытка распарсить как чистое десятичное число в строке (например, "16757504")
    if val_str.isdigit():
        try:
            return int(val_str)
        except (ValueError, TypeError) as _exc:
            log_suppressed_exception(_exc, "modules_utils/core/color_utils.py:universal_color_parser")

    # Нормализуем для поиска по русским и английским словам:
    # убираем пробелы, дефисы, подчеркивания, приводим к нижнему регистру и заменяем ё -> е
    clean_word = val_str.lower().replace("_", "").replace("-", "").replace(" ", "").replace("ё", "е")

    color_map = {
        # Английские цвета
        "lime": 0x00ff00,
        "green": 0x2ecc71,
        "darkgreen": 0x1f8b4c,
        "lightgreen": 0x2ecc71,
        "blue": 0x3498db,
        "darkblue": 0x206694,
        "lightblue": 0x1abc9c,
        "cyan": 0x00ffff,
        "teal": 0x008080,
        "turquoise": 0x40e0d0,
        "red": 0xe74c3c,
        "darkred": 0x992d22,
        "pink": 0xe91e63,
        "hotpink": 0xff69b4,
        "fuchsia": 0xff00ff,
        "magenta": 0xe91e63,
        "purple": 0x9b59b6,
        "darkpurple": 0x71368a,
        "violet": 0x9b59b6,
        "lavender": 0xe6e6fa,
        "yellow": 0xf1c40f,
        "lemon": 0xfff700,
        "orange": 0xe67e22,
        "gold": 0xffd700,
        "silver": 0xb9bbbe,
        "bronze": 0xcd7f32,
        "copper": 0xb87333,
        "white": 0xffffff,
        "black": 0x010101,
        "gray": 0x95a5a6,
        "grey": 0x95a5a6,
        "darkgray": 0x607d8b,
        "darkgrey": 0x607d8b,
        "lightgray": 0x979c9f,
        "lightgrey": 0x979c9f,
        "charcoal": 0x36393f,
        "coral": 0xff7f50,
        "brown": 0x5c3a21,
        "chocolate": 0x7b3f00,
        "olive": 0x808000,
        "beige": 0xf5f5dc,
        "khaki": 0xf0e68c,
        "apricot": 0xfbceb1,
        "peach": 0xffe5b4,
        "emerald": 0x50c878,
        "ruby": 0xe0115f,
        "sapphire": 0x0f52ba,
        "amber": 0xffbf00,
        "mint": 0x3eb489,

        # Русские цвета
        "зеленый": 0x2ecc71,
        "темнозеленый": 0x1f8b4c,
        "светлозеленый": 0x2ecc71,
        "лайм": 0x00ff00,
        "салатовый": 0x00ff00,
        "синий": 0x3498db,
        "темносиний": 0x206694,
        "голубой": 0x1abc9c,
        "светлосиний": 0x1abc9c,
        "бирюзовый": 0x1abc9c,
        "синезеленый": 0x00ffff,
        "темнобирюзовый": 0x008080,
        "красный": 0xe74c3c,
        "темнокрасный": 0x992d22,
        "розовый": 0xe91e63,
        "яркорозовый": 0xff69b4,
        "фуксия": 0xff00ff,
        "пурпурный": 0xe91e63,
        "фиолетовый": 0x9b59b6,
        "темнофиолетовый": 0x71368a,
        "аметистовый": 0x9b59b6,
        "лавандовый": 0xe6e6fa,
        "желтый": 0xf1c40f,
        "лимонный": 0xfff700,
        "оранжевый": 0xe67e22,
        "рыжий": 0xe67e22,
        "золотой": 0xffd700,
        "золото": 0xffd700,
        "серебряный": 0xb9bbbe,
        "серебро": 0xb9bbbe,
        "бронзовый": 0xcd7f32,
        "бронза": 0xcd7f32,
        "медный": 0xb87333,
        "медь": 0xb87333,
        "белый": 0xffffff,
        "черный": 0x010101,
        "серый": 0x95a5a6,
        "темносерый": 0x607d8b,
        "светлосерый": 0x979c9f,
        "угольный": 0x36393f,
        "коралловый": 0xff7f50,
        "коричневый": 0x5c3a21,
        "бурый": 0x5c3a21,
        "шоколадный": 0x7b3f00,
        "оливковый": 0x808000,
        "бежевый": 0xf5f5dc,
        "хаки": 0xf0e68c,
        "абрикосовый": 0xfbceb1,
        "персиковый": 0xffe5b4,
        "изумрудный": 0x50c878,
        "рубиновый": 0xe0115f,
        "сапфировый": 0x0f52ba,
        "янтарный": 0xffbf00,
        "мятный": 0x3eb489,
    }

    if clean_word in color_map:
        return color_map[clean_word]

    # Разбираем как RGB: "rgb(255, 128, 0)", "255,128,0", "255 128 0"
    _rgb_m = re.match(r'^rgb\s*\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$', val_str.strip(), re.IGNORECASE)
    if not _rgb_m:
        _rgb_m = re.match(r'^(\d{1,3})\s*[,]\s*(\d{1,3})\s*[,]\s*(\d{1,3})$', val_str.strip())
    if _rgb_m:
        _r, _g, _b = int(_rgb_m.group(1)), int(_rgb_m.group(2)), int(_rgb_m.group(3))
        if all(0 <= v <= 255 for v in (_r, _g, _b)):
            return (_r << 16) | (_g << 8) | _b

    # Теперь разбираем как hex
    clean_hex = val_str.lower().strip()
    if clean_hex.startswith('#'):
        clean_hex = clean_hex[1:]
    elif clean_hex.startswith('0x'):
        clean_hex = clean_hex[2:]
    # Содержит ли только hex-символы?
    if clean_hex and all(c in '0123456789abcdef' for c in clean_hex):
        if len(clean_hex) == 6:
            try:
                return int(clean_hex, 16)
            except ValueError as _exc:
                log_suppressed_exception(_exc, "modules_utils/core/color_utils.py:universal_color_parser")
        elif len(clean_hex) == 3:
            # Превращаем f00 в ff0000
            expanded = "".join(c + c for c in clean_hex)
            try:
                return int(expanded, 16)
            except ValueError as _exc:
                log_suppressed_exception(_exc, "modules_utils/core/color_utils.py:universal_color_parser")
        elif len(clean_hex) == 8:
            # Превращаем, например, aabbccff в aabbcc
            try:
                return int(clean_hex[:6], 16)
            except ValueError as _exc:
                log_suppressed_exception(_exc, "modules_utils/core/color_utils.py:universal_color_parser")

    return default


def hex_to_color_int(hex_color: Any, default: int = 0x4568DC) -> int:
    """
    Преобразует hex-цвет (#RRGGBB) или название цвета в целое число для Discord embed.
    """
    return universal_color_parser(hex_color, default)


def parse_color_to_int(color_str: Any, default: int = 0x00FF00) -> int:
    """
    Преобразует строковое или числовое представление цвета (название цвета или hex) в int.
    """
    return universal_color_parser(color_str, default)


__all__ = [
    "universal_color_parser",
    "hex_to_color_int",
    "parse_color_to_int",
]
