# modules/integrations/vk_wall/polling_runners.py
# Три режима опроса, вынесенных из GroupMonitor для уменьшения размера monitor.py.
# Каждая функция принимает GroupMonitor как первый аргумент и работает с его состоянием.
import asyncio
import random
import time
from typing import List, Tuple

import aiohttp

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from settings.config import Config

# Реестр групп, прошедших первую проверку по локальному токену в режиме
# Bots Long Poll. Позволяет отправить единое объединённое уведомление
# после старта всех групп вместо по-групповых сообщений.
_LOCAL_TOKEN_NOTICES: List[Tuple[str, str]] = []  # (имя группы, токен-инфо)


def _mark_activity(monitor) -> None:
    """Сообщает SilenceWatchdog оживости модуля (успешный опрос/Long Poll/пост)."""
    mark = getattr(monitor, "_mark_activity", None)
    try:
        if callable(mark):
            mark()
        else:
            from modules_utils.system.silence_watchdog import get_silence_watchdog
            get_silence_watchdog().mark_activity(
                f"vk_wall:{getattr(monitor, 'platform_id', '?')}",
                f"VK Wall:{_group_name(monitor)}",
            )
    except Exception:
        pass


def _group_name(monitor) -> str:
    """Имя группы для логов.

    group_search.py не требует ключ name в конфиге группы, поэтому прямой
    доступ group_config['name'] падал с KeyError — в том числе внутри
    exception-веток, где маскировал исходную ошибку.
    """
    return str(monitor.group_config.get("name") or getattr(monitor, "platform_id", "?"))


def _register_local_token_notice(monitor, token_origin_info: str) -> None:
    """Запоминает группу, прошедшую первую проверку по локальному токену."""
    monitor._local_token_notice_done = True
    name = _group_name(monitor)
    if not any(n == name for n, _ in _LOCAL_TOKEN_NOTICES):
        _LOCAL_TOKEN_NOTICES.append((name, token_origin_info))


def _take_local_token_notices() -> List[Tuple[str, str]]:
    global _LOCAL_TOKEN_NOTICES
    notices = _LOCAL_TOKEN_NOTICES
    _LOCAL_TOKEN_NOTICES = []
    return notices


async def send_combined_local_token_notices(manager, timeout_seconds: float = 45.0) -> None:
    """Ждёт завершения первых проверок всех групп с локальным токеном и отправляет
    одно объединённое уведомление об использовании локальных токенов
    (вместо отдельных сообщений по каждой группе).
    """
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline and manager.is_running:
        settled = True
        for monitor in manager.monitors.values():
            if not getattr(monitor, "_vk_monitor_started", False):
                settled = False
                break
            if getattr(monitor, "_lp_expected", None) is None:
                # Режим ещё не определился (между start() и выбором tracking_method)
                settled = False
                break
            if (getattr(monitor, "_lp_expected", False)
                    and not getattr(monitor, "_local_token_notice_done", False)):
                settled = False
                break
        if settled:
            break
        await asyncio.sleep(0.5)

    notices = _take_local_token_notices()
    if not notices:
        return

    names = ", ".join(f"[{n}]" for n, _ in notices)
    first_check_msg = BotStrings.VK_LP_FIRST_CHECK_PASSED.format(token_info=notices[0][1])
    switch_msg = str(BotStrings.VK_LP_SWITCH_TO_BOTS_LP)
    text = f"{names} {first_check_msg} {switch_msg}"

    await send_to_any_log("success", text, emoji=LogEmojis.SUCCESS)
    from log_system.discord_logger import DiscordLogger
    await DiscordLogger.send_to_channel(content=f"{LogEmojis.SUCCESS} {text}")


def _wall_poll_interval(monitor) -> int:
    fallback = 300
    interval = monitor.group_config.get("check_interval", fallback)
    if interval is None:
        interval = fallback
    try:
        interval = int(interval)
    except (TypeError, ValueError):
        return fallback
    if interval <= 0:
        return fallback
    return interval


def _cb_threshold() -> int:
    val = Config.VK_CIRCUIT_BREAKER_THRESHOLD
    try:
        val = int(val)
    except (TypeError, ValueError):
        return 5
    if val <= 0:
        return 5
    return val


def _cb_pause_minutes() -> int:
    val = Config.VK_CIRCUIT_BREAKER_PAUSE_MINUTES
    try:
        val = int(val)
    except (TypeError, ValueError):
        return 30
    if val <= 0:
        return 30
    return val


def _adaptive_idle_hours() -> int:
    val = Config.VK_ADAPTIVE_POLLING_IDLE_HOURS
    try:
        val = int(val)
    except (TypeError, ValueError):
        return 2
    if val <= 0:
        return 2
    return val


def _adaptive_max_multiplier() -> int:
    val = Config.VK_ADAPTIVE_POLLING_MAX_MULTIPLIER
    try:
        val = int(val)
    except (TypeError, ValueError):
        return 6
    if val <= 0:
        return 6
    return val


async def run_standard_polling(monitor) -> None:
    """Стандартный опрос через wall.get с адаптивным интервалом и circuit breaker."""
    from modules_utils.system.task_scheduler import scheduler

    while monitor.is_running:
        try:
            name = monitor.group_config.get('name', monitor.platform_id)

            # --- Circuit breaker ---
            if Config.VK_CIRCUIT_BREAKER_ENABLED and monitor._circuit_open_until > 0:
                remaining = monitor._circuit_open_until - time.time()
                if remaining > 0:
                    await asyncio.sleep(min(60, remaining))
                    continue
                monitor._circuit_open_until = 0.0
                await send_to_any_log("info",
                    BotStrings.VK_CB_CLOSED_RESUMING.format(name=name),
                    emoji=LogEmojis.INFO)

            lock = scheduler.get_check_lock()
            prev_processed = monitor.processed_count
            request_succeeded = False

            async with lock:
                try:
                    request_succeeded = await asyncio.wait_for(monitor.check_group(), timeout=300)
                except asyncio.TimeoutError:
                    await send_to_any_log("error",
                        BotStrings.VK_LP_POLLING_TIMEOUT.format(name=name),
                        emoji=LogEmojis.ERROR)
                except Exception as e:
                    await send_to_any_log("error",
                        BotStrings.VK_LP_POLLING_UNEXPECTED_ERR.format(name=name, error=e),
                        emoji=LogEmojis.ERROR)

            # --- Обновление circuit breaker и адаптивного интервала ---
            if request_succeeded:
                if monitor._consecutive_errors > 0:
                    monitor._consecutive_errors = 0
                    await send_to_any_log("success",
                        BotStrings.VK_CB_RESET_RESTORED.format(name=name),
                        emoji=LogEmojis.SUCCESS)

                if Config.VK_ADAPTIVE_POLLING_ENABLED:
                    if monitor.processed_count > prev_processed:
                        if monitor._interval_multiplier > 1.0:
                            monitor._interval_multiplier = 1.0
                            await send_to_any_log("info",
                                BotStrings.VK_ADAPTIVE_RESET.format(name=name),
                                emoji=LogEmojis.INFO)
                        monitor._last_new_post_time = time.time()
                    elif monitor._last_new_post_time > 0:
                        idle_hours = (time.time() - monitor._last_new_post_time) / 3600
                        if idle_hours >= _adaptive_idle_hours():
                            new_mult = min(
                                monitor._interval_multiplier * 2.0,
                                float(_adaptive_max_multiplier())
                            )
                            if new_mult != monitor._interval_multiplier:
                                monitor._interval_multiplier = new_mult
                                base = _wall_poll_interval(monitor)
                                await send_to_any_log("info",
                                    BotStrings.VK_ADAPTIVE_INCREASED.format(
                                        name=name,
                                        hours=f"{idle_hours:.1f}",
                                        multiplier=f"{monitor._interval_multiplier:.0f}",
                                        seconds=int(base * monitor._interval_multiplier)
                                    ),
                                    emoji=LogEmojis.INFO)
            else:
                monitor._consecutive_errors += 1
                pause_minutes = _cb_pause_minutes()
                if (Config.VK_CIRCUIT_BREAKER_ENABLED
                        and monitor._consecutive_errors >= _cb_threshold()
                        and monitor._circuit_open_until == 0.0):
                    pause_secs = pause_minutes * 60
                    monitor._circuit_open_until = time.time() + pause_secs
                    from modules_utils.system.stats_manager import stats_manager
                    stats_manager.log_circuit_breaker()
                    await send_to_any_log("warning",
                        BotStrings.VK_CB_PAUSING.format(
                            name=name,
                            errors=monitor._consecutive_errors,
                            minutes=pause_minutes
                        ),
                        emoji=LogEmojis.WARNING)

            if request_succeeded and monitor.is_first_run:
                monitor.is_first_run = False

            base_interval = _wall_poll_interval(monitor)
            effective = base_interval * monitor._interval_multiplier
            await asyncio.sleep(effective * random.uniform(0.9, 1.1))

        except asyncio.CancelledError:
            break
        except Exception as e:
            import traceback
            monitor.error_count += 1
            from modules_utils.system.stats_manager import stats_manager
            stats_manager.log_error()
            tb = traceback.format_exc()
            await send_to_any_log("error",
                BotStrings.LOG_VK_WALL_POLLING_LOOP_ERROR_GROUP.format(v0=_group_name(monitor), v1=str(e)[:200], v2=tb[:600]),
                emoji=LogEmojis.ERROR)
            await asyncio.sleep(60)


async def run_bots_longpoll(monitor) -> None:
    """Режим Bots Long Poll API (для групп с групповым токеном)."""
    from modules_utils.net.vk_api_client import VKApiClient, VKAPIException
    from modules_utils.net.http_client import HttpClient

    # Флаги для координатора объединённого уведомления (см. send_combined_local_token_notices).
    monitor._has_local_token = bool(monitor.group_config.get("vk_token"))
    monitor._lp_expected = monitor._has_local_token
    monitor._local_token_notice_done = False

    await send_to_any_log("info",
        BotStrings.VK_LP_BOTS_LP_START.format(name=_group_name(monitor)),
        emoji=LogEmojis.INFO)

    server = None
    key = None
    ts = None

    async def get_lp_server():
        nonlocal server, key, ts
        try:
            response = await VKApiClient.call_api(
                "groups.getLongPollServer",
                {"group_id": abs(monitor.group_id)},
                session=monitor.session,
                token=monitor.group_config.get("vk_token"),
                raise_on_error=True
            )
            if response:
                server = response.get("server")
                key = response.get("key")
                ts = response.get("ts")
                if server and not server.startswith("http"):
                    server = f"https://{server}"
                return server is not None and key is not None and ts is not None
        except VKAPIException as e:
            is_permanent = e.error_code in [5, 15, 27, 28, 100]
            if is_permanent:
                raise
            await send_to_any_log("warning",
                BotStrings.VK_LP_BOTS_LP_TEMP_ERR.format(name=_group_name(monitor), error=e.error_msg),
                emoji=LogEmojis.WARNING)
        except Exception as e:
            await send_to_any_log("error",
                BotStrings.LOG_VK_WALL_FAILED_INITIALIZE_BOTS_LONG_POLL.format(v0=_group_name(monitor), e=e),
                emoji=LogEmojis.ERROR)
        return False

    lp_ok = False
    while monitor.is_running:
        try:
            if await get_lp_server():
                lp_ok = True
                break
        except Exception as e:
            has_wall_token = bool(Config.VK_TOKEN or Config.VK_SERVICE_TOKEN)
            if has_wall_token:
                await send_to_any_log("warning",
                    BotStrings.VK_LP_BOTS_LP_PERMANENT_ERR_SWITCH.format(name=_group_name(monitor), error=e),
                    emoji=LogEmojis.WARNING)
                monitor.real_tracking_method = "polling"
                monitor._lp_expected = False  # уведомление по-группового не будет
                await run_standard_polling(monitor)
                return
            else:
                await send_to_any_log("error",
                    BotStrings.LOG_VK_WALL_BOTS_LONG_POLL_POLLING_VK_TOKEN.format(v0=_group_name(monitor), e=e),
                    emoji=LogEmojis.ERROR)

        await send_to_any_log("warning",
            BotStrings.VK_LP_BOTS_LP_RETRY_60S.format(name=_group_name(monitor)),
            emoji=LogEmojis.WARNING)
        await asyncio.sleep(60)

    if not monitor.is_running or not lp_ok:
        monitor._lp_expected = False  # LP не поднялся — уведомление не будет
        return

    # Long Poll успешно поднялся: это активность модуля, даже без новых постов.
    _mark_activity(monitor)

    # Предварительная проверка стены до начала LP
    has_local_token = bool(monitor.group_config.get("vk_token"))
    has_wall_token = bool(Config.VK_TOKEN or Config.VK_SERVICE_TOKEN)
    if has_local_token and not has_wall_token:
        await send_to_any_log("info",
            BotStrings.VK_LP_INITIAL_CHECK_SKIPPED_LOCAL.format(name=_group_name(monitor)),
            emoji=LogEmojis.INFO, targets=["console", "file"])
        # Запроса стены не было: first-run перейдёт в обычный режим только
        # после фактически успешного check_group().
    else:
        try:
            if await monitor.check_group():
                monitor.is_first_run = False
        except Exception as e:
            await send_to_any_log("error",
                BotStrings.VK_INITIAL_CHECK_FAILED.format(name=_group_name(monitor), error=e),
                emoji=LogEmojis.ERROR)

    if has_local_token:
        monitor.last_used_token_type = "local (group token)"
        if Config.VK_TOKEN:
            token_origin_info = str(BotStrings.LOG_VK_LP_TOKEN_USER)
        elif Config.VK_SERVICE_TOKEN:
            token_origin_info = str(BotStrings.LOG_VK_LP_TOKEN_SERVICE)
        else:
            token_origin_info = str(BotStrings.LOG_VK_LP_TOKEN_SKIPPED)
        # Вместо по-группового сообщения — запоминаем группу; объединённое
        # уведомление отправит координатор после старта всех групп.
        _register_local_token_notice(monitor, token_origin_info)

    retry_count = 0
    while monitor.is_running:
        try:
            timeout = aiohttp.ClientTimeout(total=40)
            params = {"act": "a_check", "key": key, "ts": ts, "wait": 25}

            # 'Connection: close' лечит дропы сокетов long-poll
            data = await HttpClient.get(
                server,
                params=params,
                timeout=timeout,
                max_retries=1,
                headers={"Connection": "close"},
                suppress_errors=True
            )

            if data is None or not isinstance(data, dict):
                retry_count += 1
                if retry_count > 5:
                    await send_to_any_log("warning",
                        BotStrings.VK_LP_BOTS_LP_REFETCH.format(name=_group_name(monitor)),
                        emoji=LogEmojis.WARNING)
                    if not await get_lp_server():
                        await asyncio.sleep(15)
                    retry_count = 0
                else:
                    await asyncio.sleep(5)
                continue

            retry_count = 0

            if "failed" in data:
                failed = data["failed"]
                if failed == 1:
                    ts = data.get("ts", ts)
                elif failed in (2, 3):
                    await get_lp_server()
                elif failed == 4:
                    await send_to_any_log("error",
                        BotStrings.VK_LP_BOTS_LP_CRITICAL_ERR.format(name=_group_name(monitor)),
                        emoji=LogEmojis.ERROR)
                    await asyncio.sleep(30)
                    await get_lp_server()
                continue

            ts = data.get("ts", ts)
            updates = data.get("updates", [])

            # Успешный ответ Long Poll = активность модуля (даже пустой `updates`).
            _mark_activity(monitor)

            for update in updates:
                if not isinstance(update, dict):
                    continue
                event_type = update.get("type")
                if event_type == "wall_post_new":
                    post = update.get("object")
                    if post:
                        await send_to_any_log("info",
                            BotStrings.VK_LP_BOTS_LP_NEW_POST.format(name=_group_name(monitor)),
                            emoji=LogEmojis.INFO)
                        await asyncio.sleep(3)  # Даем VK серверам обновить кэш контента
                        await monitor.process_post(post)
                        _mark_activity(monitor)

            await monitor.retry_pending_processed_posts()
            await monitor.retry_failed_posts()

        except asyncio.CancelledError:
            break
        except Exception as e:
            await send_to_any_log("error",
                BotStrings.VK_LP_BOTS_LP_EXCEPTION.format(name=_group_name(monitor), error=e),
                emoji=LogEmojis.ERROR)
            await asyncio.sleep(10)


async def run_user_longpoll(monitor) -> None:
    """Режим User Long Poll API с дублирующим фоновым периодическим опросом."""
    from modules_utils.net.http_client import HttpClient

    await send_to_any_log("info",
        BotStrings.VK_LP_USER_LP_START.format(name=_group_name(monitor)),
        emoji=LogEmojis.INFO)

    server = None
    key = None
    ts = None

    async def get_lp_server():
        nonlocal server, key, ts
        try:
            from modules_utils.net.vk_api_client import VKApiClient
            response = await VKApiClient.call_api(
                "messages.getLongPollServer",
                {"lp_version": 3},
                session=monitor.session,
                token=monitor.group_config.get("vk_token")
            )
            if response:
                server = response.get("server")
                key = response.get("key")
                ts = response.get("ts")
                if server and not server.startswith("http"):
                    server = f"https://{server}"
                return server is not None and key is not None and ts is not None
        except Exception as e:
            await send_to_any_log("error",
                BotStrings.VK_LP_USER_LP_INIT_FAIL.format(name=_group_name(monitor), error=e),
                emoji=LogEmojis.ERROR)
        return False

    # Фоновый опрос запускается только если Long Poll молчит дольше порога
    _LP_SILENCE_THRESHOLD = 200  # секунд
    _last_lp_event_time: list = [time.time()]  # list-обёртка для изменения из closure

    async def backup_polling():
        await asyncio.sleep(10)
        while monitor.is_running:
            silence = time.time() - _last_lp_event_time[0]
            if silence >= _LP_SILENCE_THRESHOLD:
                try:
                    await send_to_any_log("debug",
                        BotStrings.VK_LP_BACKUP_POLL_SILENT.format(name=_group_name(monitor), silence=f"{silence:.0f}"),
                        emoji=LogEmojis.DEBUG)
                    if await monitor.check_group():
                        monitor.is_first_run = False
                except Exception as e:
                    await send_to_any_log("error",
                        BotStrings.VK_LP_BACKUP_POLL_ERROR.format(name=_group_name(monitor), error=e),
                        emoji=LogEmojis.ERROR)
            await asyncio.sleep(180)

    # Предварительная проверка стены
    try:
        if await monitor.check_group():
            monitor.is_first_run = False
    except Exception as e:
        await send_to_any_log("error",
            BotStrings.VK_INITIAL_CHECK_FAILED.format(name=_group_name(monitor), error=e),
            emoji=LogEmojis.ERROR)

    from modules_utils.core.async_utils import safe_create_task
    backup_polling_task = safe_create_task(backup_polling())

    try:
        if not await get_lp_server():
            await send_to_any_log("warning",
                BotStrings.VK_LP_USER_LP_SWITCH_POLLING.format(name=_group_name(monitor)),
                emoji=LogEmojis.WARNING)
            monitor.real_tracking_method = "polling"
            await run_standard_polling(monitor)
            return

        retry_count = 0
        while monitor.is_running:
            try:
                timeout = aiohttp.ClientTimeout(total=40)
                params = {
                    "act": "a_check", "key": key, "ts": ts,
                    "wait": 25, "mode": 2, "version": 3
                }

                # 'Connection: close' лечит дропы сокетов long-poll
                data = await HttpClient.get(
                    server,
                    params=params,
                    timeout=timeout,
                    max_retries=1,
                    headers={"Connection": "close"},
                    suppress_errors=True
                )

                if data is None or not isinstance(data, dict):
                    retry_count += 1
                    if retry_count > 5:
                        await send_to_any_log("warning",
                            BotStrings.VK_LP_BOTS_LP_REFETCH.format(name=_group_name(monitor)),
                            emoji=LogEmojis.WARNING)
                        if not await get_lp_server():
                            await asyncio.sleep(15)
                        retry_count = 0
                    else:
                        await asyncio.sleep(5)
                    continue

                retry_count = 0

                if "failed" in data:
                    failed = data["failed"]
                    if failed == 1:
                        ts = data.get("ts", ts)
                    elif failed in (2, 3):
                        await get_lp_server()
                    elif failed == 4:
                        await send_to_any_log("error",
                            BotStrings.VK_LP_BOTS_LP_CRITICAL_ERR.format(name=_group_name(monitor)),
                            emoji=LogEmojis.ERROR)
                        await asyncio.sleep(30)
                        await get_lp_server()
                    continue

                ts = data.get("ts", ts)
                updates = data.get("updates", [])

                # Успешный ответ Long Poll = активность модуля (даже пустой `updates`).
                _mark_activity(monitor)

                if updates:
                    _last_lp_event_time[0] = time.time()
                    await send_to_any_log("info",
                        BotStrings.VK_LP_USER_LP_SOCKET_ACT.format(name=_group_name(monitor), count=len(updates)),
                        emoji=LogEmojis.INFO)
                    await monitor.check_group()
                else:
                    await monitor.retry_pending_processed_posts()
                    await monitor.retry_failed_posts()

            except asyncio.CancelledError:
                break
            except Exception as e:
                await send_to_any_log("error",
                    BotStrings.VK_LP_USER_LP_EXCEPTION.format(name=_group_name(monitor), error=e),
                    emoji=LogEmojis.ERROR)
                await asyncio.sleep(10)
    finally:
        backup_polling_task.cancel()
        try:
            await backup_polling_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await send_to_any_log("error",
                BotStrings.VK_LP_USER_LP_STOP_BACKUP_ERR.format(name=_group_name(monitor), error=e),
                emoji=LogEmojis.ERROR)
