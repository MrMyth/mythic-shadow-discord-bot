# modules/discord_features/management/voice_region/constants.py
from __future__ import annotations
from typing import Literal

SUPPORTED_REGIONS = [
    "Automatic",
    "russia",
    "rotterdam",
    "hong-kong",
    "brazil",
    "sydney",
    "singapore",
    "us-central",
    "us-east",
]

VoiceRegionType = Literal[
    "Automatic",
    "russia",
    "rotterdam",
    "hong-kong",
    "brazil",
    "sydney",
    "singapore",
    "us-central",
    "us-east",
]
