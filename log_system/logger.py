# log_system/logger.py

import logging
import pytz
from datetime import datetime
from settings.data_files import Files
from settings.config import Config
from constants.strings import BotStrings
from constants.colors import LoggerColors
from constants.locale_mappings import DAYS_EN, DAYS_RU, MONTHS_EN, MONTHS_RU
from log_system.redaction import SecretRedactionFilter, sanitize_text


logging.SUCCESS = logging.INFO + 5
logging.addLevelName(logging.SUCCESS, "SUCCESS")


def _resolve_timezone(timezone: str | None = None):
    """Возвращает таймзону из аргумента/Config с безопасным фолбэком."""
    # Config уже импортирован наверху модуля; прочитаем значение в момент
    # создания форматтера, чтобы смена LANG/ENV не требовала переимпорта.
    candidate = timezone or getattr(Config, "TIMEZONE_REGION", None) or "Europe/Moscow"
    try:
        return pytz.timezone(candidate)
    except (pytz.UnknownTimeZoneError, TypeError, AttributeError):
        return pytz.timezone("Europe/Moscow")


class PrintLogger:
    def __init__(self):
        self.level = logging.INFO

    def setLevel(self, level):
        self.level = level

    def log(self, level, msg, exc_info=None):
        if level >= self.level:
            tb_str = ""
            if exc_info:
                import traceback
                if isinstance(exc_info, bool) and exc_info:
                    tb_str = "\n" + traceback.format_exc()
                elif isinstance(exc_info, Exception):
                    tb_str = "\n" + "".join(traceback.format_exception(type(exc_info), exc_info, exc_info.__traceback__))
                elif isinstance(exc_info, tuple) and len(exc_info) == 3:
                    tb_str = "\n" + "".join(traceback.format_exception(*exc_info))
            safe_msg = sanitize_text(msg)
            safe_tb = sanitize_text(tb_str) if tb_str else ""
            print(BotStrings.LOG_LOGGER_MSG.format(v0=datetime.now().strftime('%Y-%m-%d %H:%M:%S'), v1=logging.getLevelName(level), msg=safe_msg, tb_str=safe_tb))

    def debug(self, msg, exc_info=None):
        self.log(logging.DEBUG, msg, exc_info)

    def info(self, msg, exc_info=None):
        self.log(logging.INFO, msg, exc_info)

    def success(self, msg, exc_info=None):
        self.log(logging.SUCCESS, msg, exc_info)

    def warning(self, msg, exc_info=None):
        self.log(logging.WARNING, msg, exc_info)

    def error(self, msg, exc_info=None):
        self.log(logging.ERROR, msg, exc_info)

    def critical(self, msg, exc_info=None):
        self.log(logging.CRITICAL, msg, exc_info)


class RussianFormatter(logging.Formatter):
    def __init__(self, fmt: str | None = None, timezone: str | None = None):
        super().__init__(fmt or '[%(asctime)s] %(levelname)s - %(message)s')
        self.timezone = _resolve_timezone(timezone)

    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, self.timezone)
        locale = str(getattr(Config, "LOCALE", "ru") or "ru").lower().replace("_", "-")
        if locale.startswith("en"):
            days, months = DAYS_EN, MONTHS_EN
        else:
            days, months = DAYS_RU, MONTHS_RU
        return f"{days[dt.weekday()]}, {dt.day} {months[dt.month - 1]} {dt.year}, {dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"


class ConsoleColor:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    BLACK = "\033[30m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"


class ColoredConsoleFormatter(logging.Formatter):
    def __init__(self, fmt: str | None = None, timezone: str | None = None):
        super().__init__(fmt or '[%(asctime)s] %(levelname)s - %(message)s')
        self.timezone = _resolve_timezone(timezone)

        self.level_colors = {
            logging.DEBUG: self._hex_to_ansi(LoggerColors.DEBUG),
            logging.INFO: self._hex_to_ansi(Config.CONSOLE_INFO_COLOR, LoggerColors.INFO),
            logging.SUCCESS: self._hex_to_ansi(Config.CONSOLE_SUCCESS_COLOR, LoggerColors.SUCCESS),
            logging.WARNING: self._hex_to_ansi(Config.CONSOLE_WARNING_COLOR, LoggerColors.WARNING),
            logging.ERROR: self._hex_to_ansi(Config.CONSOLE_ERROR_COLOR, LoggerColors.ERROR),
            logging.CRITICAL: self._hex_to_ansi(LoggerColors.CRITICAL),
        }

    def format(self, record):
        formatted = super().format(record)
        color = self.level_colors.get(record.levelno, ConsoleColor.RESET)
        return f"{color}{formatted}{ConsoleColor.RESET}"

    def _hex_to_ansi(self, hex_color: str, default: str = "#FFFFFF") -> str:
        for candidate in (hex_color, default):
            if not isinstance(candidate, str) or not candidate.startswith("#") or len(candidate) != 7:
                continue
            try:
                r = int(candidate[1:3], 16)
                g = int(candidate[3:5], 16)
                b = int(candidate[5:7], 16)
                return f"\033[38;2;{r};{g};{b}m"
            except ValueError:
                continue
        return ConsoleColor.WHITE


class NoEmojiFileFormatter(RussianFormatter):
    """Форматтер для файла — не добавляет эмодзи (это делает logger_helper)."""
    pass  # Наследуем всё от RussianFormatter, так как эмодзи уже обработаны выше




# Создаём папки до инициализации логгера (Files импортирован выше)
Files.ensure_directories()

# Инициализация логгеров — отдельные логгеры для консоли и файла
if Config.DISABLE_LOGGER:
    logger_console = PrintLogger()
    logger_file = PrintLogger()
else:
    # Отдельный логгер для консоли
    logger_console = logging.getLogger("bot.console")
    logger_console.setLevel(logging.INFO)
    logger_console.propagate = False  # Не передаем родительскому логгеру
    if logger_console.hasHandlers():
        logger_console.handlers.clear()
    
    console_handler = logging.StreamHandler()
    console_handler.addFilter(SecretRedactionFilter())
    console_formatter = ColoredConsoleFormatter('[%(asctime)s] %(levelname)s - %(message)s')
    console_handler.setFormatter(console_formatter)
    logger_console.addHandler(console_handler)

    # Отдельный логгер для файла
    logger_file = logging.getLogger("bot.file")
    logger_file.setLevel(logging.INFO)
    logger_file.propagate = False  # Не передаем родительскому логгеру
    if logger_file.hasHandlers():
        logger_file.handlers.clear()
    
    from logging.handlers import RotatingFileHandler
    file_handler = RotatingFileHandler(
        Files.LOG_FILE, 
        encoding=Config.LOG_FILE_ENCODING,
        maxBytes=5 * 1024 * 1024,  # 5 MB
        backupCount=5
    )
    file_handler.addFilter(SecretRedactionFilter())
    tz_region = getattr(Config, "TIMEZONE_REGION", None)
    safe_timezone = tz_region if isinstance(tz_region, str) and tz_region else "Europe/Moscow"
    file_formatter = NoEmojiFileFormatter(timezone=safe_timezone)
    file_handler.setFormatter(file_formatter)
    logger_file.addHandler(file_handler)

    # DiscordHandler больше не добавляем — критические ошибки шлются в Discord через logger_helper

    # Отдельный логгер для упоминаний (mentions.log)
    logger_mentions = logging.getLogger("bot.mentions")
    logger_mentions.setLevel(logging.INFO)
    logger_mentions.propagate = False
    if logger_mentions.hasHandlers():
        logger_mentions.handlers.clear()

    mentions_handler = RotatingFileHandler(
        Files.MENTIONS_LOG_FILE,
        encoding=Config.LOG_FILE_ENCODING,
        maxBytes=5 * 1024 * 1024,  # 5 MB
        backupCount=5
    )
    mentions_handler.addFilter(SecretRedactionFilter())
    mentions_handler.setFormatter(NoEmojiFileFormatter(timezone=safe_timezone))
    logger_mentions.addHandler(mentions_handler)