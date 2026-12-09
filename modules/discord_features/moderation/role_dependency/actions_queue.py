# modules/discord_features/moderation/role_dependency/actions_queue.py

import asyncio
from typing import Dict, Any, Optional
import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception


_MAX_QUEUE_ATTEMPTS = 5
_RETRY_BASE_SECONDS = 1.0
_RETRY_MAX_SECONDS = 30.0


class RoleActionQueueMixin:
    """Миксин для буферизованной очереди изменений ролей с защитой от рейт-лимитов Discord API."""

    async def apply_actions_compiled(
        self,
        member: discord.Member,
        actions: Dict[str, Any],
        reason: str,
        trigger_role_ids: set = None,
        _chain_depth: int = 0,
        audit_context: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Добавляет намеченные действия (изменение ролей) в буферизованную очередь для защиты от лимитов Discord API."""
        if member.bot or getattr(self, "_reloading", False):
            return False
        generation = getattr(self, "_config_generation", 0)

        roles_to_add_ids = actions.get("add_roles_ids", [])
        roles_to_remove_ids = actions.get("remove_roles_ids", [])
        remove_all_others = actions.get("remove_all_other_roles", False)

        if not roles_to_add_ids and not roles_to_remove_ids and not remove_all_others:
            return False

        current_role_ids = {role.id for role in member.roles}

        # БЫСТРЫЙ ВЫХОД: Пытаемся оценить, нужны ли какие-то изменения вообще
        if not remove_all_others:
            needs_add = any(rid not in current_role_ids for rid in roles_to_add_ids)
            needs_remove = any(rid in current_role_ids for rid in roles_to_remove_ids)
            if not needs_add and not needs_remove:
                return False

        # Добавляем в буферизованную очередь
        async with self._queue_lock:
            if generation != getattr(self, "_config_generation", 0) or getattr(self, "_reloading", False):
                return False
            member_id = member.id
            if member_id not in self._role_queue:
                self._role_queue[member_id] = {
                    "member": member,
                    "roles_to_add_ids": set(),
                    "roles_to_remove_ids": set(),
                    "remove_all_other_roles": False,
                    "reasons": [],
                    "trigger_role_ids": set(),
                    "audit_contexts": [],
                    "max_chain_depth": 0,
                    "retry_count": 0,
                    "next_attempt": 0.0
                }
            
            entry = self._role_queue[member_id]
            # Всегда держим актуальный объект участника
            entry["member"] = member
            entry["roles_to_add_ids"].update(roles_to_add_ids)
            entry["roles_to_remove_ids"].update(roles_to_remove_ids)
            if remove_all_others:
                entry["remove_all_other_roles"] = True
            entry["reasons"].append(reason)
            if trigger_role_ids:
                entry["trigger_role_ids"].update(trigger_role_ids)
            if audit_context:
                entry["audit_contexts"].append(audit_context)
            entry["max_chain_depth"] = max(entry["max_chain_depth"], _chain_depth)

            # Санитарное разрешение коллизий (если одну и ту же роль просят выдать и забрать одновременно)
            # В этом случае приоритет отдается выдаче роли
            entry["roles_to_remove_ids"].difference_update(entry["roles_to_add_ids"])
            return True

    async def _queue_worker_loop(self):
        """Фоновый воркер для постепенного и безопасного применения изменений ролей."""
        await self.bot.wait_until_ready()
        while self.running:
            try:
                entry = None
                wait_seconds = 0.15

                async with self._queue_lock:
                    if self._role_queue:
                        now = asyncio.get_running_loop().time()
                        member_id = next(
                            (
                                uid for uid, queued in self._role_queue.items()
                                if queued.get("next_attempt", 0.0) <= now
                            ),
                            None,
                        )
                        if member_id is not None:
                            entry = self._role_queue.pop(member_id)
                        else:
                            next_attempt = min(
                                queued.get("next_attempt", now)
                                for queued in self._role_queue.values()
                            )
                            wait_seconds = max(0.05, next_attempt - now)

                if entry is not None:
                    try:
                        await self._execute_queued_update(entry)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        await self._requeue_failed_update(entry, e)

                await asyncio.sleep(wait_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                try:
                    await send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_8444.format(e=e), emoji=LogEmojis.ERROR)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/actions_queue.py:_queue_worker_loop")
                await asyncio.sleep(1.0)

    async def _log_trap_update_failure(self, entry: Dict[str, Any], member: discord.Member, error: Exception):
        """Логирует ошибку ban-роли только после неудачного фактического member.edit."""
        for context in entry.get("audit_contexts", []):
            if context.get("kind") != "protection_trap":
                continue
            if isinstance(error, discord.Forbidden):
                message = BotStrings.LOG_PROTECTION_MSG_950A.format(
                    ban_role_id=context["role_id"], member=member
                )
            else:
                message = BotStrings.LOG_PROTECTION_MSG_F447.format(
                    ban_role_id=context["role_id"], member=member, e=error
                )
            await send_to_any_log("error", message, emoji=LogEmojis.ERROR)

    async def _execute_queued_update(self, entry: Dict[str, Any]):
        """Выполняет пакетное изменение ролей в ОДИН атомарный API-запрос к Discord через api edit."""
        member = entry["member"]
        guild = member.guild
        
        # Получаем свежие данные участника, чтобы избежать конфликтов и затирания сторонних ролей
        updated_member = guild.get_member(member.id)
        if not updated_member:
            try:
                updated_member = await guild.fetch_member(member.id)
            except discord.NotFound:
                return
                
        member = updated_member
        entry["member"] = member
        roles_to_add_ids = entry["roles_to_add_ids"]
        roles_to_remove_ids = entry["roles_to_remove_ids"]
        remove_all_others = entry["remove_all_other_roles"]
        normalized_trigger_ids = entry["trigger_role_ids"]
        
        new_roles = []
        added_roles = []
        removed_roles = []
        
        # Предварительно находим объекты ролей для выдачи
        role_objects_to_add = {}
        for r_id in roles_to_add_ids:
            role = guild.get_role(r_id)
            if role:
                role_objects_to_add[r_id] = role

        bot_top_role = guild.me.top_role if (guild.me and hasattr(guild.me, 'top_role')) else None

        for role in member.roles:
            if role.is_default():
                new_roles.append(role)
                continue
                
            # Проверяем, можем ли мы физически управлять (снимать) этой ролью
            # Роли, которые мы не можем снимать, мы обязаны оставить, чтобы не получить Forbidden
            can_manage = True
            if bot_top_role:
                can_manage = (role < bot_top_role)
            if role.managed or role.is_premium_subscriber():
                can_manage = False

            if remove_all_others:
                # Оставляем роль только если ее нужно выдать по ходу,
                # либо если она является триггером правила (чтобы не снять триггерную роль, инициировавшую всё),
                # либо если мы физически не можем её снять (чтобы избежать Forbidden)
                if role.id in roles_to_add_ids or role.id in normalized_trigger_ids or not can_manage:
                    new_roles.append(role)
                else:
                    removed_roles.append(role)
            else:
                if role.id in roles_to_remove_ids and can_manage:
                    removed_roles.append(role)
                else:
                    new_roles.append(role)
                    
        # Добавляем новые роли, которых еще нет у участника
        for role in role_objects_to_add.values():
            if role not in new_roles:
                new_roles.append(role)
                added_roles.append(role)
                
        # Если ролевой состав не изменился, запрос делать не нужно
        old_ids = {r.id for r in member.roles}
        new_ids = {r.id for r in new_roles}
        if old_ids == new_ids:
            return
            
        # Устраняем дубликаты причин и собираем audit log
        unique_reasons = list(set(entry["reasons"]))
        combined_reason = ", ".join(unique_reasons)

        try:
            # Атомарный апдейт в один HTTP-запрос!
            await member.edit(roles=new_roles, reason=f"RoleDependencyModule: {combined_reason}")

            # Успех trap-роли подтверждается только после фактического member.edit.
            added_role_ids = {role.id for role in added_roles}
            for context in entry.get("audit_contexts", []):
                if context.get("kind") != "protection_trap" or context["role_id"] not in added_role_ids:
                    continue
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_PROTECTION_MSG_71E0.format(
                        role_name=context["role_name"],
                        ban_role_id=context["role_id"],
                        member=member,
                        member_id=member.id,
                        v0=context["channel_name"],
                        message_content=context["message_content"],
                    ),
                    emoji=LogEmojis.WARNING,
                )

            # Логируем результаты
            if added_roles:
                await send_to_any_log("success", BotStrings.LOG_ROLE_DEP_MSG.format(v0=', '.join([r.name for r in added_roles]), member_display_name=member.display_name, combined_reason=combined_reason), emoji=LogEmojis.SUCCESS)
            if removed_roles:
                await send_to_any_log("success", BotStrings.LOG_ROLE_DEP_MSG_7A4F.format(v0=', '.join([r.name for r in removed_roles]), member_display_name=member.display_name, combined_reason=combined_reason), emoji=LogEmojis.SUCCESS)
                
            # Запускаем цепочку последующих зависимостей (один раз на все изменения)
            task = safe_create_task(self._delayed_chain_check(member, _depth=entry["max_chain_depth"]))
            if task is not None:
                self._aux_tasks.add(task)
                task.add_done_callback(self._aux_tasks.discard)
            
        except asyncio.CancelledError:
            raise
        except discord.Forbidden as exc:
            await self._log_trap_update_failure(entry, member, exc)
            await self._requeue_failed_update(entry, exc, member.display_name)
        except Exception as e:
            await self._log_trap_update_failure(entry, member, e)
            await self._requeue_failed_update(entry, e, member.display_name)

    async def _requeue_failed_update(self, entry: Dict[str, Any], error, member_display_name: str = None):
        """Возвращает неудачное обновление в очередь с ограниченным backoff."""
        attempt = entry.get("retry_count", 0) + 1
        display_name = member_display_name or entry["member"].display_name

        if isinstance(error, discord.Forbidden):
            message = BotStrings.LOG_ROLE_DEP_MSG_E1DD.format(member_display_name=display_name)
        else:
            error_text = f"{error} (attempt {attempt}/{_MAX_QUEUE_ATTEMPTS})"
            message = BotStrings.LOG_ROLE_DEP_MSG_BFB5.format(member_display_name=display_name, e=error_text)
        try:
            await send_to_any_log("error", message, emoji=LogEmojis.ERROR)
        except Exception as log_exc:
            log_suppressed_exception(log_exc, "modules/discord_features/moderation/role_dependency/actions_queue.py:_requeue_failed_update")

        if attempt >= _MAX_QUEUE_ATTEMPTS:
            return

        delay = min(_RETRY_MAX_SECONDS, _RETRY_BASE_SECONDS * (2 ** (attempt - 1)))
        entry["retry_count"] = attempt
        entry["next_attempt"] = asyncio.get_running_loop().time() + delay

        async with self._queue_lock:
            existing = self._role_queue.get(entry["member"].id)
            if existing is None:
                self._role_queue[entry["member"].id] = entry
                return

            existing["roles_to_add_ids"].update(entry["roles_to_add_ids"])
            existing["roles_to_remove_ids"].update(entry["roles_to_remove_ids"])
            existing["roles_to_remove_ids"].difference_update(existing["roles_to_add_ids"])
            existing["remove_all_other_roles"] |= entry["remove_all_other_roles"]
            existing["reasons"].extend(entry["reasons"])
            existing["trigger_role_ids"].update(entry["trigger_role_ids"])
            existing["audit_contexts"].extend(entry.get("audit_contexts", []))
            existing["max_chain_depth"] = max(existing["max_chain_depth"], entry["max_chain_depth"])
            existing["retry_count"] = max(existing.get("retry_count", 0), attempt)
            existing["next_attempt"] = max(existing.get("next_attempt", 0.0), entry["next_attempt"])

    async def _process_delayed_check(self, member: discord.Member, delay_config: Dict[str, Any], context: str, task_key: tuple = None):
        """Выполняет проверку через заданный интервал времени с использованием скомпилированных данных."""
        try:
            wait_seconds = delay_config.get("wait_seconds", 0.0)
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
            
            # Переполучаем участника, чтобы данные были актуальными
            guild = member.guild
            member = guild.get_member(member.id)
            if not member:
                return

            missing_role_id = delay_config.get("missing_role_id")
            required_role_id = delay_config.get("required_role_id")
            
            should_apply = False
            role_ids = {r.id for r in member.roles}
            
            # Если указана missing_role_id — условие срабатывает, если этой роли НЕТ
            if missing_role_id is not None:
                if missing_role_id not in role_ids:
                    should_apply = True
            
            # Если указана required_role_id — условие срабатывает, если эта роль ЕСТЬ
            elif required_role_id is not None:
                if required_role_id in role_ids:
                    should_apply = True
            
            # Если не указано условий — просто применяем действия
            else:
                should_apply = True

            if should_apply:
                await self.apply_actions_compiled(member, delay_config["actions"], BotStrings.ROLE_DEP_REASON_DELAY_INTERVAL.format(context=context, wait_seconds=wait_seconds))
        except asyncio.CancelledError:
            # Задача была отменена (триггерная роль снята до срабатывания) — это штатная ситуация
            raise
        finally:
            # Самоочистка из словаря после завершения (успешного или отменённого)
            if task_key and task_key in self._pending_delay_tasks:
                current = asyncio.current_task()
                tasks = self._pending_delay_tasks[task_key]
                if current in tasks:
                    tasks.remove(current)
                if not tasks:
                    self._pending_delay_tasks.pop(task_key, None)
