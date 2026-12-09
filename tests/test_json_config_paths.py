from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from constants.strings import BotStrings
from settings.data_files import Files


GLOBAL_CONFIG_ATTRIBUTES = (
    "ROLE_DEPENDENCY_CONFIG_PATH",
    "CHANNEL_NOTIFY_CONFIG_FILE",
    "TRELLO_CONFIG_FILE",
    "BOT_PRESENCE_CONFIG_PATH",
    "STATUS_CONFIG_PATH",
    "TIMEZONES_CONFIG_PATH",
    "DATE_NAMES_CONFIG_PATH",
    "RESTART_SCHEDULE_CONFIG_PATH",
    "DEFAULT_EMBEDS_CONFIG_PATH",
)

SERVER_CONFIG_ATTRIBUTES = (
    "STOP_REASON_FILE",
    "CHANNEL_PROTECTION_LIST_PATH",
    "UNPROTECTED_CHANNELS_LIST_PATH",
    "VOICE_CHANNEL_LIST_PATH",
    "SECRET_VENDORS_CONFIG_FILE",
    "DIV2_WENDORS_WEEK_CONFIG_FILE",
    "GAME_SCHEDULE_CONFIG_FILE",
    "TWITCH_DROPS_CONFIG_FILE",
    "AUTO_PUBLISH_CONFIG_FILE",
)


class JsonConfigPathTests(unittest.TestCase):
    def test_global_configs_live_outside_data(self):
        config_folder = Path(Files.GLOBAL_CONFIGS_FOLDER).resolve()
        data_path = Path(Files.DATA_PATH).resolve()
        self.assertEqual(config_folder, ROOT / "config")

        for attribute in GLOBAL_CONFIG_ATTRIBUTES:
            with self.subTest(attribute=attribute):
                path = Path(getattr(Files, attribute)).resolve()
                self.assertEqual(path.parent, config_folder)
                self.assertTrue(path.is_file())
                self.assertFalse(path.is_relative_to(data_path))

    def test_old_global_copies_are_removed_from_data(self):
        system_configs = Path(Files.SYSTEM_CONFIGS_FOLDER)
        for attribute in GLOBAL_CONFIG_ATTRIBUTES:
            with self.subTest(attribute=attribute):
                old_path = system_configs / Path(getattr(Files, attribute)).name
                self.assertFalse(old_path.exists())

    def test_server_configs_stay_in_data(self):
        data_path = Path(Files.DATA_PATH).resolve()
        system_configs = Path(Files.SYSTEM_CONFIGS_FOLDER).resolve()
        self.assertTrue(system_configs.is_relative_to(data_path))

        for attribute in SERVER_CONFIG_ATTRIBUTES:
            with self.subTest(attribute=attribute):
                path = Path(getattr(Files, attribute)).resolve()
                self.assertEqual(path.parent, system_configs)
                self.assertTrue(path.is_relative_to(data_path))

    def test_custom_assets_config_is_optional_and_outside_data(self):
        path = Path(Files.CUSTOM_ASSETS_URLS_FILE).resolve()
        self.assertEqual(path.parent, Path(Files.GLOBAL_CONFIGS_FOLDER).resolve())
        self.assertFalse(path.is_relative_to(Path(Files.DATA_PATH).resolve()))
        self.assertFalse(
            (Path(Files.SYSTEM_CONFIGS_FOLDER) / path.name).exists()
        )

    def test_missing_custom_assets_config_warns_once_without_creating_file(self):
        from modules_utils.discord import discord_utils

        with tempfile.TemporaryDirectory(prefix="custom_assets_optional_") as tmpdir:
            missing_path = Path(tmpdir) / "custom_assets_urls.json"
            with (
                patch.object(Files, "CUSTOM_ASSETS_URLS_FILE", str(missing_path)),
                patch.object(discord_utils, "_custom_assets_missing_warned", False),
                patch.object(discord_utils, "log_from_thread") as warning,
            ):
                self.assertIsNone(discord_utils.get_custom_asset_url("assets/example.png"))
                self.assertIsNone(discord_utils.get_custom_asset_url("assets/example.png"))

            self.assertFalse(missing_path.exists())
            warning.assert_called_once()
            self.assertIn(str(missing_path), warning.call_args.args[0])

    def test_custom_assets_config_is_read_when_present(self):
        from modules_utils.discord import discord_utils

        with tempfile.TemporaryDirectory(prefix="custom_assets_present_") as tmpdir:
            config_path = Path(tmpdir) / "custom_assets_urls.json"
            config_path.write_text(
                json.dumps({"assets/example.png": "https://cdn.example.com/custom.png"}),
                encoding="utf-8",
            )
            with (
                patch.object(Files, "CUSTOM_ASSETS_URLS_FILE", str(config_path)),
                patch.object(discord_utils, "_custom_assets_cache", {}),
                patch.object(discord_utils, "_custom_assets_mtime_ns", 0),
                patch.object(discord_utils, "_custom_assets_missing_warned", True),
                patch.object(discord_utils, "log_from_thread") as warning,
            ):
                self.assertEqual(
                    discord_utils.get_custom_asset_url("assets/example.png"),
                    "https://cdn.example.com/custom.png",
                )
                self.assertFalse(discord_utils._custom_assets_missing_warned)
                warning.assert_not_called()

    def test_remote_asset_mode_does_not_read_custom_assets_config(self):
        from modules_utils.discord import discord_utils
        from settings.config import Config

        with (
            patch.object(Config, "ASSETS_STORAGE_MODE", "remote"),
            patch.object(Config, "ASSETS_BASE_URL", "https://cdn.example.com"),
            patch.object(discord_utils, "get_custom_asset_url") as custom_lookup,
        ):
            self.assertEqual(
                discord_utils.resolve_asset_url("assets/example.png"),
                "https://cdn.example.com/assets/example.png",
            )
            custom_lookup.assert_not_called()

    def test_default_embeds_loader_reads_global_config(self):
        from modules_utils.discord.embed_builder_video import EmbedBuilderVideo

        expected = json.loads(
            Path(Files.DEFAULT_EMBEDS_CONFIG_PATH).read_text(encoding="utf-8")
        )
        self.assertEqual(EmbedBuilderVideo._load_default_embeds_config(), expected)

    def test_version_loader_reads_package_metadata(self):
        package_data = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        expected = {
            key: package_data[key]
            for key in ("version", "date", "changes")
        }
        self.assertEqual(BotStrings.get_version_info(), expected)

    def test_legacy_version_config_is_absent(self):
        self.assertFalse((ROOT / "config" / "version.json").exists())
        self.assertFalse(
            (Path(Files.SYSTEM_CONFIGS_FOLDER) / "version.json").exists()
        )
        self.assertFalse(hasattr(Files, "VERSION_CONFIG_PATH"))

    def test_presence_manager_uses_global_config(self):
        from modules_utils.discord.presence_manager import CONFIG_PATH

        self.assertEqual(Path(CONFIG_PATH), Path(Files.BOT_PRESENCE_CONFIG_PATH))
        self.assertEqual(Path(CONFIG_PATH).parent, Path(Files.GLOBAL_CONFIGS_FOLDER))


if __name__ == "__main__":
    unittest.main()
