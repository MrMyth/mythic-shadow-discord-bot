# modules/discord_features/commands/admin_commands.py
import asyncio
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config


class AdminCommandsMixin:
    """Миксин команд администрирования, синхронизации и управления жизненным циклом бота."""

    @commands.command(name="sync")
    @commands.is_owner()
    async def sync_prefix(self, ctx, scope: str = "guild"):
        """Синхронизирует слэш-команды (префиксная версия). 
        Использование: !sync [guild/global]
        """
        try:
            if scope.lower() == "global":
                if Config.SERVER_ID:
                    await ctx.send(
                        f"{Emojis.FAILURE} " + BotStrings.SYNC_ERROR.format(
                            error=BotStrings.SYNC_GLOBAL_UNAVAILABLE
                        )
                    )
                    return
                synced = await self.bot.tree.sync()
                await ctx.send(f"{Emojis.SUCCESS} " + BotStrings.SYNC_GLOBAL_SUCCESS.format(count=len(synced)))
            else:
                guild = ctx.guild
                if guild is None and Config.SERVER_ID:
                    guild = discord.Object(id=int(Config.SERVER_ID))
                if guild is None:
                    await ctx.send(f"{Emojis.FAILURE} " + BotStrings.SYNC_ERROR.format(error=BotStrings.SYNC_GUILD_NOT_SET))
                    return
                self.bot.tree.copy_global_to(guild=guild)
                synced = await self.bot.tree.sync(guild=guild)
                await ctx.send(f"{Emojis.SUCCESS} " + BotStrings.SYNC_GUILD_SUCCESS.format(count=len(synced)))
        except Exception as e:
            await ctx.send(f"{Emojis.FAILURE} " + BotStrings.SYNC_ERROR.format(error=e))

    @app_commands.command(name="sync", description=str(BotStrings.SYNC_CMD_DESC))
    async def sync_slash(self, interaction: discord.Interaction):
        """Синхронизирует слэш-команды (слэш-версия)."""
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.SYNC_ERR_OWNER_ONLY}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            guild = interaction.guild
            if guild is None and Config.SERVER_ID:
                guild = discord.Object(id=int(Config.SERVER_ID))
            if guild is not None:
                self.bot.tree.copy_global_to(guild=guild)
                synced = await self.bot.tree.sync(guild=guild)
                await interaction.followup.send(f"{Emojis.SUCCESS} " + BotStrings.SYNC_GUILD_SUCCESS.format(count=len(synced)))
            else:
                synced = await self.bot.tree.sync()
                await interaction.followup.send(f"{Emojis.SUCCESS} " + BotStrings.SYNC_GLOBAL_SUCCESS.format(count=len(synced)))
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} " + BotStrings.SYNC_ERROR.format(error=e))

    async def _collect_reload_tasks(self, app) -> tuple:
        tasks = []
        reloaded = 0
        managers = [getattr(app, "vk_wall_manager", None)]
        registry = getattr(app, "MANAGER_REGISTRY", None) or []
        for attr_name, *_ in registry:
            managers.append(getattr(app, attr_name, None))
        for manager in managers:
            if manager and hasattr(manager, "reload_all"):
                tasks.append(manager.reload_all())
                reloaded += 1

        standalone_attrs = getattr(app, "STANDALONE_MODULE_ATTRS", None) or []
        for attr in standalone_attrs:
            module = getattr(app, attr, None)
            if not module:
                continue
            result = None
            if hasattr(module, "reload_configs") and callable(module.reload_configs):
                result = module.reload_configs()
            elif hasattr(module, "reload_config") and callable(module.reload_config):
                result = module.reload_config()
            elif hasattr(module, "_load_module_config") and callable(module._load_module_config):
                result = module._load_module_config()
            else:
                continue
            reloaded += 1
            if asyncio.iscoroutine(result):
                tasks.append(result)
        return tasks, reloaded

    @commands.command(name="reload", aliases=["перезагрузка", "релоад"])
    @commands.has_permissions(administrator=True)
    async def reload_cmd(self, ctx: commands.Context):
        """Префиксная команда перезагрузки конфигураций."""
        try:
            if hasattr(self, "_load_status_config"):
                self._load_status_config()
            app = getattr(self.bot, "app", None)
            if not app:
                await ctx.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}")
                return

            tasks, reloaded = await self._collect_reload_tasks(app)
            if tasks:
                await asyncio.gather(*tasks)
            if reloaded:
                await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_RELOAD_SUCCESS}")
            else:
                await ctx.send(f"{Emojis.WARNING} {BotStrings.CMD_RELOAD_NO_MANAGERS}")
        except Exception as e:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_RELOAD_ERROR.format(error=str(e))}")

    @app_commands.command(name="reload", description=str(BotStrings.HELP_DESC_RELOAD))
    @app_commands.checks.has_permissions(administrator=True)
    async def reload(self, interaction: discord.Interaction):
        """Слэш-команда перезагрузки конфигураций."""
        await interaction.response.defer(ephemeral=True)
        
        try:
            # Перезагружаем настройки команд
            if hasattr(self, "_load_status_config"):
                self._load_status_config()
            
            app = getattr(self.bot, "app", None)
            if not app:
                await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}")
                return

            tasks, reloaded = await self._collect_reload_tasks(app)
            if tasks:
                await asyncio.gather(*tasks)
            if reloaded:
                await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_RELOAD_SUCCESS}")
            else:
                await interaction.followup.send(f"{Emojis.WARNING} {BotStrings.CMD_RELOAD_NO_MANAGERS}")
                
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_RELOAD_ERROR.format(error=str(e))}")

    @commands.command(name="restart")
    @commands.is_owner()
    async def restart_prefix(self, ctx):
        """Перезапускает бота (только для владельца бота)."""
        username = ctx.author.global_name or ctx.author.name
        reason = BotStrings.LOG_ADMIN_RESTART_REASON.format(author=ctx.author, username=username)
        await ctx.send(f"{Emojis.SUCCESS} {BotStrings.RESTART_EXECUTING}")
        app = getattr(self.bot, "app", None)
        if app:
            safe_create_task(app.request_graceful_restart(reason))
        else:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}")

    @commands.command(name="shutdown", aliases=["stop_bot", "off"])
    @commands.is_owner()
    async def shutdown_prefix(self, ctx):
        """Полностью выключает бота (только для владельца)."""
        username = ctx.author.global_name or ctx.author.name
        reason = BotStrings.LOG_ADMIN_SHUTDOWN_REASON.format(author=ctx.author, username=username)
        await ctx.send(f"{Emojis.SUCCESS} {BotStrings.SHUTDOWN_EXECUTING}")
        app = getattr(self.bot, "app", None)
        if app:
            safe_create_task(app.request_graceful_shutdown(reason))
        else:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}")

    @app_commands.command(name="restart", description=str(BotStrings.HELP_DESC_RESTART))
    async def restart_slash(self, interaction: discord.Interaction):
        """Перезапускает бота (слэш-версия)."""
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.OWNER_ONLY_ERROR}", ephemeral=True)
            return

        username = interaction.user.global_name or interaction.user.name
        reason = BotStrings.LOG_ADMIN_RESTART_REASON.format(author=interaction.user, username=username)
        await interaction.response.send_message(
            f"{Emojis.SUCCESS} {BotStrings.RESTART_EXECUTING}", ephemeral=True
        )
        app = getattr(self.bot, "app", None)
        if app:
            safe_create_task(app.request_graceful_restart(reason))
        else:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}", ephemeral=True)

    @app_commands.command(name="shutdown", description=str(BotStrings.HELP_DESC_SHUTDOWN))
    async def shutdown_slash(self, interaction: discord.Interaction):
        """Полностью выключает бота (слэш-версия)."""
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.OWNER_ONLY_ERROR}", ephemeral=True)
            return

        username = interaction.user.global_name or interaction.user.name
        reason = BotStrings.LOG_ADMIN_SHUTDOWN_REASON.format(author=interaction.user, username=username)
        await interaction.response.send_message(
            f"{Emojis.SUCCESS} {BotStrings.SHUTDOWN_EXECUTING}", ephemeral=True
        )
        app = getattr(self.bot, "app", None)
        if app:
            safe_create_task(app.request_graceful_shutdown(reason))
        else:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.APP_INSTANCE_ERROR}", ephemeral=True)

    async def _execute_clear_assets(self, target, author: discord.User):
        """Внутренняя логика остановки модулей, очистки канала ресурсов и перезапуска."""
        username = author.global_name or author.name
        start_msg = str(BotStrings.CMD_CLEAR_ASSETS_START)
        
        if isinstance(target, discord.Interaction):
            await target.followup.send(f"{Emojis.LOADING} {start_msg}")
        else:
            await target.send(f"{Emojis.LOADING} {start_msg}")

        app = getattr(self.bot, "app", None)
        if not app:
            err_msg = str(BotStrings.APP_INSTANCE_ERROR)
            if isinstance(target, discord.Interaction):
                await target.followup.send(f"{Emojis.FAILURE} {err_msg}")
            else:
                await target.send(f"{Emojis.FAILURE} {err_msg}")
            return

        try:
            # 1. Останавливаем все рабочие модули
            if hasattr(app, "stop_all_modules"):
                await app.stop_all_modules()

            # 2. Проверяем наличие настроенного канала ресурсов
            channel_id = getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None)
            if not channel_id:
                no_chan_msg = str(BotStrings.CMD_CLEAR_ASSETS_NO_CHANNEL)
                if isinstance(target, discord.Interaction):
                    await target.followup.send(f"{Emojis.WARNING} {no_chan_msg}")
                else:
                    await target.send(f"{Emojis.WARNING} {no_chan_msg}")
                return

            # 3. Очищаем канал ресурсов с паузой между сообщениями (1.2 сек) во избежание 429
            from modules_utils.discord.discord_asset_storage import DiscordAssetStorage
            deleted_count = await DiscordAssetStorage.clear_storage(self.bot, batch_delay=1.2)
            if deleted_count is None:
                err_msg = BotStrings.CMD_CLEAR_ASSETS_ERROR.format(
                    error=BotStrings.CMD_CLEAR_ASSETS_INCOMPLETE
                )
                if isinstance(target, discord.Interaction):
                    await target.followup.send(f"{Emojis.FAILURE} {err_msg}")
                else:
                    await target.send(f"{Emojis.FAILURE} {err_msg}")
                return

            success_msg = BotStrings.CMD_CLEAR_ASSETS_SUCCESS.format(deleted=deleted_count)
            if isinstance(target, discord.Interaction):
                await target.followup.send(f"{Emojis.SUCCESS} {success_msg}")
            else:
                await target.send(f"{Emojis.SUCCESS} {success_msg}")

            # 4. Запускаем штатный перезапуск бота только после полной очистки
            reason = BotStrings.LOG_ADMIN_CLEAR_ASSETS_RESTART.format(author=author, username=username)
            safe_create_task(app.request_graceful_restart(reason, delay=2.0))

        except Exception as e:
            err_str = BotStrings.CMD_CLEAR_ASSETS_ERROR.format(error=str(e))
            if isinstance(target, discord.Interaction):
                await target.followup.send(f"{Emojis.FAILURE} {err_str}")
            else:
                await target.send(f"{Emojis.FAILURE} {err_str}")

    @commands.command(name="clear_assets", aliases=["maintenance_reset", "purge_assets", "reset_assets"])
    @commands.is_owner()
    async def clear_assets_prefix(self, ctx):
        """Останавливает модули, очищает служебный канал ассетов с задержкой и перезапускает бота (только для владельца)."""
        await self._execute_clear_assets(ctx, ctx.author)

    @app_commands.command(
        name="clear_assets",
        description=str(BotStrings.HELP_DESC_CLEAR_ASSETS)
    )
    async def clear_assets_slash(self, interaction: discord.Interaction):
        """Слэш-команда очистки канала ассетов и перезапуска бота."""
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.OWNER_ONLY_ERROR}",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=False)
        await self._execute_clear_assets(interaction, interaction.user)
