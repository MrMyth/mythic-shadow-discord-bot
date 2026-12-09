# modules/integrations/vk_wall/monitor.py
import asyncio
import traceback
import time
from datetime import datetime
from typing import Dict, Any, Optional
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules.integrations.vk_wall.database_wall import (
    is_post_processed,
    mark_post_as_processed as save_post_as_processed,
    get_processed_post,
    update_post_timestamp,
    is_group_wall_initialized,
    mark_group_as_seeded,
)
from modules.integrations.vk_wall.content_processor.processor import ContentProcessor
from clients.discord_client import DiscordBotManager
from modules_utils.net.vk_api_client import VKApiClient
from constants.base import VKAPI
from settings.config import Config
from modules_utils.streams.base_monitor import BaseMonitor
from modules_utils.discord.event_manager import EventManager
from modules_utils.core.async_utils import safe_create_task
from modules_utils.system.silence_watchdog import get_silence_watchdog
from modules_utils.core.suppressed_log import log_suppressed_exception


class GroupMonitor(BaseMonitor):
    def __init__(self, platform_name: str, group_config: Dict[str, Any], discord_bot: DiscordBotManager):
        from modules_utils.core.type_utils import clean_vk_token
        import os as _os
        # Создаем копию словаря, чтобы не мутировать исходный конфиг
        self.group_config = group_config.copy()
        if "vk_token" in self.group_config:
            raw_token = self.group_config["vk_token"]
            # Поддержка ссылок на переменные окружения: "env:VAR_NAME"
            if isinstance(raw_token, str) and raw_token.startswith("env:"):
                env_key = raw_token[4:].strip()
                raw_token = _os.environ.get(env_key, "")
                if not raw_token:
                    import logging
                    logging.warning(
                        BotStrings.LOG_VK_WALL_GROUPMONITOR_VK_TOKEN_GROUP_REFERENCES_ENVIRONME.format(v0=group_config.get('platform_id'), env_key=env_key)
                    )
            self.group_config["vk_token"] = clean_vk_token(raw_token)

        super().__init__(
            platform_name=platform_name,
            platform_id=group_config.get("platform_id", ""),
            discord_bot=discord_bot,
        )

        self.is_first_run = True
        self.group_id = group_config.get("id") # Может быть уже в конфиге из кэша
        self.real_tracking_method = "polling"
        self.last_request_success = False
        self.last_used_token_type = "unknown"
        self.token_auth_error_count = 0
        self.last_error_msg: Optional[str] = None
        self._consecutive_errors: int = 0
        self._circuit_open_until: float = 0.0
        self._last_new_post_time: float = 0.0
        self._last_silence_alert_time: float = 0.0
        self._interval_multiplier: float = 1.0
        self._failed_posts: list[Any] = []
        # Доставленные посты, чей DB-marker не удалось записать. Ретрай меняет
        # только состояние в БД и никогда не отправляет пост повторно.
        self._pending_processed_posts: Dict[tuple[int, str], Dict[str, Any]] = {}
        self._seed_existing: bool = False
        self._seeded_count: int = 0
        self.processor = ContentProcessor(discord_bot.bot)
        self._local_token_is_group_token = False

    def _silence_watchdog_enabled(self) -> bool:
        """Per-group toggle. Default True; disable for rare-post/long-poll groups via group_config."""
        raw = self.group_config.get("silence_watchdog_enabled", None)
        if raw is None:
            raw = self.group_config.get("silence_watchdog", None)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            return raw.strip().lower() not in ("false", "0", "no", "off", "disable", "disabled")
        return True

    def _silence_threshold_seconds(self) -> int:
        """Per-group threshold.

        `silence_watchdog_minutes` / `silence_threshold_minutes` override; else `silence_threshold_seconds`;
        else default `max(900, check_interval * 6)`. Honors `silence_watchdog_longpoll_multiplier`
        for `bots_longpoll`/`user_longpoll`. SilenceWatchdog clamps to >=60s anyway.
        """
        check_interval = 300
        try:
            check_interval = int(self.group_config.get("check_interval", 300) or 300)
        except (TypeError, ValueError):
            check_interval = 300
        if check_interval <= 0:
            check_interval = 300

        for key in ("silence_watchdog_minutes", "silence_threshold_minutes"):
            if self.group_config.get(key) is not None:
                try:
                    return max(60, int(self.group_config.get(key)) * 60)
                except (TypeError, ValueError):
                    pass
        if self.group_config.get("silence_threshold_seconds") is not None:
            try:
                return max(60, int(self.group_config.get("silence_threshold_seconds")))
            except (TypeError, ValueError):
                pass

        base = max(900, check_interval * 6)
        tracking_method = str(self.group_config.get("tracking_method", "polling") or "polling").strip().lower()
        if tracking_method in ("bots_longpoll", "user_longpoll"):
            try:
                multiplier = float(self.group_config.get("silence_watchdog_longpoll_multiplier", 1.0))
            except (TypeError, ValueError):
                multiplier = 1.0
            base = int(base * max(1.0, multiplier))
        return base

    def _mark_activity(self) -> None:
        try:
            get_silence_watchdog().mark_activity(
                f"vk_wall:{self.platform_id}",
                f"VK Wall:{self.group_config.get('name', self.platform_id)}",
            )
        except Exception:
            pass

    async def start(self):
        """Запускает мониторинг группы. При неожиданном краше автоматически перезапускается."""
        import random

        # Флаги для координатора объединённого уведомления (см. send_combined_local_token_notices).
        # _lp_expected: None — режим (polling/bots_longpoll) ещё не определён;
        # True — группа в режиме Bots Long Poll и ждём проверку/уведомление;
        # False — предупреждение не ожидается (polling, без локального токена, и т.п.).
        self._vk_monitor_started = True
        self._lp_expected = None
        self._has_local_token = False
        self._local_token_notice_done = False

        # Разносим первый запуск во времени (jitter)
        await asyncio.sleep(random.uniform(0, 8))

        try:
            get_silence_watchdog().register(
                f"vk_wall:{self.platform_id}",
                f"VK Wall:{self.group_config.get('name', self.platform_id)}",
                self._silence_threshold_seconds(),
                enabled=self._silence_watchdog_enabled(),
            )
        except Exception as _exc:
            log_suppressed_exception(_exc, "vk_wall/monitor.py:start:register_silence")

        from modules_utils.net.http_client import HttpClient
        self.session = await HttpClient.get_session()
        await self.resolve_group_id()

        if not self.group_id:
            await send_to_any_log("error", BotStrings.VK_MONITOR_FAILED_RESOLVE_ID.format(platform_id=self.group_config.get('platform_id')), emoji=LogEmojis.ERROR)
            self.is_running = False
            return

        # Загружаем время последнего поста из БД во избежание ложных уведомлений о молчании
        try:
            from modules.integrations.vk_wall.database_wall import get_latest_post_timestamp
            latest_ts = await get_latest_post_timestamp(str(self.group_id))
            self._last_new_post_time = latest_ts if latest_ts else time.time()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/integrations/vk_wall/monitor.py:load_latest_post_timestamp")
            self._last_new_post_time = time.time()

        tracking_method = self.group_config.get("tracking_method", "polling").strip().lower()

        # Если это профиль пользователя (group_id > 0), Bots Long Poll технически невозможен.
        if self.group_id and self.group_id > 0 and tracking_method == "bots_longpoll":
            await send_to_any_log("warning", BotStrings.VK_MONITOR_BOTS_LP_NOT_AVAILABLE_USER.format(name=self.group_config.get('name')), emoji=LogEmojis.WARNING)
            tracking_method = "polling"

        self.real_tracking_method = tracking_method
        self._lp_expected = tracking_method == "bots_longpoll"
        name = self.group_config.get('name', self.group_config.get('platform_id'))

        restart_delay = 30  # начальная задержка перезапуска (сек)

        while True:  # внешний цикл самовосстановления
            self.is_running = True
            await send_to_any_log("info", BotStrings.VK_MONITOR_STARTING_MODE.format(name=name, mode=tracking_method), emoji=LogEmojis.INFO)
            try:
                if tracking_method == "bots_longpoll":
                    await self._run_bots_longpoll()
                elif tracking_method == "user_longpoll":
                    await self._run_user_longpoll()
                else:
                    await self._run_standard_polling()
                # Нормальный выход (is_running=False снаружи) — прекращаем цикл
                break
            except asyncio.CancelledError:
                self.is_running = False
                return
            except Exception as e:
                self.error_count += 1
                from modules_utils.system.stats_manager import stats_manager
                stats_manager.log_error()
                tb = traceback.format_exc()
                await send_to_any_log("error",
                    BotStrings.VK_LP_CRITICAL_MONITOR_ERR.format(
                        name=name,
                        error=str(e)[:200],
                        traceback=tb[:600],
                        delay=restart_delay
                    ),
                    emoji=LogEmojis.ERROR)

            if not self.is_running:
                break

            # Раньше здесь был один sleep до 600 с: stop() выставлял флаг, но
            # монитор всё равно «спал» ещё до 10 минут. Дробим ожидание и
            # проверяем флаг останова после каждого шага.
            remaining = restart_delay
            while remaining > 0 and self.is_running:
                step = min(1.0, remaining)
                await asyncio.sleep(step)
                remaining -= step
            if not self.is_running:
                break

            restart_delay = min(restart_delay * 2, 600)  # экспоненциальный бэкофф, макс. 10 мин
            self.session = await HttpClient.get_session()  # обновляем сессию перед перезапуском

    async def _run_standard_polling(self):
        """Стандартный опрос через wall.get с адаптивным интервалом и circuit breaker."""
        from modules.integrations.vk_wall.polling_runners import run_standard_polling
        await run_standard_polling(self)

    async def _run_bots_longpoll(self):
        """Режим Bots Long Poll API (групповой токен)."""
        from modules.integrations.vk_wall.polling_runners import run_bots_longpoll
        await run_bots_longpoll(self)

    async def _run_user_longpoll(self):
        """Режим User Long Poll API с дублирующим фоновым периодическим опросом."""
        from modules.integrations.vk_wall.polling_runners import run_user_longpoll
        await run_user_longpoll(self)

    async def resolve_group_id(self):
        """Получает ID группы по platform_id"""
        if not self.platform_id:
            await send_to_any_log("error", BotStrings.VK_MONITOR_FAILED_RESOLVE_ID.format(platform_id=self.group_config.get('name')), emoji=LogEmojis.ERROR)
            return
        
        if self.group_id:
            return

        # Для разрешения ID группы предпочтительнее использовать глобальный пользовательский или сервисный токен (избегаем ошибок прав групповых токенов)
        resolve_token = Config.VK_TOKEN or Config.VK_SERVICE_TOKEN or self.group_config.get("vk_token")
        group_id = await VKApiClient.get_group_id(self.platform_id, token=resolve_token)
        if group_id:
            self.group_id = group_id
            group_name = self.group_config.get('name', self.platform_id)
            await send_to_any_log("success", BotStrings.VK_MONITOR_GROUP_RESOLVED.format(name=group_name, platform_id=self.platform_id, group_id=group_id), emoji=LogEmojis.SUCCESS)
        else:
            await send_to_any_log("error", BotStrings.VK_MONITOR_FAILED_RESOLVE_ID.format(platform_id=self.platform_id), emoji=LogEmojis.ERROR)

    async def check_group(self):
        """Проверяет новые посты с защитой от параллельного запуска одного монитора.

        user_longpoll и backup-цикл могут вызвать check_group одновременно
        (общий семафор scheduler'а этого не исключает) — что давало дубли постов
        и гонку на _failed_posts.
        """
        if getattr(self, "_check_in_progress", False):
            return False
        self.last_request_success = False
        self._check_in_progress = True
        try:
            await self.check_group_impl()
            return bool(self.last_request_success)
        finally:
            self._check_in_progress = False

    async def check_group_impl(self):
        """Проверяет новые посты в группе"""
        self.last_check_time = datetime.now()
        if not self.group_id:
            return

        await self.retry_pending_processed_posts()

        # Проверка на молчание группы (silence check)
        if self._last_new_post_time > 0.0:
            silence_duration = time.time() - self._last_new_post_time
            silence_days_limit = Config.VK_MAX_SILENCE_DAYS
            if silence_days_limit is None or silence_days_limit <= 0:
                silence_days_limit = 7
            max_silence_seconds = silence_days_limit * 24 * 3600
            if silence_duration > max_silence_seconds:
                if time.time() - self._last_silence_alert_time > 24 * 3600:
                    self._last_silence_alert_time = time.time()
                    silence_days = silence_duration / (24 * 3600)
                    msg = BotStrings.VK_MONITOR_SILENCE_WARNING.format(
                        name=self.group_config.get('name', self.platform_id),
                        platform_id=self.platform_id,
                        days=f"{silence_days:.1f}",
                        threshold=silence_days_limit
                    )
                    await send_to_any_log("warning", msg, emoji=LogEmojis.WARNING)
            
        await send_to_any_log("info", BotStrings.VK_MONITOR_CHECKING_POSTS.format(name=self.group_config.get('name', self.platform_id)), emoji=LogEmojis.INFO, targets=["console", "file"])

        self._seed_existing = False
        self._seeded_count = 0
        if self.group_config.get("skip_old_posts", False):
            if not await is_group_wall_initialized(str(self.group_id)):
                self._seed_existing = True
        
        if self.is_first_run:
            count = self.group_config.get('initial_post_count', 5)
            await send_to_any_log("info", BotStrings.VK_MONITOR_FIRST_RUN_COUNT.format(name=self.group_config.get('name', self.platform_id), count=count), emoji=LogEmojis.INFO)
        else:
            count = self.group_config.get('posts_per_check', 1)
            
        # Сбрасываем флаг перед вызовом
        self.last_request_success = False
        self.last_used_token_type = "unknown"
        
        posts = await self.get_vk_posts_async(count)
        
        # Обновляем время успеха, если запрос прошел успешно (даже если вернулось 0 постов)
        if self.last_request_success:
            self.last_success_time = datetime.now()
            self._mark_activity()
            
            # Если это первая успешная проверка в текущей сессии, выводим расширенную информацию о подключении
            if self.is_first_run:
                from modules_utils.core.type_utils import get_vk_token_description
                local_tok = self.group_config.get("vk_token")
                if local_tok:
                    has_local = BotStrings.VK_HAS_LOCAL_TOKEN.format(desc=get_vk_token_description(local_tok))
                else:
                    tok_name = "VK_TOKEN" if Config.VK_TOKEN else ("VK_SERVICE_TOKEN" if Config.VK_SERVICE_TOKEN else str(BotStrings.VK_TOKEN_MISSING))
                    has_local = BotStrings.VK_NO_LOCAL_TOKEN.format(tok_name=tok_name, desc=get_vk_token_description(Config.VK_TOKEN or Config.VK_SERVICE_TOKEN))
                
                real_method = self.real_tracking_method or self.group_config.get("tracking_method", "polling")
                # Для bots_longpoll групп с локальным токеном основной механизм работает на локальном токене
                local_token = self.group_config.get("vk_token")
                if local_token and real_method == "bots_longpoll":
                    effective_token = BotStrings.VK_LOCAL_GROUP_TOKEN.format(desc=get_vk_token_description(local_token))
                else:
                    tok_to_desc = local_token if (local_token and not getattr(self, "_local_token_is_group_token", False)) else (Config.VK_TOKEN or Config.VK_SERVICE_TOKEN)
                    effective_token = BotStrings.VK_USED_TOKEN_TYPED.format(token_type=self.last_used_token_type.upper(), desc=get_vk_token_description(tok_to_desc))

                title_line = BotStrings.VK_INITIAL_CHECK_SUCCESS_TITLE.format(name=self.group_config.get('name', self.platform_id))
                mode_line = BotStrings.VK_INITIAL_CHECK_MODE.format(mode=real_method.upper())
                local_tok_line = BotStrings.VK_INITIAL_CHECK_LOCAL_TOKEN.format(status=has_local)
                used_tok_line = BotStrings.VK_INITIAL_CHECK_USED_TOKEN.format(token=effective_token)

                log_message = f"{title_line}\n{mode_line}\n{local_tok_line}\n{used_tok_line}"
                await send_to_any_log("success", log_message, emoji=LogEmojis.SUCCESS)

        if not posts:
            await send_to_any_log("info", BotStrings.VK_MONITOR_NO_POSTS.format(name=self.group_config.get('name', self.platform_id)), emoji=LogEmojis.INFO)
            if self._seed_existing and self.last_request_success and not self._pending_processed_posts:
                await mark_group_as_seeded(str(self.group_id))
                self._seed_existing = False
            await self.retry_failed_posts()
            return
        await send_to_any_log("info", BotStrings.VK_MONITOR_RECEIVED_POSTS.format(name=self.group_config.get('name', self.platform_id), count=len(posts)), emoji=LogEmojis.INFO)
        for post in reversed(posts):
            await self.process_post(post)
            await asyncio.sleep(1)
        if self._seed_existing and self.last_request_success and not self._pending_processed_posts:
            await mark_group_as_seeded(str(self.group_id))
            await send_to_any_log(
                "success",
                BotStrings.VK_MONITOR_SEEDED_OLD_POSTS.format(
                    name=self.group_config.get('name', self.platform_id),
                    count=self._seeded_count,
                ),
                emoji=LogEmojis.SUCCESS,
            )
            self._seed_existing = False
        await self.retry_failed_posts()

    async def get_vk_posts_async(self, count: int = 1) -> list[Dict[str, Any]]:
        """Асинхронное получение постов из VK с использованием HttpClient"""
        if not self.group_id:
            self.last_request_success = False
            return []

        real_method = (self.real_tracking_method or self.group_config.get("tracking_method", "polling")).strip().lower()
        local_token = self.group_config.get("vk_token")

        # В Bots Long Poll локальный токен сообщества используется для Long Poll сервера.
        # Метод wall.get API VK с версии 5.131 не поддерживает токены сообществ (ошибка 28).
        # Помечаем его, чтобы сразу использовать пользовательский или сервисный ключ для wall.get без лишней ошибки.
        if real_method == "bots_longpoll" and local_token:
            self._local_token_is_group_token = True

        # Определяем основной и запасной токены для чтения стены
        token = None
        fallback_token = None
        
        if local_token and not getattr(self, "_local_token_is_group_token", False):
            token = local_token
            self.last_used_token_type = "local (from group config)"
            fallback_token = Config.VK_TOKEN or Config.VK_SERVICE_TOKEN
        elif Config.VK_TOKEN:
            token = Config.VK_TOKEN
            self.last_used_token_type = "shared user token (VK_TOKEN)"
            fallback_token = Config.VK_SERVICE_TOKEN
        elif Config.VK_SERVICE_TOKEN:
            token = Config.VK_SERVICE_TOKEN
            self.last_used_token_type = "shared service token (VK_SERVICE_TOKEN)"
            fallback_token = None
        else:
            token = None
            self.last_used_token_type = "not set"
            fallback_token = None

        # Если для чтения стены нет подходящего токена
        if not token:
            if real_method == "bots_longpoll":
                self.last_request_success = False
                await send_to_any_log(
                    "info",
                    BotStrings.VK_LP_INITIAL_CHECK_SKIPPED_LOCAL.format(name=self.group_config.get('name', self.platform_id)),
                    emoji=LogEmojis.INFO,
                    targets=["console", "file"]
                )
                return []
            else:
                self.last_request_success = False
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_VK_WALL_POLLING_VK_TOKEN_VK_SERVICE_TOKEN.format(v0=self.group_config.get('name', self.platform_id)),
                    emoji=LogEmojis.ERROR
                )
                return []

        from modules_utils.core.type_utils import get_vk_token_description
        desc = get_vk_token_description(token)
        await send_to_any_log("info", BotStrings.VK_MONITOR_WALL_CHECK.format(name=self.group_config.get('name', self.platform_id), token=self.last_used_token_type, desc=desc), emoji=LogEmojis.INFO, targets=["console", "file"])

        from modules_utils.net.http_client import HttpClient
        url = f"{VKAPI.BASE_URL}/{VKAPI.METHODS['WALL_GET']}"
        params = {
            "owner_id": self.group_id,
            "count": count,
            "filter": VKAPI.FILTER_OWNER,
            "access_token": token,
            "v": VKAPI.VERSION
        }
        
        try:
            data = await HttpClient.get(url, params=params, timeout=VKAPI.TIMEOUT)
            if data and isinstance(data, dict):
                if "error" in data:
                    error_code = data["error"].get("error_code", 0)
                    error_msg = data["error"].get("error_msg", "Unknown error")
                    
                    # Проверяем ошибку авторизации токена группы или ошибку прав
                    is_group_auth_error = (
                        error_code in [15, 28] or
                        "group auth" in error_msg.lower() or
                        "unavailable with group auth" in error_msg.lower()
                    )
                    is_auth_error = is_group_auth_error or error_code in [5, 27]
                    
                    if is_group_auth_error:
                        self._local_token_is_group_token = True

                    if is_auth_error and fallback_token:
                        if is_group_auth_error and real_method != "bots_longpoll":
                            from modules.integrations.vk_wall.fallback_aggregator import VKGroupTokenFallbackAggregator
                            group_disp_name = self.group_config.get('name') or self.platform_id
                            VKGroupTokenFallbackAggregator.add_group(group_disp_name)

                        params["access_token"] = fallback_token
                        if fallback_token == Config.VK_TOKEN:
                            self.last_used_token_type = "shared user token (VK_TOKEN) [fallback]"
                        elif fallback_token == Config.VK_SERVICE_TOKEN:
                            self.last_used_token_type = "shared service token (VK_SERVICE_TOKEN) [fallback]"
                        
                        data = await HttpClient.get(url, params=params, timeout=VKAPI.TIMEOUT)
                        if data and isinstance(data, dict):
                            if "error" not in data:
                                self.last_request_success = True
                                if "response" in data and data["response"]["count"] > 0:
                                    return data["response"]["items"]
                                return []
                            else:
                                error_code = data["error"].get("error_code", 0)
                                error_msg = data["error"].get("error_msg", "Unknown error")
                    
                    if error_code in [5, 15, 27, 28]:
                        self.token_auth_error_count += 1
                    self.last_error_msg = f"[{error_code}] {error_msg}"
                    await send_to_any_log("error", BotStrings.LOG_VK_WALL_VK_API_ERROR.format(v0=self.group_config.get('name', self.platform_id), error_msg=error_msg), emoji=LogEmojis.ERROR)
                    self.last_request_success = False
                    return []
                self.last_request_success = True
                if "response" in data and data["response"]["count"] > 0:
                    return data["response"]["items"]
            else:
                self.last_request_success = False
            return []
        except Exception as e:
            self.last_error_msg = str(e)[:200]
            self.last_request_success = False
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_VK_REQUEST_ERROR.format(v0=self.group_config.get('name', self.platform_id), v1=str(e)[:200]), emoji=LogEmojis.ERROR)
            return []
            
    async def _mark_post_as_processed(
        self,
        post_id: int,
        group_id: str,
        text: str = "",
        attachments: list = None,
        group_name: str = None,
    ) -> bool:
        """Записывает marker; после доставки оставляет его в pending при ошибке."""
        key = (post_id, str(group_id))
        payload = {
            "text": text,
            "attachments": attachments,
            "group_name": group_name,
        }
        try:
            await save_post_as_processed(post_id, str(group_id), **payload)
        except Exception:
            self._pending_processed_posts[key] = payload
            await send_to_any_log(
                "warning",
                BotStrings.LOG_VK_WALL_PROCESSED_MARKER_PENDING.format(
                    post_id=post_id, group_id=group_id
                ),
                emoji=LogEmojis.WARNING,
            )
            return False
        self._pending_processed_posts.pop(key, None)
        return True

    async def retry_pending_processed_posts(self) -> None:
        """Повторяет только сохранение marker, без повторной Discord-доставки."""
        for key in list(self._pending_processed_posts):
            post_id, group_id = key
            payload = self._pending_processed_posts[key]
            await self._mark_post_as_processed(post_id, group_id, **payload)

    async def process_post(self, post: Dict[str, Any]):
        """Обрабатывает отдельный пост"""
        if not self.group_id:
            return
        post_id = post["id"]
        group_id_str = str(self.group_id)
        group_name = self.group_config.get("name") or str(BotStrings.VK_UNKNOWN_GROUP_NAME)

        pending_key = (post_id, group_id_str)
        if pending_key in self._pending_processed_posts:
            payload = self._pending_processed_posts[pending_key]
            await self._mark_post_as_processed(post_id, group_id_str, **payload)
            return

        # Check if post has already been processed
        if await is_post_processed(post_id, group_id_str):
            # Update timestamp so post is not cleaned up as old if it is pinned or top
            await update_post_timestamp(post_id, group_id_str)

            if not Config.SILENT_DUPLICATES:
                await send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_ALREADY_PROCESSED_SKIPPING.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO)

            # Check for post edits
            trigger_words = self.group_config.get("edit_trigger_words", [])
            if Config.CHECK_POST_EDITS or trigger_words:
                saved_post = await get_processed_post(post_id, group_id_str)
                if saved_post:
                    from modules.integrations.vk_wall.hash_utils import get_attachments_hash, normalize_text, get_added_text
                    current_text = normalize_text(post.get("text", ""))
                    current_attachments_hash = get_attachments_hash(post.get("attachments", []))
                    
                    old_text = normalize_text(saved_post.get("text") or "")
                    old_hash = saved_post.get("attachments_hash") or ""
                    
                    text_changed = current_text != old_text
                    attachments_changed = current_attachments_hash != old_hash

                    if text_changed or attachments_changed:
                        added_text = get_added_text(old_text, current_text) if text_changed else ""

                        if trigger_words:
                            added_lower = added_text.lower()
                            matched = any(word.lower() in added_lower for word in trigger_words)
                            if not matched:
                                await send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_MODIFIED_BUT_TRIGGER_WORDS.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO)
                                await self._mark_post_as_processed(post_id, group_id_str, current_text, post.get("attachments", []), group_name=group_name)
                                return

                        edit_message = await self.processor.build_edit_notification(
                            post, self.group_config, text_changed, attachments_changed, added_text=added_text
                        )
                        
                        if edit_message:
                            await send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_WAS_EDITED_TEXT_ATTACHMENTS.format(post_id=post_id, group_name=group_name, text_changed=text_changed, attachments_changed=attachments_changed), emoji=LogEmojis.INFO)
                            success = await self.discord_bot.send_message_async(
                                screen_name=self.group_config.get('platform_id'),
                                message_data=[edit_message],
                                config=self.group_config
                            )
                            if success:
                                await self._mark_post_as_processed(post_id, group_id_str, current_text, post.get("attachments", []), group_name=group_name)
                        else:
                            await self._mark_post_as_processed(post_id, group_id_str, current_text, post.get("attachments", []), group_name=group_name)
            return

        if self._seed_existing:
            await self._mark_post_as_processed(
                post_id,
                group_id_str,
                text=post.get("text", ""),
                attachments=post.get("attachments", []),
                group_name=group_name,
            )
            self._seeded_count += 1
            return

        # Check filters before sending
        if not self.processor.passes_all_filters(post, self.group_config):
            await self._mark_post_as_processed(post_id, group_id_str, 
                                       text=post.get("text", ""), 
                                       attachments=post.get("attachments", []),
                                       group_name=group_name)
            await send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_BY_FILTERS_MARKED.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO)
            return

        # Send new post
        start_send_time = time.time()
        success = await self.send_post_to_discord(post)
        if success:
            self.processed_count += 1
            self._last_new_post_time = time.time()
            from modules_utils.system.stats_manager import stats_manager
            stats_manager.log_post("vk_wall")
            stats_manager.log_processing_time(time.time() - start_send_time)
            
            await self._mark_post_as_processed(post_id, group_id_str, 
                                       text=post.get("text", ""),
                                       attachments=post.get("attachments", []),
                                       group_name=group_name)
            
            group_info = f"'{group_name}' ({group_id_str})"
            await send_to_any_log("success", BotStrings.VK_MONITOR_NEW_POST_SENT.format(post_id=post_id, group_info=group_info), emoji=LogEmojis.SUCCESS)
        elif success is None:
            await send_to_any_log("info", BotStrings.VK_MONITOR_POST_DEFERRED_LIVE.format(post_id=post_id, name=group_name), emoji=LogEmojis.INFO)
            if not any(fp[0]["id"] == post_id for fp in self._failed_posts):
                self._failed_posts.append((post, 1, time.time(), True))
        else:
            await send_to_any_log("warning", BotStrings.VK_MONITOR_SEND_RETRY_QUEUE.format(post_id=post_id, name=group_name), emoji=LogEmojis.WARNING)
            if not any(fp[0]["id"] == post_id for fp in self._failed_posts):
                self._failed_posts.append((post, 1, time.time(), False))

    async def _maybe_create_stream_event(self, post: Dict[str, Any], group_config: Dict[str, Any]) -> None:
        if not group_config.get("create_discord_event", False):
            return
        if not group_config.get("detect_stream", False):
            return
        attachments = post.get("attachments") or []
        if not attachments or attachments[0].get("type") != "video":
            return
        video = attachments[0].get("video") or {}
        video_owner_id = video.get("owner_id")
        video_id = video.get("id")
        if not video_owner_id or not video_id:
            return
        is_live = video.get("is_live") or (video.get("live") == 1) or (video.get("live_status") == "started")
        if not is_live:
            is_live = await VKApiClient.is_live_video(video_owner_id, video_id)
        if not is_live:
            return
        group_id = group_config.get("id")
        if group_id and video_owner_id != -abs(group_id):
            return
        try:
            channel_id = group_config.get("discord_channel_id")
            if not channel_id:
                raise ValueError(str(BotStrings.PROCESSOR_NO_CHANNEL_ID))
            from modules_utils.discord.discord_utils import resolve_discord_channel
            channel = await resolve_discord_channel(self.discord_bot.bot, channel_id)
            if not channel:
                raise ValueError(BotStrings.PROCESSOR_CHANNEL_NOT_FOUND.format(channel_id=channel_id))
            stream_info = video.copy()
            stream_info["url"] = f"https://{VKAPI.DOMAIN}/wall{post['owner_id']}_{post['id']}"
            stream_info["title"] = video.get("title") or str(BotStrings.FIELD_STATUS_VALUE_LIVE)
            stream_info["stream_id"] = str(post["id"])
            await EventManager.wait_after_stream_notification()
            event_id = await EventManager.create_discord_event(
                guild=channel.guild,
                event_data=stream_info,
                config=group_config
            )
            if event_id:
                await EventManager.store_event(str(post["id"]), {
                    "event_id": event_id,
                    "guild": channel.guild,
                    "guild_id": channel.guild.id,
                    "video_owner_id": video["owner_id"],
                    "video_id": video["id"]
                })
                safe_create_task(EventManager.monitor_stream_end(
                    stream_id=str(post["id"]),
                    video_owner_id=video["owner_id"],
                    video_id=video["id"]
                ))
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_CREATING_STREAM_EVENT.format(LogEmojis_ERROR=LogEmojis.ERROR, e=e))

    async def send_post_to_discord(self, post: Dict[str, Any]) -> Optional[bool]:
        """Отправляет пост в Discord.

        Возвращает True при успехе, False при настоящей ошибке отправки,
        None — если пост намеренно отложен (например, skip_live_posts=true и на
        стене сейчас активен стрим); это не ошибка и не должно тратить попытки
        ретрая.
        """
        try:
            message = await self.processor.build_discord_message(post, self.group_config)
            if message is ContentProcessor.SKIP_LIVE_POST:
                return None
            if not message:
                return False
            screen_name = self.group_config.get('platform_id')
            
            # Применяем keyword-роутинг постов, если настроено в JSON группы
            target_config = self.group_config.copy()
            keyword_routing = target_config.get("keyword_routing")
            if keyword_routing and isinstance(keyword_routing, dict):
                text = post.get("text", "") or ""
                # Если это репост, проверим также текст из истории репостов
                if "copy_history" in post and isinstance(post["copy_history"], list) and post["copy_history"]:
                    for repost in post["copy_history"]:
                        if isinstance(repost, dict) and repost.get("text"):
                            text += " " + repost["text"]
                
                text_lower = text.lower()
                for keyword, target_channel_id in keyword_routing.items():
                    if keyword.lower() in text_lower:
                        await send_to_any_log("info", BotStrings.VK_MONITOR_ROUTING_KEYWORD.format(post_id=post['id'], name=self.group_config.get('name', 'VKSource'), keyword=keyword, channel_id=target_channel_id), emoji=LogEmojis.INFO)
                        target_config["discord_channel_id"] = str(target_channel_id)
                        # Reset thread_id so the post goes to the new channel instead of original thread
                        if "thread_id" in target_config:
                            target_config.pop("thread_id", None)
                        break

            config = {**target_config, "dedup_key": f"{self.group_id}:{post['id']}"}
            success = await self.discord_bot.send_message_async(
                screen_name=screen_name,
                message_data=message,
                config=config
            )
            if success:
                safe_create_task(self._maybe_create_stream_event(post, target_config))
            if success and bool(target_config.get("separate_notification", False)) and target_config.get("role_id"):
                try:
                    from modules_utils.discord.batch_notifier import batch_notifier
                    await batch_notifier.record_vk_event(
                        group_config=target_config,
                        discord_bot=self.discord_bot,
                        post_id=post.get("id")
                    )
                except Exception as notif_err:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_VK_WALL_VK_BATCH_NOTIFIER.format(v0=target_config.get('name'), notif_err=notif_err),
                        emoji=LogEmojis.WARNING
                    )
            return success
        except Exception as e:
            await send_to_any_log("error", BotStrings.VK_MONITOR_SEND_DISCORD_ERROR.format(error=e), emoji=LogEmojis.ERROR)
            return False

    async def retry_failed_posts(self):
        """Attempts to resend posts that previously failed to send."""
        if not self._failed_posts:
            return

        still_failed = []
        for entry in self._failed_posts:
            if len(entry) == 4:
                post, attempts, last_time, is_deferred = entry
            else:
                post, attempts, last_time = entry
                is_deferred = False

            post_id = post["id"]
            group_name = self.group_config.get("name") or str(BotStrings.VK_UNKNOWN_GROUP_NAME)
            
            # Wait 30 seconds * 2^(attempts-1) (exponential backoff)
            wait_time = min(30 * (2 ** (attempts - 1)), 600)
            if time.time() - last_time < wait_time:
                still_failed.append((post, attempts, last_time, is_deferred))
                continue

            if is_deferred:
                await send_to_any_log("info", BotStrings.VK_MONITOR_STREAM_DEFERRED.format(name=group_name, post_id=post_id), emoji=LogEmojis.INFO)
            else:
                await send_to_any_log("info", BotStrings.VK_MONITOR_RETRY_POST_SEND.format(name=group_name, post_id=post_id, attempt=attempts), emoji=LogEmojis.INFO)
            
            start_send_time = time.time()
            success = await self.send_post_to_discord(post)
            if success:
                self.processed_count += 1
                self._last_new_post_time = time.time()
                from modules_utils.system.stats_manager import stats_manager
                stats_manager.log_post("vk_wall")
                stats_manager.log_processing_time(time.time() - start_send_time)
                
                await self._mark_post_as_processed(
                    post_id, str(self.group_id), 
                    text=post.get("text", ""),
                    attachments=post.get("attachments", []),
                    group_name=group_name
                )
                await send_to_any_log("success", BotStrings.VK_MONITOR_POST_SENT_AFTER_RETRY.format(post_id=post_id, name=group_name), emoji=LogEmojis.SUCCESS)
            elif success is None:
                still_failed.append((post, attempts, time.time(), True))
            else:
                if not is_deferred and attempts >= 5:
                    await send_to_any_log("error", BotStrings.VK_MONITOR_RETRY_ABORTED.format(name=group_name, post_id=post_id, attempts=attempts), emoji=LogEmojis.ERROR)
                else:
                    await send_to_any_log("warning", BotStrings.VK_MONITOR_RESEND_FAILED.format(name=group_name, post_id=post_id, attempt=attempts, max_attempts=5), emoji=LogEmojis.WARNING)
                    still_failed.append((post, attempts + 1, time.time(), False))
                    
        self._failed_posts = still_failed

    async def stop(self):
        """Останавливает мониторинг группы"""
        self.is_running = False
        try:
            get_silence_watchdog().unregister(f"vk_wall:{self.platform_id}")
        except Exception as _exc:
            log_suppressed_exception(_exc, "vk_wall/monitor.py:stop:unregister_silence")

    def get_status(self) -> Dict[str, Any]:
        """Возвращает статус монитора"""
        return {
            'running': self.is_running,
            'first_run': self.is_first_run,
            'processed_count': self.processed_count,
            'error_count': self.error_count,
            'last_check': self.last_check_time,
            'last_success': self.last_success_time,
            'group_id': self.group_id,
            'group_name': self.group_config.get('name'),
            'platform_id': self.platform_id,
            'last_error_msg': self.last_error_msg,
            'consecutive_errors': self._consecutive_errors,
            'circuit_open': (self._circuit_open_until > time.time()) if self._circuit_open_until else False,
            'interval_multiplier': self._interval_multiplier,
        }
