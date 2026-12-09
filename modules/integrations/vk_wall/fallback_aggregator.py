# modules/integrations/vk_wall/fallback_aggregator.py
import asyncio
import time
from typing import Set, Optional
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task


class VKGroupTokenFallbackAggregator:
    """
    Агрегатор сообщений о штатном переключении групп VK с локального токена сообщества
    на общий пользовательский токен для wall.get.

    Вместо вывода отдельных предупреждений (WARNING) для каждой группы,
    собирает группы в течение окна дебаунса и выводит одну сводную запись уровня INFO
    со списком групп.
    """
    _pending_groups: Set[str] = set()
    _flush_task: Optional[asyncio.Task] = None
    _first_add_time: float = 0.0

    @classmethod
    def add_group(cls, group_name: str, debounce_delay: float = 3.5, max_delay: float = 12.0) -> None:
        """
        Регистрирует группу, для которой потребовался fallback к общему токену.
        Запускает или продлевает окно дебаунса.
        """
        if not group_name:
            return

        cls._pending_groups.add(group_name)
        now = time.time()
        if cls._first_add_time == 0.0:
            cls._first_add_time = now

        time_elapsed = now - cls._first_add_time
        remaining_max = max(0.5, max_delay - time_elapsed)
        effective_delay = min(debounce_delay, remaining_max)

        if cls._flush_task and not cls._flush_task.done():
            if time_elapsed + debounce_delay <= max_delay:
                cls._flush_task.cancel()
                cls._flush_task = safe_create_task(
                    cls._flush_after_delay(effective_delay),
                    name="vk_token_fallback_flush"
                )
        else:
            cls._flush_task = safe_create_task(
                cls._flush_after_delay(effective_delay),
                name="vk_token_fallback_flush"
            )

    @classmethod
    async def _flush_after_delay(cls, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return

        await cls.flush_now()

    @classmethod
    async def flush_now(cls) -> None:
        """Немедленно отправляет накопленный лог со списком групп на уровне INFO."""
        if not cls._pending_groups:
            cls._first_add_time = 0.0
            cls._flush_task = None
            return

        groups = sorted(list(cls._pending_groups))
        cls._pending_groups.clear()
        cls._first_add_time = 0.0
        cls._flush_task = None

        group_names_str = ", ".join(groups)
        await send_to_any_log(
            "info",
            BotStrings.VK_MONITOR_LOCAL_TOKEN_FALLBACK.format(name=group_names_str, groups=group_names_str),
            emoji=LogEmojis.INFO
        )

    @classmethod
    def reset(cls) -> None:
        """Сброс состояния агрегатора."""
        if cls._flush_task and not cls._flush_task.done():
            cls._flush_task.cancel()
        cls._flush_task = None
        cls._pending_groups.clear()
        cls._first_add_time = 0.0
