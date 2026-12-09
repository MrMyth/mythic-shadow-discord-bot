# startup/error_handler.py
# Глобальный обработчик необработанных исключений.
# Внешних зависимостей нет (stdlib + локальный suppressed_log) — устанавливается
# до загрузки основной части проекта.
import logging
import os
import re
import sys
import time
import traceback
from urllib.parse import quote

from modules_utils.core.suppressed_log import log_suppressed_exception
from log_system.redaction import sanitize_text

HEADLESS_ERROR_PAUSE_SEC = 60

_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(access_token|access_token_vk|token|api[_-]?key|apikey|secret|password|passwd|pwd|authorization|signature|sig)"
    r"([\"']?\s*[:=]\s*[\"']?)([^\s,&;\"'}]+)"
)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[^\s,\"']+")
_WEBHOOK_TOKEN_RE = re.compile(r"(?i)(https?://[^\s\"']*?/webhooks/\d+/)[^\s/\"']+")
_VK_TOKEN_RE = re.compile(r"\bvk1\.[as]\.[A-Za-z0-9_-]+")


def sanitize_error(value) -> str:
    """Return diagnostic text without credentials, tokens, or signed URLs."""
    text = str(value) if value is not None else ""
    text = sanitize_text(text)
    text = _BEARER_RE.sub(r"\1***", text)
    text = _SENSITIVE_ASSIGNMENT_RE.sub(r"\1\2***", text)
    text = _WEBHOOK_TOKEN_RE.sub(r"\1***", text)
    text = _VK_TOKEN_RE.sub("***", text)

    # Exact configured values also cover tokens that do not have a recognizable
    # prefix. Import lazily: this module is installed before dependency checks.
    secret_values = set()
    try:
        from settings.config import Config
        for attr in (
            "DISCORD_BOT_TOKEN", "VK_TOKEN", "VK_SERVICE_TOKEN", "YOUTUBE_API_KEY",
            "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET", "TRELLO_API_KEY",
        ):
            secret = getattr(Config, attr, None)
            if isinstance(secret, str) and len(secret) >= 4:
                secret_values.add(secret)
    except Exception:
        pass
    for name in os.environ:
        if re.search(r"(?i)(token|secret|password|api[_-]?key|webhook)", name):
            secret = os.environ.get(name)
            if secret and len(secret) >= 4:
                secret_values.add(secret)
    for secret in sorted(secret_values, key=len, reverse=True):
        text = text.replace(secret, "***")
        text = text.replace(quote(secret, safe=""), "***")
    return text


def _unexpected_command_message() -> str:
    """Localized generic response; internal exception details never reach users."""
    fallback = "An unexpected error occurred. Please try again later."
    try:
        from constants.strings import BotStrings
        from settings.config import Config
        if str(getattr(Config, "LOCALE", "ru")).lower().startswith("en"):
            fallback = "An unexpected error occurred. Please try again later."
        else:
            fallback = "Произошла непредвиденная ошибка. Попробуйте позже."
        return str(BotStrings.get("ERROR_HANDLER_UNEXPECTED_COMMAND", default=fallback))
    except Exception:
        return fallback


def _is_unknown_interaction(error) -> bool:
    try:
        import discord
        from discord import app_commands
        if isinstance(error, (discord.NotFound, app_commands.CommandNotFound)):
            return True
        return isinstance(error, discord.HTTPException) and getattr(error, "status", None) == 404
    except Exception:
        return False


async def _log_unexpected_error(source: str, error) -> None:
    details = sanitize_error(error) or type(error).__name__
    message = f"Unexpected {source} error ({type(error).__name__}): {details}"
    logging.getLogger(__name__).error(message)
    try:
        from constants.emojis import LogEmojis
        from log_system.logger_helper import send_to_any_log
        await send_to_any_log(
            "error", message, emoji=LogEmojis.ERROR, targets=["console", "file"]
        )
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/error_handler.py:_log_unexpected_error")


async def _send_interaction_error(interaction, message: str) -> None:
    """Send once, using an ephemeral followup if the interaction was acknowledged."""
    try:
        import discord
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except (discord.NotFound, discord.InteractionResponded):
        return
    except discord.HTTPException as exc:
        # Unknown/expired interactions and already-acknowledged responses are
        # normal races; retrying would create duplicate responses.
        if getattr(exc, "status", None) in (400, 404) or getattr(exc, "code", None) in (40060, 10062):
            return
        log_suppressed_exception(exc, "startup/error_handler.py:_send_interaction_error")
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/error_handler.py:_send_interaction_error")


def register_error_handlers(bot) -> None:
    """Install fallback prefix and application-command error handlers.

    Command/Cog-local handlers still run first. These callbacks only handle
    errors that would otherwise be silently ignored by discord.py.
    """
    async def on_command_error(ctx, error, /):
        try:
            from discord.ext import commands
            if isinstance(error, commands.CommandNotFound):
                return
            command = getattr(ctx, "command", None)
            if command is not None and command.has_error_handler():
                return
            cog = getattr(ctx, "cog", None)
            if cog is not None and cog.has_error_handler():
                return
            command_name = getattr(command, "qualified_name", None) or getattr(ctx, "invoked_with", "unknown")
            await _log_unexpected_error(f"prefix command {command_name}", error)
            message = _unexpected_command_message()
            interaction = getattr(ctx, "interaction", None)
            if interaction is not None:
                await _send_interaction_error(interaction, message)
            else:
                try:
                    await ctx.send(message)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "startup/error_handler.py:on_command_error")
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/error_handler.py:on_command_error")

    async def on_app_command_error(interaction, error, /):
        if _is_unknown_interaction(error):
            logging.getLogger(__name__).debug(
                "Ignoring unknown interaction/command: %s", sanitize_error(error)
            )
            return
        command = getattr(interaction, "command", None)
        command_name = getattr(command, "qualified_name", None) or "unknown"
        await _log_unexpected_error(f"application command {command_name}", error)
        await _send_interaction_error(interaction, _unexpected_command_message())

    # Direct assignment replaces discord.py's default no-op logger without
    # bypassing Command.dispatch_error/Cog error handlers.
    bot.on_command_error = on_command_error
    bot.tree.on_error = on_app_command_error


def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    # Внешних зависимостей нет: log_suppressed_exception — локальный модуль проекта.
    # Строки локализуем лениво, если проект уже загружен.
    crit = "!!!"
    title = "CRITICAL ERROR ON STARTUP OR EXECUTION:"
    type_line = f"Error Type: {exc_type.__name__}"
    message_line = f"Message: {sanitize_error(exc_value)}"
    stack_line = "FULL STACKTRACE:"
    paused = "CONSOLE WINDOW PAUSED FOR DIAGNOSTICS (STARTUP ERROR)."
    press_enter = "Press Enter to close this window..."
    headless_line = f"HEADLESS MODE: waiting {HEADLESS_ERROR_PAUSE_SEC} seconds before exit (stdin is not a TTY)."
    try:
        from constants.strings import BotStrings
        title = str(BotStrings.LOG_ERROR_HANDLER_TITLE)
        type_line = BotStrings.LOG_ERROR_HANDLER_TYPE.format(type=exc_type.__name__)
        message_line = BotStrings.LOG_ERROR_HANDLER_MESSAGE.format(message=sanitize_error(exc_value))
        stack_line = str(BotStrings.LOG_ERROR_HANDLER_STACK)
        paused = str(BotStrings.LOG_ERROR_HANDLER_PAUSED)
        press_enter = str(BotStrings.LOG_ERROR_HANDLER_PRESS_ENTER)
        headless_line = BotStrings.LOG_ERROR_HANDLER_HEADLESS.format(seconds=HEADLESS_ERROR_PAUSE_SEC)
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/error_handler.py:handle_exception")

    print("\n" + crit * 20)
    print(f"{crit} {title}")
    print(crit * 20)
    print(type_line)
    print(message_line)
    print(f"\n{stack_line}")
    formatted_traceback = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    print(sanitize_error(formatted_traceback), end="")
    print(crit * 20)

    print("\n" + "=" * 60)
    if sys.stdin is not None and sys.stdin.isatty():
        print(paused)
        print(press_enter)
    else:
        print(headless_line)
    print("=" * 60)

    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input()
        except Exception:
            pass  # сбой ввода не должен заменять исходное исключение
    else:
        # Под планировщиком/редиректом input() сразу вернёт EOF — держим окно
        # доступным для диагностики фиксированным сном.
        time.sleep(HEADLESS_ERROR_PAUSE_SEC)

    # Необработанное исключение уже даёт код 1, но хук могут вызвать и вручную —
    # завершаемся явно, чтобы код выхода гарантированно был ненулевым.
    raise SystemExit(1)


def install_exception_hook():
    """Устанавливает handle_exception как глобальный обработчик исключений."""
    sys.excepthook = handle_exception
