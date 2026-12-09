# modules/discord_features/moderation/protection/permissions.py
from __future__ import annotations
from typing import Any
import discord
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules_utils.discord.discord_utils import resolve_discord_channel


class ProtectionPermissionManager:
    """Управляет правами доступа (send_messages) в каналах Discord для роли @everyone."""

    @staticmethod
    async def apply_protection_permissions(
        bot: Any,
        config_manager: ProtectionConfigManager,
        force_reset: bool = False
    ):
        """Применяет или сбрасывает права доступа к каналам в зависимости от настроек."""
        block_sending = (
            config_manager.block_sending_instead_of_delete and
            config_manager.enabled and
            not force_reset
        )

        # Собираем все каналы, которые ДОЛЖНЫ быть защищены блокировкой отправки прямо сейчас
        target_protected = set()
        if block_sending:
            target_protected.update(config_manager.protected_channels)
            target_protected.update(config_manager.auto_protected_channels)
            if config_manager.disable_chat_in_voice:
                target_protected.update(config_manager.voice_channels)
            # Исключаем каналы без защиты с наивысшим приоритетом
            target_protected.difference_update(config_manager.unprotected_channels)

        # Каналы для обработки: те, которые должны быть заблокированы, и те, которые были заблокированы ранее
        channels_to_process = target_protected | config_manager.currently_blocked_channels
        if not channels_to_process:
            return

        changed_any = False

        # Резолвим каналы один раз: guild.get_channel() может не находить forum threads.
        resolved_channels = {}
        failed_channel_ids = set()
        for ch_id in channels_to_process:
            try:
                channel = await resolve_discord_channel(bot, ch_id)
            except (TypeError, ValueError, discord.NotFound):
                channel = None
            except Exception:
                failed_channel_ids.add(ch_id)
                continue
            if channel is not None:
                resolved_channels[ch_id] = channel

        existing_ids = set(resolved_channels)
        missing_ids = config_manager.currently_blocked_channels - existing_ids - failed_channel_ids
        # Учитывается флаг очистки мёртвых ID (PROTECTION_PRUNE_DEAD_IDS).
        if not getattr(config_manager, "prune_dead_ids", True):
            missing_ids = set()
        if missing_ids:
            config_manager.currently_blocked_channels -= missing_ids
            snapshots = getattr(config_manager, "permission_overwrite_snapshots", {})
            for channel_id in missing_ids:
                snapshots.pop(channel_id, None)
            changed_any = True

        permission_requests = {}
        snapshots = getattr(config_manager, "permission_overwrite_snapshots", {})
        for channel_id, channel in resolved_channels.items():
            parent_id = getattr(channel, "parent_id", None)
            is_target = (
                channel_id in target_protected
                and channel_id not in config_manager.unprotected_channels
                and parent_id not in config_manager.unprotected_channels
            )

            # discord.Thread не поддерживает собственные overwrites. Не меняем
            # родителя: thread-specific блокировка выполняется в enforcer.
            if isinstance(channel, discord.Thread):
                if channel_id in config_manager.currently_blocked_channels or channel_id in snapshots:
                    config_manager.currently_blocked_channels.discard(channel_id)
                    snapshots.pop(channel_id, None)
                    changed_any = True
                continue

            if not hasattr(channel, "overwrites_for") or not hasattr(channel, "set_permissions"):
                continue

            # ForumChannel блокирует создание постов через send_messages,
            # а не через send_messages_in_threads.
            permission_name = "send_messages"
            key = (channel.id, permission_name)
            request = permission_requests.setdefault(
                key,
                {"channel": channel, "is_target": False, "channel_ids": set()},
            )
            request["is_target"] = request["is_target"] or is_target
            request["channel_ids"].add(channel_id)

        for (permission_channel_id, permission_name), request in permission_requests.items():
            permission_channel = request["channel"]
            guild = permission_channel.guild
            overwrites = permission_channel.overwrites_for(guild.default_role)
            current_send = getattr(overwrites, permission_name)
            is_target = request["is_target"]
            changed = False
            snapshot_added = False
            channel_snapshot = snapshots.get(permission_channel_id)
            has_snapshot = channel_snapshot is not None and permission_name in channel_snapshot

            if is_target:
                if channel_snapshot is None:
                    channel_snapshot = {}
                    snapshots[permission_channel_id] = channel_snapshot
                if permission_name not in channel_snapshot:
                    # Запоминаем и явный False, и None, и True до первой мутации.
                    channel_snapshot[permission_name] = current_send
                    snapshot_added = True
                if current_send is not False:
                    setattr(overwrites, permission_name, False)
                    changed = True
            elif has_snapshot:
                original_send = channel_snapshot[permission_name]
                if current_send is not original_send:
                    setattr(overwrites, permission_name, original_send)
                    changed = True
            # Legacy-запись без snapshot не доказывает, что право изменил модуль.
            # Убираем только учёт, не меняя текущие Discord permissions.

            if changed:
                try:
                    await permission_channel.set_permissions(
                        guild.default_role,
                        overwrite=overwrites,
                        reason=str(BotStrings.PROTECTION_AUDIT_SET_PERMS)
                    )
                except Exception as exc:
                    if is_target and snapshot_added:
                        channel_snapshot.pop(permission_name, None)
                        if not channel_snapshot:
                            snapshots.pop(permission_channel_id, None)
                    if isinstance(exc, discord.HTTPException):
                        failure = f"{type(exc).__name__} (HTTP {exc.status})"
                    else:
                        failure = type(exc).__name__
                    safe_create_task(send_to_any_log(
                        "error",
                        BotStrings.LOG_PROTECTION_MSG_56C5.format(channel_id=permission_channel.id, e=failure),
                        emoji=LogEmojis.ERROR
                    ))
                    continue

            if is_target:
                blocked_ids = {permission_channel_id, *request["channel_ids"]}
                if not blocked_ids.issubset(config_manager.currently_blocked_channels):
                    config_manager.currently_blocked_channels.update(blocked_ids)
                    changed_any = True
                if snapshot_added:
                    changed_any = True
            else:
                if has_snapshot:
                    channel_snapshot.pop(permission_name, None)
                    if not channel_snapshot:
                        snapshots.pop(permission_channel_id, None)
                ids_to_untrack = {permission_channel_id, *request["channel_ids"]}
                if ids_to_untrack & config_manager.currently_blocked_channels:
                    config_manager.currently_blocked_channels.difference_update(ids_to_untrack)
                    changed_any = True

        if changed_any:
            config_manager.save_currently_blocked_channels()
