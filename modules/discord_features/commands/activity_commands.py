# modules/discord_features/commands/activity_commands.py
from datetime import datetime
from typing import Optional
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import Emojis, StatusEmojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from settings.config import Config


class ActivityCommandsMixin:
    """Миксин команд проверки активности пользователей, синхронизации ролей и мониторинга групп."""

    def _apply_command_visuals(self, embed, *, keep_footer_text: bool = False, thumbnail_url: Optional[str] = None):
        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        from settings.data_files import Files
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=keep_footer_text,
        )
        if thumbnail_url:
            embed.set_thumbnail(url=thumbnail_url)
        return embed

    @commands.command(name="activity", aliases=["активность", "my_activity"])
    async def activity_cmd(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        """Префиксная команда проверки активности участника."""
        target_member = member or ctx.author
        app = getattr(self.bot, "app", None)
        if not app or not app.user_activity_module:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}")
            return

        last_seen_ts = await app.user_activity_module.db.get_user_activity_info(target_member.id)
        
        embed = discord.Embed(
            title=f"{Emojis.STATUS} {BotStrings.CMD_ACT_TITLE.format(name=target_member.display_name)}",
            color=target_member.color if target_member.color.value != 0 else parse_color_to_int(Config.EMBED_COLOR, 0x00FF00),
            timestamp=discord.utils.utcnow()
        )
        if target_member and getattr(target_member, "display_avatar", None):
            embed.set_thumbnail(url=target_member.display_avatar.url)
        
        status_map = {
            discord.Status.online: str(BotStrings.STATUS_ONLINE),
            discord.Status.offline: str(BotStrings.STATUS_OFFLINE),
            discord.Status.idle: str(BotStrings.STATUS_IDLE),
            discord.Status.dnd: str(BotStrings.STATUS_DND),
            discord.Status.do_not_disturb: str(BotStrings.STATUS_DND),
            discord.Status.invisible: str(BotStrings.STATUS_INVISIBLE),
        }
        status_text = status_map.get(target_member.status, str(target_member.status).title())
        status_emoji = StatusEmojis.ONLINE if target_member.status != discord.Status.offline else StatusEmojis.OFFLINE
        embed.add_field(name=str(BotStrings.CMD_ACT_CURRENT_STATUS), value=f"{status_emoji} {status_text}", inline=True)
        
        if last_seen_ts:
            dt = datetime.fromtimestamp(last_seen_ts)
            rel_time = discord.utils.format_dt(dt, style="R")
            abs_time = discord.utils.format_dt(dt, style="f")
            embed.add_field(name=str(BotStrings.CMD_ACT_LAST_SEEN), value=f"{abs_time} ({rel_time})", inline=False)
        else:
            embed.add_field(name=str(BotStrings.CMD_ACT_LAST_SEEN), value=str(BotStrings.CMD_ACT_NO_DATA), inline=False)

        roles_val = str(BotStrings.CMD_ACT_NO_SPECIAL_ROLES)
        special_roles = []
        if app.user_activity_module.roles_manager.active_role_id:
            role = target_member.guild.get_role(app.user_activity_module.roles_manager.active_role_id)
            if role and role in target_member.roles:
                special_roles.append(f"{Emojis.SUCCESS} {role.mention}")
        if app.user_activity_module.roles_manager.afk_role_id:
            role = target_member.guild.get_role(app.user_activity_module.roles_manager.afk_role_id)
            if role and role in target_member.roles:
                special_roles.append(f"{Emojis.WARNING} {role.mention}")

        if special_roles:
            roles_val = "\n".join(special_roles)

        embed.add_field(name=str(BotStrings.CMD_ACT_ROLE_STATUS), value=roles_val, inline=False)
        member_avatar = target_member.display_avatar.url if (target_member and getattr(target_member, "display_avatar", None)) else None
        self._apply_command_visuals(embed, thumbnail_url=member_avatar)
        await ctx.send(embed=embed)

    @app_commands.command(name="activity", description=str(BotStrings.CMD_ACTIVITY_DESC))
    @app_commands.describe(member=str(BotStrings.CMD_ACTIVITY_MEMBER_DESC))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def activity(self, interaction: discord.Interaction, member: discord.Member = None):
        """Слэш-команда проверки активности."""
        member = member or interaction.user
        
        app = getattr(self.bot, "app", None)
        if not app or not app.user_activity_module:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}", ephemeral=True)
            return

        await interaction.response.defer()
        last_seen_ts = await app.user_activity_module.db.get_user_activity_info(member.id)
        
        embed = discord.Embed(
            title=f"{Emojis.STATUS} {BotStrings.CMD_ACT_TITLE.format(name=member.display_name)}",
            color=member.color if member.color.value != 0 else parse_color_to_int(Config.EMBED_COLOR, 0x00FF00),
            timestamp=discord.utils.utcnow()
        )
        if member and getattr(member, "display_avatar", None):
            embed.set_thumbnail(url=member.display_avatar.url)
        
        status_map = {
            discord.Status.online: str(BotStrings.STATUS_ONLINE),
            discord.Status.offline: str(BotStrings.STATUS_OFFLINE),
            discord.Status.idle: str(BotStrings.STATUS_IDLE),
            discord.Status.dnd: str(BotStrings.STATUS_DND),
            discord.Status.do_not_disturb: str(BotStrings.STATUS_DND),
            discord.Status.invisible: str(BotStrings.STATUS_INVISIBLE),
        }
        status_text = status_map.get(member.status, str(member.status).title())
        status_emoji = StatusEmojis.ONLINE if member.status != discord.Status.offline else StatusEmojis.OFFLINE
        embed.add_field(name=str(BotStrings.CMD_ACT_CURRENT_STATUS), value=f"{status_emoji} {status_text}", inline=True)
        
        if last_seen_ts:
            dt = datetime.fromtimestamp(last_seen_ts)
            rel_time = discord.utils.format_dt(dt, style="R")
            abs_time = discord.utils.format_dt(dt, style="f")
            embed.add_field(name=str(BotStrings.CMD_ACT_LAST_SEEN), value=f"{abs_time} ({rel_time})", inline=False)
        else:
            embed.add_field(name=str(BotStrings.CMD_ACT_LAST_SEEN), value=str(BotStrings.CMD_ACT_NO_DATA), inline=False)

        roles_val = str(BotStrings.CMD_ACT_NO_SPECIAL_ROLES)
        special_roles = []
        if app.user_activity_module.roles_manager.active_role_id:
            role = member.guild.get_role(app.user_activity_module.roles_manager.active_role_id)
            if role and role in member.roles:
                special_roles.append(f"{Emojis.SUCCESS} {role.mention}")
        if app.user_activity_module.roles_manager.afk_role_id:
            role = member.guild.get_role(app.user_activity_module.roles_manager.afk_role_id)
            if role and role in member.roles:
                special_roles.append(f"{Emojis.WARNING} {role.mention}")

        if special_roles:
            roles_val = "\n".join(special_roles)
        
        embed.add_field(name=str(BotStrings.CMD_ACT_ROLE_STATUS), value=roles_val, inline=False)
        member_avatar = member.display_avatar.url if (member and getattr(member, "display_avatar", None)) else None
        self._apply_command_visuals(embed, thumbnail_url=member_avatar)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="check_groups", description=str(BotStrings.CMD_CHECK_GROUPS_DESC))
    async def check_groups_slash(self, interaction: discord.Interaction):
        """Слэш-команда для ручной проверки всех VK групп."""
        is_owner = await self.bot.is_owner(interaction.user)
        is_admin = interaction.user.guild_permissions.administrator if interaction.guild else False
        if not is_owner and not is_admin:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_NO_PERMS_ADMIN}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        
        app = getattr(self.bot, "app", None)
        if not app or not getattr(app, "vk_wall_manager", None):
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_VK_GROUPS_INACTIVE}")
            return

        monitors = app.vk_wall_manager.monitors
        if not monitors:
            await interaction.followup.send(f"{Emojis.WARNING} {BotStrings.CMD_VK_GROUPS_NO_MONITORS}")
            return

        await interaction.followup.send(f"{Emojis.TIME_REMAINING} {BotStrings.CMD_CHECK_GROUPS_STARTING.format(count=len(monitors))}")
        
        results_str = await self._check_groups_collect()
        await interaction.followup.send(f"{Emojis.STATUS} {BotStrings.CMD_CHECK_GROUPS_RESULTS.format(results=results_str)}")

    @commands.command(name="check_groups", aliases=["checkgroups", "checkall"])
    @commands.is_owner()
    async def check_groups_prefix(self, ctx):
        """Принудительно проверить все группы VK на новые посты (префиксная версия)."""
        app = getattr(self.bot, "app", None)
        if not app or not getattr(app, "vk_wall_manager", None):
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_VK_GROUPS_INACTIVE}")
            return

        monitors = app.vk_wall_manager.monitors
        if not monitors:
            await ctx.send(f"{Emojis.WARNING} {BotStrings.CMD_VK_GROUPS_NO_MONITORS}")
            return

        msg = await ctx.send(f"{Emojis.TIME_REMAINING} {BotStrings.CMD_CHECK_GROUPS_STARTING.format(count=len(monitors))}")
        
        results_str = await self._check_groups_collect()
        await msg.edit(content=f"{Emojis.STATUS} {BotStrings.CMD_CHECK_GROUPS_RESULTS.format(results=results_str)}")

    @app_commands.command(name="sync_activity", description=str(BotStrings.CMD_SYNC_ACTIVITY_DESC))
    async def sync_activity_slash(self, interaction: discord.Interaction):
        """Слэш-команда ручной синхронизации активности участников."""
        is_owner = await self.bot.is_owner(interaction.user)
        is_admin = interaction.user.guild_permissions.administrator if hasattr(interaction.user, "guild_permissions") else False
        if not (is_owner or is_admin):
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_SYNC_ACT_NO_PERMS}", ephemeral=True)
            return

        app = getattr(self.bot, "app", None)
        module = getattr(app, "user_activity_module", None)
        if not module or not module.is_running:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}", ephemeral=True)
            return

        guild = interaction.guild
        if not guild:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False)
        try:
            stats = await module.roles_manager.sync_all_members_activity(guild)
            embed = self._build_sync_activity_embed(stats)
            await interaction.followup.send(embed=embed)
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_SYNC_ACT_ERROR.format(error=e)}")

    @commands.command(name="sync_activity", aliases=["syncactivity", "sync_active"])
    @commands.has_permissions(administrator=True)
    async def sync_activity_prefix(self, ctx):
        """Принудительно синхронизировать роли активности (Активный/AFK) участников (префиксная версия)."""
        app = getattr(self.bot, "app", None)
        module = getattr(app, "user_activity_module", None)
        if not module or not module.is_running:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_ACTIVITY_INACTIVE}")
            return

        guild = ctx.guild
        if not guild:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_GUILD_ONLY}")
            return

        msg = await ctx.send(f"{Emojis.COOLDOWN} {BotStrings.CMD_SYNC_ACT_STARTING}")
        try:
            stats = await module.roles_manager.sync_all_members_activity(guild)
            embed = self._build_sync_activity_embed(stats)
            await msg.edit(content=None, embed=embed)
        except Exception as e:
            await msg.edit(content=f"{Emojis.FAILURE} {BotStrings.CMD_SYNC_ACT_ERROR.format(error=e)}")

    @commands.command(name="reload_roles", aliases=["обновить_роли", "перезагрузить_роли"])
    async def reload_roles_cmd(self, ctx: commands.Context):
        """Префиксная команда перезагрузки файла role_dependencies.json."""
        is_owner = await self.bot.is_owner(ctx.author)
        if not is_owner:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}")
            return

        app = getattr(self.bot, "app", None)
        rdm = getattr(app, "role_dependency_module", None) if app else None
        if not rdm or not getattr(rdm, "running", False):
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_ROLE_DEP_INACTIVE}")
            return

        await rdm.reload_config()
        await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_ROLE_DEP_RELOAD_SUCCESS}")

    @app_commands.command(name="reload_roles", description=str(BotStrings.CMD_RELOAD_ROLES_DESC))
    async def reload_roles_slash(self, interaction: discord.Interaction):
        """Слэш-команда для ручной перезагрузки конфига зависимостей ролей."""
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}", ephemeral=True)
            return

        app = getattr(self.bot, "app", None)
        rdm = getattr(app, "role_dependency_module", None) if app else None
        if not rdm or not getattr(rdm, "running", False):
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_ROLE_DEP_INACTIVE}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        await rdm.reload_config()
        await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_ROLE_DEP_RELOAD_SUCCESS}")

    # =========================
    # Общая логика slash/prefix пар (раньше дублировалась дословно —
    # копипаст уже приводил к расхождению прав и логики)
    # =========================

    async def _check_groups_collect(self) -> str:
        """Последовательно проверяет все VK-группы, возвращает готовый отчёт."""
        app = getattr(self.bot, "app", None)
        monitors = app.vk_wall_manager.monitors if app else {}
        checked_names = []
        for pid, monitor in list(monitors.items()):
            name = monitor.group_config.get("name", pid)
            try:
                await monitor.check_group()
                checked_names.append(f"{Emojis.SUCCESS} {name}")
            except Exception as e:
                checked_names.append(f"{Emojis.FAILURE} {name}: {e}")
        return "\n".join(checked_names)

    def _build_sync_activity_embed(self, stats: dict) -> discord.Embed:
        """Эмбед результатов синхронизации ролей активности."""
        embed = discord.Embed(
            title=f"{Emojis.SYNC} {BotStrings.CMD_SYNC_ACT_TITLE}",
            description=str(BotStrings.CMD_SYNC_ACT_DESC),
            color=parse_color_to_int(Config.EMBED_COLOR, 0x00FF00),
            timestamp=discord.utils.utcnow()
        )
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_TOTAL), value=f"{Emojis.USERS} **{stats['total_checked']}**", inline=False)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_ACTIVE), value=f"{Emojis.ACTIVE} **{stats['active_assigned']}**", inline=True)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_AFK), value=f"{Emojis.AFK} **{stats['afk_assigned']}**", inline=True)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_REMOVED), value=f"{Emojis.SHIELD} **{stats['roles_removed_no_req']}**", inline=True)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_IGNORED), value=f"{Emojis.MUTED} **{stats['ignored']}**", inline=True)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_NO_CHANGE), value=f"{Emojis.DOC} **{stats['no_change']}**", inline=True)
        embed.add_field(name=str(BotStrings.CMD_SYNC_ACT_ERRORS), value=f"{Emojis.FAILURE} **{stats['errors']}**", inline=True)

        embed.set_footer(text=str(BotStrings.CMD_SYNC_ACT_FOOTER))
        self._apply_command_visuals(embed, keep_footer_text=True)
        return embed

    def _build_vk_group_info_lines(self, monitor, pid) -> list:
        """Строки информации по одной VK-группе (токены, режим, ошибки)."""
        from modules_utils.core.type_utils import get_vk_token_description
        from settings.config import Config
        local_tok = monitor.group_config.get("vk_token")
        if local_tok:
            has_local = str(BotStrings.CMD_VK_INFO_HAS_LOCAL).format(desc=get_vk_token_description(local_tok))
        else:
            tok_name = "VK_TOKEN" if Config.VK_TOKEN else ("VK_SERVICE_TOKEN" if Config.VK_SERVICE_TOKEN else str(BotStrings.CMD_VK_INFO_TOKEN_MISSING))
            has_local = str(BotStrings.CMD_VK_INFO_NO_LOCAL).format(tok_name=tok_name, desc=get_vk_token_description(Config.VK_TOKEN or Config.VK_SERVICE_TOKEN))

        real_method = monitor.real_tracking_method or monitor.group_config.get("tracking_method", "polling")

        if real_method == "bots_longpoll" and local_tok:
            wall_tok = Config.VK_TOKEN or Config.VK_SERVICE_TOKEN
            wall_desc = get_vk_token_description(wall_tok) if wall_tok else str(BotStrings.CMD_VK_INFO_WALL_SKIPPED)
            desc_str = f"LP: {get_vk_token_description(local_tok)} | {BotStrings.CMD_VK_INFO_WALL}: {wall_desc}"
        else:
            active_tok = local_tok if local_tok else (Config.VK_TOKEN or Config.VK_SERVICE_TOKEN)
            desc_str = get_vk_token_description(active_tok) if active_tok else str(BotStrings.CMD_NONE)

        auth_errors = getattr(monitor, 'token_auth_error_count', 0)
        auth_status = f"**{auth_errors}** {Emojis.WARNING}" if auth_errors > 0 else f"**{auth_errors}** {Emojis.SUCCESS}"
        last_error = getattr(monitor, 'last_error_msg', None)

        lines = [
            f"{Emojis.INFO} **{BotStrings.CMD_VK_INFO_GROUP.format(name=monitor.group_config.get('name', pid))}**",
            f"• {BotStrings.CMD_VK_INFO_MODE.format(mode=real_method.upper())}",
            f"• {BotStrings.CMD_VK_INFO_LOCAL_TOKEN.format(value=has_local)}",
            f"• {BotStrings.CMD_VK_INFO_TOKEN_DETAILS.format(value=desc_str)}",
            f"• {BotStrings.CMD_VK_INFO_AUTH_ERRORS.format(status=auth_status)}",
        ]
        if last_error:
            lines.append(f"• {BotStrings.CMD_VK_INFO_LAST_ERROR.format(error=last_error)}")
        return lines

    @app_commands.command(name="vk_groups_info", description=str(BotStrings.CMD_VK_GROUPS_INFO_DESC))
    async def vk_groups_info_slash(self, interaction: discord.Interaction):
        """Слэш-команда для вывода информации по всем группам VK."""
        # Команда показывает маскированные токены и ошибки мониторов — только владелец,
        # как и префиксная версия (иначе любой участник читает внутренние данные).
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=False)
        
        app = getattr(self.bot, "app", None)
        if not app or not getattr(app, "vk_wall_manager", None):
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_VK_GROUPS_INACTIVE}")
            return

        monitors = app.vk_wall_manager.monitors
        if not monitors:
            await interaction.followup.send(f"{Emojis.WARNING} {BotStrings.CMD_VK_GROUPS_NO_MONITORS}")
            return

        for pid, monitor in list(monitors.items()):
            message = "\n".join(self._build_vk_group_info_lines(monitor, pid))
            await interaction.channel.send(message)

        await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_VK_INFO_SUCCESS}")

    @commands.command(name="vk_groups_info", aliases=["vkinfo", "vkgroups"])
    @commands.is_owner()
    async def vk_groups_info_prefix(self, ctx):
        """Показать информацию о подключении и токенах для всех активных групп VK (префиксная версия)."""
        app = getattr(self.bot, "app", None)
        if not app or not getattr(app, "vk_wall_manager", None):
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_VK_GROUPS_INACTIVE}")
            return

        monitors = app.vk_wall_manager.monitors
        if not monitors:
            await ctx.send(f"{Emojis.WARNING} {BotStrings.CMD_VK_GROUPS_NO_MONITORS}")
            return

        for pid, monitor in list(monitors.items()):
            message = "\n".join(self._build_vk_group_info_lines(monitor, pid))
            await ctx.send(message)
