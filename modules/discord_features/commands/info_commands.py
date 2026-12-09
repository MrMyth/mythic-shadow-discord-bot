# modules/discord_features/commands/info_commands.py
import os
import json
from datetime import datetime, timezone
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from settings.config import Config
from settings.data_files import Files
from modules.discord_features.moderation.role_dependency.ui import build_rules_embed, RoleRulesPaginationView
from modules_utils.core.suppressed_log import log_suppressed_exception


class InfoCommandsMixin:
    """Миксин информационных команд: правила ролей, бусты сервера и подключенные источники."""

    @commands.command(name="rules", aliases=["правила", "role_rules"])
    async def rules_cmd(self, ctx: commands.Context):
        """Префиксная команда вывода правил связанных ролей."""
        app = getattr(self.bot, "app", None)
        if not app or not app.role_dependency_module:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_RULES_INACTIVE}")
            return

        module = app.role_dependency_module
        if not module.dependencies:
            await ctx.send(f"{Emojis.INFO} {BotStrings.CMD_RULES_EMPTY}")
            return

        rules = module.dependencies
        if len(rules) > 10:
            view = RoleRulesPaginationView(rules, ctx.guild, bot_user=self.bot.user, per_page=8)
            embed = build_rules_embed(rules, ctx.guild, bot_user=self.bot.user, page=1, per_page=8)
            await ctx.send(embed=embed, view=view)
        else:
            embed = build_rules_embed(rules, ctx.guild, bot_user=self.bot.user, page=1, per_page=10)
            await ctx.send(embed=embed)

    @app_commands.command(name="rules", description=str(BotStrings.HELP_DESC_RULES))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def rules(self, interaction: discord.Interaction):
        """Показывает правила RoleDependencyModule в виде эмбеда."""
        app = getattr(self.bot, "app", None)
        if not app or not app.role_dependency_module:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_RULES_INACTIVE}", ephemeral=True)
            return

        module = app.role_dependency_module
        if not module.dependencies:
            await interaction.response.send_message(f"{Emojis.INFO} {BotStrings.CMD_RULES_EMPTY}", ephemeral=True)
            return

        rules = module.dependencies
        if len(rules) > 10:
            view = RoleRulesPaginationView(rules, interaction.guild, bot_user=self.bot.user, per_page=8)
            embed = build_rules_embed(rules, interaction.guild, bot_user=self.bot.user, page=1, per_page=8)
            await interaction.response.send_message(embed=embed, view=view)
        else:
            embed = build_rules_embed(rules, interaction.guild, bot_user=self.bot.user, page=1, per_page=10)
            await interaction.response.send_message(embed=embed)

    def _build_activity_rules_embed(self, module, guild):
        roles_manager = module.roles_manager
        activity_logger = module.activity_logger
        not_configured = f"*{BotStrings.CMD_NOT_CONFIGURED}*"
        active_role_mention = f"<@&{roles_manager.active_role_id}>" if roles_manager.active_role_id else not_configured
        afk_role_mention = f"<@&{roles_manager.afk_role_id}>" if roles_manager.afk_role_id else not_configured
        required_role_mention = f"<@&{roles_manager.required_role_id}>" if roles_manager.required_role_id else f"*{BotStrings.CMD_ABSENT_ALL}*"

        ignore_roles_mentions = []
        if roles_manager.ignore_role_ids:
            for rid in roles_manager.ignore_role_ids:
                ignore_roles_mentions.append(f"<@&{rid}>")
        ignore_roles_str = ", ".join(ignore_roles_mentions) if ignore_roles_mentions else f"*{BotStrings.CMD_NONE}*"

        log_channel_mention = f"<#{activity_logger.channel_id}>" if activity_logger.channel_id else f"*{BotStrings.CMD_DISABLED}*"
        manage_roles_status = f"{Emojis.ACTIVE} {BotStrings.CMD_ENABLED_AUTO}" if getattr(Config, "USER_ACTIVITY_MANAGE_ROLES", True) else f"{Emojis.CLOSED} {BotStrings.CMD_DISABLED}"
        afk_days = getattr(Config, "AFK_DAYS_THRESHOLD", 180)

        embed = discord.Embed(
            title=f"{Emojis.STATUS} {BotStrings.CMD_ACT_RULES_TITLE}",
            description=str(BotStrings.CMD_ACT_RULES_DESC),
            color=parse_color_to_int(Config.EMBED_COLOR, 0x4568DC),
            timestamp=discord.utils.utcnow()
        )

        bot_avatar = self.bot.user.display_avatar.url if self.bot.user else None
        thumbnail_url = guild.icon.url if guild.icon else bot_avatar
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)

        embed.add_field(
            name=f"{Emojis.GEAR} {BotStrings.CMD_ACT_RULES_FIELD_MANAGE}",
            value=BotStrings.CMD_ACT_RULES_FIELD_MANAGE_VAL.format(status=manage_roles_status),
            inline=False
        )
        embed.add_field(
            name=f"{Emojis.TAG} {BotStrings.CMD_ACT_RULES_FIELD_ROLES}",
            value=BotStrings.CMD_ACT_RULES_FIELD_ROLES_VAL.format(
                active_emoji=Emojis.ACTIVE,
                active_role=active_role_mention,
                afk_emoji=Emojis.AFK,
                afk_role=afk_role_mention,
            ),
            inline=False
        )
        embed.add_field(
            name=f"{Emojis.COOLDOWN} {BotStrings.CMD_ACT_RULES_FIELD_AFK}",
            value=BotStrings.CMD_ACT_RULES_FIELD_AFK_VAL.format(days=afk_days),
            inline=False
        )
        embed.add_field(
            name=f"{Emojis.SHIELD} {BotStrings.CMD_ACT_RULES_FIELD_REQ_ROLE}",
            value=required_role_mention,
            inline=True
        )
        embed.add_field(
            name=f"{Emojis.MUTED} {BotStrings.CMD_ACT_RULES_FIELD_IGN_ROLES}",
            value=ignore_roles_str,
            inline=True
        )
        embed.add_field(
            name=f"{Emojis.MAIL} {BotStrings.CMD_ACT_RULES_FIELD_LOG_CHAN}",
            value=log_channel_mention,
            inline=False
        )
        embed.add_field(
            name=f"{Emojis.DOC} {BotStrings.CMD_ACT_RULES_FIELD_ALGO}",
            value=BotStrings.CMD_ACT_RULES_ALGO_DESC.format(days=afk_days),
            inline=False
        )

        footer_icon = self.bot.user.display_avatar.url if (self.bot.user and getattr(self.bot.user, "display_avatar", None)) else None
        embed.set_footer(
            text=str(BotStrings.CMD_ACT_RULES_FOOTER),
            icon_url=footer_icon
        )
        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        from settings.data_files import Files
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=True,
        )
        return embed

    @commands.command(name="activity_rules", aliases=["правила_активности", "активность_правила"])
    async def activity_rules_cmd(self, ctx: commands.Context):
        """Префиксная команда отображения правил активности."""
        app = getattr(self.bot, "app", None)
        if not app or not app.user_activity_module:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}")
            return

        guild = ctx.guild
        if not guild:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}")
            return

        await ctx.send(embed=self._build_activity_rules_embed(app.user_activity_module, guild))

    @app_commands.command(name="activity_rules", description=str(BotStrings.HELP_DESC_ACTIVITY_RULES))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def activity_rules(self, interaction: discord.Interaction):
        """Показывает правила и настройки UserActivityModule в виде эмбеда."""
        app = getattr(self.bot, "app", None)
        if not app or not app.user_activity_module:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}", ephemeral=True)
            return

        guild = interaction.guild
        if not guild:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}", ephemeral=True)
            return

        await interaction.response.send_message(embed=self._build_activity_rules_embed(app.user_activity_module, guild))

    async def _prepare_boosts(self, guild):
        TIER_THRESHOLD = {1: 2, 2: 7, 3: 14}
        TIER_EMOJI = {0: Emojis.BASE_SQUARE, 1: Emojis.BRONZE, 2: Emojis.SILVER, 3: Emojis.GOLD}
        BOOST_EMOJI = Emojis.DIAMOND

        tier = guild.premium_tier
        count = guild.premium_subscription_count or 0

        subscribers = guild.premium_subscribers
        if not subscribers and count > 0:
            try:
                await guild.chunk()
                subscribers = guild.premium_subscribers
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_prepare_boosts")

        if count == 0 and tier == 0:
            return None, str(BotStrings.CMD_BOOSTS_NONE)

        boosters: list[tuple[discord.Member, datetime]] = []
        for member in subscribers:
            if member.premium_since:
                ps = member.premium_since.astimezone(timezone.utc)
                boosters.append((member, ps))

        boosters.sort(key=lambda x: x[1])

        color = [0x4F545C, 0xF47B67, 0xF47BE8, 0x9B59B6][min(tier, 3)]
        embed = discord.Embed(
            title=f"{Emojis.ROCKET} {str(BotStrings.CMD_BOOSTS_TITLE).format(guild=guild.name)}",
            color=color,
            timestamp=discord.utils.utcnow()
        )

        next_tier = tier + 1
        next_threshold = TIER_THRESHOLD.get(next_tier)
        current_label = str(BotStrings.CMD_BOOSTS_LEVEL_LABEL).format(level=tier)
        if next_threshold:
            next_label = str(BotStrings.CMD_BOOSTS_LEVEL_LABEL).format(level=next_tier)
            progress = str(BotStrings.CMD_BOOSTS_NEXT_PROGRESS).format(
                count=count, threshold=next_threshold, emoji=BOOST_EMOJI, next_label=next_label
            )
        else:
            progress = str(BotStrings.CMD_BOOSTS_MAX_LEVEL).format(count=count, emoji=BOOST_EMOJI)

        embed.add_field(
            name=f"{TIER_EMOJI[tier]} {BotStrings.CMD_BOOSTS_CURRENT_LEVEL}",
            value=f"**{current_label}** — {progress}",
            inline=False
        )

        embed.set_footer(text=str(BotStrings.CMD_BOOSTS_FOOTER))
        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=True,
        )

        if boosters:
            lines = []
            for member, ps in boosters:
                ts = int(ps.timestamp())
                lines.append(str(BotStrings.CMD_BOOSTS_LINE).format(name=member.display_name, ts=ts))

            MAX_EXTRA_FIELDS = 23
            MAX_FIELD_LEN = 1000
            # Небольшой запас ниже лимита Discord 6000 символов на весь embed.
            MAX_TOTAL_EMBED_CHARS = 5900
            truncation_notice = str(BotStrings.CMD_BOOSTS_MORE_BOOSTERS)
            base_len = (
                len(embed.title or "")
                + len(embed.description or "")
                + len(getattr(embed.author, "name", "") or "")
                + len(getattr(embed.footer, "text", "") or "")
                + sum(len(field.name) + len(field.value) for field in embed.fields)
            )
            available = max(0, MAX_TOTAL_EMBED_CHARS - base_len - len(truncation_notice) - 1)
            first_name = f"{Emojis.DIAMOND} {str(BotStrings.CMD_BOOSTS_ACTIVE_BOOSTERS).format(count=len(boosters))}"
            chunks: list[tuple[str, str]] = []
            chunk: list[str] = []
            used = 0
            truncated = False

            def commit_chunk():
                nonlocal used
                name = first_name if not chunks else "\u200b"
                text = "\n".join(chunk)
                chunks.append((name, text))
                used += len(name) + len(text)
                chunk.clear()

            for line in lines:
                if len(line) > MAX_FIELD_LEN:
                    line = line[:MAX_FIELD_LEN - 1] + "…"
                if chunk:
                    candidate_len = sum(len(part) for part in chunk) + 1 + len(line)
                    if candidate_len > MAX_FIELD_LEN:
                        commit_chunk()

                if not chunk:
                    name = first_name if not chunks else "\u200b"
                    if len(chunks) >= MAX_EXTRA_FIELDS or used + len(name) + len(line) > available:
                        truncated = True
                        break
                    chunk.append(line)
                else:
                    candidate_len = sum(len(part) for part in chunk) + 1 + len(line)
                    candidate_name_len = len(first_name) if not chunks else 1
                    if used + candidate_name_len + candidate_len > available:
                        truncated = True
                        break
                    chunk.append(line)

            if chunk:
                commit_chunk()

            if truncated:
                if chunks:
                    name, text = chunks[-1]
                    if len(text) + len(truncation_notice) <= MAX_FIELD_LEN:
                        text += truncation_notice
                    else:
                        text = text[:MAX_FIELD_LEN - len(truncation_notice)] + truncation_notice
                    chunks[-1] = (name, text)
                else:
                    chunks.append(("\u200b", truncation_notice))

            for name, text in chunks:
                embed.add_field(name=name, value=text, inline=False)
        else:
            embed.add_field(
                name=f"{Emojis.DIAMOND} {BotStrings.CMD_BOOSTS_FIELD_BOOSTERS}",
                value=str(BotStrings.CMD_BOOSTS_NO_ACTIVE),
                inline=False
            )

        return embed, None

    @commands.command(name="boosts", aliases=["бусты", "бустеры"])
    async def boosts_cmd(self, ctx: commands.Context):
        """Префиксная команда отображения списка бустеров сервера."""
        guild = ctx.guild
        if not guild:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}")
            return

        embed, text = await self._prepare_boosts(guild)
        if text:
            await ctx.send(text)
            return
        await ctx.send(embed=embed)

    @app_commands.command(name="boosts", description=str(BotStrings.HELP_DESC_BOOSTS))
    @app_commands.checks.cooldown(1, 15.0, key=lambda i: (i.guild_id, i.user.id))
    async def boosts_slash(self, interaction: discord.Interaction):
        """Показывает текущий уровень буста, общее количество бустов и список бустеров с точной датой начала буста."""
        await interaction.response.defer()

        guild = interaction.guild
        if not guild:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}", ephemeral=True)
            return

        embed, text = await self._prepare_boosts(guild)
        if text:
            await interaction.followup.send(text)
            return
        await interaction.followup.send(embed=embed)

    def _build_sources_embed(self) -> discord.Embed:
        """Собирает и строит Embed со всеми подключенными источниками и каналами назначения."""
        embed = discord.Embed(
            title=f"{Emojis.LINK} {BotStrings.CMD_SOURCES_TITLE}",
            description=str(BotStrings.CMD_SOURCES_DESC),
            color=0x2B2D31,
            timestamp=discord.utils.utcnow()
        )

        def get_channel_str(cid):
            no_chan = str(BotStrings.CMD_SOURCES_NO_CHAN)
            if not cid:
                return no_chan
            cid_s = str(cid).strip()
            if not cid_s or cid_s.lower() == "none" or cid_s == "0":
                return no_chan
            return f"<#{cid_s}>"

        def collect_dir_lines(dir_path, url_builder, channel_key="discord_channel_id"):
            lines = []
            if not os.path.exists(dir_path):
                return lines
            for f in sorted(os.listdir(dir_path)):
                if not f.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(dir_path, f), "r", encoding="utf-8") as fp:
                        cfg = json.load(fp)
                    name = cfg.get("name") or cfg.get("platform_id") or f
                    cid = cfg.get(channel_key)
                    url = url_builder(cfg)
                    lines.append(f"• [{name}]({url}) ➔ {get_channel_str(cid)}")
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:collect_dir_lines")
            return lines

        base_data_path = Files.JSON_FOLDER

        # 1. VK Группы
        vk_lines = []
        vk_dir = os.path.join(base_data_path, "group_configs")
        if os.path.exists(vk_dir):
            for f in sorted(os.listdir(vk_dir)):
                if f.endswith(".json"):
                    try:
                        with open(os.path.join(vk_dir, f), "r", encoding="utf-8") as fp:
                            cfg = json.load(fp)
                            name = cfg.get("name") or cfg.get("platform_id") or f
                            pid = cfg.get("platform_id") or ""
                            url = pid if pid.startswith("http") else (f"https://vk.com/{pid}" if pid else "https://vk.com")
                            cid = cfg.get("discord_channel_id")
                            vk_lines.append(f"• [{name}]({url}) ➔ {get_channel_str(cid)}")
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")
        if vk_lines:
            embed.add_field(
                name=str(BotStrings.CMD_SOURCES_FIELD_VK),
                value="\n".join(vk_lines[:20]),
                inline=False
            )

        # 2. YouTube Каналы
        yt_lines = []
        yt_dir = os.path.join(base_data_path, "youtube_configs")
        if os.path.exists(yt_dir):
            for f in sorted(os.listdir(yt_dir)):
                if f.endswith(".json"):
                    try:
                        with open(os.path.join(yt_dir, f), "r", encoding="utf-8") as fp:
                            cfg = json.load(fp)
                            name = cfg.get("name") or cfg.get("platform_id") or f
                            pid = cfg.get("platform_id") or ""
                            url = pid if pid.startswith("http") else (f"https://www.youtube.com/channel/{pid}" if pid else "https://youtube.com")
                            cid = cfg.get("discord_channel_id")
                            yt_lines.append(f"• [{name}]({url}) ➔ {get_channel_str(cid)}")
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")
        if yt_lines:
            embed.add_field(
                name=str(BotStrings.CMD_SOURCES_FIELD_YT),
                value="\n".join(yt_lines[:20]),
                inline=False
            )

        # 3. Twitch Стримы
        tw_lines = []
        tw_dir = os.path.join(base_data_path, "twitch_configs")
        if os.path.exists(tw_dir):
            for f in sorted(os.listdir(tw_dir)):
                if f.endswith(".json"):
                    try:
                        with open(os.path.join(tw_dir, f), "r", encoding="utf-8") as fp:
                            cfg = json.load(fp)
                            name = cfg.get("name") or cfg.get("platform_id") or f
                            pid = cfg.get("platform_id") or ""
                            url = pid if pid.startswith("http") else (f"https://www.twitch.tv/{pid}" if pid else "https://twitch.tv")
                            cid = cfg.get("discord_channel_id")
                            tw_lines.append(f"• [{name}]({url}) ➔ {get_channel_str(cid)}")
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")
        if tw_lines:
            embed.add_field(
                name=str(BotStrings.CMD_SOURCES_FIELD_TWITCH),
                value="\n".join(tw_lines[:20]),
                inline=False
            )

        # 4. Live Стримы (VK Live / Kick / Rutube / GoodGame / VK.com)
        def _live_url(cfg, fallback_tpl, fallback_home):
            pid = cfg.get("platform_id") or ""
            mirrors = cfg.get("mirrors")
            if mirrors and isinstance(mirrors, dict) and mirrors:
                return list(mirrors.values())[0]
            if isinstance(pid, str) and pid.startswith("http"):
                return pid
            return fallback_tpl.format(pid=pid) if pid else fallback_home

        live_lines = []
        live_specs = [
            ("live_configs", "https://live.vkvideo.ru/{pid}", "https://live.vkvideo.ru"),
            ("kick_configs", "https://kick.com/{pid}", "https://kick.com"),
            ("rutube_configs", "https://rutube.ru/channel/{pid}", "https://rutube.ru"),
            ("goodgame_configs", "https://goodgame.ru/channel/{pid}", "https://goodgame.ru"),
            ("vk_com_live_configs", "https://vk.com/{pid}", "https://vk.com"),
        ]
        for dirname, tpl, home in live_specs:
            live_lines.extend(collect_dir_lines(
                os.path.join(base_data_path, dirname),
                lambda cfg, t=tpl, h=home: _live_url(cfg, t, h),
            ))
        if live_lines:
            embed.add_field(
                name=str(BotStrings.CMD_SOURCES_FIELD_LIVE),
                value="\n".join(live_lines[:20]),
                inline=False
            )

        # 5. Системные и игровые модули
        sys_lines = []
        gs_file = os.path.join(base_data_path, "system_configs", "game_schedule_config.json")
        if os.path.exists(gs_file):
            try:
                with open(gs_file, "r", encoding="utf-8") as fp:
                    cfg = json.load(fp)
                    cid = cfg.get("channel_id")
                    sys_lines.append(f"• **{BotStrings.CMD_SOURCES_GAME_SCHEDULE}** ➔ {get_channel_str(cid)}")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")

        sv_file = os.path.join(base_data_path, "system_configs", "secret_vendors_config.json")
        if os.path.exists(sv_file):
            try:
                with open(sv_file, "r", encoding="utf-8") as fp:
                    cfg = json.load(fp)
                    cid = cfg.get("channel_id")
                    cat_url = cfg.get("catalog_url") or ""
                    sys_lines.append(f"• [{BotStrings.CMD_SOURCES_VENDORS}]({cat_url}) ➔ {get_channel_str(cid)}")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")

        ww_file = os.path.join(base_data_path, "system_configs", "div2_wendors_week_config.json")
        if os.path.exists(ww_file):
            try:
                with open(ww_file, "r", encoding="utf-8") as fp:
                    cfg = json.load(fp)
                    name = cfg.get("name") or BotStrings.CMD_SOURCES_DIV2_WW
                    url = cfg.get("url") or ""
                    cid = cfg.get("channel_id")
                    sys_lines.append(f"• [{name}]({url}) ➔ {get_channel_str(cid)}")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")

        td_file = os.path.join(base_data_path, "system_configs", "twitch_drops_config.json")
        if os.path.exists(td_file):
            try:
                with open(td_file, "r", encoding="utf-8") as fp:
                    cfg = json.load(fp)
                    cid = cfg.get("channel_id")
                    sys_lines.append(f"• **Twitch Drops** ➔ {get_channel_str(cid)}")
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/info_commands.py:_build_sources_embed")

        vk_asset_lines = collect_dir_lines(
            os.path.join(base_data_path, "vk_asset_configs"),
            lambda cfg: (
                cfg.get("url")
                or (f"https://vk.com/{cfg.get('platform_id')}" if cfg.get("platform_id") else "https://vk.com")
            ),
            channel_key="channel_id",
        )
        sys_lines.extend(vk_asset_lines)

        if sys_lines:
            embed.add_field(
                name=str(BotStrings.CMD_SOURCES_FIELD_SYS),
                value="\n".join(sys_lines[:20]),
                inline=False
            )

        if not embed.fields:
            embed.description = str(BotStrings.CMD_SOURCES_NONE)

        sources_footer = str(BotStrings.CMD_SOURCES_FOOTER)
        if self.bot.user and getattr(self.bot.user, "display_avatar", None):
            embed.set_footer(text=sources_footer, icon_url=self.bot.user.display_avatar.url)
        else:
            embed.set_footer(text=sources_footer)

        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        from settings.data_files import Files
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=True,
        )
        return embed

    @commands.command(name="sources", aliases=["источники", "list_sources", "sources_list", "connections", "подключения"])
    async def sources_prefix(self, ctx: commands.Context):
        """Показать красивый список всех подключенных источников и каналов публикации (префиксная версия)."""
        embed = self._build_sources_embed()
        await ctx.send(embed=embed)

    @app_commands.command(name="sources", description=str(BotStrings.HELP_DESC_SOURCES))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def sources_slash(self, interaction: discord.Interaction):
        """Слэш-команда вывода всех подключенных источников."""
        embed = self._build_sources_embed()
        await interaction.response.send_message(embed=embed)
