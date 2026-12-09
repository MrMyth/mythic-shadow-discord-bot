# modules/discord_features/activity/user_activity/roles_manager.py
from __future__ import annotations
import time
from typing import Optional, List, Dict, Any

import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules.discord_features.activity.user_activity.database import UserActivityDatabase


class UserActivityRolesManager:
    """
    Управляет назначением и снятием ролей 'Активный' и 'AFK', проверкой обязательной роли
    и игнорируемых ролей, а также ручной синхронизацией всех участников сервера.
    """

    def __init__(self, bot: discord.Client, db: UserActivityDatabase):
        self.bot = bot
        self.db = db
        self.active_role_id: Optional[int] = getattr(Config, "ACTIVE_ROLE_ID", None)
        self.afk_role_id: Optional[int] = getattr(Config, "AFK_ROLE_ID", None)
        self.required_role_id: Optional[int] = getattr(Config, "USER_ACTIVITY_REQUIRED_ROLE_ID", None)
        self.ignore_role_ids: List[int] = getattr(Config, "USER_ACTIVITY_IGNORE_ROLE_IDS", [])

    def reload_config(
        self,
        active_role_id: Optional[int],
        afk_role_id: Optional[int],
        required_role_id: Optional[int],
        ignore_role_ids: List[int]
    ):
        """Обновление параметров ролей при горячей перезагрузке."""
        self.active_role_id = active_role_id
        self.afk_role_id = afk_role_id
        self.required_role_id = required_role_id
        self.ignore_role_ids = ignore_role_ids

    def has_ignored_role(self, member: discord.Member) -> bool:
        """Проверяет, есть ли у пользователя игнорируемые роли."""
        if not self.ignore_role_ids:
            return False
        return any(role.id in self.ignore_role_ids for role in member.roles)

    def has_required_role(self, member: discord.Member) -> bool:
        """Проверяет, есть ли у пользователя обязательная роль (если задана)."""
        if not self.required_role_id:
            return True
        return any(role.id == self.required_role_id for role in member.roles)

    async def handle_active_role(self, member: discord.Member):
        """Выдает роль 'Активный' и убирает 'AFK'."""
        if member.bot:
            return

        # Игнорируем пользователей с ролями-исключениями
        if self.has_ignored_role(member):
            return

        # Проверяем обязательную роль
        if self.required_role_id and not self.has_required_role(member):
            # Если у пользователя нет обязательной роли, убираем роли активности
            guild = member.guild
            active_role = guild.get_role(self.active_role_id) if self.active_role_id else None
            afk_role = guild.get_role(self.afk_role_id) if self.afk_role_id else None

            changed = False
            try:
                if afk_role and afk_role in member.roles:
                    await member.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_REMOVE_AFK_NO_REQ))
                    changed = True
                if active_role and active_role in member.roles:
                    await member.remove_roles(active_role, reason=str(BotStrings.ACT_REASON_REMOVE_ACTIVE_NO_REQ))
                    changed = True
                if changed:
                    await send_to_any_log(
                        "success",
                        BotStrings.LOG_USER_ACT_MSG_0103.format(member_display_name=member.display_name),
                        emoji=LogEmojis.SUCCESS
                    )
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_USER_ACT_MSG_F4FC2.format(member_display_name=member.display_name, e=e),
                    emoji=LogEmojis.ERROR
                )
            return

        guild = member.guild
        active_role = guild.get_role(self.active_role_id) if self.active_role_id else None
        afk_role = guild.get_role(self.afk_role_id) if self.afk_role_id else None

        changed = False
        try:
            if afk_role and afk_role in member.roles:
                await member.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_CAME_ONLINE))
                changed = True

            if active_role and active_role not in member.roles:
                await member.add_roles(active_role, reason=str(BotStrings.ACT_REASON_ACTIVE_ONLINE))
                changed = True

            if changed:
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_USER_ACT_MSG_237F.format(member_display_name=member.display_name),
                    emoji=LogEmojis.SUCCESS
                )
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_USER_ACT_MSG_5FE3.format(member_display_name=member.display_name, e=e),
                emoji=LogEmojis.ERROR
            )

    async def handle_member_roles_changed(self, before: discord.Member, after: discord.Member):
        """Обрабатывает смену ролей участника (например, снятие обязательной роли)."""
        if after.bot or not Config.USER_ACTIVITY_MANAGE_ROLES:
            return

        if after.status != discord.Status.offline:
            await self.handle_active_role(after)
        else:
            # Если статус оффлайн, но роли изменились (например сняли обязательную роль),
            # проверяем обязательную роль и снимаем активный/AFK если её нет.
            if self.required_role_id and not self.has_required_role(after):
                guild = after.guild
                active_role = guild.get_role(self.active_role_id) if self.active_role_id else None
                afk_role = guild.get_role(self.afk_role_id) if self.afk_role_id else None

                changed = False
                try:
                    if afk_role and afk_role in after.roles:
                        await after.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_REMOVE_AFK_REQ_REMOVED))
                        changed = True
                    if active_role and active_role in after.roles:
                        await after.remove_roles(active_role, reason=str(BotStrings.ACT_REASON_REMOVE_ACTIVE_REQ_REMOVED))
                        changed = True
                    if changed:
                        await send_to_any_log(
                            "success",
                            BotStrings.LOG_USER_ACT_MSG_D9D0.format(after_display_name=after.display_name),
                            emoji=LogEmojis.SUCCESS
                        )
                except Exception as e:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_USER_ACT_MSG_A836.format(after_display_name=after.display_name, e=e),
                        emoji=LogEmojis.ERROR
                    )

    async def sync_all_members_activity(self, guild: discord.Guild) -> Dict[str, Any]:
        """
        Принудительная ручная синхронизация ролей активности (Активный/AFK) для всех участников сервера.
        Возвращает словарь с результатами синхронизации.
        """
        stats = {
            "total_checked": 0,
            "active_assigned": 0,
            "afk_assigned": 0,
            "roles_removed_no_req": 0,
            "ignored": 0,
            "errors": 0,
            "no_change": 0
        }

        afk_role = guild.get_role(self.afk_role_id) if self.afk_role_id else None
        active_role = guild.get_role(self.active_role_id) if self.active_role_id else None

        if not afk_role and not active_role:
            raise ValueError(str(BotStrings.ACT_REASON_ROLES_NOT_CONFIGURED))

        afk_days = Config.AFK_DAYS_THRESHOLD
        if afk_days is None or afk_days <= 0:
            afk_days = 180
        afk_seconds = afk_days * 24 * 3600
        current_time = int(time.time())

        activity_map = await self.db.get_all_activity_map()
        online_ids = []

        for member in guild.members:
            if member.bot:
                continue

            stats["total_checked"] += 1

            # 1. Проверяем игнорируемые роли
            if self.has_ignored_role(member):
                stats["ignored"] += 1
                continue

            # 2. Проверяем обязательную роль
            if self.required_role_id and not self.has_required_role(member):
                removed = False
                try:
                    if afk_role and afk_role in member.roles:
                        await member.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_REMOVE_AFK_NO_REQ_FORCE))
                        removed = True
                    if active_role and active_role in member.roles:
                        await member.remove_roles(active_role, reason=str(BotStrings.ACT_REASON_REMOVE_ACTIVE_NO_REQ_FORCE))
                        removed = True
                    if removed:
                        stats["roles_removed_no_req"] += 1
                    else:
                        stats["no_change"] += 1
                except Exception as e:
                    stats["errors"] += 1
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_USER_ACT_MSG_C31B.format(member_display_name=member.display_name, e=e),
                        emoji=LogEmojis.ERROR
                    )
                continue

            # 3. Обработка ролей в зависимости от статуса (офлайн/онлайн)
            if member.status == discord.Status.offline:
                last_seen = activity_map.get(member.id)
                if last_seen and (current_time - last_seen) > afk_seconds:
                    if afk_role:
                        try:
                            changed = False
                            if afk_role not in member.roles:
                                await member.add_roles(afk_role, reason=BotStrings.ACT_REASON_AFK_OFFLINE_DAYS_MANUAL.format(days=afk_days))
                                changed = True
                            if active_role and active_role in member.roles:
                                await member.remove_roles(active_role, reason=str(BotStrings.ACT_REASON_SYNC_TO_AFK))
                                changed = True
                            if changed:
                                stats["afk_assigned"] += 1
                            else:
                                stats["no_change"] += 1
                        except Exception as e:
                            stats["errors"] += 1
                            await send_to_any_log(
                                "error",
                                BotStrings.LOG_USER_ACT_AFK_3EB5.format(member_display_name=member.display_name, e=e),
                                emoji=LogEmojis.ERROR
                            )
                    else:
                        stats["no_change"] += 1
                else:
                    stats["no_change"] += 1
            else:
                online_ids.append(member.id)
                try:
                    changed = False
                    if afk_role and afk_role in member.roles:
                        await member.remove_roles(afk_role, reason=str(BotStrings.ACT_REASON_CAME_ONLINE_MANUAL))
                        changed = True
                    if active_role and active_role not in member.roles:
                        await member.add_roles(active_role, reason=str(BotStrings.ACT_REASON_ACTIVE_ONLINE_MANUAL))
                        changed = True
                    if changed:
                        stats["active_assigned"] += 1
                    else:
                        stats["no_change"] += 1
                except Exception as e:
                    stats["errors"] += 1
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_USER_ACT_MSG_A10D.format(member_display_name=member.display_name, e=e),
                        emoji=LogEmojis.ERROR
                    )

        if online_ids:
            await self.db.update_activity_batch(online_ids)

        return stats

    async def seed_existing_roles(self, guild: discord.Guild) -> Dict[str, int]:
        stats = {"active": 0, "afk": 0, "skipped": 0}
        if not guild:
            return stats
        if not await self.db.is_empty():
            return stats

        active_role = guild.get_role(self.active_role_id) if self.active_role_id else None
        afk_role = guild.get_role(self.afk_role_id) if self.afk_role_id else None
        if not active_role and not afk_role:
            return stats

        afk_days = Config.AFK_DAYS_THRESHOLD
        if afk_days is None or afk_days <= 0:
            afk_days = 180
        now = int(time.time())
        afk_last_seen = now - (afk_days * 24 * 3600) - 1
        records = []

        for member in guild.members:
            if member.bot:
                continue
            if self.has_ignored_role(member):
                stats["skipped"] += 1
                continue
            if self.required_role_id and not self.has_required_role(member):
                stats["skipped"] += 1
                continue

            has_afk = bool(afk_role and afk_role in member.roles)
            has_active = bool(active_role and active_role in member.roles)
            if has_afk:
                records.append((member.id, afk_last_seen))
                stats["afk"] += 1
            elif has_active:
                records.append((member.id, now))
                stats["active"] += 1

        if records:
            await self.db.seed_activity_batch(records)
        return stats
