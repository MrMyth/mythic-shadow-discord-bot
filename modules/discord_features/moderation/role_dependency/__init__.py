# modules/discord_features/moderation/role_dependency/__init__.py

import asyncio
import os
from typing import List, Dict, Any, Optional
from discord.ext import commands

from settings.data_files import Files
from .rules import RoleRulesMixin
from .actions_queue import RoleActionQueueMixin
from .evaluator import RoleEvaluatorMixin
from .events import RoleEventsMixin
from .ui import RoleUIMixin, RoleRulesPaginationView, build_rules_embed, format_rule_string


class RoleDependencyModule(
    RoleRulesMixin,
    RoleActionQueueMixin,
    RoleEvaluatorMixin,
    RoleEventsMixin,
    RoleUIMixin,
    commands.Cog
):
    """
    Модуль управления зависимостями ролей в Discord.
    Автоматически синхронизирует, выдает и снимает роли по настраиваемым правилам,
    поддерживает взаимоисключающие роли, голосовые триггеры, отложенные проверки
    и защиту от лимитов Discord API через буферизованные атомарные пакетные обновления.
    """

    def __init__(self, bot):
        self.bot = bot
        self.running = False
        self.config_path = Files.ROLE_DEPENDENCY_CONFIG_PATH
        self.config_folder = getattr(Files, "ROLE_DEPENDENCIES_FOLDER", os.path.join(Files.JSON_FOLDER, "role_dependencies"))
        self.dependencies: List[Dict[str, Any]] = []
        self.compiled_dependencies: List[Dict[str, Any]] = []
        self.compiled_exclusive_dependencies: List[Dict[str, Any]] = []
        self._check_task: Optional[asyncio.Task] = None
        # (member_id, trigger_role_id) -> [Task, ...] — для отмены таймеров при снятии роли
        self._pending_delay_tasks: Dict[tuple, List[asyncio.Task]] = {}
        # Задача горячей перезагрузки конфига
        self._config_watch_task: Optional[asyncio.Task] = None
        self._full_check_task: Optional[asyncio.Task] = None
        self._aux_tasks: set[asyncio.Task] = set()
        self._reloading = False
        self._config_generation = 0

        # Очередь обновлений ролей для защиты от лимитов Discord API (Rate-Limit Buffering)
        self._role_queue: Dict[int, Dict[str, Any]] = {}
        self._queue_worker_task: Optional[asyncio.Task] = None
        self._queue_lock = asyncio.Lock()


async def setup(bot):
    cog = RoleDependencyModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, 'app'):
        bot.app.role_dependency_module = cog


__all__ = [
    "RoleDependencyModule",
    "setup",
    "RoleRulesMixin",
    "RoleActionQueueMixin",
    "RoleEvaluatorMixin",
    "RoleEventsMixin",
    "RoleUIMixin",
    "RoleRulesPaginationView",
    "build_rules_embed",
    "format_rule_string"
]
