# modules/discord_features/moderation/protection/enforcer.py
from __future__ import annotations
import asyncio
from typing import Any
import discord
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config
from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules_utils.core.suppressed_log import log_suppressed_exception

# Паузы после удаления сообщения: даём Discord время очистить ghost ping/кэш,
# иначе последующая выдача роли может наложиться на ещё живое сообщение.
MENTION_DELETE_SETTLE_DELAY_SEC = 1.2
TRAP_DELETE_SETTLE_DELAY_SEC = 0.7


class ProtectionEnforcer:
    """Обрабатывает входящие сообщения, проверяет правила защиты, ловушки бана и удаляет нарушения."""

    @staticmethod
    def has_everyone_here(message: discord.Message) -> bool:
        """Проверяет наличие @everyone или @here в сообщении."""
        # mention_everyone — надёжное поле API: подстрочный поиск ловил
        # "user@everyone.ru" и текст в код-блоках без реального пинга.
        return bool(getattr(message, "mention_everyone", False))

    @classmethod
    async def delete_and_warn(cls, message: discord.Message, reason: str):
        """Удаляет сообщение и отправляет временное предупреждение пользователю."""
        try:
            safe_create_task(send_to_any_log(
                "warning",
                BotStrings.LOG_PROTECTION_MSG_8A03.format(message_author=message.author, reason=reason, v0=getattr(message.channel, 'name', message.channel.id), v1=message.channel.id, message_content=message.content),
                emoji=LogEmojis.WARNING
            ))

            # Ждем 1.2 сек перед удалением, если есть упоминания, чтобы Discord сбросил красный индикатор (ghost ping)
            if cls.has_everyone_here(message):
                await asyncio.sleep(1.2)

            await message.delete()

            try:
                warn_template = str(BotStrings.PROTECTION_WARNING_TEXT)
                await message.channel.send(
                    warn_template.format(user=message.author.mention, reason=reason),
                    delete_after=5.0
                )
            except Exception as warn_e:
                safe_create_task(send_to_any_log(
                    "warning",
                    BotStrings.LOG_PROTECTION_MSG_6B5A.format(message_author=message.author, warn_e=warn_e),
                    emoji=LogEmojis.WARNING
                ))
        except discord.NotFound as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/enforcer.py:delete_and_warn")
        except Exception as e:
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.LOG_PROTECTION_MSG_D528.format(v0=message.channel.id, e=e),
                emoji=LogEmojis.ERROR
            ))

    @classmethod
    async def delete_and_warn_mention(cls, message: discord.Message):
        """Удаляет сообщение с несанкционированным упоминанием everyone/here и отправляет предупреждение."""
        try:
            safe_create_task(send_to_any_log(
                "warning",
                BotStrings.LOG_PROTECTION_EVERYONE_HERE.format(message_author=message.author, v0=getattr(message.channel, 'name', message.channel.id), v1=message.channel.id, message_content=message.content),
                emoji=LogEmojis.WARNING
            ))

            # Ждём перед удалением, чтобы сбросить ghost ping
            await asyncio.sleep(MENTION_DELETE_SETTLE_DELAY_SEC)

            await message.delete()

            try:
                mention_warn_template = str(BotStrings.PROTECTION_MENTION_WARNING)
                await message.channel.send(
                    mention_warn_template.format(user=message.author.mention),
                    delete_after=5.0
                )
            except Exception as warn_e:
                safe_create_task(send_to_any_log(
                    "warning",
                    BotStrings.LOG_PROTECTION_MSG_6B5A2.format(message_author=message.author, warn_e=warn_e),
                    emoji=LogEmojis.WARNING
                ))
        except discord.NotFound as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/enforcer.py:delete_and_warn_mention")
        except Exception as e:
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.LOG_PROTECTION_MSG_6AA5.format(v0=message.channel.id, e=e),
                emoji=LogEmojis.ERROR
            ))

    @classmethod
    async def handle_trap_channel(cls, bot: Any, message: discord.Message) -> bool:
        """
        Проверяет, отправлено ли сообщение в канал-ловушку.
        Если да, удаляет сообщение и автоматически выдает роль блокировки/бана.
        Возвращает True, если сообщение относилось к каналу-ловушке.
        """
        trap_channel_id = getattr(Config, 'AUTO_BAN_CHANNEL_ID', None)
        if not (trap_channel_id and message.channel.id == trap_channel_id):
            return False

        member = message.author
        channel = message.channel
        message_content = message.content[:1000] if message.content else str(BotStrings.PROTECTION_TRAP_EMPTY_MSG)

        try:
            await message.delete()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/moderation/protection/enforcer.py:handle_trap_channel")

        await asyncio.sleep(TRAP_DELETE_SETTLE_DELAY_SEC)

        if isinstance(member, discord.Member):
            is_admin = member.guild_permissions.administrator or member.id == member.guild.owner_id
            if is_admin:
                safe_create_task(send_to_any_log(
                    "warning",
                    BotStrings.LOG_PROTECTION_MSG_0220.format(member=member, member_id=member.id, v0=getattr(channel, 'name', channel.id), message_content=message_content),
                    emoji=LogEmojis.WARNING
                ))
                return True

            ban_role_id = getattr(Config, 'AUTO_BAN_ROLE_ID', None)
            if ban_role_id:
                role = member.guild.get_role(ban_role_id)
                if role:
                    if role in member.roles:
                        return True
                    try:
                        r_dep_cog = bot.get_cog("RoleDependencyModule")
                        if r_dep_cog and getattr(r_dep_cog, "running", False):
                            actions = {
                                "add_roles_ids": [ban_role_id],
                                "remove_roles_ids": [],
                                "remove_all_other_roles": True
                            }
                            queued = await r_dep_cog.apply_actions_compiled(
                                member,
                                actions,
                                str(BotStrings.PROTECTION_AUDIT_TRAP_ROLEDEP),
                                trigger_role_ids={ban_role_id},
                                audit_context={
                                    "kind": "protection_trap",
                                    "role_id": ban_role_id,
                                    "role_name": role.name,
                                    "channel_name": getattr(channel, 'name', channel.id),
                                    "message_content": message_content,
                                },
                            )
                            if queued:
                                safe_create_task(send_to_any_log(
                                    "info",
                                    BotStrings.PROTECTION_TRAP_ROLE_QUEUED.format(
                                        role_name=role.name,
                                        role_id=ban_role_id,
                                        member=member,
                                        member_id=member.id,
                                    ),
                                    emoji=LogEmojis.INFO,
                                ))
                            else:
                                safe_create_task(send_to_any_log(
                                    "warning",
                                    BotStrings.PROTECTION_TRAP_ROLE_QUEUE_FAILED.format(
                                        role_name=role.name,
                                        role_id=ban_role_id,
                                        member=member,
                                        member_id=member.id,
                                    ),
                                    emoji=LogEmojis.WARNING,
                                ))
                        else:
                            await member.add_roles(role, reason=str(BotStrings.PROTECTION_AUDIT_TRAP_ADD))
                            safe_create_task(send_to_any_log(
                                "warning",
                                BotStrings.LOG_PROTECTION_MSG_71E0.format(role_name=role.name, ban_role_id=ban_role_id, member=member, member_id=member.id, v0=getattr(channel, 'name', channel.id), message_content=message_content),
                                emoji=LogEmojis.WARNING
                            ))
                    except discord.Forbidden:
                        safe_create_task(send_to_any_log(
                            "error",
                            BotStrings.LOG_PROTECTION_MSG_950A.format(ban_role_id=ban_role_id, member=member),
                            emoji=LogEmojis.ERROR
                        ))
                    except Exception as e:
                        safe_create_task(send_to_any_log(
                            "error",
                            BotStrings.LOG_PROTECTION_MSG_F447.format(ban_role_id=ban_role_id, member=member, e=e),
                            emoji=LogEmojis.ERROR
                        ))
                else:
                    safe_create_task(send_to_any_log(
                        "error",
                        BotStrings.LOG_PROTECTION_ID.format(ban_role_id=ban_role_id, v0=member.guild.name),
                        emoji=LogEmojis.ERROR
                    ))
            else:
                safe_create_task(send_to_any_log(
                    "warning",
                    BotStrings.LOG_PROTECTION_AUTO_BAN_ROLE_ID.format(member=member, v0=getattr(channel, 'name', channel.id), message_content=message_content),
                    emoji=LogEmojis.WARNING
                ))
        return True

    @classmethod
    async def process_message(
        cls,
        bot: Any,
        config_manager: ProtectionConfigManager,
        message: discord.Message
    ):
        """Главный метод проверки и применения правил защиты к сообщению."""
        if not config_manager.enabled:
            return

        if message.author == bot.user or message.author.bot:
            return

        # Канал-ловушка
        if await cls.handle_trap_channel(bot, message):
            return

        channel = message.channel
        target_channel_id = channel.id
        parent_id = getattr(channel, "parent_id", None)

        is_unprotected = target_channel_id in config_manager.unprotected_channels or (parent_id and parent_id in config_manager.unprotected_channels)
        if is_unprotected:
            is_protected = False
            is_voice = False
        else:
            is_protected = (
                await config_manager.is_channel_protected(target_channel_id) or
                (parent_id is not None and await config_manager.is_channel_protected(parent_id))
            )
            is_voice = config_manager.disable_chat_in_voice and await config_manager.is_voice_channel(target_channel_id)

        protection_reason = None
        if is_protected:
            protection_reason = str(BotStrings.PROTECTION_REASON_PROTECTED)
            if target_channel_id in config_manager.auto_protected_channels:
                protection_reason = str(BotStrings.PROTECTION_REASON_BOT_POSTING)
        elif is_voice:
            protection_reason = str(BotStrings.PROTECTION_REASON_VOICE_DISABLED)

        # Проверка упоминаний @everyone и @here
        # Каналы-исключения (unprotected_channels, включая родителя темы) полностью снимают защиту, в т.ч. фильтр упоминаний.
        has_forbidden_mention = False
        if config_manager.protect_everyone_here_mentions and not is_unprotected:
            if cls.has_everyone_here(message):
                bypass = False
                if hasattr(message.author, "guild_permissions"):
                    if message.author.guild_permissions.administrator or message.author.guild_permissions.manage_messages:
                        bypass = True
                    elif any(r.id in config_manager.everyone_here_bypass_role_ids for r in getattr(message.author, "roles", [])):
                        bypass = True

                if not bypass:
                    has_forbidden_mention = True

        if has_forbidden_mention:
            if protection_reason:
                await cls.delete_and_warn(message, reason=protection_reason)
            else:
                await cls.delete_and_warn_mention(message)
            return

        # Runtime-проверка нужна и в block-режиме: явный Allow роли/участника
        # перекрывает Deny @everyone, а у discord.Thread нет собственных overwrites.
        if protection_reason:
            await cls.delete_and_warn(message, reason=protection_reason)
            return

        if config_manager.block_sending_instead_of_delete:
            return
