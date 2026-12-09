# modules_utils/discord/live_role_helper.py
import asyncio
import uuid
from typing import Dict, Any, Optional, Set
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.config import Config
from modules_utils.core.suppressed_log import log_suppressed_exception

class LiveRoleHelper:
    """
    Хелпер для управления ролями стримеров.
    Отслеживает активность стримеров по всем платформам, чтобы не снимать роль,
    пока идет эфир хотя бы на одной из них.
    """
    
    # { (guild_id, member_id): set(active_stream_ids) }
    # Раньше ключом был только member_id: один и тот же участник в двух
    # гильдиях/с конфигами на разные роли мешал счётчику и роль снималась
    # преждевременно.
    _active_streamers: Dict[tuple, Set[str]] = {}
    _stream_generations: Dict[tuple, str] = {}
    _state_lock: Optional[asyncio.Lock] = None
    _state_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    @staticmethod
    def _get_state_lock() -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if LiveRoleHelper._state_lock is None or LiveRoleHelper._state_lock_loop is not loop:
            LiveRoleHelper._state_lock = asyncio.Lock()
            LiveRoleHelper._state_lock_loop = loop
        return LiveRoleHelper._state_lock

    @staticmethod
    def _client(bot_or_manager):
        return getattr(bot_or_manager, "bot", bot_or_manager)

    @staticmethod
    def resolve_guild(bot_or_manager, config: Optional[Dict[str, Any]] = None):
        bot = LiveRoleHelper._client(bot_or_manager)
        if not bot:
            return None

        guild = None
        if config:
            guild_id_raw = config.get("server_id")
            if guild_id_raw:
                try:
                    guild = bot.get_guild(int(guild_id_raw))
                except (ValueError, TypeError) as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/live_role_helper.py:resolve_guild")

            if not guild and config.get("discord_channel_id"):
                try:
                    ch = bot.get_channel(int(config["discord_channel_id"]))
                    if ch and getattr(ch, "guild", None):
                        guild = ch.guild
                except (ValueError, TypeError) as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/live_role_helper.py:resolve_guild")

        if not guild and Config.SERVER_ID:
            try:
                guild = bot.get_guild(int(Config.SERVER_ID))
            except (ValueError, TypeError) as _exc:
                log_suppressed_exception(_exc, "modules_utils/discord/live_role_helper.py:resolve_guild")

        # Брать первую попавшуюся гильдию небезопасно: роль выдавалась бы не в
        # той гильдии. Допускаем только однозначный случай ровно одной гильдии.
        if not guild:
            guilds = getattr(bot, "guilds", None)
            if guilds is not None and len(guilds) == 1:
                guild = guilds[0]
        return guild

    @staticmethod
    def _stream_key(member_id: int, config: Optional[Dict[str, Any]], guild) -> tuple:
        """Ключ активного стрима с учётом гильдии."""
        guild_id = getattr(guild, "id", None)
        if guild_id is None and config:
            raw_guild_id = config.get("server_id") or config.get("guild_id")
            try:
                guild_id = int(raw_guild_id) if raw_guild_id else None
            except (ValueError, TypeError):
                guild_id = None
        if guild_id is None:
            guild_id = getattr(Config, "SERVER_ID", None)
        return (guild_id, member_id)

    @staticmethod
    async def resolve_member(bot_or_manager, member_id: int, config: Optional[Dict[str, Any]] = None):
        guild = LiveRoleHelper.resolve_guild(bot_or_manager, config)
        if not guild:
            return None
        member = guild.get_member(member_id)
        if member:
            return member
        try:
            return await guild.fetch_member(member_id)
        except Exception:
            return None

    @staticmethod
    async def resolve_streamer_label(bot_or_manager, config: Dict[str, Any]) -> Optional[str]:
        streamer_id_raw = config.get("streamer_id")
        if not streamer_id_raw:
            return None

        member = None
        try:
            member_id = int(streamer_id_raw)
        except (ValueError, TypeError):
            member_id = None

        if member_id is not None and bot_or_manager:
            member = await LiveRoleHelper.resolve_member(bot_or_manager, member_id, config)

        if member:
            nick = getattr(member, "display_name", None) or getattr(member, "name", None)
            if nick:
                return f"@{nick}"

        fallback = config.get("role_name") or config.get("name")
        if fallback:
            return f"@{fallback}"
        return None

    @staticmethod
    async def manage_role(
        discord_bot,
        config: Dict[str, Any],
        platform_name: str,
        stream_id: str,
        assign: bool,
        generation: Optional[str] = None,
    ) -> Optional[str]:
        """
        Выдает или забирает роль стримера.
        """
        # Стример (Discord User ID)
        streamer_id_raw = config.get("streamer_id")
        
        # Роль (приоритет: live_role_id -> глобальная DEFAULT_LIVE_ROLE_ID)
        role_id_raw = config.get("live_role_id")
        role_id = None
        
        if role_id_raw:
            try:
                role_id = int(role_id_raw)
            except (ValueError, TypeError) as _exc:
                log_suppressed_exception(_exc, "modules_utils/discord/live_role_helper.py:manage_role")
        
        if role_id is None:
            role_id = Config.DEFAULT_LIVE_ROLE_ID

        if not streamer_id_raw:
            return
            
        if not role_id:
            return

        try:
            member_id = int(streamer_id_raw)
        except (ValueError, TypeError):
            return

            
        guild = LiveRoleHelper.resolve_guild(discord_bot, config)
        key = LiveRoleHelper._stream_key(member_id, config, guild)
        stream_marker = f"{platform_name}:{stream_id}"

        generation_key = (key, stream_marker)
        async with LiveRoleHelper._get_state_lock():
            if assign:
                applied = await LiveRoleHelper._apply_role(discord_bot, member_id, role_id, True, platform_name, config)
                if applied:
                    token = uuid.uuid4().hex
                    LiveRoleHelper._active_streamers.setdefault(key, set()).add(stream_marker)
                    LiveRoleHelper._stream_generations[generation_key] = token
                    return token
                return None

            active = LiveRoleHelper._active_streamers.get(key)
            if active is None:
                return None
            # Завершение старого поколения не удаляет marker нового старта
            # с тем же stream_id (например, после быстрого restart стрима).
            if generation is not None and LiveRoleHelper._stream_generations.get(generation_key) != generation:
                return None

            previous_generation = LiveRoleHelper._stream_generations.pop(generation_key, None)
            active.discard(stream_marker)

            # Изменение set и pop выполняются под тем же lock, что и role API:
            # новый start не может вклиниться между проверкой и удалением.
            if not active:
                removed = await LiveRoleHelper._apply_role(discord_bot, member_id, role_id, False, platform_name, config)
                if removed:
                    if LiveRoleHelper._active_streamers.get(key) is active:
                        LiveRoleHelper._active_streamers.pop(key, None)
                    for gen_key in list(LiveRoleHelper._stream_generations):
                        if gen_key[0] == key:
                            LiveRoleHelper._stream_generations.pop(gen_key, None)
                else:
                    active.add(stream_marker)
                    if previous_generation is not None:
                        LiveRoleHelper._stream_generations[generation_key] = previous_generation
            return None

    @staticmethod
    async def _apply_role(discord_bot, member_id: int, role_id: int, assign: bool, platform: str, config: Optional[Dict[str, Any]] = None):
        try:
            guild = LiveRoleHelper.resolve_guild(discord_bot, config)
            if not guild:
                return False

            member = await LiveRoleHelper.resolve_member(discord_bot, member_id, config)
            if not member:
                return False

            role = guild.get_role(role_id)
            if not role:
                return False

            if assign:
                if role not in member.roles:
                    await member.add_roles(role, reason=BotStrings.LIVE_ROLE_REASON_START.format(platform=platform))
                    await send_to_any_log("success", BotStrings.LOG_LIVE_ROLE_HELPER_MSG.format(platform=platform, role_name=role.name, member_display_name=member.display_name), emoji=LogEmojis.SUCCESS)
            else:
                if role in member.roles:
                    await member.remove_roles(role, reason=str(BotStrings.LIVE_ROLE_REASON_END))
                    await send_to_any_log("success", BotStrings.LOG_LIVE_ROLE_HELPER_MSG_8AC5.format(platform=platform, role_name=role.name, member_display_name=member.display_name), emoji=LogEmojis.SUCCESS)

            return True

        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_LIVE_ROLE_HELPER_LIVEROLEHELPER.format(e=e), emoji=LogEmojis.ERROR)
            return False
