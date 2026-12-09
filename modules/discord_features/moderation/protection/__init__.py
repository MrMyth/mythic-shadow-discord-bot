# modules/discord_features/moderation/protection/__init__.py
"""
Пакет модуля защиты каналов Discord (ChannelProtectionModule).
Обеспечивает:
- Защиту текстовых каналов (ручную и автозащиту для каналов публикаций)
- Защиту от несанкционированных упоминаний @everyone/@here
- Запрет текстового чата в голосовых каналах
- Автоматическую реакцию на сообщения в канале-ловушке (автобан/выдача штрафных ролей)
- Автоматическую настройку прав send_messages на уровне роли @everyone
"""

from modules.discord_features.moderation.protection.config import ProtectionConfigManager
from modules.discord_features.moderation.protection.collector import ChannelCollector
from modules.discord_features.moderation.protection.permissions import ProtectionPermissionManager
from modules.discord_features.moderation.protection.enforcer import ProtectionEnforcer
from modules.discord_features.moderation.protection.embeds import ProtectionEmbedBuilder
from modules.discord_features.moderation.protection.scheduler import ProtectionRunner
from modules.discord_features.moderation.protection.cog import (
    ChannelProtectionModule,
    setup
)

__all__ = [
    "ChannelProtectionModule",
    "setup",
    "ProtectionConfigManager",
    "ChannelCollector",
    "ProtectionPermissionManager",
    "ProtectionEnforcer",
    "ProtectionEmbedBuilder",
    "ProtectionRunner",
]
