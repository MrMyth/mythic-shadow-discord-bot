from __future__ import annotations

import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from constants import emojis


EMOJI_CLASSES = (
    emojis.LogEmojis,
    emojis.Emojis,
    emojis.StartupEmojis,
    emojis.VendorEmojis,
    emojis.EmojisFields,
    emojis.StatusEmojis,
    emojis.LiveEmojis,
    emojis.ScheduleEmojis,
)

MONOCHROME_OR_TEXT_SYMBOLS = {
    "⬜",
    "⬛",
    "◼️",
    "◻️",
    "◾",
    "⚫",
    "⚪",
    "🤍",
    "🖤",
    "•",
    "▪️",
    "▫️",
    "⏹️",
    "#️⃣",
}


class EmojiConstantsTests(unittest.TestCase):
    def test_all_emoji_constants_are_unique_and_colorful(self):
        occurrences = defaultdict(list)

        for emoji_class in EMOJI_CLASSES:
            for name, value in vars(emoji_class).items():
                if name.startswith("_") or not isinstance(value, str):
                    continue
                with self.subTest(emoji=f"{emoji_class.__name__}.{name}"):
                    self.assertTrue(value.strip())
                    self.assertFalse(value.isascii())
                    self.assertNotIn(value, MONOCHROME_OR_TEXT_SYMBOLS)
                normalized = value.replace("\ufe0f", "")
                occurrences[normalized].append(f"{emoji_class.__name__}.{name}")

        duplicates = {
            value: names
            for value, names in occurrences.items()
            if len(names) > 1
        }
        self.assertFalse(duplicates, f"Duplicate emoji constants: {duplicates}")
