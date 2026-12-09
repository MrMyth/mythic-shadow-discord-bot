# tests/test_dead_id_cleaner.py
"""Тесты conservative-очистки «мёртвых» ID."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import discord

from modules_utils.discord.dead_id_cleaner import (
    _coerce_id,
    channel_exists,
    prune_dead_channel_ids,
    prune_dead_role_ids,
    role_exists,
)


def _not_found() -> discord.NotFound:
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")


def _forbidden() -> discord.Forbidden:
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


def _http() -> discord.HTTPException:
    return discord.HTTPException(SimpleNamespace(status=500, reason="Server Error"), "boom")


class LoadIdSetTests(unittest.TestCase):
    def test_load_id_set_accepts_int_str_and_integer_float(self):
        from modules.discord_features.moderation.protection.config import _load_id_set

        result = _load_id_set([1, "2", 3.0, " 4 ", 3.5, True, False, None, -1, 0, "x", [5], {"id": 6}])
        self.assertEqual(result, {1, 2, 3, 4})
        self.assertEqual(_load_id_set("not a list"), set())
        self.assertEqual(_load_id_set([]), set())


class CoerceIdTests(unittest.TestCase):
    def test_valid_ids(self):
        self.assertEqual(_coerce_id(5), 5)
        self.assertEqual(_coerce_id("5"), 5)
        self.assertEqual(_coerce_id(" 5 "), 5)
        self.assertEqual(_coerce_id(5.0), 5)

    def test_invalid_ids(self):
        self.assertIsNone(_coerce_id(None))
        self.assertIsNone(_coerce_id(True))
        self.assertIsNone(_coerce_id(False))
        self.assertIsNone(_coerce_id(0))
        self.assertIsNone(_coerce_id(-3))
        self.assertIsNone(_coerce_id(5.5))
        self.assertIsNone(_coerce_id("abc"))
        self.assertIsNone(_coerce_id(""))
        self.assertIsNone(_coerce_id([5]))
        self.assertIsNone(_coerce_id({"id": 5}))


class FakeClient:
    def __init__(self, known_ids=(), *, guilds=(), fetch_raises=None, fetch_returns=None):
        self._known = {int(i): SimpleNamespace(id=int(i)) for i in known_ids}
        self.guilds = list(guilds)
        self._fetch_raises = fetch_raises or {}
        self._fetch_returns = fetch_returns or set()
        self.fetched = []

    def get_channel(self, channel_id):
        return self._known.get(int(channel_id))

    async def fetch_channel(self, channel_id):
        cid = int(channel_id)
        self.fetched.append(cid)
        if cid in self._fetch_returns or cid in self._known:
            return SimpleNamespace(id=cid)
        exc = self._fetch_raises.get(cid, _not_found())
        raise exc


class ChannelExistsTests(IsolatedAsyncioTestCase):
    async def test_invalid_id_is_dead(self):
        self.assertFalse(await channel_exists(FakeClient(), "nope"))
        self.assertFalse(await channel_exists(FakeClient(), 0))
        self.assertFalse(await channel_exists(FakeClient(), -1))
        self.assertFalse(await channel_exists(FakeClient(), None))

    async def test_no_client_keeps_id(self):
        self.assertTrue(await channel_exists(None, 123))

    async def test_cached_channel_alive(self):
        self.assertTrue(await channel_exists(FakeClient([123]), 123))

    async def test_not_found_is_dead(self):
        self.assertFalse(await channel_exists(FakeClient(), 123))

    async def test_forbidden_is_alive(self):
        client = FakeClient(fetch_raises={123: _forbidden()})
        self.assertTrue(await channel_exists(client, 123))

    async def test_http_error_is_alive_uncertain(self):
        client = FakeClient(fetch_raises={123: _http()})
        self.assertTrue(await channel_exists(client, 123))

    async def test_fetch_success_is_alive(self):
        client = FakeClient(fetch_returns={123})
        self.assertTrue(await channel_exists(client, 123))

    async def test_guild_thread_resolution(self):
        guild = SimpleNamespace(
            id=1,
            get_channel=lambda cid: SimpleNamespace(id=cid) if cid == 999 else None,
            get_thread=lambda cid: SimpleNamespace(id=cid) if cid == 888 else None,
        )
        client = FakeClient(guilds=[guild])
        self.assertTrue(await channel_exists(client, 999))
        self.assertTrue(await channel_exists(client, 888))
        self.assertFalse(await channel_exists(client, 777))


class PruneChannelIdsTests(IsolatedAsyncioTestCase):
    async def test_prune_keeps_only_alive_and_drops_invalid(self):
        client = FakeClient([1, 3])
        result = await prune_dead_channel_ids(client, [1, 2, 3, 4, "x", -5, None, 3])
        self.assertEqual(result, {1, 3})

    async def test_prune_without_client_keeps_valid_ids(self):
        result = await prune_dead_channel_ids(None, [1, 2, "3", "x", 0])
        self.assertEqual(result, {1, 2, 3})

    async def test_prune_keeps_on_forbidden(self):
        client = FakeClient(fetch_raises={2: _forbidden()})
        result = await prune_dead_channel_ids(client, [1, 2])
        self.assertEqual(result, {2})

    async def test_prune_keeps_on_transient_error(self):
        client = FakeClient(fetch_raises={2: _http()})
        result = await prune_dead_channel_ids(client, [1, 2])
        self.assertEqual(result, {2})

    async def test_prune_empty(self):
        self.assertEqual(await prune_dead_channel_ids(FakeClient(), []), set())
        self.assertEqual(await prune_dead_channel_ids(FakeClient(), ["x", 0, -1]), set())


class RoleExistsTests(IsolatedAsyncioTestCase):
    async def test_invalid_role_id_is_dead(self):
        self.assertFalse(await role_exists(FakeClient(), "x"))
        self.assertFalse(await role_exists(FakeClient(), 0))

    async def test_no_guilds_keeps_role_uncertain(self):
        # нет ни одного guild, локально роль не найдена -> не удаляем
        self.assertTrue(await role_exists(FakeClient(guilds=[]), 123))

    async def test_guild_get_role_alive(self):
        guild = SimpleNamespace(id=1, get_role=lambda rid: SimpleNamespace(id=rid), fetch_role=None)
        self.assertTrue(await role_exists(FakeClient(guilds=[guild]), 123))

    async def test_role_not_found_anywhere_is_dead(self):
        async def fetch_role(rid):
            raise _not_found()

        guild = SimpleNamespace(id=1, get_role=lambda rid: None, fetch_role=fetch_role)
        self.assertFalse(await role_exists(FakeClient(guilds=[guild]), 123))

    async def test_role_forbidden_is_alive(self):
        async def fetch_role(rid):
            raise _forbidden()

        guild = SimpleNamespace(id=1, get_role=lambda rid: None, fetch_role=fetch_role)
        self.assertTrue(await role_exists(FakeClient(guilds=[guild]), 123))

    async def test_role_transient_error_is_alive(self):
        async def fetch_role(rid):
            raise _http()

        guild = SimpleNamespace(id=1, get_role=lambda rid: None, fetch_role=fetch_role)
        self.assertTrue(await role_exists(FakeClient(guilds=[guild]), 123))

    async def test_prune_dead_role_ids(self):
        async def fetch_role(rid):
            raise _not_found()

        guild = SimpleNamespace(id=1, get_role=lambda rid: SimpleNamespace(id=rid) if rid == 5 else None, fetch_role=fetch_role)
        client = FakeClient(guilds=[guild])
        result = await prune_dead_role_ids(client, [5, 6, "x"])
        self.assertEqual(result, {5})


class ProtectionConfigPruneTests(IsolatedAsyncioTestCase):
    def _manager(self, root: Path, **overrides):
        from modules.discord_features.moderation.protection.config import ProtectionConfigManager

        paths = dict(
            list_path=str(root / "protected_channels.json"),
            unprotected_list_path=str(root / "unprotected_channels.json"),
            voice_list_path=str(root / "protected_channels_voice.json"),
            blocked_channels_path=str(root / "permission_blocked_channels.json"),
        )
        paths.update(overrides)
        return ProtectionConfigManager(**paths)

    async def test_prune_dead_channels_rewrites_json_and_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)

            (root / "protected_channels.json").write_text(
                json.dumps({"protected_channels": [1, 999], "description": "keep me"}), encoding="utf-8"
            )
            (root / "unprotected_channels.json").write_text(
                json.dumps({"unprotected_channels": [2, 888], "everyone_here_bypass_role_ids": []}), encoding="utf-8"
            )
            (root / "protected_channels_voice.json").write_text(
                json.dumps({"voice_channels": [3, 777]}), encoding="utf-8"
            )

            mgr.protected_channels = {1, 999}
            mgr.unprotected_channels = {2, 888}
            mgr.voice_channels = {3, 777}
            mgr.auto_protected_channels = {1, 777}

            client = FakeClient([1, 2, 3])  # 999/888/777 dead
            removed = await mgr.prune_dead_channels_async(client)

            self.assertEqual(removed["protected_channels"], 1)
            self.assertEqual(removed["unprotected_channels"], 1)
            self.assertEqual(removed["voice_channels"], 1)
            self.assertEqual(removed["auto_protected_channels"], 1)

            self.assertEqual(mgr.protected_channels, {1})
            self.assertEqual(mgr.unprotected_channels, {2})
            self.assertEqual(mgr.voice_channels, {3})
            self.assertEqual(mgr.auto_protected_channels, {1})

            prot = json.loads((root / "protected_channels.json").read_text(encoding="utf-8"))
            self.assertEqual(prot["protected_channels"], [1])
            self.assertEqual(prot["description"], "keep me")  # соседние ключи сохранены

            unprot = json.loads((root / "unprotected_channels.json").read_text(encoding="utf-8"))
            self.assertEqual(unprot["unprotected_channels"], [2])
            self.assertEqual(unprot["everyone_here_bypass_role_ids"], [])

            voice = json.loads((root / "protected_channels_voice.json").read_text(encoding="utf-8"))
            self.assertEqual(voice["voice_channels"], [3])

    async def test_prune_no_client_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            mgr.protected_channels = {1, 2}
            before = set(mgr.protected_channels)
            removed = await mgr.prune_dead_channels_async(None)
            self.assertEqual(mgr.protected_channels, before)
            self.assertEqual(sum(removed.values()), 0)

    async def test_prune_cleans_dead_id_only_in_file(self):
        # id есть в файле, но не в памяти (например, on_guild_channel_delete уже убрал) -> всё равно вычищаем из JSON
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            (root / "protected_channels.json").write_text(
                json.dumps({"protected_channels": [1, 999]}), encoding="utf-8"
            )
            mgr.protected_channels = {1}  # 999 уже удалён из памяти
            client = FakeClient([1])
            await mgr.prune_dead_channels_async(client)
            prot = json.loads((root / "protected_channels.json").read_text(encoding="utf-8"))
            self.assertEqual(prot["protected_channels"], [1])

    async def test_prune_disabled_via_env_flag_keeps_everything(self):
        # PROTECTION_PRUNE_DEAD_IDS=false -> ничего не удаляем и не пересохраняем
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            (root / "protected_channels.json").write_text(
                json.dumps({"protected_channels": [1, 999]}), encoding="utf-8"
            )
            mgr.protected_channels = {1, 999}
            mgr.prune_dead_ids = False

            client = FakeClient([1])  # 999 dead, но очиститель выключен
            removed = await mgr.prune_dead_channels_async(client)

            self.assertEqual(sum(removed.values()), 0)
            self.assertEqual(mgr.protected_channels, {1, 999})
            prot = json.loads((root / "protected_channels.json").read_text(encoding="utf-8"))
            self.assertEqual(prot["protected_channels"], [1, 999])

    async def test_prune_roles_disabled_via_env_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            mgr.everyone_here_bypass_role_ids = [5, 6]
            mgr.prune_dead_ids = False

            async def fetch_role(rid):
                raise _not_found()

            guild = SimpleNamespace(id=1, get_role=lambda rid: None, fetch_role=fetch_role)
            removed = await mgr.prune_dead_roles_async(FakeClient(guilds=[guild]))
            self.assertEqual(removed, 0)
            self.assertEqual(mgr.everyone_here_bypass_role_ids, [5, 6])

    async def test_save_id_list_preserves_sibling_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            p = root / "unprotected_channels.json"
            p.write_text(
                json.dumps({
                    "unprotected_channels": [1, 2],
                    "everyone_here_bypass_role_ids": [7],
                    "description": "keep",
                }),
                encoding="utf-8",
            )
            # сохраняем только unprotected_channels -> everyone... и description не трогаем
            await mgr._save_id_list(str(p), key="unprotected_channels", ids=[1])
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(data["unprotected_channels"], [1])
            self.assertEqual(data["everyone_here_bypass_role_ids"], [7])
            self.assertEqual(data["description"], "keep")

            # сохраняем только everyone... -> unprotected_channels не трогаем
            await mgr._save_id_list(str(p), key="everyone_here_bypass_role_ids", ids=[7, 8])
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(data["unprotected_channels"], [1])
            self.assertEqual(data["everyone_here_bypass_role_ids"], [7, 8])

    def test_prune_flag_default_and_reload(self):
        from modules.discord_features.moderation.protection.config import ProtectionConfigManager
        from settings.config import Config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            self.assertEqual(mgr.prune_dead_ids, getattr(Config, "PROTECTION_PRUNE_DEAD_IDS", True))
            mgr.prune_dead_ids = not mgr.prune_dead_ids
            mgr.reload_flags_from_config()
            self.assertEqual(mgr.prune_dead_ids, getattr(Config, "PROTECTION_PRUNE_DEAD_IDS", True))

    async def test_prune_dead_roles_async(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = self._manager(root)
            (root / "unprotected_channels.json").write_text(
                json.dumps({"unprotected_channels": [], "everyone_here_bypass_role_ids": [5, 6]}),
                encoding="utf-8",
            )
            mgr.everyone_here_bypass_role_ids = [5, 6]

            async def fetch_role(rid):
                raise _not_found()

            guild = SimpleNamespace(id=1, get_role=lambda rid: SimpleNamespace(id=rid) if rid == 5 else None, fetch_role=fetch_role)
            client = FakeClient(guilds=[guild])

            removed = await mgr.prune_dead_roles_async(client)
            self.assertEqual(removed, 1)
            self.assertEqual(mgr.everyone_here_bypass_role_ids, [5])
            data = json.loads((root / "unprotected_channels.json").read_text(encoding="utf-8"))
            self.assertEqual(data["everyone_here_bypass_role_ids"], [5])


class GameSchedulePruneTests(IsolatedAsyncioTestCase):
    async def test_game_schedule_prune_dead_ids(self):
        from unittest.mock import patch
        from modules.gaming.game_schedule.config import ScheduleConfigManager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = ScheduleConfigManager(
                config_file=str(root / "game_schedule_config.json"),
                config_folder=str(root / "game_schedule"),
                cache_file=str(root / "cache.json"),
            )
            mgr.config = {
                "channel_id": 111,          # dead -> removed
                "thread_id": 222,           # alive -> kept
                "ping_role_id": 333,        # dead role -> removed
                "schedule": [
                    {"id": "a", "channel_id": 444, "thread_id": 555, "ping_role_id": None},
                    {"id": "b", "thread_id": 222},
                    {"id": "c", "ping_role_id": 333},
                ],
            }

            async def fake_channels(client, ids, **kw):
                ids = list(ids)
                return {i for i in ids if i not in (111, 444, 555)}  # 111/444/555 dead

            async def fake_roles(client, ids, **kw):
                ids = list(ids)
                return {i for i in ids if i != 333}  # 333 dead role

            with (
                patch("modules_utils.discord.dead_id_cleaner._client_from_bot", return_value=SimpleNamespace()),
                patch("modules_utils.discord.dead_id_cleaner.prune_dead_channel_ids", new=fake_channels),
                patch("modules_utils.discord.dead_id_cleaner.prune_dead_role_ids", new=fake_roles),
                patch.object(ScheduleConfigManager, "save_module_config_async", return_value=True) as save,
            ):
                removed = await mgr.prune_dead_ids_async(SimpleNamespace(), save=True)

            self.assertNotIn("channel_id", mgr.config)
            self.assertEqual(mgr.config["thread_id"], 222)
            self.assertNotIn("ping_role_id", mgr.config)

            a = mgr.config["schedule"][0]
            self.assertNotIn("channel_id", a)
            self.assertNotIn("thread_id", a)
            self.assertEqual(mgr.config["schedule"][1]["thread_id"], 222)
            self.assertNotIn("ping_role_id", mgr.config["schedule"][2])

            self.assertEqual(removed["channel_id"], 2)   # global + rule a
            self.assertEqual(removed["thread_id"], 1)    # rule a
            self.assertEqual(removed["ping_role_id"], 2) # global + rule c
            save.assert_awaited_once()


class ApplyPermissionsPruneGateTests(IsolatedAsyncioTestCase):
    async def test_apply_missing_ids_gated_by_prune_dead_ids(self):
        from unittest.mock import AsyncMock, Mock, patch
        from modules.discord_features.moderation.protection.permissions import ProtectionPermissionManager

        cm = SimpleNamespace(
            block_sending_instead_of_delete=True,
            enabled=True,
            protected_channels=set(),
            auto_protected_channels=set(),
            unprotected_channels=set(),
            voice_channels=set(),
            disable_chat_in_voice=False,
            currently_blocked_channels={999},
            permission_overwrite_snapshots={999: {"send_messages": None}},
            prune_dead_ids=False,
            save_currently_blocked_channels=Mock(),
        )

        async def _resolve(client, cid):
            return None  # 999 мёртв

        with patch(
            "modules.discord_features.moderation.protection.permissions.resolve_discord_channel",
            new=_resolve,
        ):
            await ProtectionPermissionManager.apply_protection_permissions(SimpleNamespace(), cm)

        # prune_dead_ids=False -> missing_ids не вычищаются, save не вызван, id остался
        self.assertIn(999, cm.currently_blocked_channels)
        cm.save_currently_blocked_channels.assert_not_called()


if __name__ == "__main__":
    unittest.main()
