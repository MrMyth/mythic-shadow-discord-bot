# modules/discord_features/commands/cog.py
from __future__ import annotations
from discord.ext import commands

from modules.discord_features.commands.help_commands import HelpCommandsMixin
from modules.discord_features.commands.admin_commands import AdminCommandsMixin
from modules.discord_features.commands.status_commands import StatusCommandsMixin
from modules.discord_features.commands.info_commands import InfoCommandsMixin
from modules.discord_features.commands.activity_commands import ActivityCommandsMixin


class CommandsModule(
    commands.Cog,
    HelpCommandsMixin,
    AdminCommandsMixin,
    StatusCommandsMixin,
    InfoCommandsMixin,
    ActivityCommandsMixin,
):
    """Единый ког основных пользовательских и административных команд бота."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot


async def setup(bot: commands.Bot):
    """Функция подключения расширения к discord.py."""
    await bot.add_cog(CommandsModule(bot))
