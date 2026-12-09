# modules/gaming/twitch_drops/cog.py
from __future__ import annotations
import copy
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List, Tuple, Union
import discord
from discord import app_commands
from discord.ext import commands

from constants.base import TWITCH_DROPS_CAMPAIGNS_URL
from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules.gaming.twitch_drops.client import TwitchDropsClient
from modules.gaming.twitch_drops.config import TwitchDropsConfigManager
from modules.gaming.twitch_drops.database import TwitchDropsDatabase
from modules.gaming.twitch_drops.embeds import TwitchDropsEmbedBuilder
from modules.gaming.twitch_drops.notifier import TwitchDropsNotifier
from modules.gaming.twitch_drops.scheduler import TwitchDropsRunner
from modules.gaming.twitch_drops.views import TwitchDropsConfigView
from modules_utils.core.suppressed_log import log_suppressed_exception


class TwitchDropsModule(commands.Cog):
    """
    Автономный модуль оповещений о новых кампаниях Twitch Drops.
    Периодически опрашивает публичный GQL API Twitch, ищет активные Drops
    для отслеживаемых игр и отправляет красивые уведомления с наградами в Discord.
    """

    def __init__(
        self,
        bot: commands.Bot,
        config_file: Optional[str] = None,
        cache_file: Optional[str] = None,
        db_path: Optional[str] = None
    ):
        self.bot = bot
        self.config_manager = TwitchDropsConfigManager(config_file=config_file, cache_file=cache_file)
        self.db = TwitchDropsDatabase(db_path=db_path)
        self.client = TwitchDropsClient()
        self.notifier = TwitchDropsNotifier(bot=self.bot, config_manager=self.config_manager, database=self.db)
        self.runner = TwitchDropsRunner(
            bot=self.bot,
            config_manager=self.config_manager,
            database=self.db,
            client=self.client,
            notifier=self.notifier
        )

        # Загрузка конфига и кэша
        self.config_manager.load_module_config()
        self.config_manager.load_cache()

    def reload_config(self) -> Dict[str, Any]:
        return self.config_manager.reload_config()

    async def reload_config_async(self) -> Dict[str, Any]:
        return await self.config_manager.reload_config_async()

    async def start(self):
        await self.runner.start()

    async def stop(self):
        await self.runner.stop()

    async def fetch_active_drops_campaigns(self) -> Dict[str, Dict[str, Any]]:
        return await self.client.fetch_active_drops_campaigns(
            monitored_games=self.config_manager.get_monitored_games(),
            monitored_channels=self.config_manager.get_monitored_channels()
        )

    def build_drops_embed_and_files(self, campaign: Dict[str, Any]) -> Tuple[discord.Embed, List[discord.File]]:
        return TwitchDropsEmbedBuilder.build_drops_embed_and_files(
            config=self.config_manager.config,
            campaign=campaign,
            resolve_file_fn=self.config_manager.resolve_file
        )

    async def post_drop_notification(
        self,
        campaign: Dict[str, Any],
        content: Optional[str] = None,
        persist_state: bool = True,
    ) -> bool:
        return await self.notifier.post_drop_notification(
            campaign=campaign,
            content=content,
            persist_state=persist_state,
        )

    async def check_for_new_drops(self, force_notify: bool = False) -> int:
        return await self.runner.check_for_new_drops(force_notify=force_notify)

    def get_config_embed(self) -> discord.Embed:
        return TwitchDropsEmbedBuilder.get_config_embed(
            config=self.config_manager.config,
            webhook_url=self.config_manager.get_webhook_url(),
            channel_id=self.config_manager.get_target_channel_id(),
            ping_role_id=self.config_manager.get_ping_role_id(),
            interval=self.config_manager.get_check_interval(),
            games=self.config_manager.get_monitored_games(),
            channels=self.config_manager.get_monitored_channels()
        )

    # --- Slash Commands & Prefix Commands ---

    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    class TwitchDropsGroup(app_commands.Group, name="twitch_drops", description=str(BotStrings.TD_GROUP_DESC)):
        pass

    twitch_drops_group = TwitchDropsGroup()

    @twitch_drops_group.command(name="check", description=str(BotStrings.TD_CHECK_DESC))
    async def check_command(self, interaction: discord.Interaction):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            notified = await self.check_for_new_drops(force_notify=False)
            total_db = await self.db.get_active_campaigns_count()
            await interaction.followup.send(
                f"{Emojis.SUCCESS} {BotStrings.TD_CHECK_DONE.format(notified=notified, total_db=total_db)}",
                ephemeral=True
            )
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.TD_CHECK_ERROR.format(error=e)}", ephemeral=True)

    @twitch_drops_group.command(name="status", description=str(BotStrings.TD_STATUS_DESC))
    async def status_command(self, interaction: discord.Interaction):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            discovered = await self.fetch_active_drops_campaigns()
            if not discovered:
                await interaction.followup.send(f"{Emojis.INFO} {BotStrings.TD_NO_CAMPAIGNS}", ephemeral=True)
                return

            total_db = await self.db.get_active_campaigns_count()
            embed = discord.Embed(
                title=str(BotStrings.TD_STATUS_TITLE),
                description=str(BotStrings.TD_STATUS_EMBED_DESC).format(count=len(discovered), total_db=total_db),
                color=parse_color_to_int(self.config_manager.config.get("embed_color", "145, 70, 255")),
                timestamp=datetime.now(timezone.utc)
            )

            for _, camp in list(discovered.items())[:10]:
                game = camp.get("game") or {}
                game_name = game.get("displayName") or game.get("name") or str(BotStrings.TD_GAME_FALLBACK)
                camp_name = camp.get("name") or str(BotStrings.TD_CAMPAIGN_FALLBACK)
                details = camp.get("detailsURL") or TWITCH_DROPS_CAMPAIGNS_URL
                time_drops = camp.get("timeBasedDrops") or []
                rewards_count = len(time_drops)
                embed.add_field(
                    name=f"🎮 {game_name}",
                    value=str(BotStrings.TD_STATUS_FIELD).format(camp_name=camp_name, details=details, rewards_count=rewards_count),
                    inline=False
                )

            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.TD_STATUS_ERROR.format(error=e)}", ephemeral=True)

    @twitch_drops_group.command(name="config", description=str(BotStrings.TD_CONFIG_DESC))
    @app_commands.describe(
        webhook_url=str(BotStrings.TD_PARAM_WEBHOOK_URL),
        channel=str(BotStrings.TD_PARAM_CHANNEL),
        ping_role=str(BotStrings.TD_PARAM_PING_ROLE),
        notification_text=str(BotStrings.TD_PARAM_NOTIFICATION_TEXT),
        embed_color=str(BotStrings.TD_PARAM_EMBED_COLOR),
        monitored_game=str(BotStrings.TD_PARAM_MONITORED_GAME)
    )
    async def config_command(
        self,
        interaction: discord.Interaction,
        webhook_url: Optional[str] = None,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
        ping_role: Optional[discord.Role] = None,
        notification_text: Optional[str] = None,
        embed_color: Optional[str] = None,
        monitored_game: Optional[str] = None
    ):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return

        previous_config = copy.deepcopy(self.config_manager.config)
        updated = False
        if webhook_url is not None:
            self.config_manager.config["webhook_url"] = webhook_url.strip()
            updated = True
        if channel is not None:
            self.config_manager.config["channel_id"] = channel.id
            updated = True
        if ping_role is not None:
            self.config_manager.config["ping_role_id"] = ping_role.id
            updated = True
        if notification_text is not None:
            self.config_manager.config["notification_text"] = notification_text.strip()
            updated = True
        if embed_color is not None:
            self.config_manager.config["embed_color"] = embed_color.strip()
            updated = True
        if monitored_game is not None:
            cur_games = self.config_manager.config.get("monitored_games", [])
            if monitored_game.strip() and monitored_game.strip() not in cur_games:
                cur_games.append(monitored_game.strip())
                self.config_manager.config["monitored_games"] = cur_games
                updated = True

        if updated:
            if not await self.config_manager.save_module_config_async():
                self.config_manager.config.clear()
                self.config_manager.config.update(previous_config)
                await interaction.response.send_message(
                    f"{Emojis.FAILURE} {BotStrings.TD_CONFIG_SAVE_FAILED}",
                    ephemeral=True,
                )
                return
            if self.bot and self.bot.is_ready():
                try:
                    await self.config_manager.ensure_webhook(self.bot)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/gaming/twitch_drops/cog.py:config_command")

        embed = self.get_config_embed()
        view = TwitchDropsConfigView(self)
        msg = str(BotStrings.TD_CONFIG_UPDATED) if updated else str(BotStrings.TD_CONFIG_CURRENT)
        await interaction.response.send_message(content=msg, embed=embed, view=view, ephemeral=True)

    @twitch_drops_group.command(name="test", description=str(BotStrings.TD_TEST_DESC))
    async def test_command(self, interaction: discord.Interaction):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        # Всегда синтетика: /test не обращается к Twitch и не может случайно
        # выбрать настоящую кампанию или сохранить её notification-state.
        now = datetime.now(timezone.utc)
        sample_camp = {
            "id": "synthetic-test-campaign",
            "name": f"{BotStrings.TD_TEST_MARKER} {BotStrings.TD_TEST_CAMPAIGN_NAME}",
            "status": "ACTIVE",
            "startAt": now.isoformat(),
            "endAt": (now + timedelta(hours=1)).isoformat(),
            "detailsURL": TWITCH_DROPS_CAMPAIGNS_URL,
            "game": {
                "id": "synthetic-test-game",
                "name": str(BotStrings.TD_TEST_GAME_NAME),
                "displayName": str(BotStrings.TD_TEST_GAME_NAME),
                "boxArtURL": "",
            },
            "timeBasedDrops": [
                {
                    "id": "synthetic-test-drop-1",
                    "name": str(BotStrings.TD_TEST_DROP_NAME),
                    "requiredMinutesWatched": 60,
                    "benefitEdges": [
                        {
                            "benefit": {
                                "id": "synthetic-test-benefit-1",
                                "name": str(BotStrings.TD_TEST_BENEFIT_NAME),
                                "imageAssetURL": "",
                            }
                        }
                    ],
                }
            ],
        }

        notification_text = self.config_manager.config.get("notification_text", str(BotStrings.TD_DEFAULT_NOTIFICATION))
        content_template = self.config_manager.config.get("content_template", "{role_ping} {notification_text}")
        ping_role_id = self.config_manager.get_ping_role_id()
        role_ping_str = f"<@&{ping_role_id}>" if ping_role_id else ""
        try:
            mention_content = content_template.format(
                role_ping=role_ping_str,
                notification_text=notification_text,
                ping_role_id=ping_role_id or ""
            ).strip()
        except Exception:
            mention_content = f"{role_ping_str} {notification_text}".strip()

        success = await self.post_drop_notification(
            sample_camp,
            content=mention_content,
            persist_state=False,
        )
        if success:
            await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.TD_TEST_OK}", ephemeral=True)
        else:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.TD_TEST_FAIL}", ephemeral=True)

    @twitch_drops_group.command(name="reload", description=str(BotStrings.TD_RELOAD_DESC))
    async def reload_command(self, interaction: discord.Interaction):
        if not getattr(interaction.user, "guild_permissions", None) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.TD_NO_PERMS}", ephemeral=True)
            return

        await self.reload_config_async()
        embed = self.get_config_embed()
        view = TwitchDropsConfigView(self)
        await interaction.response.send_message(content=str(BotStrings.TD_RELOAD_OK), embed=embed, view=view, ephemeral=True)

    # --- Префиксные команды ---

    @commands.command(name="twitch_drops", aliases=["drops", "твич_дропс", "дропсы"])
    async def twitch_drops_prefix(self, ctx: commands.Context):
        """Показать статус и последние активные кампании Twitch Drops."""
        discovered = await self.fetch_active_drops_campaigns()
        total_db = await self.db.get_active_campaigns_count()
        embed = discord.Embed(
            title=str(BotStrings.TD_STATUS_TITLE),
            description=str(BotStrings.TD_STATUS_PREFIX_DESC).format(count=len(discovered), total_db=total_db),
            color=parse_color_to_int(self.config_manager.config.get("embed_color", "145, 70, 255")),
            timestamp=datetime.now(timezone.utc)
        )
        for _, camp in list(discovered.items())[:8]:
            game = camp.get("game") or {}
            game_name = game.get("displayName") or game.get("name") or str(BotStrings.TD_GAME_FALLBACK)
            camp_name = camp.get("name") or str(BotStrings.TD_CAMPAIGN_FALLBACK)
            details = camp.get("detailsURL") or TWITCH_DROPS_CAMPAIGNS_URL
            time_drops = camp.get("timeBasedDrops") or []
            embed.add_field(
                name=f"🎮 {game_name}",
                value=str(BotStrings.TD_STATUS_FIELD_SHORT).format(camp_name=camp_name, details=details, rewards_count=len(time_drops)),
                inline=False
            )
        await ctx.send(embed=embed)

    @commands.command(name="twitch_drops_check", aliases=["check_drops", "проверить_дропсы"])
    @commands.has_permissions(administrator=True)
    async def twitch_drops_check_prefix(self, ctx: commands.Context):
        """Запустить проверку Twitch Drops вручную."""
        notified = await self.check_for_new_drops(force_notify=False)
        total_db = await self.db.get_active_campaigns_count()
        await ctx.send(f"{Emojis.SUCCESS} {BotStrings.TD_CHECK_PREFIX_DONE.format(notified=notified, total_db=total_db)}")

    @commands.command(name="twitch_drops_config", aliases=["drops_config"])
    @commands.has_permissions(administrator=True)
    async def twitch_drops_config_prefix(self, ctx: commands.Context):
        """Показать текущую конфигурацию модуля Twitch Drops."""
        embed = self.get_config_embed()
        view = TwitchDropsConfigView(self)
        await ctx.send(embed=embed, view=view)


async def setup(bot):
    cog = TwitchDropsModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, "app"):
        bot.app.twitch_drops_module = cog
