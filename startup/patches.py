# startup/patches.py
# Monkey-patches for discord.py and Windows environment tuning.
# This module is imported for side-effects — patches are applied on import.
# Import AFTER loading .env, but BEFORE project modules import discord.py.
import os
import re
import sys
import asyncio
import inspect
import discord
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

# Диапазон discord.py, на котором проверены сигнатуры патчей (2.4.x … 2.7.x).
SUPPORTED_DISCORD_MIN = (2, 4, 0)
SUPPORTED_DISCORD_MAX = (2, 8, 0)  # верхняя граница не включается
WS_CONNECT_TIMEOUT_SEC = 60.0
OS_RESUME_ERRNOS = (54, 10054)          # macOS ENOTCONN / Windows WSAECONNRESET
CLOSE_CODE_NORMAL = 1000                # штатное закрытие WebSocket
CLOSE_CODE_PRIVILEGED_INTENTS = 4014    # запрошены привилегированные intents


def _parse_version(version: str) -> tuple:
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(version))
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def _has_parameter(func, name: str) -> bool:
    try:
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


# Сигнатуры Client._schedule_event / Client.connect в 2.7.1 совпадают с 2.4.x;
# вне проверенного диапазона патчи не применяем, чтобы не сломать другой API.
_discord_version = _parse_version(getattr(discord, "__version__", "0"))
_PATCHES_SUPPORTED = (
    SUPPORTED_DISCORD_MIN <= _discord_version < SUPPORTED_DISCORD_MAX
    and _has_parameter(discord.client.Client._schedule_event, "event_name")
    and _has_parameter(discord.client.Client.connect, "reconnect")
)
if not _PATCHES_SUPPORTED:
    print(str(BotStrings.LOG_PATCHES_UNSUPPORTED.format(
        version=getattr(discord, '__version__', '?'),
        min_version=".".join(str(part) for part in SUPPORTED_DISCORD_MIN),
        max_version=".".join(str(part) for part in SUPPORTED_DISCORD_MAX),
    )), file=sys.stderr)

# --- Windows Environment Optimization & Event Loop Policy ---
_is_win_env = os.getenv("IS_WINDOWS", "").lower() in ("true", "1", "yes") or \
              sys.platform.startswith("win")

if _is_win_env:
    # 1. Настройка WindowsSelectorEventLoopPolicy для предотвращения ошибок
    # 'Event loop is closed' и _ProactorBasePipeTransport.__del__ при закрытии соединений aiohttp/discord.py
    if sys.platform.startswith("win"):
        try:
            if hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/patches.py:module")

    # 2. Включение ANSI Escape Sequences (цвета в консоли) и UTF-8 кодировки для Windows консоли
    if sys.platform.startswith("win"):
        try:
            import ctypes
            # ENABLE_PROCESSED_OUTPUT (0x0001) | ENABLE_WRAP_AT_EOL_OUTPUT (0x0002) | ENABLE_VIRTUAL_TERMINAL_PROCESSING (0x0004) = 7
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/patches.py:module")

        # Принудительная установка UTF-8 для стандартных потоков вывода на Windows
        try:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            if hasattr(sys.stderr, "reconfigure"):
                sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/patches.py:module")


# --- Patch 1: _schedule_event ---
# Issue: after Client.close() discord.py sets self.loop = MISSING, but
# WebSocket events (disconnect и др.) могут ещё прийти и попытаться вызвать
# self.loop.create_task(). Патч подставляет текущий активный loop.
# Хендлер on_close удалён: события 'close' в discord.py не существует,
# отключения покрываются on_disconnect.

def _patched_schedule_event(self, coro, event_name, *args, **kwargs):
    from discord.utils import MISSING as _MISSING
    wrapped = self._run_event(coro, event_name, *args, **kwargs)
    loop = getattr(self, 'loop', _MISSING)
    if loop is _MISSING:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
    try:
        return loop.create_task(wrapped, name=f'discord.py: {event_name}')
    except Exception:
        return None

if _PATCHES_SUPPORTED:
    discord.client.Client._schedule_event = _patched_schedule_event


# --- Patch 2: connect() ---
# Issue: during initial failed connection attempt self.ws remains None,
# but ReconnectWebSocket / OSError / backoff handlers access
# self.ws.sequence, self.ws.gateway, self.ws.session_id causing:
#   'NoneType' object has no attribute 'sequence'
# The patch replaces self.ws accesses with safe fallback when self.ws is None.

async def _patched_connect(self, *, reconnect: bool = True) -> None:
    from discord.backoff import ExponentialBackoff
    from discord.gateway import DiscordWebSocket, ReconnectWebSocket
    from discord.errors import (
        GatewayNotFound, ConnectionClosed, HTTPException, PrivilegedIntentsRequired
    )
    import aiohttp as _aiohttp

    def _ws_attr(attr, default=None):
        ws = getattr(self, 'ws', None)
        if ws is None:
            return default
        return getattr(ws, attr, default)

    backoff = ExponentialBackoff()
    ws_params = {
        'initial': True,
        'shard_id': self.shard_id,
    }
    while not self.is_closed():
        try:
            coro = DiscordWebSocket.from_client(self, **ws_params)
            self.ws = await asyncio.wait_for(coro, timeout=WS_CONNECT_TIMEOUT_SEC)
            ws_params['initial'] = False
            while True:
                await self.ws.poll_event()
        except ReconnectWebSocket as e:
            import logging as _logging
            _logging.getLogger('discord.client').debug('Got a request to %s the websocket.', e.op)
            self.dispatch('disconnect')
            ws_params.update(
                sequence=_ws_attr('sequence'),
                resume=e.resume,
                session=_ws_attr('session_id'),
            )
            if e.resume:
                gw = _ws_attr('gateway')
                if gw is not None:
                    ws_params['gateway'] = gw
            continue
        except (
            OSError,
            HTTPException,
            GatewayNotFound,
            ConnectionClosed,
            _aiohttp.ClientError,
            asyncio.TimeoutError,
        ) as exc:
            self.dispatch('disconnect')
            if not reconnect:
                await self.close()
                if isinstance(exc, ConnectionClosed) and exc.code == CLOSE_CODE_NORMAL:
                    return
                raise

            if self.is_closed():
                return

            if isinstance(exc, OSError) and exc.errno in OS_RESUME_ERRNOS:
                # Resume errors used to spin without any delay, flooding the
                # gateway and starving the event loop. Use the same bounded
                # exponential backoff as ordinary reconnects, but yield through
                # asyncio.sleep so cancellation and other tasks remain responsive.
                retry = backoff.delay()
                import logging as _logging
                _logging.getLogger('discord.client').debug(
                    'Resume connection reset; attempting a reconnect in %.2fs', retry
                )
                await asyncio.sleep(retry)
                if self.is_closed():
                    return
                ws_params.update(
                    sequence=_ws_attr('sequence'),
                    gateway=_ws_attr('gateway'),
                    initial=False,
                    resume=True,
                    session=_ws_attr('session_id'),
                )
                continue

            if isinstance(exc, ConnectionClosed):
                if exc.code == CLOSE_CODE_PRIVILEGED_INTENTS:
                    raise PrivilegedIntentsRequired(exc.shard_id) from None
                if exc.code != CLOSE_CODE_NORMAL:
                    await self.close()
                    raise

            retry = backoff.delay()
            import logging as _logging
            _logging.getLogger('discord.client').exception('Attempting a reconnect in %.2fs', retry)
            await asyncio.sleep(retry)
            ws_params.update(
                sequence=_ws_attr('sequence'),
                gateway=_ws_attr('gateway'),
                resume=True,
                session=_ws_attr('session_id'),
            )

if _PATCHES_SUPPORTED:
    discord.client.Client.connect = _patched_connect
