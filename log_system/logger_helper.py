# log_system/logger_helper.py

import logging
import sys
import traceback
from settings.config import Config
from typing import Literal, List, Any
from log_system.logger import logger_console, logger_file  # Отдельные логгеры для каждого назначения
from log_system.redaction import sanitize_text
from modules_utils.core.suppressed_log import log_suppressed_exception

try:
    import logging as _logging
    _logger_mentions = _logging.getLogger("bot.mentions")
except Exception:
    _logger_mentions = None


# Подстроки для фильтрации логов. Русские варианты оставлены для обратной
# совместимости со старыми логами, английские — для работы при смене языка.
RESTART_LOG_KEYWORDS = ("перезапуск", "restart", "reboot")
DISCORD_INTERNAL_KEYWORDS = (
    "discord.com", "discord api", "send_to_channel",
    "send_restore_alert", "discordlogger",
    "сетевой сбой при отправке", "network error while sending",
    "network failure while sending", "семафор", "semaphore",
)
RATE_LIMIT_KEYWORDS = (
    "429", "rate limit", "too many requests",
    "слишком много запросов", "retry after", "error_code: 6",
)


def _matches_any(message: str, keywords) -> bool:
    lowered = message.lower()
    return any(keyword in lowered for keyword in keywords)


def send_log_to_console(level: str, message: str, emoji: str = "", exc_info: Any = None):
    """Отправляет лог в консоль с эмодзи (если не отключено)."""
    message = sanitize_text(message)
    if not Config.DISABLE_EMOJI_CONSOLE and emoji:
        message = f"{emoji} {message}"
    if level == "success":
        logger_console.log(logging.SUCCESS, message, exc_info=exc_info)
    else:
        getattr(logger_console, level)(message, exc_info=exc_info)  # ← пишется только в консоль
    
def send_log_to_file(level: str, message: str, emoji: str = "", exc_info: Any = None):
    """Отправляет лог в файл с эмодзи (если не отключено)."""
    message = sanitize_text(message)
    if not Config.DISABLE_EMOJI_FILE and emoji:
        message = f"{emoji} {message}"
    if level == "success":
        logger_file.log(logging.SUCCESS, message, exc_info=exc_info)
    else:
        getattr(logger_file, level)(message, exc_info=exc_info)  # ← пишется только в файл

def send_log_to_mentions_file(message: str):
    """Записывает событие с упоминанием в отдельный лог-файл mentions.log."""
    try:
        if _logger_mentions:
            _logger_mentions.info(sanitize_text(message))
    except Exception as _exc:
        log_suppressed_exception(_exc, "log_system/logger_helper.py:send_log_to_mentions_file")

async def send_log_to_discord(level: str, message: str, emoji: str = "", exc_info: Any = None):
    """Отправляет лог в Discord с эмодзи (если не отключено)."""
    # Если бот отключен — вообще не стучимся в Discord
    if Config.DISABLE_BOT:
        return

    message = sanitize_text(message)
    # НЕ отправляем уведомления о перезапуске в Discord
    if _matches_any(message, RESTART_LOG_KEYWORDS):
        return
        
    if not Config.DISABLE_EMOJI_DISCORD and emoji:
        message = f"{emoji} {message}"
    
    # Локальный импорт для разрыва цикла
    from log_system.discord_logger import DiscordLogger

    # Если Discord недоступен (активна пауза Circuit Breaker из-за сетевых сбоев) — не пытаемся отправлять
    if not DiscordLogger.is_available():
        return

    # Защита от зацикливания: если сама ошибка связана со сбоем соединения с Discord API или логгером
    if _matches_any(message, DISCORD_INTERNAL_KEYWORDS):
        return
    
    # Если это критическая ошибка, системный сбой или обычная ошибка — используем специальное уведомление
    if level in ("error", "critical"):
        # Проверяем, не является ли это рейт-лимитом (чтобы не спамить тегом роли)
        is_rate_limit = _matches_any(message, RATE_LIMIT_KEYWORDS)
        
        # Если это критическая ошибка — всегда тегаем. 
        # Если обычная ошибка — тегаем только если это НЕ рейт-лимит.
        should_mention = (level == "critical") or (level == "error" and not is_rate_limit)
        
        traceback_str = None
        if exc_info:
            try:
                if isinstance(exc_info, bool) and exc_info:
                    tb_str = traceback.format_exc()
                elif isinstance(exc_info, Exception):
                    tb_str = "".join(traceback.format_exception(type(exc_info), exc_info, exc_info.__traceback__))
                elif isinstance(exc_info, tuple) and len(exc_info) == 3:
                    tb_str = "".join(traceback.format_exception(*exc_info))
                else:
                    tb_str = ""
                
                if tb_str:
                    # Sanitize before truncation so a secret crossing the
                    # truncation boundary cannot survive as a partial value.
                    tb_str = sanitize_text(tb_str)
                    # Ограничиваем traceback последними 1000 символами
                    if len(tb_str) > 1000:
                        tb_str = "...\n" + tb_str[-1000:]
                    traceback_str = f"```py\n{tb_str}```"
            except Exception as _exc:
                log_suppressed_exception(_exc, "log_system/logger_helper.py:send_log_to_discord")
        
        await DiscordLogger.send_restore_alert(
            message,
            mention=should_mention,
            traceback_str=sanitize_text(traceback_str) if traceback_str else None,
        )
    elif level == "warning" and Config.DISCORD_LOG_WARNINGS:
        await DiscordLogger.send_warning_alert(message)
    else:
        # Информационные и отключённые предупреждения не шлём во избежание спама
        pass


async def send_to_any_log(
    level: Literal["debug", "info", "success", "warning", "error", "critical"],
    message: str,
    emoji: str = "",
    targets: List[Literal["console", "file", "discord"]] = None,
    exc_info: Any = None
):
    """
    Универсальная точка входа для логирования.
    Распределяет сообщение по указанным каналам.
    """
    message = sanitize_text(message)
    if exc_info is None:
        if level in ("error", "critical"):
            # Если мы находимся в блоке except, автоматически получаем текущее исключение
            active_exc = sys.exc_info()
            if active_exc[0] is not None:
                exc_info = active_exc

    if targets is None:
        targets = ["console", "file", "discord"]

    # Для сообщений о перезапуске отправляем ТОЛЬКО в консоль и файл
    if _matches_any(message, RESTART_LOG_KEYWORDS):
        targets = ["console", "file"]

    if "console" in targets:
        send_log_to_console(level, message, emoji, exc_info=exc_info)

    if "file" in targets:
        send_log_to_file(level, message, emoji, exc_info=exc_info)

    if "discord" in targets:
        # В Discord отправляем ошибки и включённые предупреждения
        await send_log_to_discord(level, message, emoji, exc_info=exc_info)
