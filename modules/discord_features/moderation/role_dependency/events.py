# modules/discord_features/moderation/role_dependency/events.py

import asyncio
import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, StartupEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_utils import resolve_discord_channel


class RoleEventsMixin:
    """Миксин слушателей событий Discord (роли, войс, выход участников) и управления жизненным циклом."""

    @staticmethod
    async def _cancel_and_wait(task):
        if task is None:
            return
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _cancel_all_pending_tasks(self) -> int:
        cancelled = 0
        while self._pending_delay_tasks:
            for task_key in list(self._pending_delay_tasks):
                cancelled += await self._cancel_pending_tasks(task_key)
        return cancelled

    async def _cancel_aux_tasks(self):
        while self._aux_tasks:
            tasks = list(self._aux_tasks)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._aux_tasks.difference_update(tasks)

    async def _stop_queue_worker(self):
        task = self._queue_worker_task
        self._queue_worker_task = None
        await self._cancel_and_wait(task)

    async def _cancel_pending_tasks(self, task_key) -> int:
        """Отменяет задачи по ключу и дожидается их завершения.

        Ранее запись удалялась из словаря до отмены: если между pop() и cancel()
        успевала появиться новая задача с тем же ключом, логика самоочистки
        могла работать с уже чужим списком. Теперь сначала берём снимок,
        отменяем/ожидаем задачи и только потом аккуратно чистим словарь.
        """
        pending = [t for t in self._pending_delay_tasks.get(task_key, ()) if t is not None]
        if not pending:
            self._pending_delay_tasks.pop(task_key, None)
            return 0

        cancelled = 0
        for task in pending:
            if not task.done() and task.cancel():
                cancelled += 1

        await asyncio.gather(*pending, return_exceptions=True)

        tasks = self._pending_delay_tasks.get(task_key)
        if tasks is not None:
            for task in pending:
                if task in tasks:
                    tasks.remove(task)
            if not tasks:
                self._pending_delay_tasks.pop(task_key, None)
        return cancelled

    async def on_member_update(self, before: discord.Member, after: discord.Member):
        """Обработчик изменения ролей участника."""
        if not self.running or self._reloading:
            return

        # Проверяем, включена ли моментальная проверка при выдаче/изменении ролей
        if not getattr(Config, 'ROLE_DEPENDENCY_IMMEDIATE_CHECK', True):
            return

        # Проверяем, изменились ли роли
        if before.roles == after.roles:
            return

        before_role_ids = {role.id for role in before.roles}
        after_role_ids = {role.id for role in after.roles}

        added_roles = after_role_ids - before_role_ids
        removed_roles = before_role_ids - after_role_ids

        # --- Обработка взаимоисключающих ролей при добавлении ---
        if added_roles:
            for c_exc in self.compiled_exclusive_dependencies:
                req_ids = c_exc.get("required_role_ids", set())
                # Правило взаимоисключения работает только если у участника есть требуемая роль (если она указана)
                if req_ids and not (req_ids & after_role_ids):
                    continue

                group_ids = c_exc["group_ids"]
                newly_added_in_group = added_roles & group_ids
                if newly_added_in_group:
                    current_in_group = after_role_ids & group_ids
                    conflicting_roles = current_in_group - newly_added_in_group
                    if len(newly_added_in_group) > 1:
                        ordered_ids = c_exc["ordered_ids"]
                        kept = next((r for r in ordered_ids if r in newly_added_in_group), next(iter(newly_added_in_group)))
                        conflicting_roles.update(newly_added_in_group - {kept})
                    
                    if conflicting_roles:
                        strip_actions = {
                            "add_roles_ids": [],
                            "remove_roles_ids": list(conflicting_roles),
                            "remove_all_other_roles": False
                        }
                        comment = c_exc["raw_dep"].get("comment") or str(BotStrings.ROLE_DEP_COMMENT_EXCLUSIVE)
                        reason_msg = BotStrings.ROLE_DEP_MUTUAL_EXCLUDE_REASON.format(comment=comment)
                        await self.apply_actions_compiled(
                            after,
                            strip_actions,
                            reason_msg,
                            trigger_role_ids=group_ids
                        )
                elif req_ids and (req_ids & added_roles):
                    # Была добавлена требуемая роль — разрешаем существующий конфликт ролей группы
                    current_in_group = after_role_ids & group_ids
                    if len(current_in_group) > 1:
                        ordered_ids = c_exc["ordered_ids"]
                        kept = next((r for r in ordered_ids if r in current_in_group), next(iter(current_in_group)))
                        conflicting_roles = current_in_group - {kept}
                        if conflicting_roles:
                            strip_actions = {
                                "add_roles_ids": [],
                                "remove_roles_ids": list(conflicting_roles),
                                "remove_all_other_roles": False
                            }
                            comment = c_exc["raw_dep"].get("comment") or str(BotStrings.ROLE_DEP_COMMENT_EXCLUSIVE)
                            reason_msg = BotStrings.ROLE_DEP_MUTUAL_EXCLUDE_ON_REQUIRED.format(comment=comment)
                            await self.apply_actions_compiled(
                                after,
                                strip_actions,
                                reason_msg,
                                trigger_role_ids=group_ids
                            )

        # Уведомление об отсутствии ролей
        if Config.ENABLE_NO_ROLE_NOTIFICATION and len(after.roles) <= 1 and not after.bot:
            if len(before.roles) > 1:
                async def _send_no_role_notification_with_delay(member_id: int, guild_id: int):
                    # Задержка, чтобы исключить ложные срабатывания при кике, бане или выходе с сервера
                    await asyncio.sleep(3)
                    guild = self.bot.get_guild(guild_id)
                    if not guild:
                        return
                    member = guild.get_member(member_id)
                    if not member:
                        return
                    if len(member.roles) > 1:
                        return
                    
                    channel_id = Config.GLOBAL_LOG_CHANNEL_ID
                    if channel_id:
                        try:
                            channel = await resolve_discord_channel(self.bot, channel_id)
                        except (TypeError, ValueError, discord.HTTPException):
                            channel = None
                        if channel:
                            notify_role_mention = ""
                            if Config.NO_ROLE_NOTIFICATION_ROLE_ID:
                                notify_role = guild.get_role(Config.NO_ROLE_NOTIFICATION_ROLE_ID)
                                if notify_role:
                                    notify_role_mention = f"{notify_role.mention} "

                            tmpl = BotStrings.ROLE_DEP_NO_ROLES_ALERT
                            msg = tmpl.format(
                                emoji=LogEmojis.WARNING,
                                mention=notify_role_mention,
                                name=member.display_name,
                                user_mention=member.mention
                            )
                            try:
                                await channel.send(msg)
                            except Exception as err:
                                await send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_1F69.format(err=err), emoji=LogEmojis.ERROR)

                task = safe_create_task(_send_no_role_notification_with_delay(after.id, after.guild.id))
                if task is not None:
                    self._aux_tasks.add(task)
                    task.add_done_callback(self._aux_tasks.discard)

        for c_dep in self.compiled_dependencies:
            trigger_ids = c_dep["trigger_ids"]
            voice_or_role = c_dep.get("voice_or_role", False)
            required_role_ids = c_dep.get("required_role_ids", set())

            if required_role_ids:
                has_any_required = bool(required_role_ids & after_role_ids)
                has_removed_required = bool(required_role_ids & removed_roles)

                # 1. Если обязательная роль была снята у пользователя так, что не осталось ни одной обязательной роли
                if has_removed_required and not has_any_required:
                    roles_to_strip = set()
                    roles_to_strip.update(c_dep["on_add"].get("add_roles_ids", []))
                    roles_to_strip.update(c_dep["on_voice_join"].get("add_roles_ids", []))
                    roles_to_remove = [rid for rid in roles_to_strip if rid in after_role_ids]
                    if roles_to_remove:
                        strip_actions = {
                            "add_roles_ids": [],
                            "remove_roles_ids": roles_to_remove,
                            "remove_all_other_roles": False
                        }
                        await self.apply_actions_compiled(after, strip_actions, str(BotStrings.ROLE_DEP_REASON_STRIP_REQUIRED_REMOVED), trigger_role_ids=trigger_ids)
                    continue

                # 2. Если у пользователя сейчас нет обязательной роли, полностью игнорируем любые триггеры правила
                if not has_any_required:
                    continue

                # 3. Если обязательная роль была только что добавлена
                if required_role_ids & added_roles:
                    await self.check_member_roles(after)
                    continue

            # Если одна из триггерных ролей была ДОБАВЛЕНА
            if trigger_ids & added_roles:
                matched = next(iter(trigger_ids & added_roles))
                actions = c_dep["on_add"]
                
                # Поддержка задержки проверки (Grace Period)
                delay_check = actions.get("delay_check")
                if delay_check:
                    task_key = (after.id, matched)
                    if task_key not in self._pending_delay_tasks:
                        self._pending_delay_tasks[task_key] = []
                    task = safe_create_task(self._process_delayed_check(after, delay_check, BotStrings.ROLE_DEP_REASON_DELAY_AFTER_ADD.format(matched=matched), task_key=task_key))
                    self._pending_delay_tasks[task_key].append(task)
                
                await self.apply_actions_compiled(after, actions, BotStrings.ROLE_DEP_REASON_ADD_ROLE.format(matched=matched), trigger_role_ids=trigger_ids)

                # Дополнительно: если пользователь уже сидит в войсе, запускаем для него on_voice_join
                if voice_or_role:
                    voice_actions = c_dep.get("on_voice_join")
                    if voice_actions:
                        await self.apply_actions_compiled(after, voice_actions, BotStrings.ROLE_DEP_REASON_ADD_ROLE_VOR.format(matched=matched), trigger_role_ids=trigger_ids)
                else:
                    if after.voice and after.voice.channel:
                        voice_actions = c_dep.get("on_voice_join")
                        if voice_actions:
                            await self.apply_actions_compiled(after, voice_actions, BotStrings.ROLE_DEP_REASON_ADD_ROLE_IN_VOICE.format(matched=matched), trigger_role_ids=trigger_ids)

            # Если одна из триггерных ролей была УДАЛЕНА
            if trigger_ids & removed_roles:
                matched = next(iter(trigger_ids & removed_roles))
                actions = c_dep["on_remove"]

                # Отменяем все pending delay-задачи, связанные с этой триггерной ролью для данного участника
                task_key = (after.id, matched)
                cancelled_count = await self._cancel_pending_tasks(task_key)
                if cancelled_count > 0:
                    await send_to_any_log("success", BotStrings.LOG_ROLE_DEP_MSG_A6C2.format(cancelled_count=cancelled_count, after_display_name=after.display_name, matched=matched), emoji=LogEmojis.SUCCESS)

                # Поддержка задержки проверки (Grace Period) при снятии
                delay_check = actions.get("delay_check")
                if delay_check:
                    task_key = (after.id, matched)
                    if task_key not in self._pending_delay_tasks:
                        self._pending_delay_tasks[task_key] = []
                    task = safe_create_task(self._process_delayed_check(after, delay_check, BotStrings.ROLE_DEP_REASON_DELAY_AFTER_REMOVE.format(matched=matched), task_key=task_key))
                    self._pending_delay_tasks[task_key].append(task)

                await self.apply_actions_compiled(after, actions, BotStrings.ROLE_DEP_REASON_REMOVE_ROLE.format(matched=matched), trigger_role_ids=trigger_ids)

                # Дополнительно: если пользователь в войсе, но у него сняли триггерную роль, забираем войсовую роль
                if voice_or_role:
                    is_in_voice = after.voice is not None and after.voice.channel is not None
                    if not is_in_voice:
                        voice_actions = c_dep.get("on_voice_leave")
                        if voice_actions:
                            await self.apply_actions_compiled(after, voice_actions, BotStrings.ROLE_DEP_REASON_REMOVE_ROLE_VOR.format(matched=matched), trigger_role_ids=trigger_ids)
                else:
                    if after.voice and after.voice.channel:
                        voice_actions = c_dep.get("on_voice_leave")
                        if voice_actions:
                            await self.apply_actions_compiled(after, voice_actions, BotStrings.ROLE_DEP_REASON_REMOVE_ROLE_VOICE_CLEAN.format(matched=matched), trigger_role_ids=trigger_ids)

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        """Обработчик изменения состояния голосового канала участника."""
        if not self.running or self._reloading:
            return
        if member.bot:
            return

        was_in_voice = before.channel is not None
        is_in_voice = after.channel is not None

        if was_in_voice == is_in_voice:
            return

        current_role_ids = {role.id for role in member.roles}

        for c_dep in self.compiled_dependencies:
            trigger_ids = c_dep["trigger_ids"]
            voice_or_role = c_dep.get("voice_or_role", False)
            required_role_ids = c_dep.get("required_role_ids", set())
            
            if required_role_ids and not (required_role_ids & current_role_ids):
                continue

            has_trigger = bool(trigger_ids & current_role_ids)
            
            if is_in_voice:
                if has_trigger or voice_or_role:
                    actions = c_dep.get("on_voice_join")
                    if actions:
                        await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_VOICE_JOIN_TRIGGER) if has_trigger else str(BotStrings.ROLE_DEP_REASON_VOICE_JOIN_VOR), trigger_role_ids=trigger_ids)
            else:
                if voice_or_role:
                    if not has_trigger:
                        actions = c_dep.get("on_voice_leave")
                        if actions:
                            await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_VOICE_LEAVE_VOR), trigger_role_ids=trigger_ids)
                else:
                    actions = c_dep.get("on_voice_leave")
                    if actions:
                        await self.apply_actions_compiled(member, actions, str(BotStrings.ROLE_DEP_REASON_VOICE_LEAVE), trigger_role_ids=trigger_ids)

    async def _on_member_remove(self, member: discord.Member):
        """Отменяет все pending delay-задачи для участника, покинувшего сервер."""
        member_id = member.id
        cancelled = 0
        for key in list(self._pending_delay_tasks.keys()):
            if key[0] == member_id:
                cancelled += await self._cancel_pending_tasks(key)
        if cancelled > 0:
            await send_to_any_log("success",
                BotStrings.LOG_ROLE_DEP_MSG_D162.format(cancelled=cancelled, member_display_name=member.display_name),
                emoji=LogEmojis.SUCCESS)

    async def _watch_config_loop(self):
        """Следит за изменением JSON файлов правил и перезагружает конфиг при обнаружении."""
        last_sig = self._get_configs_mtime_signature()

        while self.running:
            await asyncio.sleep(5)
            try:
                curr_sig = self._get_configs_mtime_signature()
                if curr_sig > 0 and curr_sig != last_sig:
                    last_sig = curr_sig
                    await self.reload_config()
            except Exception as e:
                await send_to_any_log("warning", BotStrings.LOG_ROLE_DEP_MSG_3505.format(e=e), emoji=LogEmojis.WARNING)

    async def reload_config(self):
        """Перезагружает конфигурацию зависимостей ролей без перезапуска бота."""
        old_dependencies = self.dependencies
        old_compiled = self.compiled_dependencies
        old_compiled_exclusive = self.compiled_exclusive_dependencies
        try:
            new_deps = await asyncio.to_thread(self.load_config)
            self._reloading = True

            # Компилируем до остановки worker: при ошибке старые правила и задачи
            # остаются работоспособными, а новый конфиг не публикуется частично.
            self.dependencies = new_deps
            self.compile_dependencies()
            self._config_generation = getattr(self, "_config_generation", 0) + 1
            await self._cancel_all_pending_tasks()
            await self._cancel_aux_tasks()
            await self._cancel_and_wait(self._full_check_task)
            self._full_check_task = None
            await self._cancel_and_wait(self._check_task)
            self._check_task = None
            await self._stop_queue_worker()
            async with self._queue_lock:
                self._role_queue.clear()

            if self.running:
                self._queue_worker_task = safe_create_task(self._queue_worker_loop())
                if Config.ROLE_DEPENDENCY_CHECK_INTERVAL > 0:
                    self._check_task = safe_create_task(self._background_check_task())
            await send_to_any_log("success", BotStrings.LOG_ROLE_DEP_MSG_554A.format(v0=len(self.dependencies)), emoji=LogEmojis.SUCCESS)
            if self.running:
                self._full_check_task = safe_create_task(self.run_full_check())
        except Exception as e:
            self.dependencies = old_dependencies
            self.compiled_dependencies = old_compiled
            self.compiled_exclusive_dependencies = old_compiled_exclusive
            await send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_4B65.format(e=e), emoji=LogEmojis.ERROR)
        finally:
            self._reloading = False
            # Даже если остановка/перезапуск задач упали посередине, running=True
            # не должен означать модуль с мёртвым queue worker.
            if self.running:
                if self._queue_worker_task is None or self._queue_worker_task.done():
                    self._queue_worker_task = safe_create_task(self._queue_worker_loop())
                if Config.ROLE_DEPENDENCY_CHECK_INTERVAL > 0 and (
                    self._check_task is None or self._check_task.done()
                ):
                    self._check_task = safe_create_task(self._background_check_task())

    async def start(self):
        """Запускает модуль."""
        if self.running:
            return
        
        self.dependencies = self.load_config()
        self.compile_dependencies()
        if not self.dependencies:
            await send_to_any_log("info", BotStrings.LOG_ROLE_DEP_MSG_A68E, emoji=LogEmojis.INFO)
            return
        
        self.bot.add_listener(self.on_member_update, 'on_member_update')
        self.bot.add_listener(self.on_voice_state_update, 'on_voice_state_update')
        self.bot.add_listener(self._on_member_remove, 'on_member_remove')
        self.running = True

        # Запуск фонового воркера очереди ролей для защиты от лимитов Discord API
        self._queue_worker_task = safe_create_task(self._queue_worker_loop())

        # Логируем правила при запуске (пытаемся найти гильдию для имен ролей)
        guild = None
        if Config.SERVER_ID:
            guild = self.bot.get_guild(Config.SERVER_ID)
            if not guild:
                try:
                    guild = await self.bot.fetch_guild(Config.SERVER_ID)
                except Exception as e:
                    await send_to_any_log("warning", BotStrings.LOG_ROLE_DEP_MSG_6FBF.format(e=e), emoji=LogEmojis.WARNING)
            
            if guild:
                try:
                    await guild.fetch_roles()
                except Exception as e:
                    await send_to_any_log("warning", BotStrings.LOG_ROLE_DEP_MSG_D044.format(e=e), emoji=LogEmojis.WARNING)
        
        rules_log = []
        for dep in self.dependencies:
            rules_log.append(self.format_rule(dep, guild))
        
        if rules_log:
            await send_to_any_log(
                "info",
                BotStrings.ROLE_DEP_LOADED_RULES_LIST.format(
                    rules="\n".join([f"{StartupEmojis.BLUE_DIAMOND} {r}" for r in rules_log])
                ),
                emoji=LogEmojis.INFO,
            )

        # Запуск фоновой задачи, если включена в Config
        if Config.ROLE_DEPENDENCY_CHECK_INTERVAL > 0:
            self._check_task = safe_create_task(self._background_check_task())
            msg_interval = BotStrings.ROLE_DEP_PERIODIC_CHECK.format(interval=Config.ROLE_DEPENDENCY_CHECK_INTERVAL)
        else:
            msg_interval = ""

        # Горячая перезагрузка конфига при изменении файла
        self._config_watch_task = safe_create_task(self._watch_config_loop())

        await send_to_any_log("info", BotStrings.ROLE_DEP_MODULE_STARTED.format(count=len(self.dependencies), interval=msg_interval), emoji=LogEmojis.STARTUP)

    async def stop(self):
        """Останавливает модуль."""
        self.running = False
        
        await self._cancel_and_wait(self._check_task)
        self._check_task = None
        await self._cancel_and_wait(self._config_watch_task)
        self._config_watch_task = None
        await self._cancel_and_wait(self._full_check_task)
        self._full_check_task = None
        await self._cancel_aux_tasks()
        await self._cancel_all_pending_tasks()
        await self._stop_queue_worker()
        async with self._queue_lock:
            self._role_queue.clear()

        self.bot.remove_listener(self.on_member_update, 'on_member_update')
        self.bot.remove_listener(self.on_voice_state_update, 'on_voice_state_update')
        self.bot.remove_listener(self._on_member_remove, 'on_member_remove')
        await send_to_any_log("info", BotStrings.ROLE_DEP_MODULE_STOPPED, emoji=LogEmojis.INFO)

    async def cog_unload(self):
        """Вызывается при выгрузке модуля."""
        await self.stop()
