from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import logging
import os
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Импорты тестов не должны читать проектный .env или создавать рабочие каталоги
# через инициализацию логгера.
with patch.object(dotenv, "load_dotenv", return_value=False):
    from settings.config import Config
    from settings.data_files import Files

    with patch.object(Files, "ensure_directories"):
        import bot_watchdog
        from log_system import logger_helper, redaction
        from modules_utils.core import async_utils, files as core_files, type_utils as core_type_utils
        from modules_utils.discord import discord_utils
        from modules_utils.net import http_client, url_safety
        from modules_utils.system import db_maintenance, restart_scheduler, task_scheduler
        from scripts import stop_bot
        from scripts_repeatable import install, redact_logs
        from settings import config_validator
        from startup import deps, env_bootstrap, runner, single_instance


def _stub_module(name: str, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def _load_bot_module():
    """Загружает startup.bot без инициализации Discord и рабочих менеджеров."""
    stubs = {
        "clients.discord_client": _stub_module(
            "clients.discord_client", DiscordBotManager=MagicMock()
        ),
        "clients.bot_instance": _stub_module("clients.bot_instance", bot=None),
        "log_system.discord_logger": _stub_module(
            "log_system.discord_logger", DiscordLogger=MagicMock()
        ),
        "modules_utils.system.restart_helper": _stub_module(
            "modules_utils.system.restart_helper", RestartHelper=MagicMock()
        ),
        "modules_utils.system.group_cache": _stub_module(
            "modules_utils.system.group_cache",
            start_periodic_cleanup=MagicMock(),
            init_group_cache=AsyncMock(),
        ),
        "modules_utils.discord.presence_manager": _stub_module(
            "modules_utils.discord.presence_manager", PresenceManager=MagicMock()
        ),
        "modules.integrations.trello.trello_boards": _stub_module(
            "modules.integrations.trello.trello_boards",
            get_trello_boards=AsyncMock(),
        ),
        "modules_utils.system.stats_manager": _stub_module(
            "modules_utils.system.stats_manager", stats_manager=types.SimpleNamespace()
        ),
        "modules.integrations.vk_wall.group_search": _stub_module(
            "modules.integrations.vk_wall.group_search", load_groups=AsyncMock()
        ),
        "modules_utils.system.restart_scheduler": _stub_module(
            "modules_utils.system.restart_scheduler", RestartScheduleManager=MagicMock()
        ),
    }
    module_name = "_startup_bot_unit_test"
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "startup" / "bot.py")
    bot = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**stubs, module_name: bot}):
        spec.loader.exec_module(bot)
        return bot


def _address(ip: str, port: int = 443):
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))


def _resolved(ip: str, hostname: str = "public.example", port: int = 443):
    return {"host": ip, "hostname": hostname, "port": port, "family": socket.AF_INET}


def _redirect_context(url: str, location: str):
    response = MagicMock()
    response.status = 302
    response.url = url
    response.headers = {"Location": location}
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


class StartupLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_constructor_failure_cleans_scheduler_on_every_retry(self):
        constructor = MagicMock(side_effect=RuntimeError("constructor failed"))
        bot_module = _stub_module("startup.bot", MythicShadowBot=constructor)
        with (
            patch.dict(sys.modules, {"startup.bot": bot_module}),
            patch.object(Files, "ensure_directories"),
            patch.multiple(
                Config,
                DISABLE_BOT=False,
                DISCORD_BOT_TOKEN="unit-test-token",
            ),
            patch.object(config_validator, "validate_config", new=AsyncMock()),
            patch.object(logger_helper, "send_to_any_log", new=AsyncMock()),
            patch.object(async_utils, "cancel_all_tracked_tasks", new=AsyncMock()),
            patch.object(task_scheduler.scheduler, "prepare_for_start", new=AsyncMock()) as prepare,
            patch.object(task_scheduler.scheduler, "stop_all", new=AsyncMock()) as stop_all,
            patch.object(http_client.HttpClient, "close_session", new=AsyncMock()) as close,
            patch.object(runner.asyncio, "sleep", new=AsyncMock()),
        ):
            await runner.main()

        self.assertEqual(constructor.call_count, 5)
        self.assertEqual(prepare.await_count, 5)
        self.assertEqual(stop_all.await_count, 5)
        self.assertEqual(close.await_count, 5)

    async def test_failed_discord_start_cancels_monitor_and_cleans_scheduler(self):
        client = types.SimpleNamespace(
            start=AsyncMock(side_effect=RuntimeError("start failed")),
            is_closed=MagicMock(return_value=True),
            close=AsyncMock(),
        )
        bot = types.SimpleNamespace(
            _started=False,
            discord_client=client,
            stop=AsyncMock(),
        )
        constructor = MagicMock(return_value=bot)
        bot_module = _stub_module("startup.bot", MythicShadowBot=constructor)
        created_tasks = []
        real_create_task = async_utils.safe_create_task

        def track_task(coroutine, *, name=None):
            task = real_create_task(coroutine, name=name)
            if task is not None:
                created_tasks.append(task)
            return task

        with (
            patch.dict(sys.modules, {"startup.bot": bot_module}),
            patch.object(Files, "ensure_directories"),
            patch.multiple(Config, DISABLE_BOT=False, DISCORD_BOT_TOKEN="unit-test-token"),
            patch.object(config_validator, "validate_config", new=AsyncMock()),
            patch.object(logger_helper, "send_to_any_log", new=AsyncMock()),
            patch.object(async_utils, "cancel_all_tracked_tasks", new=AsyncMock()),
            patch.object(async_utils, "safe_create_task", side_effect=track_task),
            patch.object(task_scheduler.scheduler, "prepare_for_start", new=AsyncMock()),
            patch.object(task_scheduler.scheduler, "stop_all", new=AsyncMock()) as stop_all,
            patch.object(http_client.HttpClient, "close_session", new=AsyncMock()),
            patch.object(runner.asyncio, "sleep", new=AsyncMock()),
        ):
            await runner.main()

        self.assertEqual(bot.stop.await_count, 5)
        self.assertEqual(stop_all.await_count, 5)
        self.assertEqual(len(created_tasks), 5)
        self.assertTrue(all(task.done() for task in created_tasks))

    async def test_bot_stop_marks_scheduler_before_cleaning_modules(self):
        bot_module = _load_bot_module()
        bot = object.__new__(bot_module.MythicShadowBot)
        bot._started = True
        bot.STANDALONE_MODULE_ATTRS = []
        bot.MANAGER_REGISTRY = []
        bot.vk_wall_manager = None
        bot.discord_client = types.SimpleNamespace(
            loop=object(),
            is_closed=MagicMock(return_value=False),
            close=AsyncMock(),
        )
        bot.stop_all_modules = AsyncMock()
        bot_module.RestartScheduleManager.stop = AsyncMock()
        heartbeat = types.SimpleNamespace(stop=MagicMock())
        gateway = types.SimpleNamespace(stop=MagicMock())
        silence = types.SimpleNamespace(stop=MagicMock())
        dynamic_stubs = {
            "modules_utils.system.heartbeat_manager": _stub_module(
                "modules_utils.system.heartbeat_manager", HeartbeatManager=heartbeat
            ),
            "modules_utils.system.gateway_watchdog": _stub_module(
                "modules_utils.system.gateway_watchdog", GatewayWatchdog=gateway
            ),
            "modules_utils.system.silence_watchdog": _stub_module(
                "modules_utils.system.silence_watchdog",
                get_silence_watchdog=MagicMock(return_value=silence),
            ),
            "modules_utils.system.db_maintenance": _stub_module(
                "modules_utils.system.db_maintenance",
                DatabaseMaintenanceManager=types.SimpleNamespace(stop=MagicMock()),
            ),
        }
        with (
            patch.dict(sys.modules, dynamic_stubs),
            patch.object(task_scheduler.scheduler, "set_stopping") as set_stopping,
            patch.object(task_scheduler.scheduler, "stop_all", new=AsyncMock()) as stop_all,
            patch.object(http_client.HttpClient, "close_session", new=AsyncMock()),
            patch.object(async_utils, "cancel_all_tracked_tasks", new=AsyncMock()),
        ):
            async def stop_modules():
                set_stopping.assert_called_once_with(True)

            bot.stop_all_modules.side_effect = stop_modules
            await bot.stop("unit test")

        stop_all.assert_awaited_once()
        bot.discord_client.close.assert_awaited_once()
        bot_module.RestartHelper.save_stop_reason.assert_called_once_with("unit test")


class TaskSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_start_backoff_is_cancelled_and_scheduler_can_restart(self):
        scheduler = task_scheduler.TaskScheduler()
        release = asyncio.Event()
        started = asyncio.Event()
        factory = MagicMock(side_effect=lambda: _wait(release, started))

        async def fail():
            raise RuntimeError("monitor failed")

        async def wait_until(predicate):
            async def poll():
                while not predicate():
                    await asyncio.sleep(0)

            await asyncio.wait_for(poll(), timeout=2)

        with (
            patch.object(task_scheduler, "send_to_any_log", new=AsyncMock()),
            patch("log_system.logger_helper.send_log_to_console"),
        ):
            await scheduler.add_monitor("old", fail(), factory)
            await wait_until(lambda: "old" in scheduler._restart_tasks)
            pending_restart = scheduler._restart_tasks["old"]

            await scheduler.stop_all()
            self.assertTrue(pending_restart.cancelled())
            self.assertEqual(scheduler.tasks, {})
            factory.assert_not_called()

            await scheduler.prepare_for_start()
            await scheduler.add_monitor("new", _wait(release, started))
            await wait_until(started.is_set)
            self.assertFalse(scheduler.tasks["new"].done())
            await scheduler.stop_all()

    async def test_restart_backoff_from_previous_generation_cannot_start_factory(self):
        scheduler = task_scheduler.TaskScheduler()

        async def fail():
            raise RuntimeError("monitor failed")

        finished = asyncio.create_task(fail())
        await asyncio.gather(finished, return_exceptions=True)
        factory = MagicMock()
        scheduler.tasks["monitor"] = finished
        scheduler._restart_factories["monitor"] = factory

        async def advance_generation(_delay):
            await scheduler.prepare_for_start()

        with (
            patch.object(task_scheduler, "send_to_any_log", new=AsyncMock()),
            patch.object(task_scheduler.asyncio, "sleep", new=advance_generation),
        ):
            await scheduler._restart_monitor(
                "monitor", factory, _expected_task=finished, _generation=0
            )

        factory.assert_not_called()
        self.assertIs(scheduler.tasks["monitor"], finished)


async def _wait(release: asyncio.Event, started: asyncio.Event):
    started.set()
    await release.wait()


class RestartScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_config_change_during_warning_wait_prevents_restart(self):
        enabled = {
            "enabled": True,
            "timezone": "UTC",
            "times": ["04:00"],
            "days_of_week": ["monday"],
            "warning_seconds_before": 120,
        }
        disabled = {**enabled, "enabled": False}
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                raise asyncio.CancelledError

        bot = types.SimpleNamespace(request_graceful_restart=AsyncMock())
        with (
            patch.object(
                restart_scheduler.RestartScheduleManager,
                "load_config",
                side_effect=[enabled, enabled, enabled, disabled, disabled],
            ),
            patch.object(
                restart_scheduler.RestartScheduleManager,
                "calculate_next_restart",
                return_value=(MagicMock(), 180.0),
            ),
            patch.object(restart_scheduler.asyncio, "sleep", new=fake_sleep),
            patch.object(restart_scheduler, "send_to_any_log", new=AsyncMock()),
        ):
            await restart_scheduler.RestartScheduleManager._worker(bot)

        self.assertEqual(sleeps, [60.0, 60.0, 60.0])
        bot.request_graceful_restart.assert_not_awaited()


class WatchdogTests(unittest.TestCase):
    def test_entrypoint_uses_independent_watchdog_lock(self):
        with (
            patch.object(single_instance, "ensure_single_instance", return_value=False) as ensure,
            patch.object(subprocess, "Popen") as popen,
        ):
            with self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(ROOT / "bot_watchdog.py"), run_name="__main__")

        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(ensure.call_args.kwargs["lock_namespace"], "watchdog")
        self.assertFalse(ensure.call_args.kwargs["auto_exit"])
        popen.assert_not_called()

    def test_bot_and_watchdog_locks_have_separate_namespaces(self):
        fcntl = types.ModuleType("fcntl")
        fcntl.LOCK_EX = 2
        fcntl.LOCK_NB = 4
        fcntl.LOCK_UN = 8
        fcntl.flock = MagicMock()
        single_instance.release_lock()
        with tempfile.TemporaryDirectory(prefix="watchdog_lock_") as tmpdir:
            paths = [os.path.join(tmpdir, "bot.lock"), os.path.join(tmpdir, "watchdog.lock")]
            try:
                with (
                    patch.object(single_instance.sys, "platform", "linux"),
                    patch.object(single_instance.os, "name", "posix"),
                    patch.dict(sys.modules, {"fcntl": fcntl}),
                    patch.object(single_instance, "_lock_file_path", side_effect=paths),
                ):
                    self.assertTrue(single_instance.ensure_single_instance(
                        tmpdir, auto_exit=False, lock_namespace="bot"
                    ))
                    self.assertEqual(single_instance._LOCK_FILE_PATH, paths[0])
                    single_instance.release_lock()

                    self.assertTrue(single_instance.ensure_single_instance(
                        tmpdir, auto_exit=False, lock_namespace="watchdog"
                    ))
                    self.assertEqual(single_instance._LOCK_FILE_PATH, paths[1])
                    self.assertNotEqual(paths[0], paths[1])
            finally:
                single_instance.release_lock()

    def test_lock_failure_uses_localized_message(self):
        with (
            patch(
                "constants.strings.BotStrings.SINGLE_INSTANCE_LOCK_FAILED",
                "LOCALIZED {error}",
            ),
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(RuntimeError, "LOCALIZED flock"):
                single_instance._fail_closed("flock")

    def test_bot_process_matching_uses_exact_script_argument_and_cwd(self):
        python_name = "python.exe" if os.name == "nt" else "python"
        cases = (
            ([python_name, bot_watchdog.START_SCRIPT], "/other", True),
            ([python_name, "start.py"], str(ROOT), True),
            ([python_name, "-c", f"run('{bot_watchdog.START_SCRIPT}')"], str(ROOT), False),
            ([python_name, "start.py"], "/other", False),
            ([python_name, "start.py"], None, None),
            (["node.exe", bot_watchdog.START_SCRIPT], str(ROOT), False),
        )
        for index, (cmdline, cwd, expected) in enumerate(cases, 101):
            with self.subTest(cmdline=cmdline, cwd=cwd):
                process = types.SimpleNamespace(info={
                    "pid": index,
                    "name": cmdline[0],
                    "cmdline": cmdline,
                    "cwd": cwd,
                })
                self.assertIs(bot_watchdog._process_match(process), expected)

    def test_find_bot_pids_ignores_ambiguous_and_foreign_processes(self):
        python_name = "python.exe" if os.name == "nt" else "python"

        def process(pid, script, cwd):
            return types.SimpleNamespace(info={
                "pid": pid,
                "name": python_name,
                "cmdline": [python_name, script],
                "cwd": cwd,
            })

        psutil = types.ModuleType("psutil")
        psutil.process_iter = MagicMock(return_value=[
            process(201, str(ROOT / "foreign" / "start.py"), "/other"),
            process(202, "start.py", str(ROOT)),
            process(203, "-c", str(ROOT)),
            process(204, "start.py", "/other"),
            process(205, "start.py", None),
        ])
        with patch.dict(sys.modules, {"psutil": psutil}):
            self.assertEqual(bot_watchdog._find_bot_pids(), [202])

    def test_spawn_discards_successful_stale_child_before_popen(self):
        watchdog = bot_watchdog.Watchdog()
        stale = MagicMock(returncode=0, pid=101)
        stale.poll.return_value = 0
        watchdog._proc = stale
        new_process = MagicMock(pid=202)
        seen_children = []

        def spawn(*args, **kwargs):
            seen_children.append(watchdog._proc)
            return new_process

        with (
            patch.object(bot_watchdog.subprocess, "Popen", side_effect=spawn),
            patch.object(bot_watchdog, "_log"),
        ):
            self.assertTrue(watchdog.spawn_bot())

        self.assertIs(watchdog._proc, new_process)
        stale.poll.assert_called_once_with()
        self.assertEqual(seen_children, [None])


class UrlSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_ip_literals_and_private_dns_are_rejected(self):
        resolver = AsyncMock()
        loop = asyncio.get_running_loop()
        with patch.object(loop, "getaddrinfo", resolver):
            for url in (
                "http://127.0.0.1/admin",
                "http://10.1.2.3/admin",
                "http://169.254.169.254/latest",
                "http://0.0.0.0/",
                "http://[::1]/",
                "http://[fc00::1]/",
            ):
                with self.subTest(url=url), self.assertRaises(url_safety.UnsafeURLError):
                    await url_safety.validate_url(url)
            resolver.assert_not_awaited()

            resolver.return_value = [_address("10.0.0.8")]
            with self.assertRaises(url_safety.UnsafeURLError):
                await url_safety.validate_url("https://private.example/resource")

    async def test_mixed_dns_and_rebinding_answers_are_rejected(self):
        resolver = AsyncMock(side_effect=[
            [_address("8.8.8.8")],
            [_address("8.8.8.8"), _address("192.168.1.10")],
        ])
        with patch.object(asyncio.get_running_loop(), "getaddrinfo", resolver):
            await url_safety.validate_url("https://rebind.example/resource")
            with self.assertRaises(url_safety.UnsafeURLError):
                await url_safety.validate_url("https://rebind.example/resource")

    async def test_dns_failure_retries_without_unsafe_url_warning(self):
        url = "https://youtube.example/videos"
        resolution_error = url_safety.HostnameResolutionError("hostname resolution failed")
        session = MagicMock()
        with (
            patch.object(
                http_client,
                "validate_url",
                new=AsyncMock(side_effect=resolution_error),
            ) as validate,
            patch.object(
                http_client.HttpClient,
                "get_session",
                new=AsyncMock(return_value=session),
            ),
            patch.object(http_client.asyncio, "sleep", new=AsyncMock()) as sleep,
            patch.object(http_client, "send_to_any_log", new=AsyncMock()) as log,
        ):
            result = await http_client.HttpClient.get(
                url, max_retries=3, error_level="warning"
            )

        self.assertIsNone(result)
        self.assertEqual(validate.await_count, 3)
        self.assertEqual(sleep.await_count, 2)
        session.request.assert_not_called()
        log.assert_awaited_once()
        self.assertEqual(log.await_args.args[0], "warning")
        message = log.await_args.args[1]
        self.assertNotIn("unsafe", message.lower())
        self.assertNotIn("небезопасный", message.lower())

    async def test_suppressed_dns_failure_emits_no_http_log(self):
        session = MagicMock()
        with (
            patch.object(
                http_client,
                "validate_url",
                new=AsyncMock(
                    side_effect=url_safety.HostnameResolutionError(
                        "hostname resolution failed"
                    )
                ),
            ),
            patch.object(
                http_client.HttpClient,
                "get_session",
                new=AsyncMock(return_value=session),
            ),
            patch.object(http_client, "send_to_any_log", new=AsyncMock()) as log,
        ):
            result = await http_client.HttpClient.get(
                "https://youtube.example/videos",
                max_retries=1,
                suppress_errors=True,
            )

        self.assertIsNone(result)
        session.request.assert_not_called()
        log.assert_not_awaited()

    async def test_unsafe_url_is_not_retried_and_still_blocked(self):
        session = MagicMock()
        with (
            patch.object(
                http_client,
                "validate_url",
                new=AsyncMock(
                    side_effect=url_safety.UnsafeURLError(
                        "non-public network addresses are not allowed"
                    )
                ),
            ) as validate,
            patch.object(
                http_client.HttpClient,
                "get_session",
                new=AsyncMock(return_value=session),
            ),
            patch.object(http_client.asyncio, "sleep", new=AsyncMock()) as sleep,
            patch.object(http_client, "send_to_any_log", new=AsyncMock()) as log,
        ):
            result = await http_client.HttpClient.get(
                "https://private.example/resource", max_retries=3
            )

        self.assertIsNone(result)
        validate.assert_awaited_once()
        sleep.assert_not_awaited()
        session.request.assert_not_called()
        log.assert_awaited_once()
        self.assertEqual(log.await_args.args[0], "warning")

    async def test_http_params_key_is_masked_in_dns_error(self):
        fake_key = "AIza" + "A" * 35
        with (
            patch.object(
                http_client,
                "validate_url",
                new=AsyncMock(
                    side_effect=url_safety.HostnameResolutionError(
                        "hostname resolution failed"
                    )
                ),
            ),
            patch.object(
                http_client.HttpClient,
                "get_session",
                new=AsyncMock(return_value=MagicMock()),
            ),
            patch.object(http_client, "send_to_any_log", new=AsyncMock()) as log,
        ):
            await http_client.HttpClient.get(
                "https://www.googleapis.com/youtube/v3/playlistItems",
                params={"key": fake_key},
                max_retries=1,
                error_level="warning",
            )

        message = log.await_args.args[1]
        self.assertIn("[params_masked]", message)
        self.assertNotIn(fake_key, message)

    async def test_connector_checks_actual_addresses_and_preserves_sni_hostname(self):
        connector = http_client._SafeConnector(False)
        resolver = AsyncMock(side_effect=[
            [_resolved("8.8.8.8", "sni.example")],
            [_resolved("10.0.0.4", "sni.example")],
        ])
        try:
            with patch.object(aiohttp.TCPConnector, "_resolve_host", resolver):
                selected = await connector._resolve_host("sni.example", 443)
                self.assertEqual(selected[0]["hostname"], "sni.example")
                self.assertEqual(selected[0]["host"], "8.8.8.8")
                with self.assertRaises(url_safety.UnsafeURLError):
                    await connector._resolve_host("sni.example", 443)
        finally:
            await connector.close()

    async def test_http_redirect_to_private_address_is_never_requested(self):
        initial = "https://public.example/start"
        session = MagicMock()
        session.request.return_value = _redirect_context(initial, "http://127.0.0.1/secret")
        resolver = AsyncMock(return_value=[_address("8.8.8.8")])
        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo", resolver),
            patch.object(http_client.HttpClient, "get_session", new=AsyncMock(return_value=session)),
            patch.object(http_client, "send_to_any_log", new=AsyncMock()),
            patch.object(Config, "HTTP_ALLOW_PRIVATE_HOSTS", False),
        ):
            result = await http_client.HttpClient.get(initial, max_retries=1)

        self.assertIsNone(result)
        session.request.assert_called_once()
        self.assertFalse(session.request.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.request.call_args.args[:2], ("GET", initial))

    async def test_media_redirect_to_private_address_is_never_requested(self):
        initial = "https://public.example/image.png"
        session = MagicMock()
        session.get.return_value = _redirect_context(initial, "http://127.0.0.1/image.png")
        resolver = AsyncMock(return_value=[_address("8.8.8.8")])
        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo", resolver),
            patch.object(http_client.HttpClient, "get_session", new=AsyncMock(return_value=session)),
            patch.object(Config, "HTTP_ALLOW_PRIVATE_HOSTS", False),
        ):
            data, status, error = await discord_utils.download_media_bytes(initial)

        self.assertIsNone(data)
        self.assertIsNone(status)
        self.assertIsInstance(error, discord_utils.MediaUrlError)
        session.get.assert_called_once()
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.get.call_args.args[0], initial)


class RedactionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sources = patch.object(redaction, "_secret_sources", return_value=())
        registry = patch.object(redaction, "_registered_secrets", set())
        sources.start()
        registry.start()
        redaction.reset_secret_cache()
        self.addCleanup(redaction.reset_secret_cache)
        self.addCleanup(registry.stop)
        self.addCleanup(sources.stop)

    def test_direct_json_secrets_and_common_secret_paths_are_masked(self):
        secrets = {
            "token": "direct-json-token-abcdefgh",
            "api_key": "direct-json-api-key-12345678",
            "client_secret": "direct-json-client-secret-87654321",
            "access_token": "direct-json-access-token-11223344",
            "webhook_url": "https://discord.com/api/webhooks/123/direct-json-webhook-token",
        }
        rendered = redaction.sanitize_text(json.dumps(secrets))
        for name, secret in secrets.items():
            with self.subTest(name=name):
                self.assertNotIn(secret, rendered)
        self.assertIn(redaction.MASK, rendered)

        quoted_cases = (
            ('{"password":"ab\'cd"}', '{"password":"***"}'),
            (r'{"password":"ab\"cd"}', '{"password":"***"}'),
            ("{'password': 'ab\"cd'}", "{'password': '***'}"),
            (r'{"password":"ab\\cd"}', '{"password":"***"}'),
        )
        for sample, expected in quoted_cases:
            with self.subTest(sample=sample):
                self.assertEqual(redaction.sanitize_text(sample), expected)

        for sample in (
            "https://api.vk.ru/method/users.get?access_token=query-token-abcdefgh",
            "https://discord.com/api/webhooks/456/path-token-abcdefgh",
            "AIza" + "A" * 35,
        ):
            with self.subTest(sample=sample):
                sanitized = redaction.sanitize_text(sample)
                self.assertIn(redaction.MASK, sanitized)
                self.assertNotIn(sample, sanitized)

    async def test_traceback_is_sanitized_before_truncation(self):
        from log_system.discord_logger import DiscordLogger

        secret = "truncation-secret-0123456789abcdef"
        suffix = "0123456789abcdef"
        redaction.register_secret_values([secret])
        error = RuntimeError("x" * 1000 + secret + "y" * 100)
        with (
            patch.object(Config, "DISABLE_BOT", False),
            patch.object(DiscordLogger, "is_available", return_value=True),
            patch.object(DiscordLogger, "send_restore_alert", new=AsyncMock()) as send,
        ):
            await logger_helper.send_log_to_discord(
                "critical", "unit failure", exc_info=(RuntimeError, error, None)
            )

        send.assert_awaited_once()
        traceback_text = send.await_args.kwargs["traceback_str"]
        self.assertIn(redaction.MASK, traceback_text)
        self.assertNotIn(secret, traceback_text)
        self.assertNotIn(suffix, traceback_text)

    def test_secret_registry_is_thread_safe(self):
        secret = "thread-secret-0123456789abcdef"
        barrier = threading.Barrier(8)

        class YieldingSet(set):
            def __contains__(self, value):
                time.sleep(0.002)
                return super().__contains__(value)

        def worker(_):
            barrier.wait(timeout=2)
            added = redaction.register_secret_values([secret])
            return added, redaction.sanitize_text(f"value={secret}")

        with (
            patch.object(redaction, "_registered_secrets", YieldingSet()),
            ThreadPoolExecutor(max_workers=8) as executor,
        ):
            results = list(executor.map(worker, range(8)))

        self.assertEqual(sum(added for added, _ in results), 1)
        for _, result in results:
            self.assertNotIn(secret, result)
            self.assertIn(redaction.MASK, result)


class EnvironmentBootstrapTests(unittest.TestCase):
    def test_env_fallback_works_without_python_dotenv(self):
        with tempfile.TemporaryDirectory(prefix="env_bootstrap_") as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "DISCORD_BOT_TOKEN=env:UNIT_DISCORD\n"
                "UNIT_DISCORD='unit-discord-token'\n"
                "DATA_FOLDER=\"custom data\"\n"
                "COMBINED=${UNIT_DISCORD}-suffix\n"
                "EMPTY=\n",
                encoding="utf-8",
            )
            with (
                patch.dict(sys.modules, {"dotenv": None}),
                patch.dict(os.environ, {}, clear=True),
            ):
                self.assertTrue(env_bootstrap.load_environment(tmpdir))
                self.assertEqual(os.environ["DISCORD_BOT_TOKEN"], "env:UNIT_DISCORD")
                self.assertEqual(os.environ["UNIT_DISCORD"], "unit-discord-token")
                self.assertEqual(os.environ["DATA_FOLDER"], "custom data")
                self.assertEqual(os.environ["COMBINED"], "unit-discord-token-suffix")
                self.assertEqual(os.environ["EMPTY"], "")

    def test_config_resolves_secret_env_references_before_use(self):
        environment = {
            "DISCORD_BOT_TOKEN": "env:UNIT_DISCORD",
            "UNIT_DISCORD": "unit-discord-token",
            "VK_TOKEN": "env:UNIT_VK",
            "UNIT_VK": "unit-vk-token",
            "YOUTUBE_API_KEY": "env:UNIT_YOUTUBE",
            "UNIT_YOUTUBE": "unit-youtube-key",
            "TWITCH_CLIENT_ID": "env:UNIT_TWITCH_ID",
            "UNIT_TWITCH_ID": "unit-twitch-id",
            "TWITCH_CLIENT_SECRET": "env:UNIT_TWITCH_SECRET",
            "UNIT_TWITCH_SECRET": "unit-twitch-secret",
            "SECRET_VENDORS_WEBHOOK_URL": "env:UNIT_WEBHOOK",
            "UNIT_WEBHOOK": "https://discord.com/api/webhooks/123/unit-token",
            "GAME_SCHEDULE_WEBHOOK_URL": "env:UNIT_WEBHOOK",
            "TWITCH_DROPS_WEBHOOK_URL": "env:UNIT_WEBHOOK",
            "DIV2_WENDORS_WEEK_WEBHOOK_URL": "env:UNIT_WEBHOOK",
        }
        dotenv_stub = _stub_module("dotenv", load_dotenv=MagicMock(return_value=False))
        with (
            patch.dict(sys.modules, {"dotenv": dotenv_stub}),
            patch.dict(os.environ, environment, clear=True),
        ):
            namespace = runpy.run_path(str(ROOT / "settings" / "config.py"))
            config = namespace["Config"]

        self.assertEqual(config.DISCORD_BOT_TOKEN, environment["UNIT_DISCORD"])
        self.assertEqual(config.VK_TOKEN, environment["UNIT_VK"])
        self.assertEqual(config.YOUTUBE_API_KEY, environment["UNIT_YOUTUBE"])
        self.assertEqual(config.TWITCH_CLIENT_ID, environment["UNIT_TWITCH_ID"])
        self.assertEqual(config.TWITCH_CLIENT_SECRET, environment["UNIT_TWITCH_SECRET"])
        for name in (
            "SECRET_VENDORS_WEBHOOK_URL",
            "GAME_SCHEDULE_WEBHOOK_URL",
            "TWITCH_DROPS_WEBHOOK_URL",
            "DIV2_WENDORS_WEEK_WEBHOOK_URL",
        ):
            self.assertFalse(hasattr(config, name))
        self.assertEqual(config.VK_SERVICE_TOKEN, "")
        self.assertEqual(core_type_utils._get_secret("MISSING", "env:UNIT_MISSING"), "")

    def test_console_color_config_uses_env_with_hex_defaults(self):
        from constants.colors import LoggerColors

        names = ("INFO", "SUCCESS", "WARNING", "ERROR")
        defaults = {name: getattr(LoggerColors, name) for name in names}
        overrides = {
            "CONSOLE_INFO_COLOR": "#112233",
            "CONSOLE_SUCCESS_COLOR": "#445566",
            "CONSOLE_WARNING_COLOR": "#778899",
            "CONSOLE_ERROR_COLOR": "#AABBCC",
        }
        dotenv_stub = _stub_module("dotenv", load_dotenv=MagicMock(return_value=False))
        scenarios = (
            ({}, defaults),
            (overrides, {name: overrides[f"CONSOLE_{name}_COLOR"] for name in names}),
            ({name: "" for name in overrides}, defaults),
        )
        for environment, expected in scenarios:
            with (
                self.subTest(overridden=bool(environment)),
                patch.dict(sys.modules, {"dotenv": dotenv_stub}),
                patch.dict(os.environ, environment, clear=True),
            ):
                config = runpy.run_path(str(ROOT / "settings" / "config.py"))["Config"]
                for name in names:
                    self.assertEqual(getattr(config, f"CONSOLE_{name}_COLOR"), expected[name])


class ConfigValidatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_twitch_keys_notice_is_info_and_logged_once(self):
        from constants.emojis import LogEmojis
        from constants.strings import BotStrings

        for client_id, client_secret in (("", "unit-secret"), ("unit-id", "")):
            with self.subTest(client_id=bool(client_id), client_secret=bool(client_secret)):
                overrides = {
                    "DISABLE_BOT": False,
                    "DISCORD_BOT_TOKEN": "unit-discord-token-" + "x" * 60,
                    "VK_TOKEN": "",
                    "VK_SERVICE_TOKEN": "",
                    "YOUTUBE_API_KEY": "",
                    "ENABLE_VK_WALL_MONITORING": False,
                    "ENABLE_VK_LIVE_MONITORING": False,
                    "ENABLE_YOUTUBE_MONITORING": False,
                    "ENABLE_TWITCH_LIVE_MONITORING": True,
                    "TWITCH_USE_SCRAPER_PRIMARY": True,
                    "TWITCH_CLIENT_ID": client_id,
                    "TWITCH_CLIENT_SECRET": client_secret,
                    "TWITCH_KEYS_MISSING_NOTICED": False,
                }
                with (
                    patch.multiple(Config, **overrides),
                    patch.object(redaction, "register_secret_values"),
                    patch.object(config_validator, "send_to_any_log", new=AsyncMock()) as send,
                ):
                    await config_validator.validate_required_tokens()
                    await config_validator.validate_required_tokens()

                    notice_calls = [
                        entry for entry in send.await_args_list
                        if entry.args[1] == str(BotStrings.LOG_TWITCH_MISSING_KEYS_NOTICE)
                    ]
                    self.assertEqual(len(notice_calls), 1)
                    self.assertEqual(notice_calls[0].args[0], "info")
                    self.assertEqual(notice_calls[0].kwargs["emoji"], LogEmojis.INFO)
                    self.assertFalse(Config.DISABLE_BOT)

    async def test_missing_required_token_disables_bot_but_empty_youtube_key_allows_rss(self):
        from constants.strings import BotStrings

        cases = (
            (
                "missing Discord env reference",
                {"DISCORD_BOT_TOKEN": "env:CORE_REPAIR_MISSING_DISCORD"},
                {"ENABLE_YOUTUBE_MONITORING": False, "YOUTUBE_API_KEY": "unit-key"},
                {},
                True,
                "critical",
            ),
            (
                "empty YouTube env value",
                {"DISCORD_BOT_TOKEN": "unit-token"},
                {
                    "ENABLE_YOUTUBE_MONITORING": True,
                    "YOUTUBE_API_KEY": "env:CORE_REPAIR_EMPTY_YOUTUBE",
                },
                {"CORE_REPAIR_EMPTY_YOUTUBE": ""},
                False,
                "info",
            ),
        )
        for name, token_overrides, module_overrides, environment, disabled, level in cases:
            with self.subTest(case=name):
                overrides = {
                    "DISABLE_BOT": False,
                    "VK_TOKEN": "",
                    "VK_SERVICE_TOKEN": "",
                    "ENABLE_VK_WALL_MONITORING": False,
                    "ENABLE_VK_LIVE_MONITORING": False,
                    "ENABLE_TWITCH_LIVE_MONITORING": False,
                    **token_overrides,
                    **module_overrides,
                }
                with (
                    patch.multiple(Config, create=True, **overrides),
                    patch.dict(os.environ, environment, clear=True),
                    patch.object(config_validator, "send_to_any_log", new=AsyncMock()) as send,
                ):
                    await config_validator.validate_required_tokens()
                    self.assertEqual(Config.DISABLE_BOT, disabled)
                    self.assertTrue(any(entry.args[0] == level for entry in send.await_args_list))
                    if not disabled:
                        self.assertTrue(any(
                            entry.args[1] == str(BotStrings.LOG_CONFIG_YOUTUBE_KEY_MISSING)
                            for entry in send.await_args_list
                        ))

    async def test_group_tokens_with_missing_or_empty_env_are_invalid(self):
        group_module = _stub_module(
            "modules.integrations.vk_wall.group_search",
            load_groups=AsyncMock(return_value=[
                {"vk_token": "env:CORE_REPAIR_MISSING_GROUP"},
                {"vk_token": "env:CORE_REPAIR_EMPTY_GROUP"},
                {"vk_token": "   "},
            ]),
        )
        live_module = _stub_module(
            "modules.integrations.streams.vk_live.live_config",
            load_live_configs=AsyncMock(return_value=[]),
        )
        with (
            patch.multiple(
                Config,
                ENABLE_VK_WALL_MONITORING=True,
                ENABLE_VK_LIVE_MONITORING=True,
            ),
            patch.dict(os.environ, {"CORE_REPAIR_EMPTY_GROUP": ""}, clear=True),
            patch.dict(sys.modules, {
                "modules.integrations.vk_wall.group_search": group_module,
                "modules.integrations.streams.vk_live.live_config": live_module,
            }),
            patch.object(redaction, "register_secret_values"),
        ):
            self.assertFalse(await config_validator._all_vk_groups_have_local_tokens())

    async def test_destination_channel_and_fallback_modes_are_checked(self):
        cases = (
            (False, "invalid", False, "invalid", True),
            (True, True, False, None, False),
            (True, 123, False, None, True),
            (False, 123, True, None, True),
            (False, 123, True, 0, False),
            (False, 123, True, "456", False),
            (False, "invalid", True, None, True),
        )
        for user_enabled, user_channel, game_enabled, game_channel, expected in cases:
            with self.subTest(user=user_channel, game=game_channel):
                with (
                    patch.multiple(
                        Config,
                        DISABLE_BOT=False,
                        ENABLE_USER_ACTIVITY_MODULE=user_enabled,
                        USER_ACTIVITY_LOG_CHANNEL_ID=user_channel,
                        ENABLE_GAME_TRACKER_MODULE=game_enabled,
                        GAME_TRACKER_CHANNEL_ID=game_channel,
                    ),
                    patch.object(config_validator, "send_to_any_log", new=AsyncMock()),
                ):
                    self.assertEqual(await config_validator.validate_destinations(), expected)

    async def test_webhook_env_values_do_not_disable_json_configured_modules(self):
        environment = {
            "SECRET_VENDORS_WEBHOOK_URL": "file:///tmp/not-a-webhook",
            "GAME_SCHEDULE_WEBHOOK_URL": "file:///tmp/not-a-webhook",
            "TWITCH_DROPS_WEBHOOK_URL": "file:///tmp/not-a-webhook",
            "DIV2_WENDORS_WEEK_WEBHOOK_URL": "file:///tmp/not-a-webhook",
        }
        with (
            patch.multiple(
                Config,
                DISABLE_BOT=False,
                ENABLE_USER_ACTIVITY_MODULE=False,
                ENABLE_GAME_TRACKER_MODULE=False,
                ENABLE_SECRET_VENDORS_MODULE=True,
                ENABLE_GAME_SCHEDULE_MODULE=True,
                ENABLE_TWITCH_DROPS_MODULE=True,
                ENABLE_DIV2_WENDORS_WEEK=True,
            ),
            patch.dict(os.environ, environment),
            patch.object(config_validator, "send_to_any_log", new=AsyncMock()),
        ):
            self.assertTrue(await config_validator.validate_destinations())


class StopBotTests(unittest.TestCase):
    @staticmethod
    def _process(pid, name, cmdline, cwd=None):
        return types.SimpleNamespace(
            pid=pid,
            info={"name": name, "cmdline": cmdline, "cwd": cwd},
            terminate=MagicMock(),
            wait=MagicMock(),
            kill=MagicMock(),
        )

    def test_process_match_uses_exact_script_and_cwd(self):
        python_name = "python.exe" if os.name == "nt" else "python"
        current_pid = os.getpid()
        cases = (
            (self._process(11, python_name, [python_name, stop_bot.START_SCRIPT], "/other"), True),
            (self._process(12, python_name, [python_name, "start.py"], str(ROOT)), True),
            (self._process(13, python_name, [python_name, "start.py"], "/other"), False),
            (self._process(14, python_name, [python_name, "-c", stop_bot.START_SCRIPT], str(ROOT)), False),
            (self._process(15, "node.exe", ["node.exe", "start.py"], str(ROOT)), False),
            (self._process(current_pid, python_name, [python_name, stop_bot.START_SCRIPT], str(ROOT)), False),
        )
        for process, expected in cases:
            with self.subTest(pid=process.pid):
                self.assertEqual(stop_bot._process_match(process, current_pid), expected)

    def test_unverifiable_relative_process_is_not_killed(self):
        python_name = "python.exe" if os.name == "nt" else "python"
        target = self._process(21, python_name, [python_name, stop_bot.START_SCRIPT], str(ROOT))
        ambiguous = self._process(22, python_name, [python_name, "start.py"], None)
        psutil = types.ModuleType("psutil")
        psutil.Error = type("Error", (Exception,), {})
        psutil.NoSuchProcess = type("NoSuchProcess", (psutil.Error,), {})
        psutil.TimeoutExpired = type("TimeoutExpired", (psutil.Error,), {})
        psutil.process_iter = MagicMock(side_effect=[[target, ambiguous], []])

        with patch.dict(sys.modules, {"psutil": psutil}), patch("builtins.print"):
            result = stop_bot._stop_with_psutil()

        self.assertEqual(result, 1)
        target.terminate.assert_called_once()
        ambiguous.terminate.assert_not_called()
        ambiguous.kill.assert_not_called()

    def test_psutil_unavailable_fails_closed_without_powershell_fallback(self):
        with (
            patch.dict(sys.modules, {"psutil": None}),
            patch("builtins.open") as open_file,
            patch("builtins.print"),
        ):
            result = stop_bot.main()

        self.assertEqual(result, 1)
        open_file.assert_not_called()


class DatabaseMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_maintenance_reports_database_errors_not_success(self):
        for failing_stage in ("prune", "optimize"):
            with self.subTest(stage=failing_stage):
                pruned = AsyncMock(return_value=False if failing_stage == "prune" else {})
                optimized = AsyncMock(return_value=False if failing_stage == "optimize" else {})
                with (
                    patch.object(db_maintenance.DatabaseMaintenanceManager, "_is_running", False),
                    patch.object(db_maintenance.DatabaseMaintenanceManager, "get_total_db_size_bytes", return_value=100),
                    patch.object(db_maintenance.DatabaseMaintenanceManager, "prune_stale_records", pruned),
                    patch.object(db_maintenance.DatabaseMaintenanceManager, "optimize_and_checkpoint_all", optimized),
                    patch.object(db_maintenance, "send_to_any_log", new=AsyncMock()) as send,
                ):
                    result = await db_maintenance.DatabaseMaintenanceManager.run_full_maintenance()

                self.assertEqual(result["status"], "error")
                self.assertFalse(
                    any(entry.args[0] in {"info", "success"} for entry in send.await_args_list)
                )

    async def test_periodic_scheduler_retries_after_failure(self):
        sleeps = []

        async def fake_wait(seconds, stop_event):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                raise asyncio.CancelledError
            return False

        maintenance = AsyncMock(side_effect=[{"status": "error"}, {"status": "success"}])
        with (
            patch.object(
                db_maintenance.DatabaseMaintenanceManager,
                "_wait_or_stop",
                new=fake_wait,
            ),
            patch.object(db_maintenance.DatabaseMaintenanceManager, "run_full_maintenance", maintenance),
            patch.object(db_maintenance, "send_to_any_log", new=AsyncMock()),
        ):
            try:
                db_maintenance.DatabaseMaintenanceManager.start_periodic_scheduler(interval_hours=24)
                task = db_maintenance.DatabaseMaintenanceManager._bg_task
                self.assertIsNotNone(task)
                await task
            finally:
                await db_maintenance.DatabaseMaintenanceManager.stop()

        self.assertEqual(maintenance.await_count, 2)
        self.assertEqual(sleeps, [60, 3600, 24 * 3600])

    async def test_busy_wal_checkpoint_is_reported_as_failure(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (1, 7, 7)
        manager = db_maintenance.DatabaseMaintenanceManager
        with (
            patch.object(manager, "get_all_db_files", return_value=["busy.db"]),
            patch.object(db_maintenance.sqlite3, "connect", return_value=connection),
            patch.object(db_maintenance, "send_to_any_log", new=AsyncMock()),
        ):
            result = await manager.optimize_and_checkpoint_all()

        self.assertIs(result, False)
        connection.execute.assert_any_call("PRAGMA wal_checkpoint(TRUNCATE);")
        connection.close.assert_called_once()

    async def test_stop_waits_for_active_maintenance_task(self):
        manager = db_maintenance.DatabaseMaintenanceManager
        release = asyncio.Event()

        async def active_maintenance():
            await release.wait()

        active_task = asyncio.create_task(active_maintenance())
        try:
            with (
                patch.object(manager, "_active_maintenance_task", active_task),
                patch.object(manager, "_bg_task", None),
                patch.object(manager, "_stop_event", asyncio.Event()),
            ):
                stop_task = asyncio.create_task(manager.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop_task.done())
                release.set()
                await asyncio.wait_for(stop_task, timeout=1)
        finally:
            release.set()
            await asyncio.gather(active_task, return_exceptions=True)


class PathsAndRepeatableScriptsTests(unittest.TestCase):
    def test_config_and_data_paths_are_consistent(self):
        self.assertEqual(
            Files.DATA_PATH,
            os.path.abspath(os.path.join(Files.PROJECT_ROOT, Config.DATA_FOLDER)),
        )
        with tempfile.TemporaryDirectory(prefix="core_paths_") as tmpdir:
            json_folder = os.path.join(tmpdir, "json")
            with patch.object(Files, "JSON_FOLDER", json_folder):
                self.assertEqual(
                    core_files.get_config_path("core_repair_missing.json"),
                    os.path.join(json_folder, "core_repair_missing.json"),
                )

    def test_instance_lock_uses_configured_cache_folder(self):
        with tempfile.TemporaryDirectory(prefix="core_lock_") as tmpdir:
            with patch.object(Files, "CACHE_FOLDER", tmpdir):
                path = single_instance._lock_file_path(str(ROOT), "abc123", "bot")
        self.assertEqual(os.path.dirname(path), tmpdir)
        self.assertEqual(os.path.basename(path), "bot_instance_abc123.lock")

    def test_redact_logs_refuses_to_run_while_bot_lock_is_held(self):
        with (
            patch.object(single_instance, "ensure_single_instance", return_value=False),
            patch.object(single_instance, "release_lock") as release,
            patch.object(redact_logs, "_redact_logs") as redact,
            patch.object(sys, "argv", ["redact_logs.py"]),
            patch("builtins.print"),
        ):
            result = redact_logs.main()

        self.assertEqual(result, 1)
        redact.assert_not_called()
        release.assert_not_called()

    def test_redact_logs_uses_files_logs_folder_and_rotations(self):
        secret = "redact-logs-test-token-abcdefgh"
        with tempfile.TemporaryDirectory(prefix="redact_logs_") as tmpdir:
            folder = Path(tmpdir)
            names = ("bot.log", "bot.txt", "bot.log.1", "bot.txt.2026-11-28.2")
            for name in names:
                (folder / name).write_text(f"before {secret} after\n", encoding="utf-8")
            ignored = folder / "ignore.json"
            ignored.write_text(secret, encoding="utf-8")
            output = io.StringIO()

            with (
                patch.dict(os.environ, {"CORE_REPAIR_LOG_TOKEN": secret}),
                patch.object(dotenv, "load_dotenv", return_value=False),
                patch.object(Config, "LOG_FILE_ENCODING", "utf-8"),
                patch.object(Files, "LOGS_FOLDER", str(folder)),
                patch.object(single_instance, "ensure_single_instance", return_value=True),
                patch.object(single_instance, "release_lock"),
                patch.object(sys, "argv", ["redact_logs.py"]),
                redirect_stdout(output),
            ):
                result = redact_logs.main()

            self.assertEqual(result, 0)
            for name in names:
                content = (folder / name).read_text(encoding="utf-8")
                self.assertNotIn(secret, content)
                self.assertIn(redaction.MASK, content)
            self.assertEqual(ignored.read_text(encoding="utf-8"), secret)
            self.assertEqual(
                re.findall(r"=(\d+)", output.getvalue()),
                ["4", "4", "4", "0"],
            )
        redaction.reset_secret_cache()


class TokenDescriptionTests(unittest.TestCase):
    def test_vk_token_description_never_exposes_token_value(self):
        from modules_utils.core.type_utils import get_vk_token_description

        token = "vk1.a." + "a" * 80
        for value in (token, f"https://example.invalid/oauth?access_token={token}"):
            with self.subTest(value_type=type(value).__name__):
                description = get_vk_token_description(value)
                self.assertTrue(description)
                self.assertNotIn(token, description)
                self.assertNotIn("a" * 20, description)
                self.assertNotIn("VK_TOKEN_CONFIGURED", description)


class JsonWebhookConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_module_webhooks_round_trip_through_json(self):
        from modules.gaming.div2_wendors_week.config import VendorsWeekConfigManager
        from modules.gaming.game_schedule.config import ScheduleConfigManager
        from modules.gaming.secret_vendors.config import VendorsConfigManager
        from modules.gaming.twitch_drops.config import TwitchDropsConfigManager

        webhook_url = "https://discord.com/api/webhooks/123/unit-json-token"
        environment = {
            "SECRET_VENDORS_WEBHOOK_URL": "file:///tmp/env-webhook",
            "GAME_SCHEDULE_WEBHOOK_URL": "file:///tmp/env-webhook",
            "TWITCH_DROPS_WEBHOOK_URL": "file:///tmp/env-webhook",
            "DIV2_WENDORS_WEEK_WEBHOOK_URL": "file:///tmp/env-webhook",
        }
        with tempfile.TemporaryDirectory(prefix="json_webhooks_") as tmpdir:
            root = Path(tmpdir)
            config_data = {
                "webhook_url": webhook_url,
                "url": "https://example.invalid/rotation",
            }
            paths = {name: root / f"{name}.json" for name in ("vendors", "weekly", "drops", "schedule")}
            for path in paths.values():
                path.write_text(json.dumps(config_data), encoding="utf-8")

            vendors = VendorsConfigManager(str(paths["vendors"]), str(root / "vendors_cache.json"))
            weekly = VendorsWeekConfigManager(str(paths["weekly"]))
            drops = TwitchDropsConfigManager(str(paths["drops"]), str(root / "drops_cache.json"))
            drops.load_module_config()
            schedule = ScheduleConfigManager(
                str(paths["schedule"]),
                str(root / "rules"),
                str(root / "schedule_cache.json"),
            )
            schedule.load_module_config()
            managers = (vendors, weekly, drops, schedule)

            with patch.dict(os.environ, environment):
                for manager in managers:
                    self.assertEqual(manager.get_webhook_url(), webhook_url)

                vendors.save_module_config()
                weekly.save_module_config()
                self.assertTrue(await drops.save_module_config_async())
                self.assertTrue(schedule.save_module_config())

            for path in paths.values():
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(payload["webhook_url"], webhook_url)


class DependencyAndExampleTests(unittest.TestCase):
    def test_missing_or_invalid_requirements_lock_fails_closed(self):
        for content in (None, "", "package>=1.0\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory(prefix="deps_lock_") as tmpdir:
                if content is not None:
                    (Path(tmpdir) / "requirements.lock").write_text(content, encoding="utf-8")
                with (
                    patch.object(deps, "__file__", os.path.join(tmpdir, "startup", "deps.py")),
                    patch.object(deps, "_run_python_module") as run,
                    patch("builtins.print"),
                ):
                    with self.assertRaises(SystemExit) as raised:
                        deps.check_and_install_deps()
                self.assertEqual(raised.exception.code, 1)
                run.assert_not_called()

    def test_installer_rejects_missing_empty_or_malformed_lock_before_pip(self):
        for content in (None, "", "package>=1.0\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory(prefix="install_lock_") as tmpdir:
                if content is not None:
                    (Path(tmpdir) / "requirements.lock").write_text(content, encoding="utf-8")
                with (
                    patch.object(install, "project_root", tmpdir),
                    patch.object(install.os, "chdir"),
                    patch.object(install.os, "system"),
                    patch.object(install, "_pip_available", return_value=True) as pip_available,
                    patch.object(install, "_pip_install") as pip_install,
                    patch("builtins.input", return_value=""),
                    patch("builtins.print"),
                ):
                    with self.assertRaises(SystemExit) as raised:
                        install.main()
                self.assertEqual(raised.exception.code, 1)
                pip_available.assert_not_called()
                pip_install.assert_not_called()

    def test_installer_does_not_report_success_when_lock_install_fails(self):
        from constants.strings import BotStrings

        with tempfile.TemporaryDirectory(prefix="install_lock_") as tmpdir:
            (Path(tmpdir) / "requirements.lock").write_text(
                "unit-package==1.2.3\n", encoding="utf-8"
            )
            output = io.StringIO()
            with (
                patch.object(install, "project_root", tmpdir),
                patch.object(install.os, "chdir"),
                patch.object(install.os, "system"),
                patch.object(install.os.path, "exists", return_value=True),
                patch.object(install, "_pip_available", return_value=True),
                patch.object(install, "_pip_supports_break_system_packages", return_value=False),
                patch.object(install, "_pip_install", side_effect=[True, False]) as pip_install,
                patch("builtins.input", return_value=""),
                redirect_stdout(output),
            ):
                with self.assertRaises(SystemExit) as raised:
                    install.main()

            self.assertEqual(raised.exception.code, 1)
            self.assertEqual(pip_install.call_count, 2)
            self.assertIn("-r", pip_install.call_args_list[1].args[0])
            self.assertNotIn(str(BotStrings.INSTALL_DONE), output.getvalue())

    def test_startup_pip_uses_managed_override_only_after_exact_error(self):
        managed = subprocess.CompletedProcess(
            [], 1, "", "error: externally-managed-environment"
        )
        help_result = subprocess.CompletedProcess(
            [], 0, "--break-system-packages", ""
        )
        success = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(
            deps, "_run_python_module", side_effect=[managed, help_result, success]
        ) as run:
            result = deps._pip_install(["pip", "install", "-q", "unit-package"])

        self.assertEqual(result.returncode, 0)
        self.assertTrue(run.call_args_list[0].kwargs["stream_output"])
        self.assertTrue(run.call_args_list[2].kwargs["stream_output"])
        self.assertNotIn("--break-system-packages", run.call_args_list[0].args[0])
        self.assertIn("--break-system-packages", run.call_args_list[2].args[0])

        network_error = subprocess.CompletedProcess([], 1, "", "network error")
        with patch.object(deps, "_run_python_module", return_value=network_error) as run:
            result = deps._pip_install(["pip", "install", "-q", "unit-package"])
        self.assertEqual(result.returncode, 1)
        run.assert_called_once()

    def test_python_subprocess_disables_interactive_input(self):
        completed = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(deps.subprocess, "run", return_value=completed) as run:
            deps._run_python_module(["pip", "--version"], deps.PIP_HELP_TIMEOUT_SEC)

        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_python_subprocess_streams_sanitized_progress(self):
        process = MagicMock()
        process.stdout = io.BytesIO(
            b"Collecting unit-package\r"
            b"Downloading https://user:supersecret@example.com/pkg.whl\n"
        )
        process.wait.return_value = 0
        process.poll.return_value = 0
        output = io.StringIO()

        with (
            patch.object(deps.subprocess, "Popen", return_value=process),
            redirect_stdout(output),
        ):
            result = deps._run_python_module(
                ["pip", "install"], deps.PIP_RUN_TIMEOUT_SEC, stream_output=True
            )

        self.assertEqual(result.returncode, 0)
        self.assertIn("Collecting unit-package", output.getvalue())
        self.assertIn("Downloading", output.getvalue())
        self.assertNotIn("supersecret", output.getvalue())
        self.assertIn("***@", output.getvalue())
        self.assertEqual(process.wait.call_count, 1)

    def test_normal_dependency_check_reads_and_enforces_requirements_lock(self):
        with tempfile.TemporaryDirectory(prefix="deps_lock_") as tmpdir:
            lock_file = Path(tmpdir) / "requirements.lock"
            lock_file.write_text("unit-package==1.2.3\n", encoding="utf-8")
            installed = MagicMock(side_effect=["0.0.1", "1.2.3"])
            run = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
            with (
                patch.object(deps, "__file__", os.path.join(tmpdir, "startup", "deps.py")),
                patch.object(deps.importlib.metadata, "version", installed),
                patch.object(deps, "_missing_packages", return_value=[]),
                patch.object(deps, "_pip_available", return_value=True),
                patch.object(deps, "_pip_supports_break_system_packages", return_value=False),
                patch.object(deps, "_run_python_module", run),
                patch("builtins.print"),
            ):
                self.assertTrue(deps.check_and_install_deps())

            self.assertEqual(installed.call_count, 2)
            command = run.call_args.args[0]
            self.assertEqual(command[:2], ["pip", "install"])
            self.assertIn("--progress-bar", command)
            progress_index = command.index("--progress-bar")
            self.assertEqual(command[progress_index + 1], "on")
            self.assertTrue(run.call_args.kwargs["stream_output"])
            self.assertIn("--no-input", command)
            self.assertIn("--disable-pip-version-check", command)
            self.assertIn("--timeout", command)
            self.assertIn("--retries", command)
            self.assertIn("-r", command)
            self.assertIn(str(lock_file), command)
            self.assertNotIn("--break-system-packages", command)

    def test_install_adds_break_system_packages_only_when_supported(self):
        cases = (
            ("ordinary success", True, None, True, 1),
            ("unrelated pip failure", True, "network error", False, 1),
            ("managed environment without support", False, "externally-managed-environment", False, 1),
            ("managed environment with support", True, "externally managed environment", True, 2),
        )
        for name, supported, output, succeeded, expected_calls in cases:
            with self.subTest(case=name):
                commands = []

                def run(command, description, captured_output=None):
                    commands.append(command)
                    if captured_output is not None and output is not None:
                        captured_output.append(output)
                    first_attempt_succeeds = expected_calls == 1 and succeeded
                    return first_attempt_succeeds if len(commands) == 1 else True

                with (
                    patch.object(install, "run_command", side_effect=run),
                    patch("builtins.print"),
                ):
                    result = install._pip_install(
                        [sys.executable, "-m", "pip", "install", "-r", "requirements.lock"],
                        "unit install",
                        supported,
                        "unit managed-environment override",
                    )

                self.assertEqual(result, succeeded)
                self.assertEqual(len(commands), expected_calls)
                self.assertNotIn("--break-system-packages", commands[0])
                if expected_calls == 2:
                    self.assertIn("--break-system-packages", commands[1])

class LoggingLevelTests(unittest.IsolatedAsyncioTestCase):
    def test_info_is_purple_and_success_is_green(self):
        from constants.colors import LoggerColors

        self.assertEqual(LoggerColors.INFO, "#A020F0")
        self.assertEqual(LoggerColors.SUCCESS, "#00FF00")
        self.assertNotEqual(LoggerColors.INFO, LoggerColors.SUCCESS)

    def test_success_level_is_registered_between_info_and_warning(self):
        from log_system.logger import PrintLogger

        self.assertEqual(logging.SUCCESS, 25)
        self.assertEqual(logging.getLevelName(logging.SUCCESS), "SUCCESS")
        self.assertGreater(logging.SUCCESS, logging.INFO)
        self.assertLess(logging.SUCCESS, logging.WARNING)
        self.assertTrue(hasattr(PrintLogger(), "success"))

    def test_console_formatter_uses_exact_info_and_success_colors(self):
        from constants.colors import LoggerColors
        from log_system.logger import ColoredConsoleFormatter

        with patch.multiple(
            Config,
            CONSOLE_INFO_COLOR=LoggerColors.INFO,
            CONSOLE_SUCCESS_COLOR=LoggerColors.SUCCESS,
            CONSOLE_WARNING_COLOR=LoggerColors.WARNING,
            CONSOLE_ERROR_COLOR=LoggerColors.ERROR,
        ):
            formatter = ColoredConsoleFormatter(timezone="UTC")

            def render(level, message):
                record = logging.LogRecord("test", level, __file__, 1, message, (), None)
                return formatter.format(record)

            self.assertTrue(render(logging.INFO, "info").startswith("\033[38;2;160;32;240m"))
            self.assertTrue(render(logging.SUCCESS, "success").startswith("\033[38;2;0;255;0m"))
            self.assertTrue(render(logging.INFO, "info").endswith("\033[0m"))

    def test_console_formatter_uses_all_configured_colors(self):
        from log_system.logger import ColoredConsoleFormatter

        colors = {
            logging.INFO: ("CONSOLE_INFO_COLOR", "#112233", "17;34;51"),
            logging.SUCCESS: ("CONSOLE_SUCCESS_COLOR", "#445566", "68;85;102"),
            logging.WARNING: ("CONSOLE_WARNING_COLOR", "#778899", "119;136;153"),
            logging.ERROR: ("CONSOLE_ERROR_COLOR", "#AABBCC", "170;187;204"),
        }
        with patch.multiple(Config, **{name: value for name, value, _ in colors.values()}):
            formatter = ColoredConsoleFormatter(timezone="UTC")
            for level, (_, _, ansi_rgb) in colors.items():
                with self.subTest(level=level):
                    record = logging.LogRecord("test", level, __file__, 1, "message", (), None)
                    self.assertTrue(formatter.format(record).startswith(f"\033[38;2;{ansi_rgb}m"))

    def test_console_formatter_invalid_colors_fall_back_to_defaults(self):
        from constants.colors import LoggerColors
        from log_system.logger import ColoredConsoleFormatter

        defaults = {
            logging.INFO: (LoggerColors.INFO, "160;32;240"),
            logging.SUCCESS: (LoggerColors.SUCCESS, "0;255;0"),
            logging.WARNING: (LoggerColors.WARNING, "255;255;0"),
            logging.ERROR: (LoggerColors.ERROR, "255;0;0"),
        }
        names = ("CONSOLE_INFO_COLOR", "CONSOLE_SUCCESS_COLOR", "CONSOLE_WARNING_COLOR", "CONSOLE_ERROR_COLOR")
        for invalid in ("", "#12345", "#GGGGGG", None):
            with self.subTest(invalid=invalid), patch.multiple(Config, **{name: invalid for name in names}):
                formatter = ColoredConsoleFormatter(timezone="UTC")
                for level, (_, ansi_rgb) in defaults.items():
                    record = logging.LogRecord("test", level, __file__, 1, "message", (), None)
                    self.assertTrue(formatter.format(record).startswith(f"\033[38;2;{ansi_rgb}m"))

    def test_print_logger_success_respects_info_threshold(self):
        from log_system.logger import PrintLogger

        output = io.StringIO()
        with redirect_stdout(output):
            PrintLogger().success("operation complete")

        self.assertIn("SUCCESS", output.getvalue())
        self.assertIn("operation complete", output.getvalue())

    def test_file_formatter_writes_success_level_name(self):
        from log_system.logger import NoEmojiFileFormatter

        record = logging.LogRecord("test", logging.SUCCESS, __file__, 1, "saved", (), None)
        formatted = NoEmojiFileFormatter(timezone="UTC").format(record)
        self.assertIn("SUCCESS - saved", formatted)

    async def test_success_routes_to_console_and_file_at_success_level(self):
        console = MagicMock()
        log_file = MagicMock()
        discord = AsyncMock()
        with (
            patch.object(logger_helper, "logger_console", console),
            patch.object(logger_helper, "logger_file", log_file),
            patch.object(logger_helper, "send_log_to_discord", discord),
        ):
            await logger_helper.send_to_any_log("success", "operation complete", emoji="OK")

        console.log.assert_called_once_with(logging.SUCCESS, "OK operation complete", exc_info=None)
        log_file.log.assert_called_once_with(logging.SUCCESS, "OK operation complete", exc_info=None)
        discord.assert_awaited_once_with("success", "operation complete", "OK", exc_info=None)

    async def test_info_and_success_are_not_forwarded_to_discord(self):
        discord_module = types.ModuleType("log_system.discord_logger")
        discord_module.DiscordLogger = types.SimpleNamespace(
            is_available=MagicMock(return_value=True),
            send_restore_alert=AsyncMock(),
            send_warning_alert=AsyncMock(),
        )
        discord = discord_module.DiscordLogger
        with (
            patch.dict(sys.modules, {"log_system.discord_logger": discord_module}),
            patch.object(Config, "DISABLE_BOT", False),
            patch.object(Config, "DISCORD_LOG_WARNINGS", True),
        ):
            await logger_helper.send_log_to_discord("info", "diagnostic")
            await logger_helper.send_log_to_discord("success", "operation complete")

        discord.is_available.assert_called()
        discord.send_restore_alert.assert_not_awaited()
        discord.send_warning_alert.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
