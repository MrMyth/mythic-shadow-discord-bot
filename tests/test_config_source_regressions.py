from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class JsonOnlyConfigTests(unittest.TestCase):
    def test_removed_operational_env_names_are_not_config_aliases(self):
        from settings.config import Config

        removed = (
            "RETENTION_DAYS",
            "ACCEPT_LANGUAGE",
            "UNPROTECTED_CHANNELS",
            "EVERYONE_HERE_BYPASS_ROLE_IDS",
            "ENABLE_INPLACE_STREAM_UPDATE",
            "VK_WALL_CHECK_INTERVAL",
            "YOUTUBE_CHECK_INTERVAL",
            "TWITCH_DROPS_CHECK_INTERVAL",
            "CHANNEL_NOTIFY_CHANNEL_ID",
            "AUTO_PUBLISH_DELAY_SECONDS",
        )
        for name in removed:
            with self.subTest(name=name):
                self.assertFalse(hasattr(Config, name))
        self.assertTrue(hasattr(Config, "HTTP_ACCEPT_LANGUAGE"))
        self.assertTrue(hasattr(Config, "RETENTION_POSTS_DAYS"))

    def test_vendor_configs_use_only_canonical_channel_id(self):
        from modules.gaming.div2_wendors_week.config import VendorsWeekConfigManager
        from modules.gaming.secret_vendors.config import VendorsConfigManager

        with tempfile.TemporaryDirectory(prefix="json_only_vendors_") as tmpdir:
            root = Path(tmpdir)
            payload = {
                "channel_id": 42,
                "discord_channel_id": 99,
                "url": "https://example.invalid/vendors",
            }
            div2_path = root / "div2.json"
            secret_path = root / "secret.json"
            write_json(div2_path, payload)
            write_json(secret_path, payload)

            with patch.multiple(
                "settings.config.Config",
                create=True,
                DIV2_WENDORS_WEEK_CHANNEL_ID=100,
                SECRET_VENDORS_CHANNEL_ID=101,
            ):
                div2 = VendorsWeekConfigManager(config_file=str(div2_path))
                secret = VendorsConfigManager(
                    config_file=str(secret_path),
                    cache_file=str(root / "secret_cache.json"),
                )

            self.assertEqual(div2.get_target_channel_id(), 42)
            self.assertEqual(secret.get_target_channel_id(), 42)
            div2.save_module_config()
            secret.save_module_config()
            self.assertEqual(json.loads(div2_path.read_text(encoding="utf-8"))["channel_id"], 42)
            self.assertEqual(json.loads(secret_path.read_text(encoding="utf-8"))["channel_id"], 42)

    def test_channel_notify_reads_canonical_json_and_ignores_env_aliases(self):
        from modules.discord_features.management.channel_notify.config import ChannelNotifyConfigManager

        with tempfile.TemporaryDirectory(prefix="json_only_channel_notify_") as tmpdir:
            root = Path(tmpdir)
            write_json(root / "settings.json", {"enabled": True, "discord_log": False})
            write_json(
                root / "chains" / "test.json",
                {"id": "test", "channel_ids": [42], "role_ids": [7], "message": "hello"},
            )
            with patch.multiple(
                "settings.config.Config",
                create=True,
                CHANNEL_NOTIFY_CHANNEL_ID=99,
                CHANNEL_NOTIFY_ROLE_ID=98,
                CHANNEL_NOTIFY_MESSAGE="legacy",
                DISCORD_LOG_CHANNEL_NOTIFY=True,
            ):
                manager = ChannelNotifyConfigManager(
                    config_file=str(root / "settings.json"),
                    config_folder=str(root / "chains"),
                )

            self.assertFalse(manager.module_config["discord_log"])
            self.assertEqual(manager.module_config["chains"][0]["channel_ids"], [42])
            self.assertEqual(manager.module_config["chains"][0]["role_ids"], [7])
            self.assertEqual(manager.module_config["chains"][0]["message"], "hello")

    def test_auto_publish_flags_come_from_json(self):
        from modules.discord_features.management.auto_publish.config import load_config

        with tempfile.TemporaryDirectory(prefix="json_only_auto_publish_") as tmpdir:
            path = Path(tmpdir) / "auto_publish.json"
            write_json(path, {"add_reaction": False, "discord_log": False})
            with patch.multiple(
                "settings.config.Config",
                create=True,
                AUTO_PUBLISH_ADD_REACTION=True,
                DISCORD_LOG_AUTO_PUBLISH=True,
            ):
                config = load_config(str(path))

            self.assertFalse(config["add_reaction"])
            self.assertFalse(config["discord_log"])

    def test_stream_interval_uses_json_without_env_fallback(self):
        from modules_utils.streams.base_stream_monitor import (
            BaseStreamMonitor,
            default_check_interval,
        )

        class FakeStreamMonitor(BaseStreamMonitor):
            async def fetch_current_streams(self):
                return []

        with patch.multiple(
            "settings.config.Config",
            create=True,
            YOUTUBE_CHECK_INTERVAL=1,
            TWITCH_CHECK_INTERVAL=2,
        ):
            youtube = FakeStreamMonitor(
                "YouTube",
                {"platform_id": "UC-test", "check_interval": 777},
                object(),
            )
            twitch = FakeStreamMonitor(
                "Twitch",
                {"platform_id": "test"},
                object(),
            )

        self.assertEqual(youtube.check_interval, 777)
        self.assertEqual(default_check_interval("YouTube"), 420)
        self.assertEqual(default_check_interval("Twitch"), 300)
        self.assertEqual(twitch.check_interval, 300)


class ProtectionConfigSourceTests(unittest.TestCase):
    def _manager(self, root: Path):
        from modules.discord_features.moderation.protection.config import ProtectionConfigManager

        return ProtectionConfigManager(
            list_path=str(root / "protected.json"),
            unprotected_list_path=str(root / "unprotected.json"),
            voice_list_path=str(root / "voice.json"),
            blocked_channels_path=str(root / "blocked.json"),
        )

    def test_new_protection_files_have_empty_id_lists(self):
        from modules.discord_features.moderation.protection import config as config_module

        with tempfile.TemporaryDirectory(prefix="protection_defaults_") as tmpdir:
            root = Path(tmpdir)
            manager = self._manager(root)
            with patch.object(
                config_module,
                "safe_create_task",
                side_effect=lambda coroutine: coroutine.close(),
            ):
                manager._ensure_protection_list()
                manager._ensure_unprotected_list()
                manager._ensure_voice_list()

            self.assertEqual(json.loads((root / "protected.json").read_text(encoding="utf-8"))["protected_channels"], [])
            unprotected = json.loads((root / "unprotected.json").read_text(encoding="utf-8"))
            self.assertEqual(unprotected["unprotected_channels"], [])
            self.assertEqual(unprotected["everyone_here_bypass_role_ids"], [])
            self.assertEqual(json.loads((root / "voice.json").read_text(encoding="utf-8"))["voice_channels"], [])

    def test_id_lists_are_normalized_and_legacy_keys_are_ignored(self):
        with tempfile.TemporaryDirectory(prefix="protection_ids_") as tmpdir:
            root = Path(tmpdir)
            manager = self._manager(root)
            write_json(
                root / "protected.json",
                {"protected_channels": [1, "2", "bad", 0, -3, True, 4.5]},
            )
            write_json(
                root / "unprotected.json",
                {
                    "unprotected_channels": ["5", 5, None, False],
                    "excluded_channels": [90],
                    "ignored_channels": [91],
                    "everyone_here_bypass_role_ids": ["7", 7, -1, True],
                },
            )
            write_json(root / "voice.json", {"voice_channels": ["8", 8, "bad", 9.5]})
            write_json(
                root / "blocked.json",
                {
                    "blocked_channels": ["10", 10, "bad", True, 11.5],
                    "permission_overwrite_snapshots": {
                        "10": {"send_messages": False, "send_messages_in_threads": None},
                        "11": {"send_messages": True},
                    },
                },
            )

            with patch.multiple(
                "settings.config.Config",
                create=True,
                UNPROTECTED_CHANNELS=[92],
                EVERYONE_HERE_BYPASS_ROLE_IDS=[93],
            ):
                manager.load_protected_channels(verbose=False)
                manager.load_unprotected_channels(verbose=False)
                manager.load_voice_channels(verbose=False)
                manager.load_currently_blocked_channels(verbose=False)

            self.assertEqual(manager.protected_channels, {1, 2})
            self.assertEqual(manager.unprotected_channels, {5})
            self.assertEqual(manager.everyone_here_bypass_role_ids, [7])
            self.assertEqual(manager.voice_channels, {8})
            self.assertEqual(manager.currently_blocked_channels, {10})
            self.assertEqual(
                manager.permission_overwrite_snapshots,
                {10: {"send_messages": False, "send_messages_in_threads": None}},
            )


class ProtectionLegacySnapshotTests(unittest.IsolatedAsyncioTestCase):
    def _config_manager(self, *, target: bool, current_send):
        return SimpleNamespace(
            enabled=True,
            block_sending_instead_of_delete=True,
            protected_channels={42} if target else set(),
            auto_protected_channels=set(),
            voice_channels=set(),
            unprotected_channels=set(),
            currently_blocked_channels={42},
            permission_overwrite_snapshots={},
            disable_chat_in_voice=False,
            save_currently_blocked_channels=Mock(),
        )

    async def _apply(self, config_manager, current_send):
        from modules.discord_features.moderation.protection import permissions

        overwrite = SimpleNamespace(send_messages=current_send)
        channel = SimpleNamespace(
            id=42,
            parent_id=None,
            guild=SimpleNamespace(default_role=object()),
            overwrites_for=Mock(return_value=overwrite),
            set_permissions=AsyncMock(),
        )
        background = []
        with (
            patch.object(permissions, "resolve_discord_channel", new=AsyncMock(return_value=channel)),
            patch.object(permissions, "send_to_any_log", new=AsyncMock()) as log,
            patch.object(permissions, "safe_create_task", side_effect=background.append),
        ):
            await permissions.ProtectionPermissionManager.apply_protection_permissions(
                object(), config_manager
            )
        if background:
            await asyncio.gather(*background)
        return channel, overwrite, log

    async def test_target_without_snapshot_keeps_current_value_as_baseline_without_legacy_warning(self):
        manager = self._config_manager(target=True, current_send=False)
        channel, overwrite, log = await self._apply(manager, current_send=False)

        self.assertFalse(overwrite.send_messages)
        channel.set_permissions.assert_not_awaited()
        self.assertEqual(manager.currently_blocked_channels, {42})
        self.assertEqual(manager.permission_overwrite_snapshots, {42: {"send_messages": False}})
        manager.save_currently_blocked_channels.assert_called_once()
        log.assert_not_awaited()

    async def test_non_target_is_untracked_without_permission_mutation(self):
        manager = self._config_manager(target=False, current_send=False)
        channel, overwrite, log = await self._apply(manager, current_send=False)

        self.assertFalse(overwrite.send_messages)
        channel.set_permissions.assert_not_awaited()
        self.assertEqual(manager.currently_blocked_channels, set())
        self.assertEqual(manager.permission_overwrite_snapshots, {})
        manager.save_currently_blocked_channels.assert_called_once()
        log.assert_not_awaited()


class YouTubeConfigAndFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_rss_live_detection_parses_public_player_response(self):
        from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser

        responses = {
            "live": "live",
            "offline": "offline",
            "broken": None,
        }

        async def fake_get(url, **kwargs):
            video_id = url.split("v=", 1)[1]
            status = responses[video_id]
            if status is None:
                return "<html>no player data</html>"
            is_live = status == "live"
            payload = {"videoDetails": {"isLive": is_live}}
            return f"<script>var ytInitialPlayerResponse = {json.dumps(payload)}; var other = 1;</script>"

        with patch(
            "modules.integrations.streams.youtube.rss_parser.HttpClient.get",
            new=AsyncMock(side_effect=fake_get),
        ) as get:
            statuses = await YouTubeRssParser.fetch_live_statuses(
                ["live", "live", "offline", "broken"]
            )

        self.assertEqual(statuses, {"live": True, "offline": False, "broken": None})
        self.assertEqual(get.await_count, 3)

    async def test_resolver_uses_rss_statuses_without_api_key(self):
        from modules.integrations.streams.youtube.resolver import YouTubeStreamResolver
        from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser

        api_client = SimpleNamespace(
            has_key=False,
            error_reported=False,
            fetch_uploads_playlist_items=AsyncMock(return_value=None),
        )
        videos = [
            {"video_id": "live", "title": "Live", "author": "A", "description": "", "image": "", "is_live": False},
            {"video_id": "video", "title": "Video", "author": "A", "description": "", "image": "", "is_live": False},
        ]
        with (
            patch.object(
                YouTubeRssParser,
                "fetch_channel_rss_videos",
                new=AsyncMock(return_value=[dict(video) for video in videos]),
            ),
            patch.object(
                YouTubeRssParser,
                "fetch_live_statuses",
                new=AsyncMock(return_value={"live": True, "video": False}),
            ),
        ):
            items = await YouTubeStreamResolver(api_client).resolve_items(
                channel_id="UC-test",
                default_author="A",
                all_active_ids=[],
                active_memory_streams={},
                detect_live=True,
            )

        self.assertEqual([item["is_live"] for item in items], [True, False])

    async def test_resolver_deduplicates_combined_source_outage(self):
        from modules.integrations.streams.youtube.resolver import YouTubeStreamResolver
        from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser

        api_client = SimpleNamespace(
            has_key=False,
            error_reported=False,
            fetch_uploads_playlist_items=AsyncMock(return_value=None),
        )
        with (
            patch.object(
                YouTubeRssParser,
                "fetch_channel_rss_videos",
                new=AsyncMock(side_effect=[None, None, [], None]),
            ),
            patch(
                "modules.integrations.streams.youtube.resolver.send_to_any_log",
                new=AsyncMock(),
            ) as log,
        ):
            resolver = YouTubeStreamResolver(api_client)
            for _ in range(4):
                await resolver.resolve_items(
                    channel_id="UC-test",
                    default_author="Author",
                    all_active_ids=[],
                    active_memory_streams={},
                )

        warnings = [call for call in log.await_args_list if call.args[0] == "warning"]
        successes = [call for call in log.await_args_list if call.args[0] == "success"]
        self.assertEqual(len(warnings), 2)
        self.assertEqual(len(successes), 1)

    async def test_source_outage_does_not_duplicate_videos_api_warning(self):
        from modules.integrations.streams.youtube.resolver import YouTubeStreamResolver
        from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser

        api_client = SimpleNamespace(
            has_key=True,
            error_reported=False,
            fetch_uploads_playlist_items=AsyncMock(return_value=None),
            fetch_videos_details=AsyncMock(return_value=None),
            mark_error_reported=Mock(),
        )
        with (
            patch.object(
                YouTubeRssParser,
                "fetch_channel_rss_videos",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "modules.integrations.streams.youtube.resolver.send_to_any_log",
                new=AsyncMock(),
            ) as log,
        ):
            items = await YouTubeStreamResolver(api_client).resolve_items(
                channel_id="UC-test",
                default_author="Author",
                all_active_ids=["active-video"],
                active_memory_streams={
                    "active-video": {"title": "Previously known live title"}
                },
            )

        warnings = [call for call in log.await_args_list if call.args[0] == "warning"]
        self.assertEqual(len(warnings), 1)
        self.assertTrue(items[0]["is_live"])
        api_client.mark_error_reported.assert_not_called()

    async def test_rss_failure_returns_none_without_duplicate_warning(self):
        from modules.integrations.streams.youtube.rss_parser import YouTubeRssParser

        with (
            patch(
                "modules.integrations.streams.youtube.rss_parser.HttpClient.get",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "modules.integrations.streams.youtube.rss_parser.send_to_any_log",
                new=AsyncMock(),
            ) as log,
        ):
            result = await YouTubeRssParser.fetch_channel_rss_videos(
                "UC-test", "Author"
            )

        self.assertIsNone(result)
        log.assert_not_awaited()

    async def test_playlist_api_suppresses_low_level_http_logging(self):
        from modules.integrations.streams.youtube.api_client import YouTubeApiClient

        client = YouTubeApiClient("test-key")
        with (
            patch(
                "modules.integrations.streams.youtube.api_client.HttpClient.get",
                new=AsyncMock(return_value=None),
            ) as get,
            patch(
                "modules.integrations.streams.youtube.api_client.send_to_any_log",
                new=AsyncMock(),
            ) as log,
        ):
            result = await client.fetch_uploads_playlist_items("UC-test", "Author")

        self.assertIsNone(result)
        self.assertTrue(get.await_args.kwargs["suppress_errors"])
        log.assert_not_awaited()

    async def test_youtube_monitor_prefers_json_key_and_reloads_it(self):
        from modules.integrations.streams.youtube.youtube_monitor import YouTubeMonitor
        from settings.config import Config

        with patch.object(Config, "YOUTUBE_API_KEY", "global-test-key"):
            monitor = YouTubeMonitor(
                "YouTube",
                {"platform_id": "UC-test", "api_key": "json-test-key"},
                object(),
            )
            self.assertEqual(monitor.api_key, "json-test-key")

            monitor.apply_config({"platform_id": "UC-test", "api_key": None})
            self.assertEqual(monitor.api_key, "global-test-key")

            with patch.dict(os.environ, {"YOUTUBE_TEST_KEY": "env-reference-test-key"}):
                monitor.apply_config(
                    {"platform_id": "UC-test", "api_key": "env:YOUTUBE_TEST_KEY"}
                )
            self.assertEqual(monitor.api_key, "env-reference-test-key")
            self.assertEqual(monitor.resolver.api_client, monitor.api_client)


class StreamManagerConfigTests(unittest.IsolatedAsyncioTestCase):
    def _manager(self, monitor_class=object):
        from modules_utils.streams.base_monitor_manager import BaseMonitorManager

        return BaseMonitorManager(
            platform_name="YouTube",
            monitor_class=monitor_class,
            discord_bot=None,
            config_dir_name="youtube_stream",
            enable_flag=True,
        )

    async def test_invalid_config_files_are_skipped_without_affecting_valid_ones(self):
        with tempfile.TemporaryDirectory(prefix="stream_config_validation_") as tmpdir:
            root = Path(tmpdir)
            write_json(root / "valid.json", {"platform_id": "UC-valid", "check_interval": 420})
            write_json(root / "bad_interval.json", {"platform_id": "UC-bad", "check_interval": 0})
            write_json(root / "bad_mode.json", {"platform_id": "UC-mode", "stream_end_mode": "unknown"})
            write_json(root / "bad_root.json", [])
            manager = self._manager()

            with (
                patch("modules_utils.streams.base_monitor_manager.get_config_path", return_value=str(root)),
                patch("modules_utils.streams.base_monitor_manager.send_to_any_log", new=AsyncMock()),
            ):
                configs = await manager._load_configs()

            self.assertEqual(configs, [{"platform_id": "UC-valid", "check_interval": 420}])

    async def test_duplicate_ids_start_once_and_failures_are_counted(self):
        valid = {"platform_id": "UC-valid", "check_interval": 420}

        class FakeMonitor:
            def __init__(self, platform_name, config, discord_bot):
                if config["platform_id"] == "UC-bad":
                    raise RuntimeError("invalid monitor")
                self.config = config

            async def start(self):
                return None

        manager = self._manager(FakeMonitor)
        manager._load_configs = AsyncMock(
            return_value=[valid, dict(valid), {"platform_id": "UC-bad", "check_interval": 420}]
        )

        async def fake_add_monitor(task_name, start_coro, restart_factory=None):
            start_coro.close()

        with (
            patch(
                "modules_utils.streams.base_monitor_manager.scheduler.add_monitor",
                new=AsyncMock(side_effect=fake_add_monitor),
            ) as add,
            patch("modules_utils.streams.base_monitor_manager.send_to_any_log", new=AsyncMock()),
            patch("modules_utils.streams.base_monitor_manager.asyncio.sleep", new=AsyncMock()),
        ):
            await manager._load_and_start_monitors()

        self.assertEqual(list(manager.monitors), ["UC-valid"])
        self.assertEqual(manager.startup_errors, 1)
        add.assert_awaited_once()

    async def test_stream_retention_uses_one_45_day_default(self):
        from modules_utils.streams.generic_stream_manager import GenericStreamManager

        db = SimpleNamespace(init_db=AsyncMock(), cleanup=AsyncMock())
        default_manager = GenericStreamManager(
            platform_name="YouTube",
            monitor_class=object,
            discord_bot=None,
            db_helper=db,
            config_dir_name="youtube_configs",
            enable_flag=True,
        )
        invalid_manager = GenericStreamManager(
            platform_name="Twitch",
            monitor_class=object,
            discord_bot=None,
            db_helper=db,
            config_dir_name="twitch_configs",
            enable_flag=True,
            retention_days=0,
        )

        self.assertEqual(default_manager.retention_days, 45)
        self.assertEqual(invalid_manager.retention_days, 45)
        await invalid_manager.db_cleanup_func()
        db.cleanup.assert_awaited_once_with(45)

    async def test_stream_database_cleanup_uses_configured_retention(self):
        from modules_utils.streams.generic_stream_database import GenericStreamDatabase
        from settings.config import Config

        db = GenericStreamDatabase(":memory:", "test_streams")
        db._cleanup_internal = AsyncMock()
        with patch.object(Config, "RETENTION_STREAMS_DAYS", 45):
            await db.cleanup()
            await db.cleanup("invalid")
            await db.cleanup(0)

        self.assertEqual(db._cleanup_internal.await_args_list, [call(45)] * 3)

    async def test_hot_reload_applies_json_interval_and_monitor_specific_config(self):
        monitor = SimpleNamespace(
            config={"platform_id": "UC-test", "check_interval": 420},
            platform_name="YouTube",
            check_interval=420,
            apply_config=Mock(),
        )
        manager = self._manager()
        manager.monitors = {"UC-test": monitor}
        updated = {"platform_id": "UC-test", "check_interval": 777}
        manager._load_configs = AsyncMock(return_value=[updated])

        with patch("modules_utils.streams.base_monitor_manager.send_to_any_log", new=AsyncMock()):
            await manager.reload_all()

        self.assertIs(monitor.config, updated)
        self.assertEqual(monitor.check_interval, 777)
        monitor.apply_config.assert_called_once_with(updated)


class RetentionConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_asset_cleanup_uses_modules_retention(self):
        from modules.integrations.vk_assets import asset_database
        from settings.config import Config

        db = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())
        with (
            patch.object(Config, "RETENTION_MODULES_DAYS", 90),
            patch.object(asset_database, "_get_db", new=AsyncMock(return_value=db)),
        ):
            await asset_database.cleanup_old_assets()
            await asset_database.cleanup_old_assets(0)

        self.assertEqual(
            [entry.args[1][0] for entry in db.execute.await_args_list],
            ["-90 days", "-90 days"],
        )


class StartupMonitorRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_module_failure_updates_status_and_monitor_error_set(self):
        from startup.bot import MythicShadowBot

        bot = MythicShadowBot.__new__(MythicShadowBot)
        bot._module_status = {"youtube": True}
        bot._module_errors = {}
        bot._monitor_errors = set()

        bot._mark_module_failure("youtube", RuntimeError("startup failed"), monitor=True)

        self.assertFalse(bot._module_status["youtube"])
        self.assertIn("startup failed", bot._module_errors["youtube"])
        self.assertEqual(bot._monitor_errors, {"youtube"})

    async def test_zero_monitor_watchdog_restarts_only_after_expected_failure(self):
        from modules_utils.system.task_scheduler import scheduler
        from startup.bot import MythicShadowBot

        class FakeTask:
            def __init__(self, done):
                self._done = done

            def done(self):
                return self._done

        cases = (
            ({}, set(), False, False),
            ({}, {"youtube"}, False, True),
            ({"youtube": FakeTask(True)}, set(), False, True),
            ({"youtube": FakeTask(False)}, set(), False, False),
            ({}, set(), True, True),
        )
        for tasks, errors, incomplete, expected_restart in cases:
            with self.subTest(tasks=list(tasks), errors=errors, incomplete=incomplete):
                bot = MythicShadowBot.__new__(MythicShadowBot)
                bot._monitor_errors = set(errors)
                bot._monitor_start_incomplete = incomplete
                bot.request_graceful_restart = AsyncMock()
                with (
                    patch.object(scheduler, "tasks", tasks),
                    patch.multiple(
                        "settings.config.Config",
                        create=True,
                        ZERO_MONITORS_STARTUP_GRACE_SECONDS=1,
                        ZERO_MONITORS_CHECK_INTERVAL_SECONDS=60,
                        ZERO_MONITORS_RESTART_DELAY_SECONDS=30,
                    ),
                    patch("startup.bot.send_to_any_log", new=AsyncMock()),
                    patch(
                        "startup.bot.asyncio.sleep",
                        new=AsyncMock(side_effect=[None, asyncio.CancelledError()]),
                    ),
                ):
                    with self.assertRaises(asyncio.CancelledError):
                        await bot._auto_restart_on_zero_monitors()

                self.assertEqual(bot.request_graceful_restart.await_count, int(expected_restart))


if __name__ == "__main__":
    unittest.main()
