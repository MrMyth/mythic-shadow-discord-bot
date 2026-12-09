# modules/discord_features/activity/user_activity/afk_checker.py
from __future__ import annotations
import asyncio
import time

import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules.discord_features.activity.user_activity.database import UserActivityDatabase
from modules.discord_features.activity.user_activity.roles_manager import UserActivityRolesManager


class AfkChecker:
    """
    Фоновый цикл периодической проверки участников сервера на AFK (длительный офлайн).
    Запускается с интервалом раз в 12 часов.
    """

    def __init__(
        self,
        bot: discord.Client,
        db: UserActivityDatabase,
        roles_manager: UserActivityRolesManager
    ):
        self.bot = bot
        self.db = db
        self.roles_manager = roles_manager

    @staticmethod
    def _can_manage_role(guild: discord.Guild, role: discord.Role) -> bool:
        bot_member = guild.me
        if not bot_member or not bot_member.guild_permissions.manage_roles:
            return False
        if bot_member.id == guild.owner_id:
            return True
        return (
            not role.managed
            and not role.is_premium_subscriber()
            and role < bot_member.top_role
        )

    async def run_loop(self, is_running_fn):
        """Основной цикл проверки AFK-статуса."""
        await self.bot.wait_until_ready()
        await asyncio.sleep(30)

        afk_days = Config.AFK_DAYS_THRESHOLD
        if afk_days is None or afk_days <= 0:
            afk_days = 180
        afk_seconds = afk_days * 24 * 3600

        while is_running_fn():
            try:
                guild = self.bot.get_guild(Config.SERVER_ID)
                if not guild:
                    await asyncio.sleep(60)
                    continue

                afk_role_id = self.roles_manager.afk_role_id
                active_role_id = self.roles_manager.active_role_id

                afk_role = guild.get_role(afk_role_id) if afk_role_id else None
                active_role = guild.get_role(active_role_id) if active_role_id else None

                if not afk_role:
                    await asyncio.sleep(3600)
                    continue

                current_time = int(time.time())
                activity_map = await self.db.get_all_activity_map()
                online_ids = []

                for member in guild.members:
                    if member.bot:
                        continue

                    # Игнорируем пользователей с ролями-исключениями
                    if self.roles_manager.has_ignored_role(member):
                        continue

                    # Если задана обязательная роль, и у пользователя её нет - пропускаем и снимаем роли активности
                    if self.roles_manager.required_role_id and not self.roles_manager.has_required_role(member):
                        if Config.USER_ACTIVITY_MANAGE_ROLES:
                            try:
                                removed = False
                                if afk_role and afk_role in member.roles:
                                    await member.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_REMOVE_AFK_NO_REQ))
                                    removed = True
                                if active_role and active_role in member.roles:
                                    await member.remove_roles(active_role, reason=str(BotStrings.ACT_REASON_REMOVE_ACTIVE_NO_REQ))
                                    removed = True
                                if removed:
                                    await send_to_any_log(
                                        "success",
                                        BotStrings.LOG_USER_ACT_MSG.format(member_display_name=member.display_name),
                                        emoji=LogEmojis.SUCCESS
                                    )
                            except Exception as e:
                                await send_to_any_log(
                                    "error",
                                    BotStrings.LOG_USER_ACT_MSG_F4FC.format(member_display_name=member.display_name, e=e),
                                    emoji=LogEmojis.ERROR
                                )
                        continue

                    # Если пользователь не в сети сейчас
                    if member.status == discord.Status.offline:
                        last_seen = activity_map.get(member.id)
                        if last_seen and (current_time - last_seen) > afk_seconds:
                            needs_afk = bool(afk_role and afk_role not in member.roles)
                            needs_active_removed = bool(active_role and active_role in member.roles)
                            if Config.USER_ACTIVITY_MANAGE_ROLES and afk_role and (needs_afk or needs_active_removed):
                                try:
                                    if needs_afk and not self._can_manage_role(member.guild, afk_role):
                                        raise RuntimeError(str(BotStrings.LOG_USER_ACT_ROLE_UNMANAGEABLE_AFK))
                                    if needs_active_removed and not self._can_manage_role(member.guild, active_role):
                                        raise RuntimeError(str(BotStrings.LOG_USER_ACT_ROLE_UNMANAGEABLE_ACTIVE))

                                    # Сохраняем порядок остальных ролей и выполняем
                                    # добавление AFK + снятие Active одним API-запросом.
                                    new_roles = [
                                        role for role in member.roles
                                        if not role.is_default() and not (needs_active_removed and role == active_role)
                                    ]
                                    if needs_afk:
                                        new_roles.append(afk_role)
                                    await member.edit(
                                        roles=new_roles,
                                        reason=str(BotStrings.ACT_REASON_AUTO_TO_AFK),
                                    )
                                    await send_to_any_log(
                                        "success",
                                        BotStrings.LOG_USER_ACT_AFK_401E.format(member_display_name=member.display_name, Config_AFK_DAYS_THRESHOLD=afk_days),
                                        emoji=LogEmojis.SUCCESS
                                    )
                                except Exception as e:
                                    await send_to_any_log(
                                        "error",
                                        BotStrings.LOG_USER_ACT_AFK_637D.format(member_display_name=member.display_name, e=e),
                                        emoji=LogEmojis.ERROR
                                    )
                    else:
                        # В сети: запоминаем для пачки
                        online_ids.append(member.id)

                        # Если у него была роль AFK, но он в сети - восстанавливаем
                        if Config.USER_ACTIVITY_MANAGE_ROLES and afk_role and afk_role in member.roles:
                            await self.roles_manager.handle_active_role(member)

                # Массово обновляем активность онлайн-пользователей
                if online_ids:
                    await self.db.update_activity_batch(online_ids)

            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_USER_ACT_AFK.format(e=e), emoji=LogEmojis.ERROR)

            await asyncio.sleep(12 * 3600)  # Проверка раз в 12 часов
