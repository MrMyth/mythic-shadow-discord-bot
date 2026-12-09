# modules/gaming/twitch_drops/__init__.py
"""
Пакет автономного модуля Twitch Drops.
Обеспечивает периодический мониторинг активных кампаний Twitch Drops через публичный GQL API,
сохранение истории в SQLite БД и отправку красивых оповещений через Webhook или Discord канал.
"""

from modules.gaming.twitch_drops.client import (
    TwitchDropsClient,
    TWITCH_GQL_URL,
    TWITCH_CLIENT_ID,
    safe_get,
    _parse_iso_datetime
)
from modules.gaming.twitch_drops.database import TwitchDropsDatabase
from modules.gaming.twitch_drops.config import TwitchDropsConfigManager
from modules.gaming.twitch_drops.embeds import TwitchDropsEmbedBuilder
from modules.gaming.twitch_drops.notifier import TwitchDropsNotifier
from modules.gaming.twitch_drops.scheduler import TwitchDropsRunner
from modules.gaming.twitch_drops.views import (
    TwitchDropsConfigModal,
    TwitchDropsConfigView
)
from modules.gaming.twitch_drops.cog import (
    TwitchDropsModule,
    setup
)

__all__ = [
    "TwitchDropsClient",
    "TWITCH_GQL_URL",
    "TWITCH_CLIENT_ID",
    "safe_get",
    "_parse_iso_datetime",
    "TwitchDropsDatabase",
    "TwitchDropsConfigManager",
    "TwitchDropsEmbedBuilder",
    "TwitchDropsNotifier",
    "TwitchDropsRunner",
    "TwitchDropsConfigModal",
    "TwitchDropsConfigView",
    "TwitchDropsModule",
    "setup",
]
