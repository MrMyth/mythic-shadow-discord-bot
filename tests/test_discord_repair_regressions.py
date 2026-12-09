from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ProtectionPermissionRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_overwrite_is_restored_for_all_tristate_values(self):
        from modules.discord_features.moderation.protection import permissions
        from modules.discord_features.moderation.protection.permissions import ProtectionPermissionManager

        for original in (None, False, True):
            with self.subTest(original=original):
                overwrite = SimpleNamespace(send_messages=original)
                permission_calls = []

                async def record_permissions(_role, *, overwrite, **_kwargs):
                    permission_calls.append(SimpleNamespace(**vars(overwrite)))

                default_role = object()
                guild = SimpleNamespace(default_role=default_role)
                channel = SimpleNamespace(
                    id=42,
                    guild=guild,
                    overwrites_for=Mock(return_value=overwrite),
                    set_permissions=AsyncMock(side_effect=record_permissions),
                )
                config = SimpleNamespace(
                    enabled=True,
                    block_sending_instead_of_delete=True,
                    protected_channels={42},
                    auto_protected_channels=set(),
                    voice_channels=set(),
                    unprotected_channels=set(),
                    disable_chat_in_voice=False,
                    currently_blocked_channels=set(),
                    permission_overwrite_snapshots={},
                    save_currently_blocked_channels=Mock(),
                )

                with patch.object(
                    permissions,
                    "resolve_discord_channel",
                    new=AsyncMock(return_value=channel),
                ):
                    await ProtectionPermissionManager.apply_protection_permissions(
                        SimpleNamespace(), config
                    )
                    self.assertIs(overwrite.send_messages, False)
                    self.assertEqual(
                        config.permission_overwrite_snapshots[42]["send_messages"],
                        original,
                    )

                    config.protected_channels.clear()
                    await ProtectionPermissionManager.apply_protection_permissions(
                        SimpleNamespace(), config
                    )

                self.assertIs(overwrite.send_messages, original)
                expected_values = [] if original is False else [False, original]
                self.assertEqual(
                    [call.send_messages for call in permission_calls],
                    expected_values,
                )
                self.assertEqual(config.currently_blocked_channels, set())
                self.assertNotIn(42, config.permission_overwrite_snapshots)

    async def test_block_mode_still_deletes_explicitly_allowed_protected_messages(self):
        from modules.discord_features.moderation.protection.enforcer import ProtectionEnforcer

        channel = SimpleNamespace(id=42, parent_id=7, name="protected-topic")
        author = SimpleNamespace(bot=False)
        message = SimpleNamespace(channel=channel, author=author)
        config = SimpleNamespace(
            enabled=True,
            unprotected_channels=set(),
            block_sending_instead_of_delete=True,
            disable_chat_in_voice=False,
            auto_protected_channels=set(),
            protect_everyone_here_mentions=False,
            is_channel_protected=AsyncMock(return_value=True),
            is_voice_channel=AsyncMock(return_value=False),
        )

        with (
            patch.object(ProtectionEnforcer, "handle_trap_channel", new=AsyncMock(return_value=False)),
            patch.object(ProtectionEnforcer, "delete_and_warn", new=AsyncMock()) as delete_and_warn,
        ):
            await ProtectionEnforcer.process_message(
                SimpleNamespace(user=object()), config, message
            )

        delete_and_warn.assert_awaited_once()
        self.assertIs(delete_and_warn.await_args.args[0], message)


class RoleDependencyRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_standard_rule_accepts_required_role_aliases(self):
        from modules.discord_features.moderation.role_dependency.rules import RoleRulesMixin

        aliases = {
            "required_role_id": 2,
            "required_roles": [2, 3],
            "required_role": "2",
            "required_role_ids": "2 or 3",
        }
        rules = RoleRulesMixin()
        rules.dependencies = [
            {"trigger_role_id": 1, alias: value, "on_add": {}}
            for alias, value in aliases.items()
        ]
        rules.compile_dependencies()

        self.assertEqual(
            [rule["required_role_ids"] for rule in rules.compiled_dependencies],
            [{2}, {2, 3}, {2}, {2, 3}],
        )

    async def test_compile_failure_keeps_old_rules_and_worker_running(self):
        from modules.discord_features.moderation.role_dependency import events

        class Dummy(events.RoleEventsMixin):
            pass

        module = Dummy()
        old_rules = [{"trigger_role_id": 1}]
        old_compiled = [{"trigger_ids": {1}}]
        old_exclusive = [{"group_ids": {1, 2}}]
        worker = SimpleNamespace(done=lambda: False)
        module.dependencies = old_rules
        module.compiled_dependencies = old_compiled
        module.compiled_exclusive_dependencies = old_exclusive
        module.running = True
        module._reloading = False
        module._config_generation = 0
        module._queue_worker_task = worker
        module._check_task = SimpleNamespace(done=lambda: False)
        module._full_check_task = None
        module.load_config = Mock(return_value=[{"trigger_role_id": 9}])
        module.compile_dependencies = Mock(side_effect=RuntimeError("invalid rule"))
        module._cancel_all_pending_tasks = AsyncMock()
        module._cancel_aux_tasks = AsyncMock()
        module._cancel_and_wait = AsyncMock()
        module._stop_queue_worker = AsyncMock()

        with patch.object(events, "send_to_any_log", new=AsyncMock()):
            await module.reload_config()

        self.assertIs(module.dependencies, old_rules)
        self.assertIs(module.compiled_dependencies, old_compiled)
        self.assertIs(module.compiled_exclusive_dependencies, old_exclusive)
        self.assertIs(module._queue_worker_task, worker)
        self.assertEqual(module._config_generation, 0)
        self.assertFalse(module._reloading)
        module._stop_queue_worker.assert_not_awaited()


    async def test_queued_role_changes_use_one_atomic_member_edit(self):
        from modules.discord_features.moderation.role_dependency import actions_queue
        from modules.discord_features.moderation.role_dependency.actions_queue import RoleActionQueueMixin

        def role(role_id, *, default=False):
            return SimpleNamespace(
                id=role_id,
                name=f"role-{role_id}",
                managed=False,
                is_default=lambda: default,
                is_premium_subscriber=lambda: False,
            )

        default_role = role(0, default=True)
        removed_role = role(2)
        kept_role = role(3)
        added_role = role(4)
        member = SimpleNamespace(
            id=100,
            display_name="member",
            roles=[default_role, removed_role, kept_role],
            edit=AsyncMock(),
        )
        guild = SimpleNamespace(
            me=None,
            get_member=lambda member_id: member if member_id == 100 else None,
            get_role=lambda role_id: added_role if role_id == 4 else None,
        )
        member.guild = guild
        module = RoleActionQueueMixin()
        module._aux_tasks = set()
        module._delayed_chain_check = AsyncMock()
        entry = {
            "member": member,
            "roles_to_add_ids": {4},
            "roles_to_remove_ids": {2},
            "remove_all_other_roles": False,
            "trigger_role_ids": set(),
            "reasons": ["test"],
            "audit_contexts": [],
            "max_chain_depth": 0,
        }

        def discard_task(coroutine, **_kwargs):
            coroutine.close()
            return None

        with (
            patch.object(actions_queue, "send_to_any_log", new=AsyncMock()),
            patch.object(actions_queue, "safe_create_task", side_effect=discard_task),
        ):
            await module._execute_queued_update(entry)

        member.edit.assert_awaited_once()
        self.assertEqual(
            member.edit.await_args.kwargs["roles"],
            [default_role, kept_role, added_role],
        )


    async def test_trap_failure_is_logged_without_premature_success(self):
        from modules.discord_features.moderation.role_dependency import actions_queue
        from modules.discord_features.moderation.role_dependency.actions_queue import RoleActionQueueMixin
        from constants.strings import BotStrings

        default_role = SimpleNamespace(
            id=0,
            is_default=lambda: True,
            managed=False,
            is_premium_subscriber=lambda: False,
        )
        ban_role = SimpleNamespace(
            id=10,
            name="ban",
            managed=False,
            is_default=lambda: False,
            is_premium_subscriber=lambda: False,
        )
        member = SimpleNamespace(
            id=100,
            display_name="member",
            roles=[default_role],
            edit=AsyncMock(side_effect=RuntimeError("denied")),
        )
        guild = SimpleNamespace(
            me=None,
            get_member=lambda member_id: member,
            get_role=lambda role_id: ban_role if role_id == 10 else None,
        )
        member.guild = guild
        module = RoleActionQueueMixin()
        module._aux_tasks = set()
        module._requeue_failed_update = AsyncMock()
        entry = {
            "member": member,
            "roles_to_add_ids": {10},
            "roles_to_remove_ids": set(),
            "remove_all_other_roles": True,
            "trigger_role_ids": {10},
            "reasons": ["trap"],
            "audit_contexts": [{
                "kind": "protection_trap",
                "role_id": 10,
                "role_name": "ban",
                "channel_name": "trap",
                "message_content": "test",
            }],
            "max_chain_depth": 0,
        }

        with patch.object(actions_queue, "send_to_any_log", new=AsyncMock()) as send_log:
            await module._execute_queued_update(entry)

        member.edit.assert_awaited_once()
        module._requeue_failed_update.assert_awaited_once()
        send_log.assert_awaited_once()
        self.assertEqual(
            send_log.await_args.args[1],
            BotStrings.LOG_PROTECTION_MSG_F447.format(
                ban_role_id=10, member=member, e=RuntimeError("denied")
            ),
        )


class DiscordAssetRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_cache_misses_share_one_load_task(self):
        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage

        task = SimpleNamespace(done=lambda: False)

        def create_task(coroutine, **_kwargs):
            coroutine.close()
            return task

        with (
            patch.multiple(
                DiscordAssetStorage,
                _cache={},
                _load_task=None,
                _load_task_loop=None,
            ),
            patch.object(
                DiscordAssetStorage,
                "load_cache",
                new=AsyncMock(return_value={}),
            ) as load_cache,
            patch(
                "modules_utils.discord.discord_asset_storage.safe_create_task",
                side_effect=create_task,
            ) as schedule,
        ):
            self.assertIsNone(DiscordAssetStorage.get_asset_url("assets/missing.png"))
            self.assertIsNone(DiscordAssetStorage.get_asset_url("assets/another.png"))

        load_cache.assert_called_once_with()
        schedule.assert_called_once()

    async def test_partial_discord_cleanup_does_not_clear_database_or_cache(self):
        from modules_utils.discord import discord_asset_storage
        from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
        from settings.config import Config

        class FakeChannel:
            id = 42
            name = "assets"

            async def history(self, **_kwargs):
                yield SimpleNamespace(id=1)

        class OtherChannel:
            pass

        channel = FakeChannel()
        bot = SimpleNamespace(get_channel=lambda _channel_id: channel)
        clear_db = AsyncMock(return_value=1)
        clear_cache = AsyncMock()

        with (
            patch.object(Config, "ASSETS_STORAGE_CHANNEL_ID", 42),
            patch.object(DiscordAssetStorage, "_sync_lock", asyncio.Lock()),
            patch.object(discord_asset_storage.discord, "TextChannel", FakeChannel),
            patch.object(discord_asset_storage.discord, "Thread", OtherChannel),
            patch.object(
                DiscordAssetStorage,
                "_delete_message_with_retries",
                new=AsyncMock(return_value=False),
            ),
            patch.object(DiscordAssetStorage.db, "clear_all", new=clear_db),
            patch.object(DiscordAssetStorage, "clear_cache", new=clear_cache),
            patch.object(discord_asset_storage, "send_to_any_log", new=AsyncMock()),
        ):
            result = await DiscordAssetStorage.clear_storage(bot, batch_delay=0)

        self.assertIsNone(result)
        clear_db.assert_not_awaited()
        clear_cache.assert_not_awaited()


class UserActivityAndVoiceRegionRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_afk_and_active_roles_are_updated_atomically(self):
        from modules.discord_features.activity.user_activity import afk_checker
        from modules.discord_features.activity.user_activity.afk_checker import AfkChecker
        from settings.config import Config

        afk_role = SimpleNamespace(id=10, is_default=lambda: False)
        active_role = SimpleNamespace(id=11, is_default=lambda: False)
        member = SimpleNamespace(
            id=100,
            bot=False,
            status=discord.Status.offline,
            roles=[active_role],
            display_name="member",
            guild=SimpleNamespace(),
            edit=AsyncMock(),
        )
        guild = SimpleNamespace(
            members=[member],
            get_role=lambda role_id: {10: afk_role, 11: active_role}.get(role_id),
        )
        bot = SimpleNamespace(
            get_guild=lambda _guild_id: guild,
            wait_until_ready=AsyncMock(),
        )
        db = SimpleNamespace(
            get_all_activity_map=AsyncMock(return_value={100: 1}),
            update_activity_batch=AsyncMock(),
        )
        roles_manager = SimpleNamespace(
            afk_role_id=10,
            active_role_id=11,
            required_role_id=None,
            has_ignored_role=Mock(return_value=False),
        )
        checker = AfkChecker(bot, db, roles_manager)

        with (
            patch.multiple(
                Config,
                SERVER_ID=1,
                AFK_DAYS_THRESHOLD=1,
                USER_ACTIVITY_MANAGE_ROLES=True,
            ),
            patch.object(AfkChecker, "_can_manage_role", return_value=True),
            patch.object(afk_checker.asyncio, "sleep", new=AsyncMock()),
            patch.object(afk_checker, "send_to_any_log", new=AsyncMock()),
        ):
            await checker.run_loop(Mock(side_effect=[True, False]))

        member.edit.assert_awaited_once()
        self.assertEqual(member.edit.await_args.kwargs["roles"], [afk_role])

    async def test_voice_region_rejects_unknown_prefix_and_reports_failures(self):
        from modules.discord_features.management.voice_region.service import VoiceRegionService

        self.assertEqual(VoiceRegionService.normalize_region("RUSSIA"), "russia")
        self.assertIsNone(VoiceRegionService.normalize_region("automatic"))
        with self.assertRaises(ValueError):
            VoiceRegionService.normalize_region("russia-custom")

        successful = SimpleNamespace(
            id=1,
            name="updated",
            rtc_region="automatic",
            edit=AsyncMock(),
        )
        failed = SimpleNamespace(
            id=2,
            name="failed",
            rtc_region="automatic",
            edit=AsyncMock(side_effect=RuntimeError("forbidden")),
        )
        guild = SimpleNamespace(name="guild", voice_channels=[successful, failed])

        with (
            patch(
                "modules.discord_features.management.voice_region.service.asyncio.sleep",
                new=AsyncMock(),
            ),
            patch(
                "modules.discord_features.management.voice_region.service.send_to_any_log",
                new=AsyncMock(),
            ),
        ):
            updated, errors = await VoiceRegionService.update_guild_voice_regions(
                guild, "russia"
            )

        self.assertEqual((updated, errors), (1, 1))
        successful.edit.assert_awaited_once_with(rtc_region="russia")
        failed.edit.assert_awaited_once_with(rtc_region="russia")


    def test_voice_status_cache_is_pruned_for_departed_member_only(self):
        from modules.discord_features.activity.user_activity.logger import ActivityLogger

        logger = ActivityLogger(SimpleNamespace())
        logger.last_updates[1] = 1.0
        logger.last_updates[2] = 2.0
        logger.custom_status_cache[1] = "away"
        logger.custom_status_cache[2] = "online"
        logger.voice_status_cache[(1, 10)] = "streaming"
        logger.voice_status_cache[(1, 11)] = "music"
        logger.voice_status_cache[(2, 10)] = "streaming"

        logger.cleanup_member(1)

        self.assertNotIn(1, logger.last_updates)
        self.assertNotIn(1, logger.custom_status_cache)
        self.assertNotIn((1, 10), logger.voice_status_cache)
        self.assertNotIn((1, 11), logger.voice_status_cache)
        self.assertEqual(logger.voice_status_cache[(2, 10)], "streaming")


class InfoAndChannelNotifyRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_boost_embed_respects_discord_limits_for_many_boosters(self):
        from modules.discord_features.commands.info_commands import InfoCommandsMixin
        from modules_utils.discord import discord_utils

        premium_since = datetime(2026, 1, 1, tzinfo=timezone.utc)
        boosters = [
            SimpleNamespace(display_name=f"booster-{index:03d}", premium_since=premium_since)
            for index in range(80)
        ]
        guild = SimpleNamespace(
            name="guild",
            premium_tier=3,
            premium_subscription_count=80,
            premium_subscribers=boosters,
        )

        with (
            patch.object(discord_utils, "load_embed_visual_config", return_value=None),
            patch.object(discord_utils, "apply_embed_visuals"),
        ):
            embed, text = await InfoCommandsMixin._prepare_boosts(None, guild)

        self.assertIsNone(text)
        self.assertLessEqual(len(embed.fields), 25)
        for field in embed.fields:
            self.assertLessEqual(len(field.name), 256)
            self.assertLessEqual(len(field.value), 1024)
        total = (
            len(embed.title or "")
            + len(embed.description or "")
            + len(embed.footer.text or "")
            + sum(len(field.name) + len(field.value) for field in embed.fields)
        )
        self.assertLessEqual(total, 6000)

    async def test_channel_notify_rejects_nonexistent_role_without_saving(self):
        from modules.discord_features.management.channel_notify import views

        class FakeTextChannel:
            def __init__(self):
                self.guild = SimpleNamespace(id=1)

        class FakeThread:
            pass

        channel = FakeTextChannel()
        guild = SimpleNamespace(
            id=1,
            get_channel=lambda channel_id: channel if channel_id == 42 else None,
            get_role=lambda role_id: None,
            fetch_channel=AsyncMock(),
        )
        interaction = SimpleNamespace(
            user=SimpleNamespace(guild_permissions=SimpleNamespace(administrator=True)),
            guild=guild,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        cog = SimpleNamespace(
            chains=[],
            module_config={"chains": []},
            _save_config_async=AsyncMock(),
        )
        modal = views.AddChainModal(cog)
        modal.name_input._value = "chain"
        modal.channel_input._value = "42"
        modal.role_input._value = "999"
        modal.message_input._value = "message"

        with patch.multiple(
            views.discord,
            TextChannel=FakeTextChannel,
            Thread=FakeThread,
        ):
            await modal.on_submit(interaction)

        cog._save_config_async.assert_not_awaited()
        self.assertEqual(cog.module_config["chains"], [])
        interaction.response.send_message.assert_awaited_once()


class AdminCommandRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_global_sync_is_rejected_when_server_id_is_configured(self):
        from modules.discord_features.commands.admin_commands import AdminCommandsMixin
        from constants.strings import BotStrings
        from settings.config import Config

        tree = SimpleNamespace(sync=AsyncMock(return_value=[]))
        dummy = SimpleNamespace(bot=SimpleNamespace(tree=tree))
        ctx = SimpleNamespace(send=AsyncMock())

        with patch.object(Config, "SERVER_ID", 123):
            await AdminCommandsMixin.sync_prefix.callback(dummy, ctx, "global")

        tree.sync.assert_not_awaited()
        ctx.send.assert_awaited_once()
        self.assertIn(str(BotStrings.SYNC_GLOBAL_UNAVAILABLE), str(ctx.send.await_args.args[0]))


class DiscordClientDestinationRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_edit_does_not_fall_back_to_parent_when_thread_is_missing(self):
        from clients import discord_client
        from clients.discord_client import DiscordBotManager

        class FakeThread:
            pass

        parent = SimpleNamespace(
            id=42,
            get_thread=Mock(return_value=None),
            fetch_message=AsyncMock(),
        )
        bot = SimpleNamespace(
            is_ready=lambda: False,
            fetch_channel=AsyncMock(return_value=None),
        )
        manager = DiscordBotManager(bot)

        with (
            patch.object(discord_client.discord, "Thread", FakeThread),
            patch(
                "modules_utils.discord.discord_utils.resolve_discord_channel",
                new=AsyncMock(return_value=parent),
            ),
            patch.object(discord_client, "send_to_any_log", new=AsyncMock()),
            patch.object(discord_client, "log_suppressed_exception"),
        ):
            result = await manager.edit_message_async(
                42,
                100,
                {"content": "updated"},
                {"discord_channel_id": 42, "thread_id": 99},
            )

        self.assertFalse(result)
        parent.fetch_message.assert_not_awaited()
        bot.fetch_channel.assert_awaited_once_with(99)


if __name__ == "__main__":
    unittest.main()
