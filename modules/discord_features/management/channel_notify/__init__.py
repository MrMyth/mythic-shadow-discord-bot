# modules/discord_features/management/channel_notify/__init__.py
from __future__ import annotations

from modules.discord_features.management.channel_notify.config import ChannelNotifyConfigManager
from modules.discord_features.management.channel_notify.embeds import (
    format_notification_text,
    build_status_embed,
)
from modules.discord_features.management.channel_notify.dispatcher import ChannelNotifyDispatcher
from modules.discord_features.management.channel_notify.handler import ChannelNotifyHandler
from modules.discord_features.management.channel_notify.views import (
    AddChainModal,
    ChannelNotifyControlView,
)
from modules.discord_features.management.channel_notify.cog import (
    ChannelNotifyModule,
    setup,
)

__all__ = [
    "ChannelNotifyModule",
    "setup",
    "ChannelNotifyConfigManager",
    "format_notification_text",
    "build_status_embed",
    "ChannelNotifyDispatcher",
    "ChannelNotifyHandler",
    "AddChainModal",
    "ChannelNotifyControlView",
]
