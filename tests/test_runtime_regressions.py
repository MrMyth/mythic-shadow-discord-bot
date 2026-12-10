from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ProtectionCollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_modules_do_not_replace_protection_manager(self):
        from modules.discord_features.moderation.protection import collector
        from modules.discord_features.moderation.protection.config import ProtectionConfigManager
        from modules.gaming.twitch_drops.config import TwitchDropsConfigManager
        from settings.config import Config

        with tempfile.TemporaryDirectory(prefix="protection_regression_") as tmpdir:
            config_dir = Path(tmpdir)
            protection_config = ProtectionConfigManager(
                list_path=str(config_dir / "protected.json"),
                unprotected_list_path=str(config_dir / "unprotected.json"),
                voice_list_path=str(config_dir / "voice.json"),
                blocked_channels_path=str(config_dir / "blocked.json"),
            )
            twitch_config = TwitchDropsConfigManager(
                config_file=str(config_dir / "twitch.json"),
                cache_file=str(config_dir / "twitch_cache.json"),
            )
            twitch_config.config["channel_id"] = 204
            twitch_state = dict(vars(twitch_config))

            app = SimpleNamespace(
                div2_wendors_week_module=SimpleNamespace(
                    config_manager=SimpleNamespace(get_target_channel_id=lambda: 201),
                ),
                secret_vendors_module=SimpleNamespace(
                    config={"channel_id": 202},
                ),
                game_schedule_module=SimpleNamespace(
                    config_manager=SimpleNamespace(get_target_channel_id=lambda: 203),
                ),
                twitch_drops_module=SimpleNamespace(config_manager=twitch_config),
            )
            bot = SimpleNamespace(app=app)
            config_overrides = {
                "AUTO_PROTECT_POSTING_CHANNELS": True,
                "GLOBAL_LOG_CHANNEL_ID": 101,
                "ERROR_LOG_CHANNEL_ID": None,
                "USER_ACTIVITY_LOG_CHANNEL_ID": None,
                "ASSETS_STORAGE_CHANNEL_ID": None,
                "GAME_TRACKER_CHANNEL_ID": None,
            }

            with (
                patch.multiple(Config, create=True, **config_overrides),
                patch.object(collector.asyncio, "sleep", new=AsyncMock()),
                patch.object(collector, "send_to_any_log", new=AsyncMock()),
                patch.object(
                    collector,
                    "safe_create_task",
                    side_effect=lambda coroutine: coroutine.close(),
                ),
            ):
                await collector.ChannelCollector.gather_auto_protected_channels(
                    bot,
                    protection_config,
                )

            self.assertTrue(
                {101, 201, 202, 203, 204}.issubset(
                    protection_config.auto_protected_channels
                )
            )
            self.assertEqual(vars(twitch_config), twitch_state)


class ShortcutScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script_path = ROOT / "scripts" / "make_shortcut.py"
        spec = importlib.util.spec_from_file_location("shortcut_script_test", script_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load {script_path}")
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def test_target_is_existing_repeatable_launcher(self):
        expected = ROOT / "scripts_repeatable" / "start_bot.py"
        self.assertTrue(expected.is_file())
        self.assertEqual(Path(self.module.TARGET_ARGS.strip('"')), expected)
        self.assertEqual(Path(self.module.TARGET), Path(sys.executable))

    def test_powershell_command_contains_shortcut_settings(self):
        with tempfile.TemporaryDirectory(prefix="shortcut_regression_") as tmpdir:
            temp_dir = Path(tmpdir)
            icon = temp_dir / "bot.ico"
            icon.touch()
            commands = []

            def fake_run_ps(command):
                commands.append(command)
                (temp_dir / self.module.SHORTCUT_NAME).touch()
                return subprocess.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout="",
                    stderr="",
                )

            with (
                patch.object(self.module, "get_desktop", return_value=tmpdir),
                patch.object(self.module, "run_ps", side_effect=fake_run_ps),
                patch.object(self.module, "get_shortcut_icon", return_value=str(icon)),
                patch("builtins.print"),
            ):
                result = self.module.main()

            self.assertEqual(result, 0)
            self.assertEqual(len(commands), 1)
            command = commands[0]
            self.assertIn(
                f"$sc.TargetPath = '{self.module.ps_quote(self.module.TARGET)}';",
                command,
            )
            self.assertIn(
                "$sc.Arguments = "
                f"'{self.module.ps_quote(self.module.TARGET_ARGS)}';",
                command,
            )
            self.assertIn(
                "$sc.WorkingDirectory = "
                f"'{self.module.ps_quote(str(ROOT))}';",
                command,
            )
            self.assertIn(
                "$sc.IconLocation = "
                f"'{self.module.ps_quote(str(icon))},0';",
                command,
            )


class NotificationDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def _dispatch(self, bot, **overrides):
        from modules_utils.discord import notification_dispatcher

        kwargs = {
            "bot": bot,
            "webhook_url": "https://discord.com/api/webhooks/1/token",
            "channel_id": 42,
            "cfg": {},
            "config_file": None,
            "content": "content",
            "embed": discord.Embed(title="test"),
            "files": None,
            "username": "test",
            "avatar_url": None,
            "context": "test",
            "log_success_webhook": AsyncMock(),
            "log_success_channel": AsyncMock(),
            "log_fallback_warning": AsyncMock(),
            "log_fallback_disabled": AsyncMock(),
            "log_webhook_error": AsyncMock(),
            "log_channel_error": AsyncMock(),
            "log_no_destination": AsyncMock(),
        }
        kwargs.update(overrides)
        return await notification_dispatcher.dispatch_webhook_or_channel(**kwargs)

    async def test_webhook_targets_existing_thread(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        sent_message = object()

        class FakeThread:
            id = 42
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock()

        thread = FakeThread()
        client = SimpleNamespace(get_channel=lambda channel_id: thread)
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(sent_message, "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            result = await self._dispatch(bot)

        self.assertTrue(result)
        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, thread.id)
        self.assertEqual(send_webhook.await_args.kwargs["config"]["channel_id"], thread.id)
        thread.send.assert_not_awaited()

    async def test_manager_wrapper_uses_underlying_client_for_thread_resolution(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        sent_message = object()

        class FakeThread:
            id = 42
            name = "forum-topic"

        thread = FakeThread()
        client = SimpleNamespace(get_channel=lambda channel_id: thread)
        manager = SimpleNamespace(bot=client, _handle_auto_publish=AsyncMock())
        bot = SimpleNamespace(app=SimpleNamespace(discord_bot=manager))
        send_webhook = AsyncMock(return_value=(sent_message, "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
        ):
            result = await self._dispatch(bot)

        self.assertTrue(result)
        self.assertIs(send_webhook.await_args.kwargs["bot"], client)
        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, thread.id)
        manager._handle_auto_publish.assert_awaited_once()

    async def test_webhook_failure_falls_back_to_thread_send(self):
        from modules_utils.discord import discord_utils, notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        sent_message = object()
        embed = discord.Embed(title="test")
        log_webhook_error = AsyncMock()
        log_channel_error = AsyncMock()
        log_fallback_warning = AsyncMock()

        class FakeThread:
            id = 42
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock(return_value=sent_message)

        thread = FakeThread()
        client = SimpleNamespace(get_channel=lambda channel_id: thread)
        manager = SimpleNamespace(bot=client, _handle_auto_publish=AsyncMock())
        bot = SimpleNamespace(app=SimpleNamespace(discord_bot=manager))
        send_webhook = AsyncMock(side_effect=RuntimeError("webhook failed"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
            patch.object(
                discord_utils,
                "collect_embed_media_files",
                new=AsyncMock(return_value=[]),
            ),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
        ):
            result = await self._dispatch(
                bot,
                embed=embed,
                log_webhook_error=log_webhook_error,
                log_channel_error=log_channel_error,
                log_fallback_warning=log_fallback_warning,
            )

        self.assertTrue(result)
        thread.send.assert_awaited_once()
        log_fallback_warning.assert_awaited_once()
        self.assertEqual(thread.send.await_args.kwargs["content"], "content")
        self.assertIs(thread.send.await_args.kwargs["embed"], embed)
        log_webhook_error.assert_awaited_once()
        log_channel_error.assert_not_awaited()

    async def test_forum_parent_with_thread_id_targets_topic(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeForum:
            id = 2
            name = "forum"

            def __init__(self):
                self.send = AsyncMock()

        class FakeThread:
            id = 42
            parent_id = 2
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock()

        forum = FakeForum()
        thread = FakeThread()
        channels = {forum.id: forum, thread.id: thread}
        client = SimpleNamespace(get_channel=lambda channel_id: channels.get(channel_id))
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(object(), "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            result = await self._dispatch(
                bot,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "thread_id": thread.id},
            )

        self.assertTrue(result)
        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, thread.id)
        self.assertEqual(send_webhook.await_args.kwargs["config"]["thread_id"], thread.id)
        forum.send.assert_not_awaited()
        thread.send.assert_not_awaited()

    async def test_forum_webhook_failure_falls_back_to_configured_topic(self):
        from modules_utils.discord import discord_utils, notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        class FakeForum:
            id = 2
            name = "forum"

            def __init__(self):
                self.send = AsyncMock()

        class FakeThread:
            id = 42
            parent_id = 2
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock(return_value=object())

        forum = FakeForum()
        thread = FakeThread()
        channels = {forum.id: forum, thread.id: thread}
        client = SimpleNamespace(get_channel=lambda channel_id: channels.get(channel_id))
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(None, "webhook-url"))
        log_fallback_warning = AsyncMock()

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
            patch.object(discord_utils, "collect_embed_media_files", new=AsyncMock(return_value=[])),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
        ):
            result = await self._dispatch(
                bot,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "thread_id": thread.id},
                log_fallback_warning=log_fallback_warning,
            )

        self.assertTrue(result)
        thread.send.assert_awaited_once()
        forum.send.assert_not_awaited()
        log_fallback_warning.assert_awaited_once()

    async def test_forum_without_thread_id_reuses_existing_topic_by_name(self):
        from modules_utils.discord import discord_utils, notification_dispatcher

        class FakeForum:
            id = 2
            name = "forum"

            def __init__(self):
                self.threads = []
                self.send = AsyncMock()

        class FakeThread:
            id = 42
            name = "clan_container"
            parent_id = 2

            def __init__(self):
                self.send = AsyncMock(return_value=object())

        forum = FakeForum()
        thread = FakeThread()
        forum.threads = [thread]
        channels = {forum.id: forum, thread.id: thread}
        client = SimpleNamespace(get_channel=lambda channel_id: channels.get(channel_id))
        bot = SimpleNamespace(discord_bot=client)

        with (
            patch.object(notification_dispatcher.discord, "ForumChannel", FakeForum),
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(
                discord_utils,
                "collect_embed_media_files",
                new=AsyncMock(return_value=[]),
            ),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            result = await self._dispatch(
                bot,
                webhook_url=None,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "name": "clan_container", "thread_id": None},
                embed=discord.Embed(title="Event"),
            )

        self.assertTrue(result)
        forum.send.assert_not_awaited()
        thread.send.assert_awaited_once()

    async def test_forum_without_thread_id_or_matching_topic_returns_false_not_crash(self):
        from modules_utils.discord import discord_utils, notification_dispatcher

        class FakeForum:
            id = 2
            name = "forum"
            threads = []

            def __init__(self):
                self.send = AsyncMock()

        forum = FakeForum()
        client = SimpleNamespace(get_channel=lambda channel_id: forum if channel_id == forum.id else None)
        bot = SimpleNamespace(discord_bot=client)
        log_channel_error = AsyncMock()

        with (
            patch.object(notification_dispatcher.discord, "ForumChannel", FakeForum),
            patch.object(discord_utils, "collect_embed_media_files", new=AsyncMock(return_value=[])),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            result = await self._dispatch(
                bot,
                webhook_url=None,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "name": "missing"},
                embed=discord.Embed(title="Event"),
                log_channel_error=log_channel_error,
            )

        self.assertFalse(result)
        forum.send.assert_not_awaited()
        log_channel_error.assert_awaited_once()

    async def test_unresolved_forum_topic_never_falls_back_to_parent(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        class FakeThread:
            pass

        class FakeForum:
            id = 2
            name = "forum"

            def __init__(self):
                self.send = AsyncMock()

        forum = FakeForum()
        client = SimpleNamespace(
            get_channel=lambda channel_id: forum if channel_id == forum.id else None,
            fetch_channel=AsyncMock(return_value=None),
        )
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(None, "webhook-url"))
        log_fallback_warning = AsyncMock()
        log_no_destination = AsyncMock()

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
        ):
            result = await self._dispatch(
                bot,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "thread_id": 42},
                log_fallback_warning=log_fallback_warning,
                log_no_destination=log_no_destination,
            )

        self.assertFalse(result)
        forum.send.assert_not_awaited()
        log_fallback_warning.assert_not_awaited()
        log_no_destination.assert_awaited_once()

    async def test_thread_from_another_forum_is_not_used(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        class FakeForum:
            id = 2
            name = "forum"

            def __init__(self):
                self.send = AsyncMock()

        class FakeThread:
            id = 42
            parent_id = 3
            name = "other-topic"

            def __init__(self):
                self.send = AsyncMock()

        forum = FakeForum()
        thread = FakeThread()
        channels = {forum.id: forum, thread.id: thread}
        client = SimpleNamespace(get_channel=lambda channel_id: channels.get(channel_id))
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(None, "webhook-url"))
        log_no_destination = AsyncMock()

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
        ):
            result = await self._dispatch(
                bot,
                channel_id=forum.id,
                cfg={"channel_id": forum.id, "thread_id": thread.id},
                log_no_destination=log_no_destination,
            )

        self.assertFalse(result)
        thread.send.assert_not_awaited()
        forum.send.assert_not_awaited()
        log_no_destination.assert_awaited_once()

    async def test_regular_channel_webhook_has_no_thread_parameter(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            pass

        class FakeChannel:
            id = 42
            name = "text-channel"

            def __init__(self):
                self.send = AsyncMock()

        channel = FakeChannel()
        client = SimpleNamespace(get_channel=lambda channel_id: channel)
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(object(), "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            result = await self._dispatch(bot)

        self.assertTrue(result)
        self.assertNotIn("thread", send_webhook.await_args.kwargs)
        channel.send.assert_not_awaited()

    async def test_unresolved_destination_does_not_claim_fallback_started(self):
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        client = SimpleNamespace(
            get_channel=lambda channel_id: None,
            fetch_channel=AsyncMock(side_effect=RuntimeError("unavailable")),
        )
        bot = SimpleNamespace(discord_bot=client)
        send_webhook = AsyncMock(return_value=(None, "webhook-url"))
        log_fallback_warning = AsyncMock()
        log_no_destination = AsyncMock()

        with (
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
        ):
            result = await self._dispatch(
                bot,
                log_fallback_warning=log_fallback_warning,
                log_no_destination=log_no_destination,
            )

        self.assertFalse(result)
        send_webhook.assert_awaited_once()
        log_fallback_warning.assert_not_awaited()
        log_no_destination.assert_awaited_once()


class DiscordClientThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_uses_thread_id_from_destination(self):
        from clients.discord_client import DiscordBotManager
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        sent_message = object()

        class FakeThread:
            id = 42
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock()

        thread = FakeThread()
        bot = SimpleNamespace(
            get_channel=lambda channel_id: thread,
            fetch_channel=AsyncMock(),
            is_ready=lambda: True,
        )
        manager = DiscordBotManager(bot)
        send_webhook = AsyncMock(return_value=(sent_message, "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(manager, "_handle_auto_publish", new=AsyncMock()),
        ):
            result = await manager.send_message_async(
                message_data={"content": "content"},
                config={"discord_channel_id": 42, "webhook_url": "webhook-url"},
                return_message=True,
            )

        self.assertIs(result, sent_message)
        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, thread.id)
        thread.send.assert_not_awaited()

    async def test_webhook_failure_falls_back_to_thread(self):
        from clients import discord_client
        from clients.discord_client import DiscordBotManager
        from modules_utils.discord import discord_utils, notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager
        from settings.config import Config

        sent_message = object()

        class FakeThread:
            id = 42
            name = "forum-topic"

            def __init__(self):
                self.send = AsyncMock(return_value=sent_message)

        thread = FakeThread()
        bot = SimpleNamespace(
            get_channel=lambda channel_id: thread,
            fetch_channel=AsyncMock(),
            is_ready=lambda: True,
        )
        manager = DiscordBotManager(bot)
        send_webhook = AsyncMock(side_effect=RuntimeError("webhook failed"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(manager, "_handle_auto_publish", new=AsyncMock()),
            patch.object(discord_client, "send_to_any_log", new=AsyncMock()),
            patch.object(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
        ):
            result = await manager.send_message_async(
                message_data={"content": "content"},
                config={"discord_channel_id": 42, "webhook_url": "webhook-url"},
                return_message=True,
            )

        self.assertIs(result, sent_message)
        thread.send.assert_awaited_once()
        self.assertEqual(thread.send.await_args.kwargs["content"], "content")

    async def test_override_destination_replaces_stale_thread_config(self):
        from clients.discord_client import DiscordBotManager
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            id = 42
            name = "saved-thread"

        thread = FakeThread()
        bot = SimpleNamespace(
            get_channel=lambda channel_id: thread,
            fetch_channel=AsyncMock(),
            is_ready=lambda: True,
        )
        manager = DiscordBotManager(bot)
        send_webhook = AsyncMock(return_value=(object(), "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(manager, "_handle_auto_publish", new=AsyncMock()),
        ):
            result = await manager.send_message_async(
                message_data={"content": "content"},
                override_channel_id=42,
                config={
                    "discord_channel_id": 1,
                    "thread_id": 1,
                    "webhook_url": "webhook-url",
                },
            )

        self.assertTrue(result)
        sent_config = send_webhook.await_args.kwargs["config"]
        self.assertEqual(sent_config["discord_channel_id"], 42)
        self.assertIsNone(sent_config["thread_id"])
        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, 42)

    async def test_regular_channel_webhook_keeps_missing_thread(self):
        from clients.discord_client import DiscordBotManager
        from modules_utils.discord import notification_dispatcher
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            pass

        class FakeChannel:
            id = 42
            name = "text-channel"

            def __init__(self):
                self.send = AsyncMock()

        channel = FakeChannel()
        bot = SimpleNamespace(
            get_channel=lambda channel_id: channel,
            fetch_channel=AsyncMock(),
            is_ready=lambda: True,
        )
        manager = DiscordBotManager(bot)
        send_webhook = AsyncMock(return_value=(object(), "webhook-url"))

        with (
            patch.object(notification_dispatcher.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
            patch.object(manager, "_handle_auto_publish", new=AsyncMock()),
        ):
            result = await manager.send_message_async(
                message_data={"content": "content"},
                config={"discord_channel_id": 42, "webhook_url": "webhook-url"},
            )

        self.assertTrue(result)
        self.assertIs(send_webhook.await_args.kwargs["thread"], discord.utils.MISSING)
        channel.send.assert_not_awaited()


class WebhookDestinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_thread_destination_adds_thread_when_caller_omits_it(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            id = 42
            parent_id = 2

        class FakeWebhook:
            channel_id = 2
            send = AsyncMock(return_value=object())

        thread = FakeThread()
        webhook = FakeWebhook()
        bot = SimpleNamespace(get_channel=lambda channel_id: thread)

        with (
            patch.object(webhook_manager.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "get_webhook", new=AsyncMock(return_value=webhook)),
        ):
            sent, url = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="webhook-url",
                config={"channel_id": 42},
                content="content",
            )

        self.assertIsNotNone(sent)
        self.assertEqual(url, "webhook-url")
        self.assertEqual(webhook.send.await_args.kwargs["thread"].id, thread.id)

    async def test_forum_parent_and_thread_id_use_exact_topic(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            id = 42
            parent_id = 2

        class FakeWebhook:
            channel_id = 2
            send = AsyncMock(return_value=object())

        thread = FakeThread()
        webhook = FakeWebhook()
        forum = SimpleNamespace(id=2)
        channels = {forum.id: forum, thread.id: thread}
        bot = SimpleNamespace(get_channel=lambda channel_id: channels.get(channel_id))

        with (
            patch.object(webhook_manager.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "get_webhook", new=AsyncMock(return_value=webhook)),
        ):
            sent, url = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="webhook-url",
                config={"channel_id": forum.id, "thread_id": thread.id},
                content="content",
            )

        self.assertIsNotNone(sent)
        self.assertEqual(url, "webhook-url")
        self.assertEqual(webhook.send.await_args.kwargs["thread"].id, thread.id)

    async def test_stale_webhook_is_recreated_for_thread_parent(self):
        from modules_utils.discord import discord_utils, webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            id = 42
            parent_id = 2

        class FakeWebhook:
            def __init__(self, channel_id):
                self.channel_id = channel_id
                self.send = AsyncMock(return_value=object())
                self.fetch = AsyncMock(return_value=self)

        old_webhook = FakeWebhook(None)
        fetched_old_webhook = FakeWebhook(1)
        old_webhook.fetch.return_value = fetched_old_webhook
        new_webhook = FakeWebhook(2)
        thread = FakeThread()
        bot = SimpleNamespace(is_ready=lambda: True)
        config = {"channel_id": 42, "webhook_id": "old"}
        ensure_webhook = AsyncMock(return_value="new-url")

        with (
            patch.object(webhook_manager.discord, "Thread", FakeThread),
            patch.object(
                discord_utils,
                "resolve_discord_channel",
                new=AsyncMock(return_value=thread),
            ),
            patch.object(
                WebhookManager,
                "get_webhook",
                new=AsyncMock(side_effect=[old_webhook, new_webhook]),
            ),
            patch.object(WebhookManager, "ensure_config_webhook", new=ensure_webhook),
            patch.object(WebhookManager, "invalidate_webhook", new=AsyncMock()),
            patch.object(WebhookManager, "invalidate_webhook_id", new=AsyncMock()),
        ):
            sent, url = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="old-url",
                config=config,
                content="content",
            )

        self.assertIsNotNone(sent)
        self.assertEqual(url, "new-url")
        old_webhook.fetch.assert_awaited_once()
        fetched_old_webhook.send.assert_not_awaited()
        new_webhook.send.assert_awaited_once()
        ensure_webhook.assert_awaited_once_with(
            bot,
            config,
            file_path=None,
            recreate=True,
        )

    async def test_unverified_webhook_is_recreated_and_rechecked(self):
        from modules_utils.discord import discord_utils, webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeWebhook:
            def __init__(self, channel_id):
                self.channel_id = channel_id
                self.send = AsyncMock(return_value=object())
                self.fetch = AsyncMock(return_value=None)

        old_webhook = FakeWebhook(None)
        new_webhook = FakeWebhook(42)
        bot = SimpleNamespace(is_ready=lambda: True)
        config = {"channel_id": 42, "webhook_id": "old"}
        ensure_webhook = AsyncMock(return_value="new-url")

        with (
            patch.object(
                discord_utils,
                "resolve_discord_channel",
                new=AsyncMock(return_value=SimpleNamespace(id=42)),
            ),
            patch.object(
                WebhookManager,
                "get_webhook",
                new=AsyncMock(side_effect=[old_webhook, new_webhook]),
            ),
            patch.object(WebhookManager, "ensure_config_webhook", new=ensure_webhook),
            patch.object(WebhookManager, "invalidate_webhook", new=AsyncMock()),
            patch.object(WebhookManager, "invalidate_webhook_id", new=AsyncMock()),
            patch.object(webhook_manager, "send_to_any_log", new=AsyncMock()),
        ):
            sent, url = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="old-url",
                config=config,
                content="content",
            )

        self.assertIsNotNone(sent)
        self.assertEqual(url, "new-url")
        old_webhook.fetch.assert_awaited_once()
        old_webhook.send.assert_not_awaited()
        new_webhook.send.assert_awaited_once()
        ensure_webhook.assert_awaited_once_with(
            bot,
            config,
            file_path=None,
            recreate=True,
        )

    async def test_unverified_webhook_is_not_sent_when_recreation_fails(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeWebhook:
            channel_id = None
            fetch = AsyncMock(return_value=None)
            send = AsyncMock(return_value=object())

        webhook = FakeWebhook()
        bot = SimpleNamespace(is_ready=lambda: True)
        config = {"channel_id": 42, "webhook_id": "old"}
        ensure_webhook = AsyncMock(return_value="old-url")

        with (
            patch.object(WebhookManager, "get_webhook", new=AsyncMock(return_value=webhook)),
            patch.object(WebhookManager, "ensure_config_webhook", new=ensure_webhook),
            patch.object(WebhookManager, "invalidate_webhook", new=AsyncMock()),
            patch.object(WebhookManager, "invalidate_webhook_id", new=AsyncMock()),
            patch.object(webhook_manager, "send_to_any_log", new=AsyncMock()),
        ):
            sent, url = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="old-url",
                config=config,
                content="content",
            )

        self.assertIsNone(sent)
        self.assertEqual(url, "old-url")
        webhook.send.assert_not_awaited()
        ensure_webhook.assert_awaited_once_with(
            bot,
            config,
            file_path=None,
            recreate=True,
        )


class TrelloThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_receives_existing_thread(self):
        from modules.integrations.trello import notifier
        from modules_utils.discord.webhook_manager import WebhookManager

        class FakeThread:
            id = 42
            name = "trello-thread"

        thread = FakeThread()
        bot = SimpleNamespace(get_channel=lambda channel_id: thread)
        trello = notifier.TrelloNotifier(bot, db=object())
        send_webhook = AsyncMock(return_value=(object(), None))

        with (
            patch.object(notifier.discord, "Thread", FakeThread),
            patch.object(WebhookManager, "send_webhook_safely", new=send_webhook),
        ):
            await trello._send_via_webhook(
                {"channel_id": 42},
                {},
                "webhook-url",
                discord.Embed(title="trello"),
            )

        self.assertEqual(send_webhook.await_args.kwargs["thread"].id, 42)
        self.assertEqual(send_webhook.await_args.kwargs["config"]["channel_id"], 42)


class ProtectionThreadPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_thread_protection_does_not_mutate_parent_permissions(self):
        from modules.discord_features.moderation.protection import permissions

        class FakeParent:
            id = 2

            def __init__(self, guild):
                self.guild = guild
                self.overwrite = SimpleNamespace(
                    send_messages=None,
                    send_messages_in_threads=None,
                )
                self.set_permissions = AsyncMock()

            def overwrites_for(self, role):
                return self.overwrite

        class FakeThread:
            id = 42
            parent_id = 2

            def __init__(self, guild):
                self.guild = guild
                self.parent = None

        default_role = object()
        guild = SimpleNamespace(id=1, default_role=default_role)
        parent = FakeParent(guild)
        thread = FakeThread(guild)
        bot = SimpleNamespace(
            guilds=[guild],
            get_channel=lambda channel_id: None,
            fetch_channel=AsyncMock(side_effect=lambda channel_id: thread if channel_id == 42 else parent),
        )
        config_manager = SimpleNamespace(
            enabled=True,
            block_sending_instead_of_delete=True,
            protected_channels={42},
            auto_protected_channels=set(),
            voice_channels=set(),
            unprotected_channels=set(),
            currently_blocked_channels=set(),
            disable_chat_in_voice=False,
            save_currently_blocked_channels=unittest.mock.Mock(),
        )

        with patch.object(permissions.discord, "Thread", FakeThread):
            await permissions.ProtectionPermissionManager.apply_protection_permissions(
                bot,
                config_manager,
            )

        bot.fetch_channel.assert_awaited_once_with(42)
        self.assertIsNone(parent.overwrite.send_messages_in_threads)
        self.assertIsNone(parent.overwrite.send_messages)
        parent.set_permissions.assert_not_awaited()
        self.assertEqual(config_manager.currently_blocked_channels, set())
        config_manager.save_currently_blocked_channels.assert_not_called()

    async def test_removed_thread_drops_legacy_parent_entry_without_mutation(self):
        from modules.discord_features.moderation.protection import permissions

        class FakeParent:
            id = 2

            def __init__(self, guild):
                self.guild = guild
                self.overwrite = SimpleNamespace(
                    send_messages=None,
                    send_messages_in_threads=False,
                )
                self.set_permissions = AsyncMock()

            def overwrites_for(self, role):
                return self.overwrite

        class FakeThread:
            id = 42
            parent_id = 2

            def __init__(self, guild):
                self.guild = guild
                self.parent = None

        guild = SimpleNamespace(id=1, default_role=object())
        parent = FakeParent(guild)
        thread = FakeThread(guild)
        bot = SimpleNamespace(
            guilds=[guild],
            get_channel=lambda channel_id: None,
            fetch_channel=AsyncMock(side_effect=lambda channel_id: thread if channel_id == 42 else parent),
        )
        config_manager = SimpleNamespace(
            enabled=True,
            block_sending_instead_of_delete=True,
            protected_channels=set(),
            auto_protected_channels=set(),
            voice_channels=set(),
            unprotected_channels=set(),
            currently_blocked_channels={2, 42},
            disable_chat_in_voice=False,
            save_currently_blocked_channels=unittest.mock.Mock(),
        )

        with patch.object(permissions.discord, "Thread", FakeThread):
            await permissions.ProtectionPermissionManager.apply_protection_permissions(
                bot,
                config_manager,
            )

        self.assertFalse(parent.overwrite.send_messages_in_threads)
        self.assertIsNone(parent.overwrite.send_messages)
        parent.set_permissions.assert_not_awaited()
        self.assertEqual(config_manager.currently_blocked_channels, set())
        config_manager.save_currently_blocked_channels.assert_called_once()

    async def test_channel_delete_uses_config_manager_blocked_set(self):
        from modules.discord_features.moderation.protection.cog import ChannelProtectionModule

        cog = ChannelProtectionModule.__new__(ChannelProtectionModule)
        cog.config_manager = SimpleNamespace(
            protected_channels={42},
            auto_protected_channels={42},
            voice_channels={42},
            currently_blocked_channels={42},
            save_currently_blocked_channels=unittest.mock.Mock(),
        )

        await cog.on_guild_channel_delete(SimpleNamespace(id=42))

        self.assertNotIn(42, cog.config_manager.currently_blocked_channels)
        cog.config_manager.save_currently_blocked_channels.assert_called_once()


class AutoPublishThreadTests(unittest.TestCase):
    def test_only_news_threads_are_eligible_even_when_whitelisted(self):
        from modules.discord_features.management.auto_publish import publisher

        class FakeThread:
            def __init__(self, parent_type):
                self.id = 42
                self.parent = SimpleNamespace(type=parent_type)

        news_thread = FakeThread(discord.ChannelType.news)
        forum_thread = FakeThread(discord.ChannelType.forum)
        message_publisher = publisher.MessagePublisher(
            SimpleNamespace(user=None),
            db=object(),
        )
        config = {"mode": "whitelisted_channels", "channel_ids": [42]}

        with patch.object(publisher.discord, "Thread", FakeThread):
            self.assertTrue(message_publisher.is_channel_eligible(news_thread, config))
            self.assertFalse(message_publisher.is_channel_eligible(forum_thread, config))


class GameScheduleThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_per_item_destination_is_passed_to_dispatcher(self):
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": 1, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event", "channel_id": 42}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: 1,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )
        dispatch = AsyncMock(return_value=True)

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=dispatch,
            ),
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertTrue(result)
        self.assertEqual(dispatch.await_args.kwargs["channel_id"], 42)
        self.assertEqual(dispatch.await_args.kwargs["cfg"]["channel_id"], 42)
        self.assertIsNone(dispatch.await_args.kwargs["config_file"])

    async def test_global_forum_thread_is_passed_to_dispatcher(self):
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": 2, "thread_id": 42, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event"}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: 2,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )
        dispatch = AsyncMock(return_value=True)

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=dispatch,
            ),
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertTrue(result)
        self.assertEqual(dispatch.await_args.kwargs["channel_id"], 2)
        self.assertEqual(dispatch.await_args.kwargs["cfg"]["thread_id"], 42)
        self.assertEqual(dispatch.await_args.kwargs["config_file"], "global.json")

    async def test_per_item_thread_is_passed_to_dispatcher(self):
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": 2, "thread_id": 42, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event", "thread_id": 99}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: 2,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )
        dispatch = AsyncMock(return_value=True)

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=dispatch,
            ),
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertTrue(result)
        self.assertEqual(dispatch.await_args.kwargs["channel_id"], 2)
        self.assertEqual(dispatch.await_args.kwargs["cfg"]["thread_id"], 99)
        self.assertIsNone(dispatch.await_args.kwargs["config_file"])

    async def test_per_item_channel_clears_global_thread(self):
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": 2, "thread_id": 42, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event", "channel_id": 7}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: 2,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )
        dispatch = AsyncMock(return_value=True)

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=dispatch,
            ),
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertTrue(result)
        self.assertEqual(dispatch.await_args.kwargs["cfg"]["channel_id"], 7)
        self.assertIsNone(dispatch.await_args.kwargs["cfg"]["thread_id"])

    async def test_unresolved_configured_destination_is_not_reported_as_missing(self):
        from constants.strings import BotStrings
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": 42, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event"}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: 42,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )

        async def fail_dispatch(bot, **kwargs):
            await kwargs["log_no_destination"]()
            return False

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=fail_dispatch,
            ),
            patch.object(notifier, "send_to_any_log", new=AsyncMock()) as log,
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertFalse(result)
        log.assert_awaited_once()
        self.assertEqual(
            log.await_args.args[1],
            str(BotStrings.LOG_GAME_SCHEDULE_CHANNEL_UNAVAILABLE).format(channel_id=42),
        )

    async def test_missing_destination_warning_does_not_claim_webhook_is_missing(self):
        from constants.strings import BotStrings
        from modules.gaming.game_schedule import notifier
        from modules_utils.discord import notification_dispatcher

        cfg = {"channel_id": None, "webhook_url": "global-url"}
        item = {"id": "event", "name": "Event"}
        config_manager = SimpleNamespace(
            config=cfg,
            config_file="global.json",
            get_target_channel_id=lambda: None,
            get_webhook_url=lambda: "global-url",
            resolve_file=lambda value: value,
            save_module_config_async=AsyncMock(return_value=True),
        )
        schedule_notifier = notifier.ScheduleNotifier(
            SimpleNamespace(is_ready=lambda: True),
            config_manager,
        )

        async def fail_dispatch(bot, **kwargs):
            await kwargs["log_no_destination"]()
            return False

        with (
            patch.object(
                notifier.ScheduleEmbedBuilder,
                "build_event_embed_and_files",
                return_value=(discord.Embed(title="Event"), []),
            ),
            patch.object(
                notification_dispatcher,
                "dispatch_webhook_or_channel",
                new=fail_dispatch,
            ),
            patch.object(notifier, "send_to_any_log", new=AsyncMock()) as log,
        ):
            result = await schedule_notifier.send_event_notification(item)

        self.assertFalse(result)
        log.assert_awaited_once()
        self.assertEqual(
            log.await_args.args[1],
            str(BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_WEBHOOK_URL_CHANNEL_ID),
        )
        self.assertNotIn("webhook_url", log.await_args.args[1])


class GameScheduleForumTopicTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_create_forum_topic_creates_once_and_persists_thread_id(self):
        from modules.gaming.game_schedule import notifier as notifier_mod
        from modules_utils.discord import discord_utils, notification_dispatcher

        class FakeForum(discord.ForumChannel):
            def __init__(self):
                self.created_kwargs = None

            async def create_thread(self, **kwargs):
                self.created_kwargs = kwargs
                return SimpleNamespace(thread=SimpleNamespace(id=999), message=None)

        forum = FakeForum()
        forum.id = 2

        config_manager = SimpleNamespace(save_module_config_async=AsyncMock(return_value=True))
        sched = notifier_mod.ScheduleNotifier(SimpleNamespace(is_ready=lambda: True), config_manager)
        item = {"id": "event", "name": "Event"}

        with (
            patch.object(discord_utils, "resolve_discord_channel", new=AsyncMock(return_value=forum)),
            patch.object(discord_utils, "refresh_discord_files", side_effect=lambda files: files),
            patch.object(discord_utils, "collect_embed_media_files", new=AsyncMock(return_value=[])),
            patch.object(discord_utils, "prepare_embed_local_files", return_value=[]),
            patch.object(notification_dispatcher, "_auto_publish", new=AsyncMock()),
        ):
            ok = await sched._create_forum_topic_and_send(
                forum.id,
                item=item,
                name="Event",
                content=None,
                embed=discord.Embed(title="Event"),
                files=[],
                webhook_url=None,
                send_cfg={"channel_id": forum.id},
                username=None,
                avatar_url=None,
            )

        self.assertTrue(ok)
        self.assertIsNotNone(forum.created_kwargs)
        self.assertEqual(forum.created_kwargs["name"], "Event")
        self.assertEqual(item["thread_id"], 999)
        self.assertEqual(item["channel_id"], forum.id)
        config_manager.save_module_config_async.assert_awaited_once()

    async def test_not_forum_channel_does_nothing(self):
        from modules.gaming.game_schedule import notifier as notifier_mod
        from modules_utils.discord import discord_utils

        config_manager = SimpleNamespace(save_module_config_async=AsyncMock(return_value=True))
        sched = notifier_mod.ScheduleNotifier(SimpleNamespace(is_ready=lambda: True), config_manager)
        not_forum = SimpleNamespace(id=2)

        with patch.object(discord_utils, "resolve_discord_channel", new=AsyncMock(return_value=not_forum)):
            ok = await sched._create_forum_topic_and_send(
                2, item={"id": "e"}, name="E", content=None,
                embed=discord.Embed(title="E"), files=[], webhook_url=None,
                send_cfg={"channel_id": 2}, username=None, avatar_url=None,
            )
        self.assertFalse(ok)
        config_manager.save_module_config_async.assert_not_awaited()


class GameScheduleRetryTests(unittest.IsolatedAsyncioTestCase):
    def _make_runner(self, send_results):
        from modules.gaming.game_schedule.rotation import MSK_TZ
        from modules.gaming.game_schedule.scheduler import ScheduleRunner

        target_minute = datetime(2026, 11, 30, 11, 0, tzinfo=MSK_TZ)
        config_manager = SimpleNamespace(
            config={
                "schedule": [{
                    "id": "event",
                    "days": [0],
                    "time": "11:00",
                    "enabled": True,
                }],
            },
            cache={"sent_events": {}},
            get_target_channel_id=lambda: 42,
            save_runner_state_async=AsyncMock(return_value=True),
            save_cache_async=AsyncMock(return_value=True),
        )
        cog = SimpleNamespace(
            config_manager=config_manager,
            notifier=SimpleNamespace(
                send_event_notification=AsyncMock(side_effect=send_results),
            ),
            db=SimpleNamespace(save_sent_event=AsyncMock(return_value=True)),
        )
        runner = ScheduleRunner(cog)
        runner._state_loaded = True
        runner._next_minute = target_minute
        return runner, target_minute

    async def test_failed_delivery_uses_backoff_without_advancing_cursor(self):
        runner, target_minute = self._make_runner([False, False])
        first_attempt = target_minute + timedelta(seconds=30)

        self.assertFalse(await runner._process_due_windows(first_attempt))
        self.assertEqual(runner._next_minute, target_minute)
        self.assertEqual(runner._retry_after, first_attempt + timedelta(seconds=30))
        self.assertEqual(runner._retry_delay_seconds, 60)
        runner.cog.config_manager.save_runner_state_async.assert_not_awaited()

        self.assertTrue(await runner._process_due_windows(first_attempt + timedelta(seconds=10)))
        runner.cog.notifier.send_event_notification.assert_awaited_once()
        self.assertEqual(runner._next_minute, target_minute)

        second_attempt = first_attempt + timedelta(seconds=30)
        self.assertFalse(await runner._process_due_windows(second_attempt))
        self.assertEqual(runner.cog.notifier.send_event_notification.await_count, 2)
        self.assertEqual(runner._retry_after, second_attempt + timedelta(seconds=60))
        self.assertEqual(runner._retry_delay_seconds, 120)
        self.assertEqual(runner._next_minute, target_minute)

    async def test_successful_retry_records_delivery_and_resets_backoff(self):
        runner, target_minute = self._make_runner([False, True])

        self.assertFalse(await runner._process_due_windows(target_minute))
        self.assertTrue(await runner._process_due_windows(target_minute + timedelta(seconds=30)))

        self.assertEqual(runner._next_minute, target_minute + timedelta(minutes=1))
        self.assertIsNone(runner._retry_after)
        self.assertEqual(runner._retry_delay_seconds, 30)
        self.assertEqual(
            runner.cog.config_manager.cache["sent_events"]["event"],
            "2026-11-30_event_11:00",
        )
        runner.cog.db.save_sent_event.assert_awaited_once_with(
            event_id="event",
            event_key="2026-11-30_event_11:00",
            channel_id=42,
        )


class ChannelResolverTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_thread_when_not_cached(self):
        from modules_utils.discord.discord_utils import resolve_discord_channel

        thread = object()
        bot = SimpleNamespace(
            get_channel=lambda channel_id: None,
            fetch_channel=AsyncMock(return_value=thread),
        )

        result = await resolve_discord_channel(bot, 42)

        self.assertIs(result, thread)
        bot.fetch_channel.assert_awaited_once_with(42)


class MediaRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_embed_image_download_uses_three_attempts(self):
        from modules_utils.discord import discord_utils

        download = AsyncMock(return_value=(b"image", 200, None))
        with patch.object(discord_utils, "download_media_bytes", new=download):
            data, status, error = await discord_utils._fetch_image_bytes(
                "https://example.com/image.png"
            )

        self.assertEqual((data, status, error), (b"image", 200, None))
        download.assert_awaited_once_with("https://example.com/image.png", attempts=3)


class DiscordLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_warning_is_sent_to_discord_without_error_alert(self):
        from log_system import logger_helper
        from log_system.discord_logger import DiscordLogger
        from settings.config import Config

        with (
            patch.object(Config, "DISABLE_BOT", False),
            patch.object(Config, "DISCORD_LOG_WARNINGS", True),
            patch.object(DiscordLogger, "is_available", return_value=True),
            patch.object(DiscordLogger, "send_warning_alert", new=AsyncMock(return_value=True)) as warning,
            patch.object(DiscordLogger, "send_restore_alert", new=AsyncMock()) as error,
        ):
            await logger_helper.send_log_to_discord("warning", "warning text")

        warning.assert_awaited_once_with("warning text")
        error.assert_not_awaited()

    async def test_warning_delivery_can_be_disabled(self):
        from log_system import logger_helper
        from log_system.discord_logger import DiscordLogger
        from settings.config import Config

        with (
            patch.object(Config, "DISABLE_BOT", False),
            patch.object(Config, "DISCORD_LOG_WARNINGS", False),
            patch.object(DiscordLogger, "is_available", return_value=True),
            patch.object(DiscordLogger, "send_warning_alert", new=AsyncMock()) as warning,
        ):
            await logger_helper.send_log_to_discord("warning", "warning text")

        warning.assert_not_awaited()

    async def test_warning_alert_uses_log_channel_without_mention(self):
        from log_system.discord_logger import DiscordLogger
        from settings.config import Config

        with (
            patch.object(Config, "DISABLE_BOT", False),
            patch.object(Config, "DISCORD_BOT_TOKEN", "token"),
            patch.object(Config, "GLOBAL_LOG_CHANNEL_ID", 111),
            patch.object(Config, "ERROR_LOG_CHANNEL_ID", 222),
            patch.object(Config, "ALERT_ROLE_ID", 333),
            patch.object(DiscordLogger, "is_available", return_value=True),
            patch.object(DiscordLogger, "send_to_channel", new=AsyncMock(return_value=True)) as send,
        ):
            result = await DiscordLogger.send_warning_alert("warning text")

        self.assertTrue(result)
        self.assertEqual(send.await_args.kwargs["channel_id"], "222")
        self.assertIn("warning text", send.await_args.kwargs["content"])
        self.assertNotIn("<@&333>", send.await_args.kwargs["content"])


class CommandSyncScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_guild_mode_clears_global_commands_before_guild_sync(self):
        from startup.bot import MythicShadowBot
        from settings.config import Config

        class FakeCommand:
            name = "ping"

            def to_dict(self):
                return {"name": self.name, "description": "Ping", "type": 1}

        class FakeTree:
            def __init__(self):
                self.global_commands = [FakeCommand()]
                self.guild_commands = []
                self.sync_calls = []

            def copy_global_to(self, *, guild):
                self.guild_commands = list(self.global_commands)

            def clear_commands(self, *, guild=None):
                if guild is None:
                    self.global_commands = []
                else:
                    self.guild_commands = []

            def get_commands(self, *, guild=None):
                return self.guild_commands if guild is not None else self.global_commands

            async def fetch_commands(self, *, guild=None):
                return []

            async def sync(self, *, guild=None):
                self.sync_calls.append(guild)
                commands = self.guild_commands if guild is not None else self.global_commands
                return list(commands)

        tree = FakeTree()
        app = object.__new__(MythicShadowBot)
        app.discord_client = SimpleNamespace(tree=tree)
        log = AsyncMock()

        with (
            patch.object(Config, "SERVER_ID", "123"),
            patch("startup.bot.send_to_any_log", new=log),
        ):
            await app._sync_commands_if_needed()

        self.assertEqual(tree.global_commands, [])
        self.assertEqual([command.name for command in tree.guild_commands], ["ping"])
        self.assertEqual(len(tree.sync_calls), 2)
        self.assertIsNone(tree.sync_calls[0])
        self.assertEqual(tree.sync_calls[1].id, 123)
        self.assertEqual(log.await_args_list[-1].args[0], "success")
        self.assertEqual(log.await_args_list[-1].kwargs["targets"], ["console", "file"])

    async def test_global_mode_keeps_global_commands(self):
        from startup.bot import MythicShadowBot
        from settings.config import Config

        class FakeCommand:
            name = "ping"

            def to_dict(self):
                return {"name": self.name, "description": "Ping", "type": 1}

        class FakeTree:
            def __init__(self):
                self.global_commands = [FakeCommand()]
                self.sync_calls = []

            def get_commands(self, *, guild=None):
                return self.global_commands

            async def fetch_commands(self, *, guild=None):
                return []

            async def sync(self, *, guild=None):
                self.sync_calls.append(guild)
                return list(self.global_commands)

        tree = FakeTree()
        app = object.__new__(MythicShadowBot)
        app.discord_client = SimpleNamespace(tree=tree)
        log = AsyncMock()

        with (
            patch.object(Config, "SERVER_ID", None),
            patch("startup.bot.send_to_any_log", new=log),
        ):
            await app._sync_commands_if_needed()

        self.assertEqual([command.name for command in tree.global_commands], ["ping"])
        self.assertEqual(tree.sync_calls, [None])
        self.assertEqual(log.await_args_list[-1].args[0], "success")
        self.assertEqual(log.await_args_list[-1].kwargs["targets"], ["console", "file"])

    async def test_failed_sync_is_logged_as_error(self):
        from startup.bot import MythicShadowBot
        from settings.config import Config

        class FakeTree:
            def get_commands(self, *, guild=None):
                return []

            async def fetch_commands(self, *, guild=None):
                raise RuntimeError("check failed")

            async def sync(self, *, guild=None):
                raise RuntimeError("sync failed")

        tree = FakeTree()
        app = object.__new__(MythicShadowBot)
        app.discord_client = SimpleNamespace(tree=tree)
        log = AsyncMock()

        with (
            patch.object(Config, "SERVER_ID", None),
            patch("startup.bot.send_to_any_log", new=log),
            self.assertRaisesRegex(RuntimeError, "sync failed"),
        ):
            await app._sync_commands_if_needed()

        self.assertEqual(log.await_args_list[-1].args[0], "error")
        self.assertEqual(log.await_args_list[-1].kwargs["targets"], ["console", "file"])


class TwitchEventSubLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_keys_notice_is_info_and_logged_once(self):
        from constants.emojis import LogEmojis
        from constants.strings import BotStrings
        from modules.integrations.streams.twitch_live import eventsub_websocket

        client = object.__new__(eventsub_websocket.TwitchEventSubWS)
        client.client_id = ""
        client.client_secret = ""
        client.is_running = False
        log = AsyncMock()
        with (
            patch.object(eventsub_websocket.Config, "TWITCH_KEYS_MISSING_NOTICED", False),
            patch.object(eventsub_websocket, "send_to_any_log", log),
        ):
            await client.start()
            await client.start()

            notice_calls = [
                entry for entry in log.await_args_list
                if entry.args[1] == str(BotStrings.LOG_TWITCH_MISSING_KEYS_NOTICE)
            ]
            self.assertEqual(len(notice_calls), 1)
            self.assertEqual(notice_calls[0].args[0], "info")
            self.assertEqual(notice_calls[0].kwargs["emoji"], LogEmojis.INFO)

            client.client_id = "unit-id"
            client.client_secret = "unit-secret"
            client.is_running = True
            await client.start()
            self.assertFalse(eventsub_websocket.Config.TWITCH_KEYS_MISSING_NOTICED)
            self.assertEqual(len(log.await_args_list), 1)

    async def test_subscribe_all_reports_success_only_when_every_channel_is_subscribed(self):
        from constants.emojis import LogEmojis
        from modules.integrations.streams.twitch_live import eventsub_websocket

        for results, expected_level in (
            ([(True, True)], "success"),
            ([(True, False)], "warning"),
            ([(False, True)], "warning"),
        ):
            with self.subTest(results=results):
                client = object.__new__(eventsub_websocket.TwitchEventSubWS)
                client.manager = SimpleNamespace(monitors={"alpha": object()})
                client._user_id_map = {}
                log = AsyncMock()
                with (
                    patch.object(client, "_resolve_user_ids", AsyncMock(return_value={"alpha": "1"})),
                    patch.object(client, "_subscribe_to_channel", AsyncMock(side_effect=results[0])),
                    patch.object(eventsub_websocket, "send_to_any_log", log),
                ):
                    await client._subscribe_all()

                self.assertEqual(log.await_args_list[-1].args[0], expected_level)
                self.assertEqual(
                    log.await_args_list[-1].kwargs["emoji"],
                    LogEmojis.SUCCESS if expected_level == "success" else LogEmojis.WARNING,
                )

    async def test_new_monitor_success_requires_both_subscriptions(self):
        from constants.emojis import LogEmojis
        from modules.integrations.streams.twitch_live import eventsub_websocket

        for results, expected_success in (
            ([(True, True)], True),
            ([(True, False)], False),
            ([(False, True)], False),
        ):
            with self.subTest(results=results):
                client = object.__new__(eventsub_websocket.TwitchEventSubWS)
                client.is_running = True
                client._session_id = "session"
                client._user_id_map = {"alpha": "1"}
                log = AsyncMock()
                with (
                    patch.object(client, "_subscribe_to_channel", AsyncMock(side_effect=results[0])),
                    patch.object(eventsub_websocket, "send_to_any_log", log),
                ):
                    await client.subscribe_new_monitor("alpha")

                success_calls = [entry for entry in log.await_args_list if entry.args[0] == "success"]
                self.assertEqual(bool(success_calls), expected_success)
                if expected_success:
                    self.assertEqual(success_calls[0].kwargs["emoji"], LogEmojis.SUCCESS)


class AutostartScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_module(filename, module_name):
            script_path = ROOT / "scripts" / filename
            spec = importlib.util.spec_from_file_location(module_name, script_path)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Cannot load {script_path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        cls.setup = load_module("setup_autostart.py", "setup_autostart_test")
        cls.remove = load_module("remove_autostart.py", "remove_autostart_test")
        cls.launcher = load_module("autostart_bot.py", "autostart_bot_test")
        cls.common_paths = importlib.import_module("common_paths")

    def test_shortcut_path_uses_windows_startup_folder(self):
        with tempfile.TemporaryDirectory(prefix="autostart_path_") as tmpdir:
            with patch.dict(os.environ, {"APPDATA": tmpdir}):
                shortcut_path = Path(self.setup.get_autostart_shortcut_path())

        expected = (
            Path(tmpdir)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
            / "Mythic Shadow Bot.lnk"
        )
        self.assertEqual(shortcut_path, expected)

    def test_shortcut_icon_prefers_logo_then_first_ico_then_python(self):
        with tempfile.TemporaryDirectory(prefix="shortcut_icon_") as tmpdir:
            root = Path(tmpdir)
            logo = root / "Logo.ico"
            fallback = root / "Fallback.ico"
            logo.touch()
            fallback.touch()

            with patch.object(self.common_paths, "ROOT", str(root)):
                self.assertEqual(self.common_paths.get_shortcut_icon(), str(logo))
                logo.unlink()
                self.assertEqual(self.common_paths.get_shortcut_icon(), str(fallback))
                fallback.unlink()
                self.assertEqual(self.common_paths.get_shortcut_icon(), sys.executable)

    def test_setup_creates_startup_shortcut_without_scheduled_task(self):
        with tempfile.TemporaryDirectory(prefix="autostart_setup_") as tmpdir:
            shortcut_path = Path(tmpdir) / "Mythic Shadow Bot.lnk"
            commands = []

            def fake_run_ps(command):
                commands.append(command)
                shortcut_path.touch()
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout="", stderr=""
                )

            icon = Path(tmpdir) / "bot.ico"
            icon.touch()

            with (
                patch.object(
                    self.setup,
                    "get_autostart_shortcut_path",
                    return_value=str(shortcut_path),
                ),
                patch.object(self.setup, "get_shortcut_icon", return_value=str(icon)),
                patch.object(self.setup, "run_ps", side_effect=fake_run_ps),
                patch.object(self.setup.subprocess, "run") as direct_run,
                patch("builtins.print"),
            ):
                result = self.setup.main()

            self.assertEqual(result, 0)
            self.assertTrue(shortcut_path.is_file())
            direct_run.assert_not_called()
            self.assertEqual(len(commands), 1)
            self.assertIn(
                f"$sc.TargetPath = '{self.setup.ps_quote(self.setup.TARGET)}';",
                commands[0],
            )
            self.assertIn(
                "$sc.Arguments = "
                f"'{self.setup.ps_quote(self.setup.TARGET_ARGS)}';",
                commands[0],
            )
            self.assertIn(
                "$sc.WorkingDirectory = "
                f"'{self.setup.ps_quote(str(ROOT))}';",
                commands[0],
            )
            self.assertIn(
                "$sc.IconLocation = "
                f"'{self.setup.ps_quote(str(icon))},0';",
                commands[0],
            )

    def test_launcher_waits_five_minutes_before_supervisor(self):
        with (
            patch.object(self.launcher.time, "sleep") as sleep,
            patch.object(self.launcher.os.path, "exists", return_value=False),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    args=[], returncode=0, stdout="", stderr=""
                ),
            ) as run,
            patch("builtins.print"),
        ):
            result = self.launcher.main()

        self.assertEqual(result, 0)
        sleep.assert_called_once_with(300)
        run.assert_called_once_with(
            [sys.executable, self.launcher.WATCHDOG_SCRIPT],
            cwd=self.launcher.ROOT,
        )

    def test_remove_deletes_startup_shortcut(self):
        with tempfile.TemporaryDirectory(prefix="autostart_remove_") as tmpdir:
            shortcut_path = Path(tmpdir) / "Mythic Shadow Bot.lnk"
            shortcut_path.touch()
            with (
                patch.object(
                    self.remove,
                    "get_autostart_shortcut_path",
                    return_value=str(shortcut_path),
                ),
                patch("builtins.print"),
            ):
                result = self.remove.main()

            self.assertEqual(result, 0)
            self.assertFalse(shortcut_path.exists())


class YouTubeChunkStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_chunk_marks_missing_video_as_none(self):
        from modules.integrations.streams.youtube.api_client import YouTubeApiClient

        client = YouTubeApiClient("test-key")
        response = {
            "items": [
                {
                    "id": "present",
                    "snippet": {
                        "liveBroadcastContent": "live",
                        "title": "Live now",
                    },
                }
            ]
        }
        with patch(
            "modules.integrations.streams.youtube.api_client.HttpClient.get",
            new=AsyncMock(return_value=response),
        ):
            statuses = await client.fetch_videos_details(
                ["missing", "present"], "Author"
            )

        self.assertEqual(statuses["missing"]["status"], "none")
        self.assertEqual(statuses["present"]["status"], "live")

    async def test_failed_chunk_does_not_end_an_active_stream(self):
        from modules.integrations.streams.youtube.api_client import YouTubeApiClient
        from modules.integrations.streams.youtube.resolver import YouTubeStreamResolver

        raw_videos = [
            {
                "video_id": f"video-{index}",
                "title": f"Video {index}",
                "author": "Author",
                "description": "",
                "image": "",
            }
            for index in range(51)
        ]
        client = YouTubeApiClient("test-key")
        with (
            patch.object(
                client,
                "fetch_uploads_playlist_items",
                new=AsyncMock(return_value=raw_videos),
            ),
            patch(
                "modules.integrations.streams.youtube.api_client.HttpClient.get",
                new=AsyncMock(
                    side_effect=[
                        RuntimeError("first chunk failed"),
                        {"items": []},
                    ]
                ),
            ),
            patch(
                "modules.integrations.streams.youtube.api_client.asyncio.sleep",
                new=AsyncMock(),
            ),
        ):
            resolved = await YouTubeStreamResolver(client).resolve_items(
                channel_id="UC-test",
                default_author="Author",
                all_active_ids=["video-0", "ended"],
                active_memory_streams={
                    "video-0": {"title": "Previously known live title"}
                },
            )

        by_id = {item["video_id"]: item for item in resolved}
        self.assertTrue(by_id["video-0"]["is_live"])
        self.assertFalse(by_id["ended"]["is_live"])


class StreamMonitorConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_force_end_false_checks_are_serialized(self):
        from modules_utils.streams.base_stream_monitor import BaseStreamMonitor

        class DummyMonitor(BaseStreamMonitor):
            async def fetch_current_streams(self):
                return []

        monitor = object.__new__(DummyMonitor)
        monitor._status_check_lock = asyncio.Lock()
        started = asyncio.Event()
        release = asyncio.Event()
        second_attempted = asyncio.Event()
        active = 0
        max_active = 0

        async def run_check(force_end=False):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            started.set()
            await release.wait()
            active -= 1

        inner_check = AsyncMock(side_effect=run_check)
        monitor._check_status = inner_check

        async def run_second():
            second_attempted.set()
            await monitor.check_status(force_end=False)

        first = asyncio.create_task(monitor.check_status(force_end=False))
        second = asyncio.create_task(run_second())
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await second_attempted.wait()
            await asyncio.sleep(0)
            self.assertEqual(inner_check.await_count, 1)
        finally:
            release.set()
            await asyncio.gather(first, second)

        self.assertEqual(max_active, 1)
        self.assertEqual(
            inner_check.await_args_list,
            [call(force_end=False), call(force_end=False)],
        )


class StreamEndNotificationTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _make_monitor(config, db=None):
        from modules_utils.streams.base_stream_monitor import BaseStreamMonitor

        class DummyMonitor(BaseStreamMonitor):
            async def fetch_current_streams(self):
                return []

        monitor = object.__new__(DummyMonitor)
        monitor.platform_name = "Test"
        monitor.platform_id = "test-platform"
        monitor.config = {"name": "Test streamer", "platform_id": "test-platform", **config}
        monitor.db_helper = db
        monitor.send_channel_notification = True
        monitor.discord_channel_id = 42
        monitor.active_streams_data = {
            "stream-1": {
                "stream_id": "stream-1",
                "title": "Test stream",
                "message_id": "100",
                "channel_id": "99",
                "start_timestamp": 1,
            }
        }
        monitor._live_role_tokens = {}
        monitor._pending_event_ids = set()
        monitor._missed_checks = {"stream-1": 2}
        monitor.discord_bot = SimpleNamespace(
            bot=SimpleNamespace(get_channel=MagicMock(return_value=SimpleNamespace(name="destination"))),
            edit_message_async=AsyncMock(return_value=True),
        )
        monitor._send_notification = AsyncMock(return_value=True)
        monitor._persist_runtime_state = AsyncMock()
        if db is None:
            monitor.get_stream_details_from_db = AsyncMock(return_value=None)
            monitor.mark_stream_finished_in_db = AsyncMock()
        return monitor

    @staticmethod
    async def _run_ended(config, *, edit_result=True, send_result=True, db=None):
        from modules_utils.discord.live_role_helper import LiveRoleHelper
        from modules_utils.streams import base_stream_monitor
        from modules_utils.streams.stream_notification_helper import StreamNotificationHelper

        monitor = StreamEndNotificationTests._make_monitor(config, db=db)
        monitor.discord_bot.edit_message_async.return_value = edit_result
        monitor._send_notification.return_value = send_result
        builder = AsyncMock(return_value={"content": "stream ended"})
        with (
            patch.object(StreamNotificationHelper, "build_stream_end_notification", builder),
            patch.object(LiveRoleHelper, "manage_role", AsyncMock(return_value=None)),
            patch.object(base_stream_monitor, "send_to_any_log", AsyncMock()),
        ):
            result = await monitor._handle_ended_stream("stream-1")
        monitor._end_builder = builder
        return result, monitor

    def test_notify_stream_end_is_master_switch_and_mode_selects_delivery(self):
        from modules_utils.streams.base_stream_monitor import resolve_stream_end_mode

        cases = (
            ({"notify_stream_end": False, "stream_end_mode": "send_new"}, "none"),
            ({"notify_stream_end": False, "stream_end_mode": "edit_start"}, "none"),
            ({"notify_stream_end": True, "stream_end_mode": "send_new"}, "send_new"),
            ({"notify_stream_end": True, "stream_end_mode": "edit_start"}, "edit_start"),
            ({"notify_stream_end": True, "stream_end_mode": "none"}, "none"),
            ({"stream_end_mode": "none"}, "none"),
            ({"notify_stream_end": True, "stream_end_mode": " SEND_NEW "}, "send_new"),
            ({}, "edit_start"),
            ({"stream_end_mode": "invalid"}, "edit_start"),
        )
        for config, expected in cases:
            with self.subTest(config=config):
                self.assertEqual(resolve_stream_end_mode(config), expected)

    async def test_disabled_end_notification_finishes_without_building_or_sending(self):
        result, monitor = await self._run_ended(
            {"notify_stream_end": False, "stream_end_mode": "send_new"}
        )

        self.assertTrue(result)
        monitor._end_builder.assert_not_awaited()
        monitor.discord_bot.edit_message_async.assert_not_awaited()
        monitor._send_notification.assert_not_awaited()
        monitor.mark_stream_finished_in_db.assert_awaited_once_with("stream-1")
        self.assertNotIn("stream-1", monitor.active_streams_data)
        self.assertNotIn("stream-1", monitor._missed_checks)

    async def test_send_new_mode_sends_to_saved_destination_without_editing(self):
        result, monitor = await self._run_ended(
            {"notify_stream_end": True, "stream_end_mode": "send_new"}
        )

        self.assertTrue(result)
        monitor._end_builder.assert_awaited_once()
        monitor.discord_bot.edit_message_async.assert_not_awaited()
        monitor._send_notification.assert_awaited_once()
        send_config = monitor._send_notification.await_args.kwargs["config"]
        self.assertEqual(send_config["discord_channel_id"], "99")
        self.assertIsNone(send_config["thread_id"])
        monitor.mark_stream_finished_in_db.assert_awaited_once_with("stream-1")

    async def test_edit_mode_updates_saved_message_without_sending_new_one(self):
        result, monitor = await self._run_ended(
            {"notify_stream_end": True, "stream_end_mode": "edit_start"}
        )

        self.assertTrue(result)
        monitor.discord_bot.edit_message_async.assert_awaited_once()
        edit_args = monitor.discord_bot.edit_message_async.await_args.kwargs
        self.assertEqual(edit_args["channel_id"], 99)
        self.assertEqual(edit_args["message_id"], 100)
        self.assertIsNone(edit_args["config"]["thread_id"])
        monitor._send_notification.assert_not_awaited()
        monitor.mark_stream_finished_in_db.assert_awaited_once_with("stream-1")

    async def test_failed_end_delivery_keeps_stream_active_for_retry(self):
        result, monitor = await self._run_ended(
            {"notify_stream_end": True, "stream_end_mode": "send_new"},
            send_result=False,
        )

        self.assertFalse(result)
        monitor.mark_stream_finished_in_db.assert_not_awaited()
        self.assertIn("stream-1", monitor.active_streams_data)
        self.assertEqual(monitor._missed_checks["stream-1"], 2)

    async def test_failed_edit_can_fall_back_to_new_end_message(self):
        result, monitor = await self._run_ended(
            {"notify_stream_end": True, "stream_end_mode": "edit_start"},
            edit_result=False,
            send_result=True,
        )

        self.assertTrue(result)
        monitor.discord_bot.edit_message_async.assert_awaited_once()
        monitor._send_notification.assert_awaited_once()
        monitor.mark_stream_finished_in_db.assert_awaited_once_with("stream-1")

    async def test_disabled_mode_persists_finished_state_in_database(self):
        from modules_utils.streams.generic_stream_database import GenericStreamDatabase

        with tempfile.TemporaryDirectory(prefix="stream_end_mode_") as tmpdir:
            db = GenericStreamDatabase(str(Path(tmpdir) / "streams.sqlite3"), "test_streams")
            try:
                await db.init_db()
                await db.save_stream(
                    "stream-1", "test-platform", message_id="100", channel_id="99", start_time=1
                )
                result, monitor = await self._run_ended(
                    {"notify_stream_end": False}, db=db
                )
                details = await db.get_stream_details("stream-1")
                active_ids = await db.get_active_stream_ids("test-platform")
            finally:
                await db._close_db()

        self.assertTrue(result)
        self.assertEqual(details["is_finished"], 1)
        self.assertEqual(active_ids, [])
        self.assertNotIn("stream-1", monitor.active_streams_data)

    async def test_notification_builder_does_not_override_delivery_policy(self):
        from modules_utils.streams.stream_notification_helper import StreamNotificationHelper

        notification = await StreamNotificationHelper.build_stream_end_notification(
            {"stream_id": "stream-1", "title": "Test stream"},
            {
                "notify_stream_end": False,
                "use_embed": False,
                "use_mention": False,
                "end_template": "Ended: {title}",
            },
        )

        self.assertIsNotNone(notification)
        self.assertEqual(notification["content"], "Ended: Test stream")

    def test_config_schema_warns_about_true_with_none_mode(self):
        from constants.strings import BotStrings
        from modules_utils.streams.base_monitor_manager import BaseMonitorManager

        errors = BaseMonitorManager._validate_config_schema(
            {"platform_id": "test", "notify_stream_end": True, "stream_end_mode": "none"},
            "test.json",
        )
        self.assertIn(str(BotStrings.STREAM_END_MODE_CONFLICT), errors)

    def test_config_schema_rejects_unknown_stream_end_mode(self):
        from constants.strings import BotStrings
        from modules_utils.streams.base_monitor_manager import BaseMonitorManager

        errors = BaseMonitorManager._validate_config_schema(
            {"platform_id": "test", "notify_stream_end": True, "stream_end_mode": "unknown"},
            "test.json",
        )
        self.assertIn(str(BotStrings.STREAM_END_MODE_INVALID), errors)


class StreamVideoInitializationTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_baseline_survives_cleanup_and_new_video_is_delivered(self):
        from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
        from modules_utils.streams.generic_stream_database import GenericStreamDatabase

        class DummyMonitor(BaseStreamMonitor):
            async def fetch_current_streams(self):
                return []

        with tempfile.TemporaryDirectory(prefix="stream_baseline_") as tmpdir:
            db = GenericStreamDatabase(
                str(Path(tmpdir) / "streams.sqlite3"), "test_streams"
            )
            try:
                await db.init_db()
                monitor = object.__new__(DummyMonitor)
                monitor.platform_name = "Test"
                monitor.platform_id = "test-platform"
                monitor.config = {"name": "Test"}
                monitor.db_helper = db
                monitor.send_channel_notification = True
                monitor.discord_channel_id = 42
                monitor.fetch_current_videos = AsyncMock(return_value=[])
                monitor._send_notification = AsyncMock(return_value=True)

                with (
                    patch(
                        "modules_utils.streams.base_stream_monitor.send_to_any_log",
                        new=AsyncMock(),
                    ),
                    patch(
                        "modules_utils.core.text_filter.TextFilter.should_skip",
                        return_value=False,
                    ),
                    patch(
                        "modules_utils.streams.stream_notification_helper."
                        "StreamNotificationHelper.build_stream_start_notification",
                        return_value={"content": "new video"},
                    ),
                    patch(
                        "modules_utils.system.stats_manager.stats_manager.log_video"
                    ),
                ):
                    await monitor._check_videos()
                    self.assertTrue(
                        await db.is_platform_initialized("test-platform")
                    )
                    self.assertEqual(
                        await db.get_all_processed_ids("test-platform"), []
                    )

                    await db.cleanup(days=1)
                    monitor.fetch_current_videos.return_value = [
                        {
                            "video_id": "new-video",
                            "title": "New video",
                            "description": "",
                        }
                    ]
                    await monitor._check_videos()

                monitor._send_notification.assert_awaited_once()
                self.assertEqual(
                    await db.get_all_processed_ids("test-platform"), ["new-video"]
                )
            finally:
                await db._close_db()


class VkWallDeliveryStateTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _make_monitor():
        from modules.integrations.vk_wall.monitor import GroupMonitor

        monitor = GroupMonitor(
            "VK Wall",
            {
                "platform_id": "vk-test",
                "id": -1,
                "name": "Test group",
                "check_interval": 1,
                "skip_old_posts": False,
            },
            SimpleNamespace(bot=SimpleNamespace()),
        )
        monitor.processor = MagicMock()
        monitor.processor.passes_all_filters.return_value = True
        monitor.send_post_to_discord = AsyncMock(return_value=True)
        monitor._last_new_post_time = 0.0
        return monitor

    async def test_marker_failure_retries_record_without_resending_post(self):
        from modules.integrations.vk_wall import monitor as monitor_module

        monitor = self._make_monitor()
        post = {"id": 7, "text": "Delivered", "attachments": [{"type": "photo"}]}
        with (
            patch.object(
                monitor_module,
                "save_post_as_processed",
                new=AsyncMock(
                    side_effect=[
                        RuntimeError("database unavailable"),
                        RuntimeError("database still unavailable"),
                        True,
                    ]
                ),
            ) as save_marker,
            patch.object(
                monitor_module,
                "is_post_processed",
                new=AsyncMock(return_value=False),
            ) as is_processed,
            patch.object(monitor_module, "send_to_any_log", new=AsyncMock()),
            patch(
                "modules_utils.system.stats_manager.stats_manager.log_post"
            ) as log_post,
            patch(
                "modules_utils.system.stats_manager.stats_manager.log_processing_time"
            ),
        ):
            await monitor.process_post(post)
            self.assertIn((7, "-1"), monitor._pending_processed_posts)

            await monitor.process_post(post)
            monitor.send_post_to_discord.assert_awaited_once()
            self.assertIn((7, "-1"), monitor._pending_processed_posts)

            await monitor.retry_pending_processed_posts()

        self.assertEqual(save_marker.await_count, 3)
        expected_call = call(
            7,
            "-1",
            text="Delivered",
            attachments=[{"type": "photo"}],
            group_name="Test group",
        )
        self.assertEqual(save_marker.await_args_list, [expected_call] * 3)
        is_processed.assert_awaited_once_with(7, "-1")
        monitor.send_post_to_discord.assert_awaited_once()
        self.assertNotIn((7, "-1"), monitor._pending_processed_posts)
        self.assertEqual(monitor.processed_count, 1)
        log_post.assert_called_once_with("vk_wall")

    async def test_database_marker_error_is_propagated_to_caller(self):
        from modules.integrations.vk_wall import database_wall

        connection = MagicMock()
        connection.execute = AsyncMock(side_effect=RuntimeError("disk failure"))
        with (
            patch.object(
                database_wall, "_get_conn", new=AsyncMock(return_value=connection)
            ),
            patch.object(
                database_wall, "_reset_conn_unsafe", new=AsyncMock()
            ) as reset_connection,
            patch.object(database_wall, "send_to_any_log", new=AsyncMock()),
            self.assertRaisesRegex(RuntimeError, "disk failure"),
        ):
            await database_wall.mark_post_as_processed(7, "-1", text="Delivered")

        connection.execute.assert_awaited_once()
        reset_connection.assert_awaited_once()

    async def test_first_run_resets_only_after_successful_wall_request(self):
        from modules.integrations.vk_wall import monitor as monitor_module
        from modules.integrations.vk_wall import polling_runners
        from settings.config import Config

        monitor = self._make_monitor()
        monitor.is_running = True
        monitor.is_first_run = True
        monitor.get_vk_posts_async = AsyncMock()

        async def stop_after_interval(delay):
            monitor.is_running = False

        async def run_once(request_succeeded):
            monitor.is_running = True

            async def get_posts(count):
                monitor.last_request_success = request_succeeded
                return []

            monitor.get_vk_posts_async.side_effect = get_posts
            await polling_runners.run_standard_polling(monitor)

        with (
            patch.object(monitor_module, "send_to_any_log", new=AsyncMock()),
            patch.object(polling_runners, "send_to_any_log", new=AsyncMock()),
            patch.object(
                monitor_module,
                "get_silence_watchdog",
                return_value=SimpleNamespace(mark_activity=MagicMock()),
            ),
            patch(
                "modules_utils.system.task_scheduler.scheduler.get_check_lock",
                side_effect=lambda: asyncio.Lock(),
            ),
            patch.object(
                polling_runners.asyncio,
                "sleep",
                new=AsyncMock(side_effect=stop_after_interval),
            ),
            patch.object(Config, "VK_CIRCUIT_BREAKER_ENABLED", False),
            patch.object(Config, "VK_ADAPTIVE_POLLING_ENABLED", False),
            patch.object(Config, "VK_TOKEN", None),
            patch.object(Config, "VK_SERVICE_TOKEN", None),
        ):
            await run_once(False)
            self.assertTrue(monitor.is_first_run)

            await run_once(True)

        self.assertFalse(monitor.is_first_run)
        self.assertEqual(
            monitor.get_vk_posts_async.await_args_list,
            [call(5), call(5)],
        )


class AutoPublishDeliveryStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_failure_keeps_pending_record_without_republishing(self):
        from modules.discord_features.management.auto_publish import publisher

        message = SimpleNamespace(
            id=100,
            guild=object(),
            channel=SimpleNamespace(id=10, name="news"),
            author=SimpleNamespace(id=20),
            webhook_id=None,
            flags=SimpleNamespace(crossposted=False),
            publish=AsyncMock(),
            add_reaction=AsyncMock(),
            clean_content="Published once",
        )
        db = SimpleNamespace(
            has_published_message=AsyncMock(return_value=False),
            record_published_message=AsyncMock(
                side_effect=[RuntimeError("database unavailable"), True]
            ),
        )
        message_publisher = publisher.MessagePublisher(
            SimpleNamespace(user=None), db=db
        )
        cache = {"total_published_count": 0, "channel_stats": {}}
        save_cache = AsyncMock(return_value=True)

        with (
            patch.object(
                publisher,
                "is_message_already_published",
                new=AsyncMock(return_value=False),
            ),
            patch.object(
                publisher, "mark_message_as_published", new=AsyncMock()
            ),
            patch.object(publisher, "send_to_any_log", new=AsyncMock()),
            patch.object(publisher, "log_suppressed_exception", new=MagicMock()),
            patch.object(
                publisher,
                "safe_create_task",
                side_effect=lambda coroutine: coroutine.close(),
            ) as create_task,
        ):
            await message_publisher.publish_message_safely(
                message, {}, cache, save_cache
            )
            self.assertIn(message.id, message_publisher._pending_records)
            self.assertEqual(cache["total_published_count"], 0)

            await message_publisher.publish_message_safely(
                message, {}, cache, save_cache
            )

        message.publish.assert_awaited_once()
        self.assertEqual(db.record_published_message.await_count, 2)
        self.assertNotIn(message.id, message_publisher._pending_records)
        self.assertEqual(cache["total_published_count"], 1)
        self.assertEqual(cache["channel_stats"], {"10": 1})
        save_cache.assert_awaited_once()
        create_task.assert_called_once()

    async def test_should_publish_is_rechecked_after_delay(self):
        from modules.discord_features.management.auto_publish import cog as cog_module

        cog = object.__new__(cog_module.AutoPublishModule)
        cog.is_running = True
        cog.module_config = {"delay_seconds": 3}
        events = []
        should_calls = 0

        async def should_publish(message, module_config):
            nonlocal should_calls
            should_calls += 1
            events.append("should_publish")
            return should_calls == 1

        async def delayed(delay):
            events.append(("sleep", delay))

        cog.publisher = SimpleNamespace(
            reserve_message=AsyncMock(return_value=True),
            release_message=AsyncMock(),
            should_publish=AsyncMock(side_effect=should_publish),
        )
        cog._publish_message_safely = AsyncMock()
        message = SimpleNamespace(id=100)

        with patch.object(
            cog_module.asyncio, "sleep", new=AsyncMock(side_effect=delayed)
        ):
            await cog.on_message(message)

        self.assertEqual(events, ["should_publish", ("sleep", 3), "should_publish"])
        cog.publisher.should_publish.assert_awaited_with(
            message, cog.module_config
        )
        self.assertEqual(cog.publisher.should_publish.await_count, 2)
        cog._publish_message_safely.assert_not_awaited()
        cog.publisher.release_message.assert_awaited_once_with(message.id)


class LiveRoleGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from modules_utils.discord.live_role_helper import LiveRoleHelper

        LiveRoleHelper._active_streamers.clear()
        LiveRoleHelper._stream_generations.clear()
        LiveRoleHelper._state_lock = None
        LiveRoleHelper._state_lock_loop = None

    def tearDown(self):
        from modules_utils.discord.live_role_helper import LiveRoleHelper

        LiveRoleHelper._active_streamers.clear()
        LiveRoleHelper._stream_generations.clear()
        LiveRoleHelper._state_lock = None
        LiveRoleHelper._state_lock_loop = None

    @staticmethod
    def _make_discord_state():
        role = SimpleNamespace(id=10, name="Live")
        member = SimpleNamespace(
            id=20,
            name="streamer",
            display_name="streamer",
            roles=[],
            add_roles=AsyncMock(),
            remove_roles=AsyncMock(),
        )

        async def add_role(added_role, *, reason):
            member.roles.append(added_role)

        async def remove_role(removed_role, *, reason):
            member.roles.remove(removed_role)

        member.add_roles.side_effect = add_role
        member.remove_roles.side_effect = remove_role
        guild = SimpleNamespace(
            id=1,
            get_member=lambda member_id: member if member_id == 20 else None,
            fetch_member=AsyncMock(return_value=member),
            get_role=lambda role_id: role if role_id == 10 else None,
        )
        bot = SimpleNamespace(
            get_guild=lambda guild_id: guild if guild_id == 1 else None,
            guilds=[guild],
        )
        config = {"server_id": 1, "streamer_id": 20, "live_role_id": 10}
        return bot, config, member, role

    async def test_old_generation_cannot_remove_role_from_new_stream_start(self):
        from modules_utils.discord import live_role_helper

        bot, config, member, role = self._make_discord_state()
        with patch.object(live_role_helper, "send_to_any_log", new=AsyncMock()):
            old_generation = await live_role_helper.LiveRoleHelper.manage_role(
                bot, config, "YouTube", "same-stream", assign=True
            )
            new_generation = await live_role_helper.LiveRoleHelper.manage_role(
                bot, config, "YouTube", "same-stream", assign=True
            )

            self.assertNotEqual(old_generation, new_generation)
            await live_role_helper.LiveRoleHelper.manage_role(
                bot,
                config,
                "YouTube",
                "same-stream",
                assign=False,
                generation=old_generation,
            )

            member.remove_roles.assert_not_awaited()
            self.assertIn(role, member.roles)
            await live_role_helper.LiveRoleHelper.manage_role(
                bot,
                config,
                "YouTube",
                "same-stream",
                assign=False,
                generation=new_generation,
            )

        member.remove_roles.assert_awaited_once()
        self.assertNotIn(role, member.roles)

    async def test_other_active_stream_keeps_live_role(self):
        from modules_utils.discord import live_role_helper

        bot, config, member, role = self._make_discord_state()
        with patch.object(live_role_helper, "send_to_any_log", new=AsyncMock()):
            youtube_generation = await live_role_helper.LiveRoleHelper.manage_role(
                bot, config, "YouTube", "youtube-stream", assign=True
            )
            twitch_generation = await live_role_helper.LiveRoleHelper.manage_role(
                bot, config, "Twitch", "twitch-stream", assign=True
            )
            await live_role_helper.LiveRoleHelper.manage_role(
                bot,
                config,
                "YouTube",
                "youtube-stream",
                assign=False,
                generation=youtube_generation,
            )

            member.remove_roles.assert_not_awaited()
            self.assertIn(role, member.roles)
            await live_role_helper.LiveRoleHelper.manage_role(
                bot,
                config,
                "Twitch",
                "twitch-stream",
                assign=False,
                generation=twitch_generation,
            )

        member.remove_roles.assert_awaited_once()
        self.assertNotIn(role, member.roles)


class VendorDeliveryStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_secret_vendors_retries_only_failed_state_save(self):
        from modules.gaming.secret_vendors import notifier as notifier_module

        config_manager = SimpleNamespace(
            module_config={},
            cache={},
            config_file="unused.json",
            get_ping_role_id=lambda: None,
            get_target_channel_id=lambda: 10,
            get_webhook_url=lambda: "webhook-url",
            save_cache=AsyncMock(return_value=True),
        )
        database = SimpleNamespace(
            save_event_state=AsyncMock(
                side_effect=[RuntimeError("database unavailable"), True]
            )
        )
        embed_builder = SimpleNamespace(
            build_vendors_embed_and_files=MagicMock(
                return_value=(discord.Embed(title="Vendors"), [])
            )
        )
        vendors = notifier_module.VendorsNotifier(
            SimpleNamespace(is_ready=lambda: False),
            config_manager,
            database,
            embed_builder,
        )
        info = {
            "last_event_key": "event-1",
            "status": "OPEN",
            "is_open": True,
            "now_dt_msk": SimpleNamespace(isoformat=lambda: "2026-11-28T12:00:00"),
        }

        async def deliver(bot, **kwargs):
            await kwargs["on_sent"](
                SimpleNamespace(id="message-1"), SimpleNamespace(id=10)
            )
            return True

        with (
            patch.object(
                notifier_module,
                "dispatch_webhook_or_channel",
                new=AsyncMock(side_effect=deliver),
            ) as dispatch,
            patch.object(
                notifier_module, "send_to_any_log", new=AsyncMock()
            ),
            patch.object(
                notifier_module, "log_suppressed_exception", new=MagicMock()
            ),
            patch(
                "modules_utils.discord.discord_utils.get_embed_visual",
                return_value=None,
            ),
        ):
            self.assertTrue(await vendors.post_status_notification(info))
            self.assertIn("event-1", vendors._pending_event_states)

            await vendors.retry_pending_states()

        dispatch.assert_awaited_once()
        self.assertEqual(database.save_event_state.await_count, 2)
        self.assertNotIn("event-1", vendors._pending_event_states)
        self.assertEqual(config_manager.cache["last_triggered_event"], "event-1")
        self.assertEqual(config_manager.cache["last_message_id"], "message-1")
        self.assertEqual(config_manager.save_cache.await_count, 2)

    async def test_div2_week_retries_only_failed_date_save(self):
        from modules.gaming.div2_wendors_week import cog as cog_module

        cog = object.__new__(cog_module.Div2WendorsWeekModule)
        url = "https://example.invalid/vendors"
        current_date = "2026-11-28"
        date_key = f"{url}_{current_date}"
        saved_dates = set()
        save_attempts = 0

        async def add_date(date_key, source_url=None, update_date=None):
            nonlocal save_attempts
            save_attempts += 1
            if save_attempts == 1:
                return False
            saved_dates.add(date_key)
            return True

        cog.config_manager = SimpleNamespace(
            module_config={"name": "Weekly vendors"},
            get_page_url=lambda: url,
        )
        cog.parser = SimpleNamespace(
            get_last_updated_date=AsyncMock(return_value=current_date)
        )
        cog.db = SimpleNamespace(
            has_date=AsyncMock(side_effect=lambda key: key in saved_dates),
            count_dates=AsyncMock(return_value=1),
            add_date=AsyncMock(side_effect=add_date),
        )
        cog.notifier = SimpleNamespace(
            send_notification=AsyncMock(return_value=True)
        )
        cog._pending_dates = {}

        with (
            patch.object(cog_module, "send_to_any_log", new=AsyncMock()),
            patch.object(cog_module, "log_suppressed_exception", new=MagicMock()),
            patch(
                "modules_utils.core.text_filter.TextFilter.should_skip",
                return_value=False,
            ),
            patch("modules_utils.system.stats_manager.stats_manager.log_post"),
        ):
            await cog.check_update()
            self.assertIn(date_key, cog._pending_dates)

            await cog.check_update()

        cog.notifier.send_notification.assert_awaited_once_with(
            current_date, cog.config_manager.module_config
        )
        self.assertEqual(cog.db.add_date.await_count, 2)
        self.assertIn(date_key, saved_dates)
        self.assertNotIn(date_key, cog._pending_dates)


class WebhookDestinationSafetyTests(unittest.IsolatedAsyncioTestCase):
    class FakeWebhook:
        def __init__(self, channel_id):
            self.channel_id = channel_id
            self.send = AsyncMock()
            self.fetch = AsyncMock(return_value=None)

    class FakeForum:
        id = 2

        def __init__(self):
            self.send = AsyncMock()

    class FakeThread:
        id = 42
        parent_id = 2

        def __init__(self, parent):
            self.parent = parent
            self.send = AsyncMock()

    async def test_missing_webhook_channel_id_refuses_send_and_attempts_recreation(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        webhook = self.FakeWebhook(None)
        bot = SimpleNamespace(
            get_channel=lambda channel_id: None,
            fetch_channel=AsyncMock(return_value=None),
        )
        config = {"channel_id": 42, "webhook_id": "webhook-1"}
        with (
            patch.object(WebhookManager, "_webhook_cache", {}),
            patch.object(WebhookManager, "_webhook_urls_by_id", {}),
            patch.object(
                WebhookManager,
                "get_webhook",
                new=AsyncMock(return_value=webhook),
            ),
            patch.object(
                WebhookManager,
                "ensure_config_webhook",
                new=AsyncMock(return_value=None),
            ) as ensure_webhook,
            patch(
                "modules_utils.discord.discord_utils.resolve_discord_channel",
                new=AsyncMock(return_value=None),
            ) as resolve_channel,
            patch(
                "modules_utils.discord.discord_utils.refresh_discord_files",
                side_effect=lambda files: files,
            ),
            patch.object(webhook_manager, "send_to_any_log", new=AsyncMock()),
            patch.object(
                webhook_manager, "log_suppressed_exception", new=MagicMock()
            ),
        ):
            WebhookManager._webhook_cache["webhook-url"] = webhook
            WebhookManager._webhook_urls_by_id["webhook-1"] = "webhook-url"
            result = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="webhook-url",
                config=config,
                content="must not send",
            )

            self.assertEqual(result, (None, "webhook-url"))
            self.assertNotIn("webhook-url", WebhookManager._webhook_cache)
            self.assertNotIn("webhook-1", WebhookManager._webhook_urls_by_id)

        webhook.fetch.assert_awaited_once()
        webhook.send.assert_not_awaited()
        resolve_channel.assert_not_awaited()
        ensure_webhook.assert_awaited_once_with(
            bot,
            config,
            file_path=None,
            recreate=True,
        )

    async def test_unresolved_thread_does_not_fall_back_to_parent_forum(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        forum = self.FakeForum()
        webhook = self.FakeWebhook(forum.id)
        channels = {forum.id: forum}
        bot = SimpleNamespace(
            get_channel=lambda channel_id: channels.get(channel_id),
            fetch_channel=AsyncMock(return_value=None),
        )
        config = {"channel_id": 42, "webhook_id": "webhook-1"}
        with (
            patch.object(webhook_manager.discord, "Thread", self.FakeThread),
            patch.object(WebhookManager, "_webhook_cache", {}),
            patch.object(WebhookManager, "_webhook_urls_by_id", {}),
            patch.object(
                WebhookManager,
                "get_webhook",
                new=AsyncMock(return_value=webhook),
            ),
            patch.object(
                WebhookManager,
                "ensure_config_webhook",
                new=AsyncMock(return_value=None),
            ) as ensure_webhook,
            patch(
                "modules_utils.discord.discord_utils.refresh_discord_files",
                side_effect=lambda files: files,
            ),
            patch.object(webhook_manager, "send_to_any_log", new=AsyncMock()),
            patch.object(
                webhook_manager, "log_suppressed_exception", new=MagicMock()
            ),
        ):
            WebhookManager._webhook_cache["webhook-url"] = webhook
            WebhookManager._webhook_urls_by_id["webhook-1"] = "webhook-url"
            result = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="webhook-url",
                config=config,
                content="must not send",
            )

            self.assertEqual(result, (None, "webhook-url"))
            self.assertNotIn("webhook-url", WebhookManager._webhook_cache)

        bot.fetch_channel.assert_awaited_once_with(42)
        webhook.send.assert_not_awaited()
        forum.send.assert_not_awaited()
        ensure_webhook.assert_not_awaited()

    async def test_unverified_thread_never_sends_to_destination_or_parent(self):
        from modules_utils.discord import webhook_manager
        from modules_utils.discord.webhook_manager import WebhookManager

        forum = self.FakeForum()
        thread = self.FakeThread(forum)
        webhook = self.FakeWebhook(forum.id)
        channels = {forum.id: forum, thread.id: thread}
        bot = SimpleNamespace(
            get_channel=lambda channel_id: channels.get(channel_id),
            fetch_channel=AsyncMock(return_value=None),
        )
        config = {
            "channel_id": thread.id,
            "thread_id": 999,
            "webhook_id": "webhook-1",
        }
        with (
            patch.object(webhook_manager.discord, "Thread", self.FakeThread),
            patch.object(
                WebhookManager,
                "get_webhook",
                new=AsyncMock(return_value=webhook),
            ),
            patch.object(
                WebhookManager,
                "ensure_config_webhook",
                new=AsyncMock(return_value=None),
            ) as ensure_webhook,
            patch(
                "modules_utils.discord.discord_utils.refresh_discord_files",
                side_effect=lambda files: files,
            ),
            patch.object(webhook_manager, "send_to_any_log", new=AsyncMock()),
            patch.object(
                webhook_manager, "log_suppressed_exception", new=MagicMock()
            ),
        ):
            result = await WebhookManager.send_webhook_safely(
                bot=bot,
                webhook_url="webhook-url",
                config=config,
                content="must not send",
            )

        self.assertEqual(result, (None, "webhook-url"))
        bot.fetch_channel.assert_awaited_once_with(999)
        webhook.send.assert_not_awaited()
        thread.send.assert_not_awaited()
        forum.send.assert_not_awaited()
        ensure_webhook.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
