# tests/test_prepare_github.py
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts_repeatable.prepare_github import prepare_github_export, scan_output


class PrepareGithubTests(unittest.TestCase):
    def test_env_example_full_original_with_secrets_blanked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            out = Path(tmp) / "export"
            root.mkdir()
            (root / ".env").write_text(
                "COMMAND_PREFIX=\"!\"\n"
                "# comment stays\n"
                "DISCORD_BOT_TOKEN=\"real-token\"\n"
                "VK_TOKEN=vk1.a.secret\n"
                "SERVER_ID=\"835802952521351180\"\n"
                "LOG_FILE_NAME=\"bot.log\"\n"
                "GAME_SCHEDULE_WEBHOOK_URL=\"https://discord.com/api/webhooks/123/abc\"\n"
                "YOUTUBE_API_KEY='AIzaSecret'\n"
                "LOG_SUPPRESSED_EXCEPTIONS=false\n",
                encoding="utf-8",
            )
            prepare_github_export(root, out)
            example = (out / ".env.example").read_text(encoding="utf-8")
            self.assertIn('COMMAND_PREFIX="!"', example)
            self.assertIn("# comment stays", example)
            self.assertIn('SERVER_ID="835802952521351180"', example)
            self.assertIn('LOG_FILE_NAME="bot.log"', example)
            self.assertIn("LOG_SUPPRESSED_EXCEPTIONS=false", example)
            self.assertIn('DISCORD_BOT_TOKEN=""', example)
            self.assertIn("VK_TOKEN=\n", example + "\n")
            self.assertIn('GAME_SCHEDULE_WEBHOOK_URL=""', example)
            self.assertIn("YOUTUBE_API_KEY=''", example)
            self.assertNotIn("real-token", example)
            self.assertNotIn("vk1.a.secret", example)
            self.assertNotIn("AIzaSecret", example)
            self.assertNotIn("webhooks/123/abc", example)
            self.assertNotIn("YOUTUBE_API_KEY='AIzaSecret'", example)



    def test_clean_export_excludes_secrets_data_caches_and_generates_env_example_without_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            out = Path(tmp) / "export"
            (root / "data" / "json" / "system_configs").mkdir(parents=True)
            (root / "config").mkdir(parents=True)
            (root / "txt_support").mkdir(parents=True)
            (root / "modules").mkdir(parents=True)
            (root / "modules" / "__pycache__").mkdir()
            (root / "lang").mkdir()
            (root / "scripts_repeatable").mkdir()
            (root / "settings").mkdir()
            (root / "tests").mkdir()

            (root / ".env").write_text(
                "DISCORD_BOT_TOKEN=secret\nVK_TOKEN=secret\nGAME_SCHEDULE_WEBHOOK_URL=https://discord.com/api/webhooks/1/abc\n",
                encoding="utf-8",
            )
            (root / ".env.local").write_text("X=1\n", encoding="utf-8")
            (root / ".env.example").write_text("DISCORD_BOT_TOKEN=oops\n", encoding="utf-8")
            (root / "data" / "json" / "system_configs" / "game_schedule_config.json").write_text(
                json.dumps({"webhook_url": "https://discord.com/api/webhooks/1/abc"}), encoding="utf-8"
            )
            (root / "config" / "bot_presence.json").write_text("{}", encoding="utf-8")
            (root / "txt_support" / "zapret.txt").write_text("secret", encoding="utf-8")
            (root / "modules" / "__pycache__" / "x.pyc").write_bytes(b"x")
            (root / "modules" / "ok.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "lang" / "strings_ru.json").write_text("{}", encoding="utf-8")
            (root / "settings" / "config.py").write_text(
                '_get_secret("DISCORD_BOT_TOKEN", "")\n_get_int("SERVER_ID", 0)\n', encoding="utf-8"
            )
            (root / "tests" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
            (root / "notes.txt").write_text("safe text\n", encoding="utf-8")
            (root / "secret_dump.txt").write_text(
                "https://discord.com/api/webhooks/123/abcdefghijklmnop\n", encoding="utf-8"
            )
            (root / "cache.json").write_text("{}", encoding="utf-8")

            report = prepare_github_export(root, out)

            self.assertTrue(out.exists())
            self.assertFalse((out / ".gitignore").exists())
            self.assertFalse((out / ".env").exists())
            self.assertFalse((out / ".env.local").exists())
            self.assertFalse((out / ".env.example.disabled").exists())
            self.assertFalse((out / "data").exists())
            self.assertFalse((out / "config").exists())
            self.assertFalse((out / "txt_support").exists())
            self.assertFalse((out / "modules" / "__pycache__").exists())
            self.assertTrue((out / "modules" / "ok.py").is_file())
            self.assertTrue((out / "tests" / "test_x.py").is_file())
            self.assertTrue((out / ".env.example").is_file())

            env_example = (out / ".env.example").read_text(encoding="utf-8")
            self.assertIn("DISCORD_BOT_TOKEN=", env_example)
            self.assertIn("VK_TOKEN=", env_example)
            self.assertIn("GAME_SCHEDULE_WEBHOOK_URL=", env_example)
            self.assertIn("SERVER_ID=", env_example)
            self.assertNotIn("=secret", env_example)
            self.assertNotIn('="secret"', env_example)
            self.assertIn("GAME_SCHEDULE_WEBHOOK_URL=", env_example)

            # secret_dump.txt is not excluded by name, but scan must flag finding type only
            if (out / "secret_dump.txt").exists():
                findings = scan_output(out)
                self.assertTrue(any(f.startswith("secret_dump.txt:") for f in findings))
                self.assertFalse(any("abcdefghijklmnop" in f for f in findings))
                (out / "secret_dump.txt").unlink()
                self.assertFalse(scan_output(out))

            self.assertGreaterEqual(report.copied_files, 3)

    def test_refuses_non_empty_destination_unless_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            out = Path(tmp) / "export"
            root.mkdir()
            (root / "a.txt").write_text("x", encoding="utf-8")
            out.mkdir()
            (out / "old.txt").write_text("old", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                prepare_github_export(root, out)

            prepare_github_export(root, out, force=True)
            self.assertTrue((out / "a.txt").is_file())
            self.assertFalse((out / "old.txt").exists())

    def test_source_is_not_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            out = root / "github_export"
            root.mkdir()
            (root / ".env").write_text("TOKEN=x\n", encoding="utf-8")
            (root / "keep.txt").write_text("x", encoding="utf-8")
            prepare_github_export(root, out)
            self.assertTrue((root / ".env").is_file())
            self.assertTrue((root / "keep.txt").is_file())

    def test_default_destination_is_export_original_folder_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "my-project-name"
            root.mkdir()
            (root / "a.txt").write_text("x", encoding="utf-8")
            prepare_github_export(root)
            expected = root / "export" / root.name
            self.assertTrue(expected.is_dir())
            self.assertTrue((expected / "a.txt").is_file())
            self.assertFalse((root / "github_export").exists())


if __name__ == "__main__":
    unittest.main()
