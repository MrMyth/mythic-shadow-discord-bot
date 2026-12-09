# log_system/discord_logger.py
import aiohttp
import asyncio
import json
import time
from typing import Dict, Any, Optional
from settings.config import Config
from constants.emojis import LogEmojis, StartupEmojis, Emojis
from constants.strings import BotStrings
from modules_utils.core.time_utils import get_full_local_time, get_human_timezone
from modules_utils.core.type_utils import get_vk_token_description
from modules_utils.core.suppressed_log import log_suppressed_exception

try:
    import discord as _discord_lib
    _DISCORD_PY_VERSION = getattr(_discord_lib, "__version__", "2.4.0")
except Exception:
    _DISCORD_PY_VERSION = "2.4.0"

_DISCORD_BOT_USER_AGENT = (
    f"DiscordBot (https://github.com/Rapptz/discord.py, {_DISCORD_PY_VERSION}) aiohttp"
)

# Базовый URL Discord API (был захардкожен в двух местах)
DISCORD_API_BASE = "https://discord.com/api/v10"


class DiscordLogger:
    _lock: Optional[asyncio.Lock] = None
    # Явная привязка к loop: Lock._loop в Python >=3.10 остаётся None до первого
    # contention, поэтому проверка getattr(_lock, '_loop', loop) is not loop
    # пересоздавала бы лок на каждом вызове и rate-limit не работал бы.
    _lock_loop: Optional[asyncio.AbstractEventLoop] = None
    _last_request_time = 0
    _rate_limit_delay = 1.0
    _circuit_breaker_until: float = 0.0
    _consecutive_network_errors: int = 0
    _last_circuit_log_time: float = 0.0

    @staticmethod
    def _get_lock() -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
            if DiscordLogger._lock is None or DiscordLogger._lock_loop is not loop:
                DiscordLogger._lock = asyncio.Lock()
                DiscordLogger._lock_loop = loop
        except RuntimeError:
            DiscordLogger._lock = asyncio.Lock()
            DiscordLogger._lock_loop = None
        return DiscordLogger._lock

    @classmethod
    def is_available(cls) -> bool:
        """Проверяет, не заблокирована ли отправка в Discord из-за недавних сетевых проблем или таймаутов."""
        return time.time() >= cls._circuit_breaker_until

    @classmethod
    def _record_network_failure(cls, reason: str = "") -> int:
        cls._consecutive_network_errors += 1
        # Экспоненциальная пауза: 15с -> 30с -> 60с -> 120с -> максимум 300с (5 минут)
        delay = min(300, 15 * (2 ** min(cls._consecutive_network_errors - 1, 5)))
        cls._circuit_breaker_until = time.time() + delay
        return delay

    @classmethod
    def _record_success(cls) -> None:
        cls._consecutive_network_errors = 0
        cls._circuit_breaker_until = 0.0

    @staticmethod
    def _normalize_embeds(embeds: Optional[list]) -> list:
        if not embeds:
            return []
        result = []
        for emb in embeds:
            if emb is None:
                continue
            if hasattr(emb, "to_dict"):
                result.append(emb.to_dict())
            elif isinstance(emb, dict):
                result.append(emb)
        return result[:10]

    @staticmethod
    async def send_to_channel(
        content: str = "",
        channel_id: Optional[str] = None,
        embeds: Optional[list] = None,
        return_id: bool = False,
    ):
        if Config.DISABLE_BOT:
            return None if return_id else False

        final_channel_id = str(channel_id or Config.GLOBAL_LOG_CHANNEL_ID)
        embed_payload = DiscordLogger._normalize_embeds(embeds)
        if not final_channel_id or not Config.DISCORD_BOT_TOKEN or (not content and not embed_payload):
            return None if return_id else False

        if not DiscordLogger.is_available():
            now = time.time()
            if now - DiscordLogger._last_circuit_log_time > 30.0:
                DiscordLogger._last_circuit_log_time = now
                remaining = int(DiscordLogger._circuit_breaker_until - now)
                from log_system.logger_helper import send_to_any_log
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_DISCORD_LOGGER_DISCORDLOGGER_DISCORD.format(v0=max(1, remaining)),
                    targets=["console", "file"],
                    exc_info=False
                )
            return None if return_id else False

        # Discord limit is 2000 characters. Split into chunks if necessary.
        max_chunk = 1900
        if not content and embed_payload:
            chunks = [""]
        elif len(content) <= max_chunk:
            chunks = [content]
        else:
            chunks = []
            current_chunk = []
            current_len = 0
            for line in content.splitlines(keepends=True):
                if current_len + len(line) > max_chunk:
                    if current_chunk:
                        chunks.append("".join(current_chunk))
                        current_chunk = []
                        current_len = 0
                    # If a single line is absurdly long
                    while len(line) > max_chunk:
                        chunks.append(line[:max_chunk])
                        line = line[max_chunk:]
                current_chunk.append(line)
                current_len += len(line)
            if current_chunk:
                chunks.append("".join(current_chunk))

        all_ok = True
        sent_id = None
        url = f"{DISCORD_API_BASE}/channels/{final_channel_id}/messages"
        headers = {
            "Authorization": f"Bot {Config.DISCORD_BOT_TOKEN}",
            "Content-Type": "application/json",
            "User-Agent": _DISCORD_BOT_USER_AGENT
        }

        from modules_utils.net.http_client import HttpClient
        session = await HttpClient.get_session()

        for idx, chunk in enumerate(chunks):
            async with DiscordLogger._get_lock():
                current_time = time.time()
                elapsed = current_time - DiscordLogger._last_request_time
                if elapsed < DiscordLogger._rate_limit_delay:
                    await asyncio.sleep(DiscordLogger._rate_limit_delay - elapsed)
                DiscordLogger._last_request_time = time.time()

            payload: Dict[str, Any] = {}
            if chunk:
                payload["content"] = chunk
            if idx == 0 and embed_payload:
                payload["embeds"] = embed_payload
            if not payload:
                continue
            try:
                # Используем умеренный таймаут (8с общий, 4с на подключение), чтобы не блокировать бота
                timeout_cfg = aiohttp.ClientTimeout(total=8, connect=4)
                async with session.post(url, data=json.dumps(payload), headers=headers, timeout=timeout_cfg) as response:
                    if response.status in (200, 201, 204):
                        DiscordLogger._record_success()
                        if return_id and sent_id is None and response.status != 204:
                            try:
                                data = await response.json()
                                sent_id = str(data.get("id") or "") or None
                            except Exception as _exc:
                                log_suppressed_exception(_exc, "log_system/discord_logger.py:send_to_channel")
                    elif response.status == 429:
                        all_ok = False
                        retry_after = 5.0
                        try:
                            resp_text = await response.text()
                            data = json.loads(resp_text)
                            retry_after = float(data.get("retry_after", 5.0))
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "log_system/discord_logger.py:send_to_channel")
                        DiscordLogger._circuit_breaker_until = time.time() + max(1.0, retry_after)
                        from log_system.logger_helper import send_to_any_log
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_DISCORD_LOGGER_DISCORD_API_RATE_LIMIT.format(retry_after=retry_after),
                            targets=["console", "file"],
                            exc_info=False
                        )
                        break
                    elif response.status >= 500:
                        all_ok = False
                        resp_text = ""
                        try:
                            resp_text = await response.text()
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "log_system/discord_logger.py:send_to_channel")
                        cooldown = DiscordLogger._record_network_failure(f"HTTP {response.status}")
                        from log_system.logger_helper import send_to_any_log
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_DISCORD_LOGGER_DISCORD_API.format(response_status=response.status, v0=resp_text[:100], cooldown=cooldown),
                            targets=["console", "file"],
                            exc_info=False
                        )
                        break
                    else:
                        all_ok = False
                        resp_text = ""
                        try:
                            resp_text = await response.text()
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "log_system/discord_logger.py:send_to_channel")
                        from log_system.logger_helper import send_to_any_log
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_DISCORD_LOGGER_DISCORD_API_BA90.format(response_status=response.status, v0=resp_text[:200]),
                            targets=["console", "file"],
                            exc_info=False
                        )
            except (asyncio.TimeoutError, aiohttp.ClientError, TimeoutError, OSError) as e:
                err_type = e.__class__.__name__
                err_msg = str(e) or str(BotStrings.LOG_DISCORD_TIMEOUT_DISCONNECT)
                cooldown = DiscordLogger._record_network_failure(f"{err_type}: {err_msg}")
                from log_system.logger_helper import send_to_any_log
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_DISCORD_LOGGER_DISCORDLOGGER.format(final_channel_id=final_channel_id, err_type=err_type, err_msg=err_msg, cooldown=cooldown),
                    targets=["console", "file"],
                    exc_info=False
                )
                all_ok = False
                break
            except Exception as e:
                from log_system.logger_helper import send_to_any_log
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_DISCORD_LOGGER_DISCORDLOGGER_B6B6.format(final_channel_id=final_channel_id, e=e),
                    targets=["console", "file"],
                    exc_info=False
                )
                all_ok = False
                break

        if return_id:
            return sent_id
        return all_ok

    @staticmethod
    async def edit_channel_message(
        message_id: str,
        content: str = "",
        channel_id: Optional[str] = None,
        embeds: Optional[list] = None,
    ) -> bool:
        if Config.DISABLE_BOT or not message_id:
            return False

        final_channel_id = str(channel_id or Config.GLOBAL_LOG_CHANNEL_ID)
        embed_payload = DiscordLogger._normalize_embeds(embeds)
        if not final_channel_id or not Config.DISCORD_BOT_TOKEN or (not content and not embed_payload):
            return False

        if not DiscordLogger.is_available():
            return False

        url = f"{DISCORD_API_BASE}/channels/{final_channel_id}/messages/{message_id}"
        headers = {
            "Authorization": f"Bot {Config.DISCORD_BOT_TOKEN}",
            "Content-Type": "application/json",
            "User-Agent": _DISCORD_BOT_USER_AGENT
        }
        payload: Dict[str, Any] = {"content": content or ""}
        if embed_payload:
            payload["embeds"] = embed_payload

        from modules_utils.net.http_client import HttpClient
        session = await HttpClient.get_session()

        async with DiscordLogger._get_lock():
            current_time = time.time()
            elapsed = current_time - DiscordLogger._last_request_time
            if elapsed < DiscordLogger._rate_limit_delay:
                await asyncio.sleep(DiscordLogger._rate_limit_delay - elapsed)
            DiscordLogger._last_request_time = time.time()

        try:
            timeout_cfg = aiohttp.ClientTimeout(total=8, connect=4)
            async with session.patch(url, data=json.dumps(payload), headers=headers, timeout=timeout_cfg) as response:
                if response.status in (200, 201, 204):
                    DiscordLogger._record_success()
                    return True
                if response.status == 404:
                    return False
                if response.status == 429:
                    retry_after = 5.0
                    try:
                        data = json.loads(await response.text())
                        retry_after = float(data.get("retry_after", 5.0))
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "log_system/discord_logger.py:edit_channel_message")
                    DiscordLogger._circuit_breaker_until = time.time() + max(1.0, retry_after)
                    return False
                return False
        except Exception:
            return False

    @staticmethod
    def get_role_display(role_id: Optional[int]) -> str:
        """Возвращает отображаемое имя роли без @"""
        if not role_id:
            return BotStrings.ROLE_NOT_SET
        
        try:
            from clients.bot_instance import bot
            guild = bot.get_guild(Config.SERVER_ID)
            if guild:
                role = guild.get_role(role_id)
                if role:
                    return f"**{role.name}**"
        except Exception as _exc:
            log_suppressed_exception(_exc, "log_system/discord_logger.py:get_role_display")
        
        return f"**{BotStrings.ROLE_DISPLAY_TEMPLATE.format(role_id=role_id)}**"

    @staticmethod
    def get_channel_display(channel_id: Optional[int]) -> str:
        """Возвращает отображаемое имя или упоминание канала."""
        if not channel_id:
            return BotStrings.CHANNEL_NOT_SET
        
        try:
            from clients.bot_instance import bot
            channel = bot.get_channel(int(channel_id))
            if channel:
                return f"**#{channel.name}**"
        except Exception as _exc:
            log_suppressed_exception(_exc, "log_system/discord_logger.py:get_channel_display")
        
        return f"**{BotStrings.CHANNEL_DISPLAY_TEMPLATE.format(channel_id=channel_id)}**"

    @staticmethod
    async def send_startup_notification(startup_data: Dict[str, Any]) -> bool:
        """
        Отправляет уведомление о старте бота.
        Отправляется ВСЕГДА, независимо от настроек логирования.
        Разбито по логическим смысловым блокам для надежной доставки и структурированного отображения.
        """
        if Config.DISABLE_BOT:
            return False
        from log_system.logger_helper import send_to_any_log
        
        await send_to_any_log("debug", BotStrings.LOG_DISCORD_LOGGER_DISCORD, emoji=LogEmojis.DEBUG)
        
        if not Config.GLOBAL_LOG_CHANNEL_ID:
            await send_to_any_log("info", BotStrings.LOG_DISCORD_LOGGER_GLOBAL_LOG_CHANNEL_ID, emoji=LogEmojis.INFO)
            return False
        if not Config.DISCORD_BOT_TOKEN:
            await send_to_any_log("info", BotStrings.LOG_DISCORD_LOGGER_DISCORD_BOT_TOKEN, emoji=LogEmojis.INFO)
            return False
            
        await send_to_any_log("debug", BotStrings.LOG_DISCORD_LOGGER_MSG, emoji=LogEmojis.DEBUG)
        
        try:
            role_id = Config.ALERT_ROLE_ID
            role_display = DiscordLogger.get_role_display(role_id)
            
            def status_emoji(key: str) -> str:
                return Emojis.SUCCESS if startup_data['modules_status'].get(key, False) else Emojis.FAILURE

            modules_status = startup_data.get('modules_status', {})
            active_modules_count = sum(1 for v in modules_status.values() if bool(v))
            total_modules_count = len(modules_status)

            stream_keys = ['live', 'youtube', 'rutube', 'twitch_live', 'kick_live', 'vk_com_live', 'goodgame_live']
            content_keys = ['posts', 'youtube', 'rutube', 'div2_wendors_week', 'vk_assets']
            service_keys = ['trello', 'channel_protection', 'role_dependency', 'user_activity', 'game_tracker', 'voice_region', 'secret_vendors', 'game_schedule', 'twitch_drops', 'auto_publish', 'channel_notify']

            active_streams_count = sum(1 for k in stream_keys if modules_status.get(k, False))
            active_content_count = sum(1 for k in content_keys if modules_status.get(k, False))
            active_services_count = sum(1 for k in service_keys if modules_status.get(k, False))

            blocks = []

            # -------------------------------------------------------------
            # БЛОК 1: Заголовок, Время, Модули, Предыдущая остановка и Модули Стримов
            # -------------------------------------------------------------
            version_info = BotStrings.get_version_info()
            whats_new = version_info.get("changes") or version_info.get("whats_new") or version_info.get("changelog")
            whats_new_line = []
            if whats_new:
                if isinstance(whats_new, list):
                    whats_new_str = "; ".join(str(x) for x in whats_new)
                else:
                    whats_new_str = str(whats_new)
                whats_new_line = [f"{StartupEmojis.SPARKLES} **{BotStrings.STARTUP_WHATS_NEW}:** {whats_new_str}"]

            block1_lines = [
                f"{StartupEmojis.BOT} **{BotStrings.STARTUP_TITLE}** _({BotStrings.BOT_VERSION_FULL})_",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"{Emojis.CALENDAR} **{BotStrings.STARTUP_TIME_LABEL}:** {get_full_local_time()} ({get_human_timezone(startup_data.get('timezone_region', 'Europe/Moscow'))})",
                f"{StartupEmojis.SYSTEM} **{BotStrings.STARTUP_ACTIVE_MODULES}:** `{active_modules_count}/{total_modules_count}`",
                *whats_new_line,
                ""
            ]
            
            if startup_data.get('stop_reason'):
                block1_lines.append(f"{StartupEmojis.WARNING} **{BotStrings.STARTUP_PREVIOUS_STOP}:** `{startup_data['stop_reason']}`")
                block1_lines.append("")

            # Тип проверки Twitch
            twitch_enabled = startup_data.get('modules_status', {}).get('twitch_live', False)
            twitch_check_type = startup_data.get('twitch_check_type', '')
            twitch_tracking_info = (
                BotStrings.STARTUP_TWITCH_TYPE.format(type=twitch_check_type)
                if (twitch_enabled and twitch_check_type) else ""
            )
            unit_streams = str(BotStrings.STARTUP_UNIT_STREAMS_SHORT)
            unit_lives = str(BotStrings.STARTUP_UNIT_LIVES)
            unit_channels = str(BotStrings.STARTUP_UNIT_CHANNELS)

            block1_lines.extend([
                f"### {StartupEmojis.STREAMERS} {BotStrings.STARTUP_MONITORING_STREAMS} ({active_streams_count}/{len(stream_keys)})",
                f"*   {status_emoji('live')} **{BotStrings.STARTUP_STREAM_VK_LIVE}:** `{startup_data.get('vk_live_count', 0)}` {unit_streams}",
                f"*   {status_emoji('youtube')} **{BotStrings.STARTUP_STREAM_YOUTUBE}:** `{startup_data.get('youtube_live_count', 0)}` {unit_lives}",
                f"*   {status_emoji('rutube')} **{BotStrings.STARTUP_STREAM_RUTUBE}:** `{startup_data.get('rutube_live_count', 0)}` {unit_lives}",
                f"*   {status_emoji('twitch_live')} **{BotStrings.STARTUP_STREAM_TWITCH}:** `{startup_data.get('twitch_count', 0)}` {unit_channels}{twitch_tracking_info}",
                f"*   {status_emoji('kick_live')} **{BotStrings.STARTUP_STREAM_KICK}:** `{startup_data.get('kick_count', 0)}` {unit_channels}",
                f"*   {status_emoji('vk_com_live')} **{BotStrings.STARTUP_STREAM_VK_COM}:** `{startup_data.get('vk_com_count', 0)}` {unit_channels}",
                f"*   {status_emoji('goodgame_live')} **{BotStrings.STARTUP_STREAM_GOODGAME}:** `{startup_data.get('goodgame_count', 0)}` {unit_channels}"
            ])
            blocks.append("\n".join(block1_lines))

            # -------------------------------------------------------------
            # БЛОК 2: Модули Контента
            # -------------------------------------------------------------
            youtube_api_count = startup_data.get('youtube_api_count', 0)
            youtube_rss_count = startup_data.get('youtube_rss_count', 0)
            youtube_tracking_info = (
                BotStrings.STARTUP_YOUTUBE_TRACKING.format(api=youtube_api_count, rss=youtube_rss_count)
                if (youtube_api_count or youtube_rss_count) else ""
            )

            block2_lines = [
                f"### {StartupEmojis.POSTS} {BotStrings.STARTUP_MONITORING_CONTENT} ({active_content_count}/{len(content_keys)})",
                f"*   {status_emoji('posts')} **{BotStrings.STARTUP_CONTENT_VK_WALL}:** `{startup_data.get('vk_wall_count', 0)}` {BotStrings.STARTUP_UNIT_IN_USE}",
                f"*   {status_emoji('youtube')} **{BotStrings.STARTUP_CONTENT_YOUTUBE}:** `{startup_data.get('youtube_video_count', 0)}` {unit_channels}{youtube_tracking_info}",
                f"*   {status_emoji('rutube')} **{BotStrings.STARTUP_CONTENT_RUTUBE}:** `{startup_data.get('rutube_video_count', 0)}` {unit_channels}",
                f"*   {status_emoji('div2_wendors_week')} **{BotStrings.STARTUP_CONTENT_DIV2_WW}:** `{startup_data.get('div2_wendors_week_count', 0)}`",
                f"*   {status_emoji('vk_assets')} **{BotStrings.STARTUP_CONTENT_VK_ASSETS}:** `{startup_data.get('vk_assets_count', 0)}` {BotStrings.STARTUP_UNIT_RESOURCES}"
            ]
            blocks.append("\n".join(block2_lines))

            # -------------------------------------------------------------
            # БЛОК 3: Управление системами и Сервисные модули
            # -------------------------------------------------------------
            from clients.bot_instance import bot
            trap_channel_id = getattr(Config, 'AUTO_BAN_CHANNEL_ID', None)
            trap_role_id = getattr(Config, 'AUTO_BAN_ROLE_ID', None)
            trap_info = ""
            if trap_channel_id and trap_role_id:
                trap_channel = bot.get_channel(trap_channel_id)
                trap_channel_name = f"#{trap_channel.name}" if trap_channel else f"ID {trap_channel_id}"
                
                trap_role_name = f"ID {trap_role_id}"
                server_id = getattr(Config, 'SERVER_ID', None)
                if server_id:
                    guild = bot.get_guild(server_id)
                    if guild:
                        role = guild.get_role(trap_role_id)
                        if role:
                            trap_role_name = role.name
                else:
                    for guild in bot.guilds:
                        role = guild.get_role(trap_role_id)
                        if role:
                            trap_role_name = role.name
                            break
                trap_info = (
                    f"\n    *   {StartupEmojis.TRAP} **{BotStrings.STARTUP_TRAP_INFO}:** "
                    + BotStrings.STARTUP_TRAP_DETAIL.format(channel=trap_channel_name, role=trap_role_name)
                )

            dep_immediate = BotStrings.STARTUP_DEP_IMMEDIATE if getattr(Config, 'ROLE_DEPENDENCY_IMMEDIATE_CHECK', True) else BotStrings.STARTUP_DEP_TIMER
            block3_lines = [
                f"### {StartupEmojis.TOOLS} {BotStrings.STARTUP_SYSTEMS_CONTROL} ({active_services_count}/{len(service_keys)})",
                f"*   {status_emoji('trello')} **{BotStrings.STARTUP_SYSTEM_TRELLO}:** `{startup_data.get('trello_count', 0)}` {BotStrings.STARTUP_UNIT_BOARDS}",
                f"*   {status_emoji('channel_protection')} **{BotStrings.STARTUP_SYSTEM_PROTECTION}:** `{startup_data.get('protected_count', 0)}` {unit_channels}" + trap_info,
                f"*   {status_emoji('role_dependency')} **{BotStrings.STARTUP_SYSTEM_ROLE_DEP}:** `{startup_data.get('role_dependency_count', 0)}` {BotStrings.STARTUP_UNIT_LINKS} ({dep_immediate})",
                f"*   {status_emoji('user_activity')} **{BotStrings.STARTUP_SYSTEM_USER_ACT}:** {status_emoji('user_activity')}",
                f"*   {status_emoji('game_tracker')} **{BotStrings.STARTUP_SYSTEM_GAME_TRACKER}:** {status_emoji('game_tracker')}",
                f"*   {status_emoji('voice_region')} **{BotStrings.STARTUP_SYSTEM_VOICE_REGIONS}:** {status_emoji('voice_region')}",
                f"*   {status_emoji('secret_vendors')} **{BotStrings.STARTUP_SYSTEM_SECRET_VENDORS}:** {status_emoji('secret_vendors')}",
                f"*   {status_emoji('game_schedule')} **{BotStrings.STARTUP_SYSTEM_GAME_SCHEDULE}:** {status_emoji('game_schedule')}",
                f"*   {status_emoji('twitch_drops')} **{BotStrings.STARTUP_SYSTEM_TWITCH_DROPS}:** {status_emoji('twitch_drops')}",
                f"*   {status_emoji('auto_publish')} **{BotStrings.STARTUP_SYSTEM_AUTO_PUBLISH}:** {status_emoji('auto_publish')}",
                f"*   {status_emoji('channel_notify')} **{BotStrings.STARTUP_SYSTEM_CHANNEL_NOTIFY}:** `{startup_data.get('channel_notify_count', 0)}` {BotStrings.STARTUP_UNIT_CHAINS}"
            ]
            blocks.append("\n".join(block3_lines))

            module_errors = startup_data.get("module_errors", {})
            if module_errors:
                error_lines = [
                    f"### {StartupEmojis.WARNING} {BotStrings.STARTUP_MODULE_ERRORS}"
                ]
                for module_key, error_text in module_errors.items():
                    safe_error = str(error_text).replace("`", "'")[:500]
                    error_lines.append(f"*   {Emojis.FAILURE} **{module_key}:** `{safe_error}`")
                blocks.append("\n".join(error_lines))

            # -------------------------------------------------------------
            # БЛОК 4: Конфигурация и Параметры Окружения
            # -------------------------------------------------------------
            logger_status = BotStrings.LOGGER_STATUS_DISABLED if startup_data.get('disable_logger', False) else BotStrings.LOGGER_STATUS_ENABLED
            adaptive_polling_status = BotStrings.ADAPTIVE_POLLING_ENABLED if Config.VK_ADAPTIVE_POLLING_ENABLED else BotStrings.ADAPTIVE_POLLING_DISABLED
            
            auto_restart_enabled = startup_data.get('use_auto_restart', Config.USE_AUTO_RESTART)
            auto_restart_interval = startup_data.get('auto_restart_interval', Config.AUTO_RESTART_INTERVAL_MINUTES)
            restart_schedule_enabled = startup_data.get('restart_schedule_enabled')
            if restart_schedule_enabled is None:
                try:
                    from modules_utils.system.restart_scheduler import RestartScheduleManager
                    restart_schedule_enabled = RestartScheduleManager.is_enabled()
                except Exception:
                    restart_schedule_enabled = False

            stop_reason = startup_data.get('stop_reason')
            reason_info = BotStrings.STARTUP_REASON_SUFFIX.format(reason=stop_reason) if stop_reason else ""
            if restart_schedule_enabled:
                restart_info = f"`{BotStrings.STATUS_ENABLED}`{reason_info}"
            elif auto_restart_enabled:
                if auto_restart_interval and auto_restart_interval > 0:
                    interval_txt = BotStrings.STARTUP_INTERVAL_MIN.format(n=auto_restart_interval)
                    restart_info = (
                        f"`{BotStrings.STATUS_ENABLED}`"
                        + BotStrings.STARTUP_INTERVAL_SUFFIX.format(interval=interval_txt)
                        + reason_info
                    )
                else:
                    restart_info = (
                        f"`{BotStrings.STATUS_ENABLED}`"
                        + BotStrings.STARTUP_INTERVAL_SUFFIX.format(interval=BotStrings.INTERVAL_DISABLED)
                        + reason_info
                    )
            else:
                restart_info = f"`{BotStrings.STATUS_DISABLED}`{reason_info}"

            # Статус Windows и режим ресурсов (локальные или с сайта)
            is_windows = startup_data.get('is_windows', getattr(Config, 'IS_WINDOWS', False))
            windows_status_str = f"{Emojis.SUCCESS} `{BotStrings.STATUS_ENABLED}`" if is_windows else f"{Emojis.FAILURE} `{BotStrings.STATUS_DISABLED}`"

            assets_mode = str(startup_data.get('assets_storage_mode', getattr(Config, 'ASSETS_STORAGE_MODE', 'remote'))).lower().strip()
            if assets_mode == 'local':
                assets_mode_str = BotStrings.STARTUP_ASSETS_MODE_LOCAL
            elif assets_mode in ('custom', 'direct', 'urls'):
                assets_mode_str = BotStrings.STARTUP_ASSETS_MODE_CUSTOM
            else:
                assets_mode_str = BotStrings.STARTUP_ASSETS_MODE_REMOTE

            block4_lines = [
                f"### {StartupEmojis.SETTINGS} {BotStrings.STARTUP_CONFIGURATION}",
                f"*   **{BotStrings.STARTUP_SETTING_PLATFORM_OS}:** {windows_status_str}",
                f"*   **{BotStrings.STARTUP_SETTING_ASSETS_MODE}:** `{assets_mode_str}`",
                f"*   **{BotStrings.STARTUP_SETTING_LOG_CHANNEL}:** {DiscordLogger.get_channel_display(Config.GLOBAL_LOG_CHANNEL_ID)}",
                f"*   **{BotStrings.STARTUP_SETTING_ERROR_CHANNEL}:** {DiscordLogger.get_channel_display(Config.ERROR_LOG_CHANNEL_ID or Config.GLOBAL_LOG_CHANNEL_ID)}"
            ]

            # Если задан канал хранения ресурсов в Discord
            if getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None):
                block4_lines.append(f"*   **{BotStrings.STARTUP_SETTING_ASSETS_CHANNEL}:** {DiscordLogger.get_channel_display(Config.ASSETS_STORAGE_CHANNEL_ID)}")

            block4_lines.extend([
                f"*   **{BotStrings.STARTUP_SETTING_ERRORS}:** {role_display}",
                f"*   **{BotStrings.STARTUP_SETTING_NOTIF_ROLE}:** {DiscordLogger.get_role_display(Config.DEFAULT_LIVE_ROLE_ID)}",
                f"*   **{BotStrings.STARTUP_SETTING_PING_ROLE}:** {DiscordLogger.get_role_display(Config.DEFAULT_LIVE_PING_ROLE_ID)}",
                f"*   **{BotStrings.STARTUP_SETTING_VK_TOKEN}:** `{get_vk_token_description(Config.VK_TOKEN)}`",
                *( [f"*   **{BotStrings.STARTUP_SETTING_VK_SERVICE_TOKEN}:** `{get_vk_token_description(Config.VK_SERVICE_TOKEN)}`"] if Config.VK_SERVICE_TOKEN else [] ),
                f"*   **{BotStrings.STARTUP_SETTING_LOGGER}:** `{logger_status}`",
                f"*   **{BotStrings.STARTUP_SETTING_ADAPTIVE}:** `{adaptive_polling_status}`",
                f"*   **{BotStrings.STARTUP_SETTING_RESTART}:** {restart_info}",
            ])

            # Если включен перезапуск по расписанию, выводим строку расписания; если по интервалу (или отключено) — не выводим
            if restart_schedule_enabled:
                block4_lines.append(
                    f"*   **{BotStrings.STARTUP_SETTING_RESTART_SCHEDULE}:** `{startup_data.get('restart_schedule_info', BotStrings.RESTART_SCHEDULE_DISABLED)}`"
                )

            block4_lines.extend([
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"{StartupEmojis.SPARKLES} *{BotStrings.STARTUP_FOOTER}*"
            ])
            blocks.append("\n".join(block4_lines))

            await send_to_any_log("debug", BotStrings.LOG_MESSAGE_PREPARED_SENDING, emoji=LogEmojis.DEBUG)
            
            # Отправляем блоки по очереди
            all_sent = True
            for block_content in blocks:
                success = await DiscordLogger.send_to_channel(content=block_content)
                if not success:
                    all_sent = False
                    break

            if all_sent:
                from clients.bot_instance import bot
                channel = bot.get_channel(int(Config.GLOBAL_LOG_CHANNEL_ID)) if (bot and Config.GLOBAL_LOG_CHANNEL_ID) else None
                channel_info = f"'{channel.name}'" if channel else str(Config.GLOBAL_LOG_CHANNEL_ID)
                await send_to_any_log("success", BotStrings.LOG_STARTUP_NOTIFICATION_SUCCESS.format(channel_info=channel_info), emoji=LogEmojis.SUCCESS)
            else:
                await send_to_any_log("warning", BotStrings.LOG_STARTUP_NOTIFICATION_FAIL, emoji=LogEmojis.WARNING, targets=["console", "file"], exc_info=False)
            return all_sent
            
        except Exception as e:
            await send_to_any_log("warning", BotStrings.LOG_DISCORD_LOGGER_MSG_3842.format(e=e), emoji=LogEmojis.WARNING, targets=["console", "file"], exc_info=False)
            return False

    @staticmethod
    async def send_warning_alert(warning_msg: str) -> bool:
        if Config.DISABLE_BOT:
            return False
        target_channel_id = Config.ERROR_LOG_CHANNEL_ID or Config.GLOBAL_LOG_CHANNEL_ID
        if not target_channel_id or not Config.DISCORD_BOT_TOKEN or not DiscordLogger.is_available():
            return False

        content = "\n".join([
            f"{LogEmojis.WARNING} **{BotStrings.WARNING_ALERT_OCCURRED}**",
            "",
            f"**{BotStrings.WARNING_ALERT_TITLE}**",
            warning_msg,
            "",
            f"**{BotStrings.WARNING_ALERT_TIME}**",
            get_full_local_time(),
        ])
        return await DiscordLogger.send_to_channel(content=content, channel_id=str(target_channel_id))

    @staticmethod
    async def send_restore_alert(error_msg: str, mention: bool = True, traceback_str: Optional[str] = None) -> bool:
        """
        Отправляет уведомление о критической ошибке.
        Отправляется ВСЕГДА, независимо от настроек логирования.
        Использует отдельный канал для ошибок (ERROR_LOG_CHANNEL_ID), если задан,
        иначе отправляет в общий канал логов (GLOBAL_LOG_CHANNEL_ID).
        """
        if Config.DISABLE_BOT:
            return False
        target_channel_id = Config.ERROR_LOG_CHANNEL_ID or Config.GLOBAL_LOG_CHANNEL_ID
        if not target_channel_id or not Config.DISCORD_BOT_TOKEN:
            return False

        if not DiscordLogger.is_available():
            return False
            
        mention_str = f"<@&{Config.ALERT_ROLE_ID}> " if (mention and Config.ALERT_ROLE_ID) else ""
        content_lines = [
            f"{mention_str}{LogEmojis.WARNING} **{BotStrings.ERROR_ALERT_OCCURRED}**",
            "",
            f"**{StartupEmojis.ERROR_ALERT} {BotStrings.ERROR_ALERT_TITLE}**",
            f"{error_msg}",
            ""
        ]
        if traceback_str:
            content_lines.extend([
                f"**{BotStrings.ERROR_ALERT_TRACEBACK}**",
                f"{traceback_str}",
                ""
            ])
        content_lines.extend([
            f"**{BotStrings.ERROR_ALERT_TIME}**",
            f"{get_full_local_time()}"
        ])
        content = "\n".join(content_lines)
        success = await DiscordLogger.send_to_channel(content=content, channel_id=str(target_channel_id))
        if success:
            from log_system.logger_helper import send_to_any_log, send_log_to_mentions_file
            log_msg = str(BotStrings.LOG_RESTORE_ALERT_SUCCESS)
            if mention:
                log_msg += BotStrings.LOG_RESTORE_ALERT_ROLE.format(role_id=Config.ALERT_ROLE_ID)
                send_log_to_mentions_file(
                    BotStrings.LOG_RESTORE_ALERT_MENTIONS.format(role_id=Config.ALERT_ROLE_ID, error_msg=error_msg[:200])
                )
            await send_to_any_log("warning", log_msg, emoji=LogEmojis.RESTORE_ALERT, targets=["console", "file"])
        else:
            from log_system.logger_helper import send_to_any_log
            await send_to_any_log("warning", BotStrings.LOG_RESTORE_ALERT_FAIL, emoji=LogEmojis.WARNING, targets=["console", "file"], exc_info=False)
        return success
