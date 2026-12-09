# modules/discord_features/activity/user_activity/cog.py
from __future__ import annotations
import os
import asyncio
from typing import Optional

import discord
from discord.ext import commands

from settings.config import Config
from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.type_utils import _get_int_or_none, _get_int_list, _get_bool

from modules.discord_features.activity.user_activity.database import UserActivityDatabase
from modules.discord_features.activity.user_activity.logger import ActivityLogger
from modules.discord_features.activity.user_activity.roles_manager import UserActivityRolesManager
from modules.discord_features.activity.user_activity.afk_checker import AfkChecker
from modules_utils.core.suppressed_log import log_suppressed_exception


class UserActivityModule(commands.Cog):
    """Модуль для отслеживания изменений статуса, активности и управления ролями Актив/AFK."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.is_running = False

        # Подсистемы модуля
        self.db = UserActivityDatabase()
        self.roles_manager = UserActivityRolesManager(bot, self.db)
        self.activity_logger = ActivityLogger(bot)
        self.afk_checker = AfkChecker(bot, self.db, self.roles_manager)

        self._bg_task: Optional[asyncio.Task] = None
        self.config_watcher = None

    # =========================================================================
    # ЖИЗНЕННЫЙ ЦИКЛ
    # =========================================================================

    async def start(self):
        """Запускает модуль и регистрирует обработчики."""
        await self.db.init_db()

        if not self.activity_logger.channel_id:
            await send_to_any_log("warning", BotStrings.LOG_USER_ACT_USER_ACTIVITY_LOG_CHANNEL_ID, emoji=LogEmojis.WARNING)

        # Регистрация лисенеров
        self.bot.remove_listener(self.on_presence_update_activity, 'on_presence_update')
        self.bot.remove_listener(self.on_voice_state_update_activity, 'on_voice_state_update')
        self.bot.remove_listener(self.on_member_remove_activity, 'on_member_remove')
        self.bot.remove_listener(self.on_member_update_activity, 'on_member_update')
        self.bot.add_listener(self.on_presence_update_activity, 'on_presence_update')
        self.bot.add_listener(self.on_voice_state_update_activity, 'on_voice_state_update')
        self.bot.add_listener(self.on_member_remove_activity, 'on_member_remove')
        self.bot.add_listener(self.on_member_update_activity, 'on_member_update')

        if getattr(Config, "USER_ACTIVITY_SEED_EXISTING_ROLES", False):
            guild = None
            if Config.SERVER_ID:
                guild = self.bot.get_guild(Config.SERVER_ID)
            if guild is None and self.bot.guilds:
                guild = self.bot.guilds[0]
            if guild:
                seed_stats = await self.roles_manager.seed_existing_roles(guild)
                if seed_stats["active"] or seed_stats["afk"]:
                    await send_to_any_log(
                        "success",
                        BotStrings.USER_ACTIVITY_SEEDED_EXISTING_ROLES.format(
                            active=seed_stats["active"],
                            afk=seed_stats["afk"],
                        ),
                        emoji=LogEmojis.SUCCESS,
                    )

        self.is_running = True

        # Запуск фоновой проверки AFK (раз в 12 часов)
        if self.roles_manager.afk_role_id:
            self._bg_task = safe_create_task(self.afk_checker.run_loop(lambda: self.is_running))

        # Настройка ConfigWatcher для .env в корне
        try:
            from modules_utils.system.config_watcher import ConfigWatcher
            self.config_watcher = ConfigWatcher()
            root_dir = Files.PROJECT_ROOT
            self.config_watcher.watch_directory(root_dir, self.reload_config, allowed_extensions=('.env',))
            self.config_watcher.start()
        except Exception as e:
            await send_to_any_log("warning", BotStrings.LOG_USER_ACT_ENV_C4F2.format(e=e), emoji=LogEmojis.WARNING)

        log_info = str(BotStrings.USER_ACTIVITY_MODULE_STARTED)
        if self.activity_logger.channel_id:
            log_channel = self.bot.get_channel(self.activity_logger.channel_id)
            channel_info = f"'{log_channel.name}'" if log_channel else str(self.activity_logger.channel_id)
            log_info += BotStrings.USER_ACTIVITY_TRACKING_CHANNEL.format(channel=channel_info)

        await send_to_any_log("info", log_info, emoji=LogEmojis.STARTUP)

    async def _stop_afk_task(self):
        task = self._bg_task
        self._bg_task = None
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def reload_config(self):
        """Горячая перезагрузка конфигурации UserActivity из .env."""
        from dotenv import load_dotenv

        env_path = os.path.join(Files.PROJECT_ROOT, ".env")
        if os.path.exists(env_path):
            load_dotenv(env_path, override=True)

        channel_id = _get_int_or_none("USER_ACTIVITY_LOG_CHANNEL_ID")
        ignore_role_ids = _get_int_list("USER_ACTIVITY_IGNORE_ROLE_IDS", [])
        active_role_id = _get_int_or_none("ACTIVE_ROLE_ID")
        afk_role_id = _get_int_or_none("AFK_ROLE_ID")
        required_role_id = _get_int_or_none("USER_ACTIVITY_REQUIRED_ROLE_ID")
        seed_existing_roles = _get_bool("USER_ACTIVITY_SEED_EXISTING_ROLES", False)
        previous_afk_role_id = self.roles_manager.afk_role_id

        Config.USER_ACTIVITY_LOG_CHANNEL_ID = channel_id
        Config.USER_ACTIVITY_IGNORE_ROLE_IDS = ignore_role_ids
        Config.ACTIVE_ROLE_ID = active_role_id
        Config.AFK_ROLE_ID = afk_role_id
        Config.USER_ACTIVITY_REQUIRED_ROLE_ID = required_role_id
        Config.USER_ACTIVITY_SEED_EXISTING_ROLES = seed_existing_roles

        self.activity_logger.reload_config(channel_id, ignore_role_ids)
        self.roles_manager.reload_config(active_role_id, afk_role_id, required_role_id, ignore_role_ids)

        if afk_role_id != previous_afk_role_id:
            await self._stop_afk_task()
            if self.is_running and afk_role_id:
                self._bg_task = safe_create_task(self.afk_checker.run_loop(lambda: self.is_running))

        await send_to_any_log("success", BotStrings.LOG_USER_ACT_ENV, emoji=LogEmojis.SUCCESS)

    async def cog_unload(self):
        """Вызывается discord.py при выгрузке Cog — гарантирует закрытие соединения с БД."""
        await self.stop()

    async def stop(self):
        """Останавливает модуль и отписывается от событий."""
        self.is_running = False
        await self._stop_afk_task()

        if self.config_watcher:
            try:
                self.config_watcher.stop()
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/activity/user_activity/cog.py:stop")

        self.bot.remove_listener(self.on_presence_update_activity, 'on_presence_update')
        self.bot.remove_listener(self.on_voice_state_update_activity, 'on_voice_state_update')
        self.bot.remove_listener(self.on_member_remove_activity, 'on_member_remove')
        self.bot.remove_listener(self.on_member_update_activity, 'on_member_update')

        await self.db.close()
        await send_to_any_log("info", BotStrings.LOG_USER_ACT_MSG_F30B, emoji=LogEmojis.INFO)

    # =========================================================================
    # ОБРАБОТЧИКИ СОБЫТИЙ (LISTENERS)
    # =========================================================================

    async def on_member_remove_activity(self, member: discord.Member):
        """Удаляет запись об активности из базы, если участник покинул сервер."""
        if not self.is_running:
            return

        await self.db.delete_user_activity(member.id)
        self.activity_logger.cleanup_member(member.id)

        if getattr(Config, "FULL_LOG_USER_ACTIVITY", False):
            await send_to_any_log(
                "success",
                BotStrings.LOG_USER_ACT_MSG_E3CF.format(member_display_name=member.display_name),
                emoji=LogEmojis.SUCCESS
            )

    async def on_presence_update_activity(self, before: discord.Member, after: discord.Member):
        """Обработчик изменений статуса и управления ролями."""
        if not self.is_running or after.bot:
            return

        # Управление ролями (Актив / AFK)
        if after.status != discord.Status.offline:
            try:
                await self.db.update_activity(after.id)
            except Exception as e:
                try:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_USER_ACT_MSG_5995.format(e=e),
                        emoji=LogEmojis.ERROR
                    )
                except Exception as log_exc:
                    log_suppressed_exception(log_exc, "modules/discord_features/activity/user_activity/cog.py:on_presence_update_activity")
            if Config.USER_ACTIVITY_MANAGE_ROLES:
                await self.roles_manager.handle_active_role(after)

        # Логирование в канал (если включено)
        if self.activity_logger.channel_id:
            await self.activity_logger.log_presence_change(before, after)

    async def on_member_update_activity(self, before: discord.Member, after: discord.Member):
        """Обработчик обновлений участников (включая изменение ролей)."""
        if not self.is_running or after.bot:
            return

        if before.roles != after.roles:
            await self.roles_manager.handle_member_roles_changed(before, after)

    async def on_voice_state_update_activity(self, member: discord.Member, before: Any, after: Any):
        """Обработчик изменений голосового состояния — для отслеживания статуса голосового канала."""
        if not self.is_running or member.bot:
            return

        if self.activity_logger.channel_id:
            await self.activity_logger.log_voice_state_update(member, before, after)

    # =========================================================================
    # ХЕЛПЕРЫ ФОРМАТИРОВАНИЯ И ОТПРАВКИ СООБЩЕНИЙ
    # =========================================================================


async def setup(bot: commands.Bot):
    cog = UserActivityModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, 'app') and bot.app:
        bot.app.user_activity_module = cog
