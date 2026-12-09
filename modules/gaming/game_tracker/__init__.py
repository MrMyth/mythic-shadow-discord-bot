# modules/gaming/game_tracker/__init__.py
from __future__ import annotations

from modules.gaming.game_tracker.helpers import get_game_emoji, extract_games, format_duration
from modules.gaming.game_tracker.tracker import GamePresenceTracker
from modules.gaming.game_tracker.cog import GameTrackerModule, setup

__all__ = [
    "GameTrackerModule",
    "setup",
    "get_game_emoji",
    "extract_games",
    "format_duration",
    "GamePresenceTracker",
]
