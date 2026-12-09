# modules/discord_features/moderation/protection/scheduler.py
from __future__ import annotations
import asyncio
import os
from typing import Optional, Any
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config
from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules.discord_features.moderation.protection.collector import ChannelCollector
from modules.discord_features.moderation.protection.permissions import ProtectionPermissionManager
from modules_utils.core.suppressed_log import log_suppressed_exception


class ProtectionRunner:
    """Управляет фоновыми задачами, периодическими обновлениями и ConfigWatcher для модуля защиты."""

    def __init__(self, bot: Any, config_manager: ProtectionConfigManager):
        self.bot = bot
        self.config_manager = config_manager
        self.is_running: bool = False
        self._periodic_task: Optional[asyncio.Task] = None
        self._reload_task: Optional[asyncio.Task] = None
        self.config_watcher = None
        # True, пока мы сами пишем watched-файлы во время очистки мёртвых ID.
        self._pruning: bool = False

    async def _periodic_update_task(self):
        """Периодически обновляет список защищенных каналов (раз в час)."""
        await asyncio.sleep(600)  # Первое обновление через 10 минут
        while self.is_running:
            try:
                await ChannelCollector.gather_auto_protected_channels(self.bot, self.config_manager)
                ChannelCollector.sync_voice_channels(self.bot, self.config_manager)
                await self._prune_dead_ids(apply_after=True)
            except asyncio.CancelledError:
                break
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_E2E3.format(e=e), emoji=LogEmojis.ERROR)

            await asyncio.sleep(3600)

    async def reload_configs(self):
        """Горячая перезагрузка конфигураций защищенных каналов с дебаунсом."""
        # Изменения, которые сама очистка мёртвых ID записала в watched-файлы,
        # не должны запускать повторную перезагрузку/отменять текущую.
        if self._pruning:
            return
        if self._reload_task and not self._reload_task.done():
            self._reload_task.cancel()
        self._reload_task = safe_create_task(self._debounced_reload_configs())

    async def _debounced_reload_configs(self):
        try:
            await asyncio.sleep(1.0)

            old_protected = set(self.config_manager.protected_channels)
            old_unprotected = set(self.config_manager.unprotected_channels)
            old_voice = set(self.config_manager.voice_channels)

            await self.config_manager.load_protected_channels_async(verbose=False)
            await self.config_manager.load_unprotected_channels_async(verbose=False)
            await self.config_manager.load_voice_channels_async(verbose=False)
            self.config_manager.reload_flags_from_config()

            changed = (
                old_protected != self.config_manager.protected_channels or
                old_unprotected != self.config_manager.unprotected_channels or
                old_voice != self.config_manager.voice_channels
            )

            if changed:
                # после перечитывания списков убираем мёртвые ID и применяем права
                safe_create_task(self._prune_and_apply())
                safe_create_task(send_to_any_log(
                    "success",
                    BotStrings.LOG_PROTECTION_MSG_B0A2.format(v0=len(self.config_manager.protected_channels), v1=len(self.config_manager.unprotected_channels)),
                    emoji=LogEmojis.SUCCESS
                ))
        except asyncio.CancelledError:
            pass
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_A904.format(e=e), emoji=LogEmojis.ERROR))

    async def _prune_and_apply(self) -> None:
        try:
            await self._prune_dead_ids(apply_after=True)
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_A904.format(e=e), emoji=LogEmojis.ERROR))

    async def _prune_dead_ids(self, *, apply_after: bool) -> None:
        """Очистка мёртвых ID с защитой от hot-reload по собственным записям."""
        self._pruning = True
        try:
            removed_channels = await self.config_manager.prune_dead_channels_async(self.bot)
            removed_roles = await self.config_manager.prune_dead_roles_async(self.bot)
            total_removed = sum(removed_channels.values()) + removed_roles
            if total_removed:
                safe_create_task(send_to_any_log(
                    "info",
                    f"Protection: удалено {total_removed} мёртвых ID из JSON "
                    f"(каналы={sum(removed_channels.values())}, роли={removed_roles}); детали={removed_channels}",
                    emoji=LogEmojis.SYSTEM,
                ))
            if apply_after:
                await ProtectionPermissionManager.apply_protection_permissions(self.bot, self.config_manager)
        finally:
            self._pruning = False

    async def start(self):
        """Запускает фоновые сервисы и планировщик модуля защиты."""
        if not self.config_manager.enabled or self.is_running:
            if not self.config_manager.enabled:
                safe_create_task(send_to_any_log(
                    "info",
                    BotStrings.LOG_PROTECTION_MSG_3884,
                    emoji=LogEmojis.INFO
                ))
            return

        self.is_running = True

        # Собираем автоматически защищаемые каналы
        await ChannelCollector.gather_auto_protected_channels(self.bot, self.config_manager)

        # Собираем голосовые каналы с сервера
        ChannelCollector.sync_voice_channels(self.bot, self.config_manager)
        self.config_manager.save_voice_channels()

        # Применяем измененные права доступа (блокировка отправки)
        await self._prune_dead_ids(apply_after=True)

        # Запускаем фоновую периодическую задачу
        self._periodic_task = safe_create_task(self._periodic_update_task())

        # Настройка ConfigWatcher для списков защищенных каналов
        try:
            from modules_utils.system.config_watcher import ConfigWatcher
            self.config_watcher = ConfigWatcher()
            config_dir = os.path.dirname(self.config_manager.list_path)
            target_files = {
                os.path.basename(self.config_manager.list_path),
                os.path.basename(self.config_manager.unprotected_list_path),
            }
            self.config_watcher.watch_directory(config_dir, self.reload_configs, target_files=target_files)
            self.config_watcher.start()
        except Exception as e:
            safe_create_task(send_to_any_log(
                "warning",
                BotStrings.LOG_PROTECTION_MSG_3359.format(e=e),
                emoji=LogEmojis.WARNING
            ))

        # Логирование запуска
        effective_protected = (self.config_manager.protected_channels | self.config_manager.auto_protected_channels) - self.config_manager.unprotected_channels
        protected_list = list(effective_protected)
        protected_info = []
        for ch_id in protected_list:
            ch = self.bot.get_channel(ch_id)
            if ch:
                protected_info.append(f"#{ch.name}")
            else:
                protected_info.append(str(ch_id))

        info_str = f" ({', '.join(protected_info)})" if protected_info else ""

        trap_info = ""
        trap_channel_id = getattr(Config, 'AUTO_BAN_CHANNEL_ID', None)
        trap_role_id = getattr(Config, 'AUTO_BAN_ROLE_ID', None)
        if trap_channel_id and trap_role_id:
            trap_channel = self.bot.get_channel(trap_channel_id)
            trap_channel_name = f"#{trap_channel.name}" if trap_channel else f"ID {trap_channel_id}"

            trap_role_name = f"ID {trap_role_id}"
            server_id = getattr(Config, 'SERVER_ID', None)
            if server_id:
                guild = self.bot.get_guild(server_id)
                if guild:
                    role = guild.get_role(trap_role_id)
                    if role:
                        trap_role_name = role.name
            else:
                for guild in self.bot.guilds:
                    role = guild.get_role(trap_role_id)
                    if role:
                        trap_role_name = role.name
                        break

            trap_info = BotStrings.PROT_TRAP_INFO.format(channel=trap_channel_name, role=trap_role_name)

        voice_lock = BotStrings.LOGGER_STATUS_ENABLED if self.config_manager.disable_chat_in_voice else BotStrings.LOGGER_STATUS_DISABLED
        block_send = BotStrings.LOGGER_STATUS_ENABLED if self.config_manager.block_sending_instead_of_delete else BotStrings.LOGGER_STATUS_DISABLED
        safe_create_task(send_to_any_log(
            "info",
            BotStrings.LOG_PROTECTION_MSG_D736.format(v0=len(protected_list), info_str=info_str, v1=len(self.config_manager.unprotected_channels), v2=voice_lock, v3=block_send, trap_info=trap_info),
            emoji=LogEmojis.STARTUP
        ))

    async def stop(self):
        """Останавливает модуль защиты каналов."""
        if not self.is_running:
            return
        self.is_running = False

        if self._reload_task and not self._reload_task.done():
            self._reload_task.cancel()
            self._reload_task = None

        if self._periodic_task and not self._periodic_task.done():
            self._periodic_task.cancel()
            self._periodic_task = None

        if self.config_watcher:
            try:
                self.config_watcher.stop()
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/scheduler.py:stop")
            self.config_watcher = None

        safe_create_task(send_to_any_log(
            "info",
            BotStrings.LOG_PROTECTION_MSG_1F09,
            emoji=LogEmojis.INFO
        ))
