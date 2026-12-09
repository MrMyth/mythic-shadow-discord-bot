# startup/runner.py
# main() and run_forever() — entry point into asyncio and outer restart supervisor loop.
import asyncio
import os
import sys
import time
from datetime import datetime

import discord

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def main():
    """Initializes the bot and runs discord_client.start()."""
    from settings.data_files import Files
    from settings.config import Config
    from log_system.logger_helper import send_to_any_log
    from constants.emojis import LogEmojis
    from constants.strings import BotStrings
    from modules_utils.core.async_utils import safe_create_task
    from modules_utils.net.http_client import HttpClient
    from startup.bot import MythicShadowBot
    from startup.error_handler import sanitize_error

    Files.ensure_directories()

    async def _wait_disabled():
        """Бот отключён: не проверяем токены и не стучимся в Discord."""
        await send_to_any_log("warning",
            BotStrings.LOG_RUNNER_BOT_DISABLED.format(emoji=LogEmojis.BOT),
            emoji=LogEmojis.WARNING,
            targets=["console", "file"])
        while True:
            await asyncio.sleep(3600)

    async def _cleanup_failed_bot(bot, reason: str) -> None:
        """Release resources from an unsuccessful start, including constructor fallback."""
        if bot is not None:
            try:
                await bot.stop(reason=reason)
            except Exception as stop_error:
                print(BotStrings.LOG_RUNNER_DEBUG_BOT_STOP.format(
                    stop_error=sanitize_error(stop_error) or type(stop_error).__name__
                ))
        try:
            from modules_utils.core.async_utils import cancel_all_tracked_tasks
            await cancel_all_tracked_tasks()
        except Exception as cleanup_error:
            from modules_utils.core.suppressed_log import log_suppressed_exception
            log_suppressed_exception(cleanup_error, "startup/runner.py:_cleanup_failed_bot:tasks")
        try:
            from modules_utils.system.task_scheduler import scheduler
            await scheduler.stop_all()
        except Exception as cleanup_error:
            from modules_utils.core.suppressed_log import log_suppressed_exception
            log_suppressed_exception(cleanup_error, "startup/runner.py:_cleanup_failed_bot:scheduler")
        try:
            await HttpClient.close_session()
        except Exception as close_error:
            from modules_utils.core.suppressed_log import log_suppressed_exception
            log_suppressed_exception(close_error, "startup/runner.py:_cleanup_failed_bot")

    if Config.DISABLE_BOT:
        await _wait_disabled()

    # Проверка конфигурации и токенов выполняется только если бот активен
    from settings.config_validator import validate_config
    await validate_config()
    # Валидатор мог выставить DISABLE_BOT из-за отсутствующих токенов:
    # в этом случае запуск Discord-клиента недопустим.
    if Config.DISABLE_BOT:
        await _wait_disabled()

    max_rate_limit_retries = 5
    bot = None
    try:
        from modules_utils.system.task_scheduler import scheduler
        for attempt in range(max_rate_limit_retries):
            await scheduler.prepare_for_start()
            bot = None
            monitor_task = None
            try:
                # Constructor failures use the same logged, cleaned retry path as
                # setup_hook/login failures instead of escaping without context.
                bot = MythicShadowBot()

                async def monitor_connection(_bot=bot):
                    try:
                        await asyncio.sleep(6)
                        if not _bot._started:
                            await send_to_any_log("info",
                                BotStrings.LOG_RUNNER_CONNECTING_DISCORD.format(emoji=LogEmojis.CONNECTING),
                                emoji=LogEmojis.CONNECTING, targets=["console", "file"])
                        await asyncio.sleep(12)
                        if not _bot._started:
                            await send_to_any_log("info",
                                BotStrings.LOG_RUNNER_STILL_CONNECTING.format(emoji=LogEmojis.CONNECTING),
                                emoji=LogEmojis.CONNECTING, targets=["console", "file"])
                        await asyncio.sleep(22)
                        if not _bot._started:
                            await send_to_any_log("warning",
                                BotStrings.LOG_RUNNER_CONNECTION_DELAYED.format(emoji=LogEmojis.WARNING),
                                emoji=LogEmojis.WARNING, targets=["console", "file"])
                    except asyncio.CancelledError:
                        pass

                monitor_task = safe_create_task(monitor_connection())
                await bot.discord_client.start(Config.DISCORD_BOT_TOKEN)
                break
            except asyncio.CancelledError:
                await send_to_any_log("info",
                    BotStrings.LOG_RUNNER_START_CANCELLED,
                    emoji=LogEmojis.INFO, targets=["console", "file"])
                await _cleanup_failed_bot(bot, str(BotStrings.LOG_RUNNER_START_CANCELLED))
                raise
            except Exception as e:
                error_msg = sanitize_error(e) or type(e).__name__
                if isinstance(e, discord.HTTPException) and e.status == 429:
                    try:
                        retry_after = max(0.0, float(getattr(e, "retry_after", 60)))
                    except (TypeError, ValueError):
                        retry_after = 60.0
                    await send_to_any_log("critical",
                        BotStrings.LOG_RUNNER_RATE_LIMIT.format(retry_after=retry_after, attempt=attempt + 1),
                        emoji=LogEmojis.CRITICAL, targets=["console", "file"])
                    await _cleanup_failed_bot(
                        bot, BotStrings.LOG_RUNNER_RATE_LIMIT.format(
                            retry_after=retry_after, attempt=attempt + 1
                        )
                    )
                    await asyncio.sleep(retry_after)
                    continue

                if isinstance(e, discord.LoginFailure) or "Improper token" in error_msg:
                    await send_to_any_log("critical",
                        BotStrings.LOG_RUNNER_LOGIN_FAILURE,
                        emoji=LogEmojis.CRITICAL, targets=["console", "file"])
                    await _cleanup_failed_bot(bot, str(BotStrings.LOG_RUNNER_LOGIN_FAILURE))
                    raise SystemExit(1)

                await send_to_any_log("critical", BotStrings.LOG_RUNNER_STARTUP_ERROR.format(error=error_msg),
                                      emoji=LogEmojis.CRITICAL, targets=["console", "file"])
                await _cleanup_failed_bot(
                    bot, BotStrings.LOG_RUNNER_STARTUP_FAIL.format(error=error_msg)
                )
                await asyncio.sleep(15)
                continue
            finally:
                if monitor_task is not None:
                    monitor_task.cancel()
                    await asyncio.gather(monitor_task, return_exceptions=True)
    finally:
        if bot is not None:
            try:
                if bot._started or not bot.discord_client.is_closed():
                    await bot.stop(reason=str(BotStrings.LOG_RUNNER_MAIN_DONE))
            except Exception as stop_error:
                print(BotStrings.LOG_RUNNER_DEBUG_BOT_STOP.format(
                    stop_error=sanitize_error(stop_error) or type(stop_error).__name__
                ))


def run_forever(project_root: str):
    """Outer restart supervisor loop around asyncio.run(main()).
    Handles KeyboardInterrupt, critical errors, and retry delays."""
    import signal
    from settings.config import Config
    from modules_utils.core.async_utils import cleanup_pycache
    from modules_utils.system.restart_helper import RestartHelper
    from log_system.logger_helper import send_to_any_log
    from constants.emojis import LogEmojis
    from constants.strings import BotStrings

    if Config.KEYBOARD_INTERRUPT_MODE.lower() == "ignore":
        signal.signal(signal.SIGINT, signal.SIG_IGN)

    # Забираем причину прошлой остановки и маркер reexec ДО старта event loop.
    # Иначе stop_reason.json висит до send_startup_notification() и watchdog
    # может принять его за штатную остановку после краха нового процесса.
    RestartHelper.consume_stop_reason_at_startup()
    is_reexec = RestartHelper.consume_reexec_marker()

    start_delay_applied = False

    while True:
        try:
            cleanup_pycache(project_root)

            if not start_delay_applied:
                start_delay = getattr(Config, "BOT_START_DELAY_SECONDS", 15) or 0
                if start_delay > 0 and not Config.DISABLE_BOT and not is_reexec:
                    async def _log_start_delay(_delay=start_delay):
                        await send_to_any_log(
                            "info",
                            BotStrings.LOG_RUNNER_START_DELAY.format(
                                emoji=LogEmojis.CONNECTING,
                                delay=_delay,
                            ),
                            emoji=LogEmojis.CONNECTING,
                            targets=["console", "file"],
                        )
                    asyncio.run(_log_start_delay())
                    time.sleep(start_delay)
                start_delay_applied = True

            if getattr(RestartHelper, "_delay_before_start", 0.0) > 0.0:
                delay = RestartHelper._delay_before_start
                RestartHelper._delay_before_start = 0.0
                time.sleep(delay)

            asyncio.run(main())

            # Check graceful termination flags
            if RestartHelper._shutdown_requested:
                RestartHelper._shutdown_requested = False
                async def _log_shutdown():
                    from constants.strings import BotStrings
                    await send_to_any_log("info",
                        BotStrings.LOG_RUNNER_SHUTDOWN_GOODBYE,
                        emoji=LogEmojis.INFO, targets=["console", "file"])
                asyncio.run(_log_shutdown())
                break

            if RestartHelper._restart_requested:
                RestartHelper._restart_requested = False
                RestartHelper.reexec_process()

            # Unexpected main() exit
            async def _log_unexpected():
                from constants.strings import BotStrings
                await send_to_any_log("warning",
                    BotStrings.LOG_RUNNER_UNEXPECTED_EXIT,
                    emoji=LogEmojis.WARNING, targets=["console", "file"])
            asyncio.run(_log_unexpected())
            time.sleep(10)
            RestartHelper.reexec_process()

        except KeyboardInterrupt:
            mode = Config.KEYBOARD_INTERRUPT_MODE.lower()
            if mode == "restart":
                async def _log_restart():
                    from constants.strings import BotStrings
                    await send_to_any_log("warning",
                        BotStrings.LOG_RUNNER_RESTART_CTRL_C,
                        emoji=LogEmojis.WARNING, targets=["console", "file"])
                asyncio.run(_log_restart())
                RestartHelper.reexec_process()
            elif mode == "ignore":
                continue
            else:
                async def _log_stop():
                    from constants.strings import BotStrings
                    await send_to_any_log("info", BotStrings.LOG_RUNNER_STOP_CTRL_C,
                                          emoji=LogEmojis.INFO, targets=["console", "file"])
                asyncio.run(_log_stop())
                # Помечаем штатную остановку — внешний watchdog не будет перезапускать бота.
                RestartHelper.save_stop_reason(str(BotStrings.LOG_RUNNER_STOP_REASON_CTRL_C))
                break

        except Exception as e:
            from startup.error_handler import sanitize_error
            err = sanitize_error(e) or type(e).__name__
            async def _handle_critical(_err=err):
                try:
                    from log_system.logger_helper import send_to_any_log as _log
                    from constants.emojis import LogEmojis as _LE
                    await _log("critical", BotStrings.LOG_RUNNER_CRITICAL_ERROR.format(error=_err), emoji=_LE.CRITICAL,
                               targets=["console", "file"])
                    if not Config.DISABLE_BOT:
                        from log_system.discord_logger import DiscordLogger
                        await DiscordLogger.send_restore_alert(_err)
                except Exception as inner_e:
                    safe_inner = sanitize_error(inner_e) or type(inner_e).__name__
                    print(BotStrings.LOG_RUNNER_CRITICAL_976D.format(inner_e=safe_inner))
            try:
                asyncio.run(_handle_critical())
            except Exception as run_e:
                safe_run_error = sanitize_error(run_e) or type(run_e).__name__
                print(BotStrings.LOG_RUNNER_MSG_37B5.format(e=err, run_e=safe_run_error))

            print("\n" + "=" * 50)
            print(BotStrings.LOG_RUNNER_MSG)
            print(BotStrings.LOG_RUNNER_MSG_1760.format(e=err))
            print("=" * 50)

            critical_mode = getattr(Config, "CRITICAL_ERROR_MODE", "interactive").lower()

            if critical_mode in ("restart", "stop"):
                auto_delay = getattr(Config, "CRITICAL_ERROR_AUTO_DELAY", 10)
                if auto_delay is None or auto_delay <= 0:
                    auto_delay = 10
                action = str(BotStrings.LOG_RUNNER_ACTION_RESTART) if critical_mode == "restart" else str(BotStrings.LOG_RUNNER_ACTION_STOP)
                print(BotStrings.LOG_RUNNER_CRITICAL_ERROR_MODE.format(critical_mode=critical_mode, action=action, auto_delay=auto_delay))
                time.sleep(auto_delay)
                if critical_mode == "stop":
                    print(BotStrings.LOG_RUNNER_CRITICAL_ERROR_MODE_STOP)
                    # Помечаем штатную остановку — внешний watchdog не будет перезапускать бота.
                    RestartHelper.save_stop_reason(str(BotStrings.LOG_RUNNER_STOP_REASON_CRITICAL))
                    break
                print(BotStrings.LOG_RUNNER_MSG_40622)
                RestartHelper.reexec_process()

            try:
                now_str = datetime.now().strftime('%H:%M:%S')
                print(BotStrings.LOG_RUNNER_MSG_D5E5.format(now_str=now_str))
                time.sleep(60)

                now_str = datetime.now().strftime('%H:%M:%S')
                print(BotStrings.LOG_RUNNER_MSG_3B63.format(now_str=now_str))
                time.sleep(300)

                print("\n" + "!" * 40)
                print(BotStrings.LOG_RUNNER_MSG_C0F8)
                print(BotStrings.LOG_RUNNER_STOP_S)
                print(BotStrings.LOG_RUNNER_MSG_6A50)
                print("!" * 40)

                user_response = None
                timeout = 60

                if os.name == 'nt':
                    import msvcrt
                    print(BotStrings.LOG_RUNNER_MSG_8D53.format(timeout=timeout), end='', flush=True)
                    prompt_start = time.time()
                    input_str = ""
                    while time.time() - prompt_start < timeout:
                        if msvcrt.kbhit():
                            char = msvcrt.getwche()
                            if char in ['\r', '\n']:
                                user_response = input_str
                                print()
                                break
                            elif char == '\b':
                                if input_str:
                                    input_str = input_str[:-1]
                                    print(BotStrings.LOG_RUNNER_MSG_DF66, end='', flush=True)
                            else:
                                input_str += char
                        time.sleep(0.05)
                    if user_response is None:
                        print(BotStrings.LOG_RUNNER_MSG_D771)
                else:
                    import select
                    print(BotStrings.LOG_RUNNER_MSG_8D532.format(timeout=timeout), end='', flush=True)
                    rlist, _, _ = select.select([sys.stdin], [], [], timeout)
                    if rlist:
                        user_response = sys.stdin.readline().strip()
                    else:
                        print(BotStrings.LOG_RUNNER_MSG_D7712)

                stop_commands = {
                    str(cmd).strip().lower()
                    for cmd in getattr(Config, "CONSOLE_STOP_COMMANDS", ("stop", "s", "exit", "q", "quit"))
                }
                if user_response and user_response.lower() in stop_commands:
                    print(BotStrings.LOG_RUNNER_MSG_71D6)
                    # Помечаем штатную остановку — внешний watchdog не будет перезапускать бота.
                    RestartHelper.save_stop_reason(str(BotStrings.LOG_RUNNER_STOP_REASON_CONSOLE))
                    break
            except Exception as loop_err:
                safe_loop_error = sanitize_error(loop_err) or type(loop_err).__name__
                print(BotStrings.LOG_RUNNER_MSG_F0AD.format(loop_err=safe_loop_error))

            print(BotStrings.LOG_RUNNER_MSG_4062)
            time.sleep(2)
            RestartHelper.reexec_process()
