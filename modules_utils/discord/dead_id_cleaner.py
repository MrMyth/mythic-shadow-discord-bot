# modules_utils/discord/dead_id_cleaner.py
"""Очистка «мёртвых» ID из конфигов/списков защиты.

Conservative-подход: ID удаляется ТОЛЬКО когда это ОДНОЗНАЧНО доказано.
Любая неопределённость (нет клиента, нет доступа, сетевая ошибка, временный
сбой Discord) трактуется как «ID жив» — лучше оставить лишний ID, чем удалить
валидный канал/роль.

Поддерживаемые случаи «мёртвого» ID:
  * канал/тема/пост форума удалён -> discord.NotFound при fetch_channel;
  * невалидный числовой ID -> int() не проходит или id <= 0;
  * роль удалена -> guild.fetch_role -> discord.NotFound;
  * канал/роль не найдены ни в одном известном guild при локальном поиске.

НЕ считается «мёртвым»:
  * discord.Forbidden (объект есть, но боту не видно/нет прав);
  * discord.HTTPException / aiohttp-ошибки / asyncio.TimeoutError (временно);
  * недоступный Discord-клиент.
"""
from __future__ import annotations

import asyncio
from typing import Any, Iterable, Optional, Set

import discord

from modules_utils.core.suppressed_log import log_suppressed_exception

_CONTEXT = "modules_utils/discord/dead_id_cleaner.py"


def _coerce_id(raw: Any) -> Optional[int]:
    """int id из JSON-значения или None, если не валидный положительный id."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() and raw > 0 else None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            value = int(s)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None
    return None


def _client_from_bot(bot: Any) -> Any:
    """Достаёт реальный discord.Client (как в notification_dispatcher)."""
    if bot is None:
        return None
    manager = getattr(getattr(bot, "app", None), "discord_bot", None) or getattr(bot, "discord_bot", None)
    return getattr(manager, "bot", None) or manager or bot


def _iter_guilds(client: Any):
    guilds = getattr(client, "guilds", None)
    if not guilds:
        return
    for guild in guilds:
        yield guild


async def channel_exists(client: Any, channel_id: Any) -> bool:
    """True, если канал/тема жив ИЛИ его существование НЕЛЬЗЯ опровергнуть.

    False ТОЛЬКО при однозначном отсутствии: discord.NotFound или невалидный id.
    """
    cid = _coerce_id(channel_id)
    if cid is None:
        return False
    if client is None:
        return True  # нечем проверять — не удаляем

    # 1) локальный кэш
    get_channel = getattr(client, "get_channel", None)
    if callable(get_channel):
        try:
            if get_channel(cid) is not None:
                return True
        except Exception as exc:  # noqa: BLE001
            log_suppressed_exception(exc, f"{_CONTEXT}:get_channel")

    # 2) через guild-кэш (threads/forum posts часто не в client.get_channel)
    for guild in _iter_guilds(client):
        for getter_name in ("get_channel", "get_thread"):
            getter = getattr(guild, getter_name, None)
            if not callable(getter):
                continue
            try:
                if getter(cid) is not None:
                    return True
            except Exception as exc:  # noqa: BLE001
                log_suppressed_exception(exc, f"{_CONTEXT}:guild.{getter_name}")

    # 3) запрос к API. Различаем NotFound vs Forbidden/HTTP.
    fetch_channel = getattr(client, "fetch_channel", None)
    if not callable(fetch_channel):
        return True  # нечем подтвердить отсутствие — не удаляем
    try:
        await fetch_channel(cid)
        return True
    except discord.NotFound:
        return False
    except discord.Forbidden:
        return True  # объект есть, просто нет доступа
    except (TypeError, ValueError):
        return False
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001  (HTTPException, aiohttp, таймауты...)
        log_suppressed_exception(exc, f"{_CONTEXT}:fetch_channel")
        return True


async def role_exists(client: Any, role_id: Any) -> bool:
    """True, если роль жива ИЛИ её существование НЕЛЬЗЯ опровергнуть."""
    rid = _coerce_id(role_id)
    if rid is None:
        return False
    if client is None:
        return True

    for guild in _iter_guilds(client):
        get_role = getattr(guild, "get_role", None)
        if callable(get_role):
            try:
                if get_role(rid) is not None:
                    return True
            except Exception as exc:  # noqa: BLE001
                log_suppressed_exception(exc, f"{_CONTEXT}:guild.get_role")

    # Ни в одном известном guild нет -> пытаемся подтвердить через API.
    for guild in _iter_guilds(client):
        fetch_role = getattr(guild, "fetch_role", None)
        if not callable(fetch_role):
            continue
        try:
            await fetch_role(rid)
            return True
        except discord.NotFound:
            continue  # пробуем следующий guild
        except discord.Forbidden:
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log_suppressed_exception(exc, f"{_CONTEXT}:guild.fetch_role")
            return True  # неопределённость — не удаляем

    # Нет ни одного guild, в котором роль можно подтвердить через API.
    # Локально её тоже не нашли выше. Если guild'ов вообще нет — не удаляем.
    if not any(True for _ in _iter_guilds(client)):
        return True
    # Были guild'ы с fetch_role, нигде не найдено и NotFound получен.
    # Если ни один guild не поддерживал fetch_role — не удаляем.
    if not any(callable(getattr(g, "fetch_role", None)) for g in _iter_guilds(client)):
        return True
    return False


async def prune_dead_channel_ids(
    client_or_bot: Any,
    ids: Iterable[Any],
    *,
    concurrency: int = 5,
) -> Set[int]:
    """Возвращает только ЖИВЫЕ id-каналов. Невалидные/мёртвые (`NotFound`) отброшены.

    Неопределённые случаи (нет доступа/ошибки сети) сохраняются.
    """
    client = _client_from_bot(client_or_bot)
    coerced = [cid for raw in ids if (cid := _coerce_id(raw)) is not None]
    if not coerced:
        return set()

    semaphore = asyncio.Semaphore(max(1, concurrency))
    alive: Set[int] = set()

    async def _check(cid: int) -> None:
        async with semaphore:
            if await channel_exists(client, cid):
                alive.add(cid)

    await asyncio.gather(*(_check(cid) for cid in set(coerced)))
    return alive


async def prune_dead_role_ids(
    client_or_bot: Any,
    ids: Iterable[Any],
    *,
    concurrency: int = 5,
) -> Set[int]:
    """Возвращает только ЖИВЫЕ id-ролей."""
    client = _client_from_bot(client_or_bot)
    coerced = [rid for raw in ids if (rid := _coerce_id(raw)) is not None]
    if not coerced:
        return set()

    semaphore = asyncio.Semaphore(max(1, concurrency))
    alive: Set[int] = set()

    async def _check(rid: int) -> None:
        async with semaphore:
            if await role_exists(client, rid):
                alive.add(rid)

    await asyncio.gather(*(_check(rid) for rid in set(coerced)))
    return alive
