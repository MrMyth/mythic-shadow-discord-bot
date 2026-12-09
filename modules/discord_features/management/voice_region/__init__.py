# modules/discord_features/management/voice_region/__init__.py
from __future__ import annotations

from modules.discord_features.management.voice_region.constants import SUPPORTED_REGIONS, VoiceRegionType
from modules.discord_features.management.voice_region.service import VoiceRegionService
from modules.discord_features.management.voice_region.cog import VoiceRegionModule, setup

__all__ = [
    "VoiceRegionModule",
    "setup",
    "SUPPORTED_REGIONS",
    "VoiceRegionType",
    "VoiceRegionService",
]
