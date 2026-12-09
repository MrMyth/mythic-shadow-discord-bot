# modules/discord_features/moderation/role_dependency/evaluator.py

import asyncio
import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, StartupEmojis
from constants.strings import BotStrings


class RoleEvaluatorMixin:
    """Миксин для оценки соответствия ролей участников правилам и периодических фоновых проверок."""

    async def _delayed_chain_check(self, member: discord.Member, _depth: int = 0):
        """Перепроверяет правила для участника после паузы для обеспечения цепочек зависимостей."""
        if _depth >= 5:
            await send_to_any_log("warning",
                BotStrings.LOG_ROLE_DEP_MSG_ACD7.format(_depth=_depth, member_display_name=member.display_name),
                emoji=LogEmojis.WARNING)
            return
        await asyncio.sleep(1.5)  # Даем Discord время обновить данные
        try:
            guild = member.guild
            # Пытаемся получить свежие данные участника
            latest_member = guild.get_member(member.id)
            if not latest_member:
                latest_member = await guild.fetch_member(member.id)
            
            if latest_member:
                await self.check_member_roles(latest_member, _chain_depth=_depth + 1)
        except Exception as e:
            await send_to_any_log("warning", BotStrings.LOG_ROLE_DEP_MSG_B727.format(member_display_name=member.display_name, e=e), emoji=LogEmojis.WARNING)

    async def check_member_roles(self, member: discord.Member, _chain_depth: int = 0):
        """Проверяет роли участника на соответствие всем зависимостям."""
        current_role_ids = {role.id for role in member.roles}
        is_in_voice = member.voice is not None and member.voice.channel is not None
        
        # --- Проверка взаимоисключающих ролей при полной/периодической проверке ---
        for c_exc in self.compiled_exclusive_dependencies:
            req_ids = c_exc.get("required_role_ids", set())
            if req_ids and not (req_ids & current_role_ids):
                # У участника нет обязательной роли для применения этого правила взаимоисключения
                continue

            group_ids = c_exc["group_ids"]
            present_in_group = group_ids & current_role_ids
            if len(present_in_group) > 1:
                ordered_ids = c_exc["ordered_ids"]
                winner = next((r for r in ordered_ids if r in present_in_group), next(iter(present_in_group)))
                roles_to_strip = present_in_group - {winner}
                if roles_to_strip:
                    strip_actions = {
                        "add_roles_ids": [],
                        "remove_roles_ids": list(roles_to_strip),
                        "remove_all_other_roles": False
                    }
                    comment = c_exc["raw_dep"].get("comment") or str(BotStrings.ROLE_DEP_COMMENT_EXCLUSIVE)
                    await self.apply_actions_compiled(
                        member,
                        strip_actions,
                        BotStrings.ROLE_DEP_REASON_RESOLVE_EXCLUSIVE.format(winner=winner, comment=comment),
                        trigger_role_ids=group_ids,
                        _chain_depth=_chain_depth
                    )
                    current_role_ids -= roles_to_strip

        for c_dep in self.compiled_dependencies:
            trigger_ids = c_dep["trigger_ids"]
            voice_or_role = c_dep.get("voice_or_role", False)
            required_role_ids = c_dep.get("required_role_ids", set())

            # Проверяем обязательную роль на уровне правила
            if required_role_ids and not (required_role_ids & current_role_ids):
                # Если у пользователя нет обязательной роли, у него не должно быть никаких целевых ролей этого правила
                roles_to_strip = set()
                roles_to_strip.update(c_dep["on_add"].get("add_roles_ids", []))
                roles_to_strip.update(c_dep["on_voice_join"].get("add_roles_ids", []))
                roles_to_remove = [rid for rid in roles_to_strip if rid in current_role_ids]
                if roles_to_remove:
                    strip_actions = {
                        "add_roles_ids": [],
                        "remove_roles_ids": roles_to_remove,
                        "remove_all_other_roles": False
                    }
                    await self.apply_actions_compiled(member, strip_actions, str(BotStrings.ROLE_DEP_REASON_STRIP_NO_REQUIRED), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                continue

            has_trigger = bool(trigger_ids & current_role_ids)

            if voice_or_role:
                # В режиме voice_or_role:
                # 1. on_add / on_remove основаны строго на наличии самой триггерной роли.
                if has_trigger:
                    actions = c_dep["on_add"]
                    await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_HAS_TRIGGER_VOR), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                else:
                    actions = c_dep["on_remove"]
                    await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_NO_TRIGGER_VOR), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)

                # 2. on_voice_join / on_voice_leave срабатывают по условию OR: (has_trigger или is_in_voice)
                if has_trigger or is_in_voice:
                    voice_actions = c_dep.get("on_voice_join")
                    if voice_actions:
                        await self.apply_actions_compiled(member, voice_actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_VOICE_OR_TRIGGER), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                else:
                    voice_actions = c_dep.get("on_voice_leave")
                    if voice_actions:
                        await self.apply_actions_compiled(member, voice_actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_VOICE_LEAVE_VOR), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
            else:
                # Стандартный режим
                if has_trigger:
                    actions = c_dep["on_add"]
                    await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_HAS_TRIGGER), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                    
                    # Проверка войсовой роли
                    if is_in_voice:
                        voice_actions = c_dep.get("on_voice_join")
                        if voice_actions:
                            await self.apply_actions_compiled(member, voice_actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_IN_VOICE), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                    else:
                        voice_actions = c_dep.get("on_voice_leave")
                        if voice_actions:
                            await self.apply_actions_compiled(member, voice_actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_NOT_IN_VOICE), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                else:
                    actions = c_dep["on_remove"]
                    await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_NO_TRIGGER), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)
                    
                    # Если триггера нет, но пользователь в войсе или нет — на всякий случай очищаем/применяем on_voice_leave
                    voice_actions = c_dep.get("on_voice_leave")
                    if voice_actions:
                        await self.apply_actions_compiled(member, voice_actions, str(BotStrings.ROLE_DEP_REASON_PERIODIC_CLEAN_VOICE), trigger_role_ids=trigger_ids, _chain_depth=_chain_depth)

    async def run_full_check(self):
        """Принудительно выполняет полную проверку участников во всех отслеживаемых гильдиях."""
        try:
            guild = None
            if Config.SERVER_ID:
                guild = self.bot.get_guild(Config.SERVER_ID)
                if guild:
                    try:
                        await guild.fetch_roles()
                        # Запускаем проверку утерянных ролей
                        await self.validate_rules_against_guild(guild)
                    except Exception as e:
                        await send_to_any_log("warning", BotStrings.LOG_ROLE_DEP_MSG_A339.format(e=e), emoji=LogEmojis.WARNING)
            
            # Логируем пример одного из правил для контекста
            if self.dependencies:
                example_rule = self.format_rule(self.dependencies[0], guild)
                await send_to_any_log("info", BotStrings.LOG_ROLE_DEP_MSG_2136.format(StartupEmojis_BLUE_DIAMOND=StartupEmojis.BLUE_DIAMOND, example_rule=example_rule), emoji=LogEmojis.INFO, targets=["console", "file"])

            for target_guild in self.bot.guilds:
                if Config.SERVER_ID and target_guild.id != Config.SERVER_ID:
                    continue
                
                # Оптимизация получения участников:
                if self.bot.intents.members and Config.ENABLE_GUILD_CHUNKING and not target_guild.chunked:
                    try:
                        await target_guild.chunk()
                    except Exception as e:
                        await send_to_any_log("info", BotStrings.LOG_ROLE_DEP_FETCH_MEMBERS.format(e=e), emoji=LogEmojis.INFO, targets=["console"])
                
                if target_guild.members and len(target_guild.members) > 1:
                    members_to_check = target_guild.members
                else:
                    members_to_check = []
                    async for m in target_guild.fetch_members(limit=None):
                        members_to_check.append(m)
                
                # Проверяем участников
                for idx, member in enumerate(members_to_check):
                    if not self.running:
                        break
                    await self.check_member_roles(member)
                    
                    # Даем передышку циклу событий asyncio каждые 100 проверок, а в остальных случаях моментально уступаем (0 секунд)
                    if idx % 100 == 0:
                        await asyncio.sleep(0.1)
                    else:
                        await asyncio.sleep(0)
                        
            await send_to_any_log("success", BotStrings.LOG_ROLE_DEP_MSG_65D1, emoji=LogEmojis.SUCCESS)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_0158.format(e=e), emoji=LogEmojis.ERROR)

    async def _background_check_task(self):
        """Фоновая задача для периодической проверки всех участников."""
        await self.bot.wait_until_ready()
        
        while self.running:
            interval = Config.ROLE_DEPENDENCY_CHECK_INTERVAL
            if interval is None or interval <= 0:
                interval = 1800

            await send_to_any_log("info", BotStrings.LOG_ROLE_DEP_MSG_227C.format(v0=len(self.dependencies)), emoji=LogEmojis.INFO)
            await self.run_full_check()
            
            # Ждем интервал ПОСЛЕ завершения проверки
            await asyncio.sleep(interval)
