# modules/gaming/game_schedule/cog.py
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
from typing import Dict, Any, Optional, List, Tuple, Union
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import LogEmojis, ScheduleEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from log_system.redaction import sanitize_text
from modules_utils.discord.discord_utils import refresh_discord_files
from modules.gaming.game_schedule.rotation import (
    DEFAULT_LEGENDARY_ROTATION,
    DEFAULT_REFERENCE_DATE,
    get_current_reset_tuesday,
    get_current_legendary_mission,
    calculate_rotation_preview
)
from modules.gaming.game_schedule.database import GameScheduleDatabase
from modules.gaming.game_schedule.config import ScheduleConfigManager, DEFAULT_SCHEDULE_RULES
from modules.gaming.game_schedule.embeds import ScheduleEmbedBuilder
from modules.gaming.game_schedule.notifier import ScheduleNotifier
from modules.gaming.game_schedule.scheduler import ScheduleRunner
from modules.gaming.game_schedule.views import (
    SelectLegendaryView,
    SchedulePreviewActionView,
    ScheduleConfigView
)
from modules_utils.core.suppressed_log import log_suppressed_exception


async def schedule_event_id_autocomplete(
    interaction: discord.Interaction, current: str
) -> List[app_commands.Choice[str]]:
    """Динамические варианты event_id из загруженных правил расписания.

    Декоратор @app_commands.choices вычисляется на импорте, когда конфиг ещё не
    загружен, поэтому используется autocomplete с безопасным fallback на дефолтные правила.
    """
    cog = interaction.client.get_cog("GameScheduleModule") if interaction.client else None
    schedule = []
    if cog is not None:
        schedule = cog.config_manager.config.get("schedule", []) or []
    if not schedule:
        schedule = DEFAULT_SCHEDULE_RULES

    needle = (current or "").strip().lower()
    choices: List[app_commands.Choice[str]] = []
    seen = set()
    for item in schedule:
        if not isinstance(item, dict):
            continue
        event_id = str(item.get("id") or "").strip()
        if not event_id or event_id in seen:
            continue
        label = str(item.get("name") or item.get("title") or event_id)
        if needle and needle not in event_id.lower() and needle not in label.lower():
            continue
        seen.add(event_id)
        choices.append(app_commands.Choice(name=label[:100], value=event_id[:100]))
        if len(choices) >= 25:  # лимит Discord на количество вариантов
            break
    return choices


class GameScheduleModule(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = GameScheduleDatabase()
        self.config_manager = ScheduleConfigManager()
        self.notifier = ScheduleNotifier(self.bot, self.config_manager)
        self.runner = ScheduleRunner(self)

        self.config_manager.load_cache()
        self.config_manager.load_module_config()

    @staticmethod
    async def _send_followup(interaction: discord.Interaction, content: Optional[str] = None, **kwargs: Any) -> Any:
        """Все followup после ephemeral defer остаются видимыми только вызывающему."""
        kwargs["ephemeral"] = True
        return await interaction.followup.send(content, **kwargs)

    def reload_config(self) -> Dict[str, Any]:
        return self.config_manager.load_module_config()

    async def reload_config_async(self) -> Dict[str, Any]:
        return await self.config_manager.load_module_config_async()

    def get_config_embed_and_files(self) -> Tuple[discord.Embed, List[discord.File]]:
        return ScheduleEmbedBuilder.get_config_embed_and_files(
            self.config_manager.config,
            resolve_file_fn=self.config_manager.resolve_file,
        )

    def format_event_title(self, item: Dict[str, Any], target_dt: Optional[datetime] = None) -> str:
        return ScheduleEmbedBuilder.format_event_title(self.config_manager.config, item, target_dt)

    def build_event_embed_and_files(self, item: Dict[str, Any], target_dt: Optional[datetime] = None) -> Tuple[discord.Embed, List[discord.File]]:
        return ScheduleEmbedBuilder.build_event_embed_and_files(
            self.config_manager.config, item, target_dt, resolve_file_fn=self.config_manager.resolve_file
        )

    def build_event_embed(self, item: Dict[str, Any], target_dt: Optional[datetime] = None) -> discord.Embed:
        return ScheduleEmbedBuilder.build_event_embed(
            self.config_manager.config, item, target_dt, resolve_file_fn=self.config_manager.resolve_file
        )

    async def send_event_notification(self, item: Dict[str, Any], target_dt: Optional[datetime] = None) -> bool:
        return await self.notifier.send_event_notification(item, target_dt)

    async def send_week_schedule(self, delay_seconds: float = 3.0) -> Tuple[int, int, List[str]]:
        return await self.notifier.send_week_schedule(delay_seconds)

    async def _set_active_legendary_mission(self, mission_input: str) -> Tuple[bool, str, str, str]:
        """
        Устанавливает текущую легендарную миссию недели и пересчитывает точку отсчета для всей будущей ротации.
        Возвращает (success, selected_mission, reset_date_str, preview_text).
        """
        rotation = self.config_manager.config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION)
        clean_input = mission_input.strip()

        matched_idx = -1
        if clean_input.isdigit():
            idx = int(clean_input) - 1
            if 0 <= idx < len(rotation):
                matched_idx = idx

        if matched_idx == -1:
            for i, item in enumerate(rotation):
                if clean_input.lower() == item.lower():
                    matched_idx = i
                    break

        if matched_idx == -1:
            for i, item in enumerate(rotation):
                if clean_input.lower() in item.lower():
                    matched_idx = i
                    break

        if matched_idx == -1:
            current_mission = get_current_legendary_mission(
                rotation=rotation,
                ref_date_str=self.config_manager.config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE),
                start_index=self.config_manager.config.get("legendary_start_index", 0),
                override=self.config_manager.config.get("legendary_override"),
            )
            prompt = str(BotStrings.SCHEDULE_SELECT_PROMPT).format(mission=current_mission)
            return False, "", "", prompt

        selected_mission = rotation[matched_idx]
        reset_tuesday = get_current_reset_tuesday()
        keys = ("legendary_reference_date", "legendary_start_index", "legendary_override")
        previous = {key: self.config_manager.config.get(key) for key in keys}

        self.config_manager.config["legendary_reference_date"] = reset_tuesday.isoformat()
        self.config_manager.config["legendary_start_index"] = matched_idx
        self.config_manager.config["legendary_override"] = None
        if not await self.config_manager.save_module_config_async():
            self.config_manager.config.update(previous)
            return False, "", "", str(BotStrings.SCHEDULE_CONFIG_SAVE_FAILED)

        preview_text = calculate_rotation_preview(rotation, matched_idx, reset_tuesday)
        return True, selected_mission, reset_tuesday.strftime("%d.%m.%Y"), preview_text

    async def start(self):
        await self.runner.start()

    async def stop(self):
        await self.runner.stop()

    # =========================
    # КОМАНДЫ И ОБРАБОТКА ОШИБОК
    # =========================

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        """Обработчик ошибок слэш-команд модуля."""
        if isinstance(error, app_commands.errors.MissingPermissions):
            msg = f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_ERR_NO_ADMIN_SLASH}"
        elif isinstance(error, app_commands.errors.CommandOnCooldown):
            msg = f"{ScheduleEmojis.WARNING} {str(BotStrings.SCHEDULE_ERR_COOLDOWN).format(retry_after=error.retry_after)}"
        else:
            msg = f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_ERR_SLASH).format(error=error)}"
            await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_MSG.format(error=error), emoji=LogEmojis.ERROR)

        try:
            if interaction.response.is_done():
                await self._send_followup(interaction,msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/gaming/game_schedule/cog.py:cog_app_command_error")

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        """Обработчик ошибок префиксных команд модуля."""
        if isinstance(error, commands.MissingPermissions):
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_ERR_NO_ADMIN_PREFIX}")
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_ERR_MISSING_ARG).format(param=error.param.name)}")
        else:
            safe_error = sanitize_text(error)
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_ERR_PREFIX).format(error=safe_error)}")
            await send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_MSG_5979.format(error=error), emoji=LogEmojis.ERROR)

    @commands.Cog.listener()
    async def on_ready(self):
        """Вызывается при полной готовности бота."""
        await self.start()

    async def cog_unload(self):
        """Вызывается при выгрузке модуля."""
        await self.stop()

    @commands.command(name="schedule_set_legendary", aliases=["установить_легендарку", "set_legendary", "legendary_set", "легендарка"])
    @commands.has_permissions(administrator=True)
    async def schedule_set_legendary_cmd(self, ctx: commands.Context, *, mission_name: Optional[str] = None):
        """Префиксная команда установки текущей легендарной миссии недели."""
        if not mission_name or not mission_name.strip():
            view = SelectLegendaryView(self)
            curr_mission = get_current_legendary_mission(
                rotation=self.config_manager.config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION),
                ref_date_str=self.config_manager.config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE),
                start_index=self.config_manager.config.get("legendary_start_index", 0)
            )
            await ctx.send(
                content=f"{ScheduleEmojis.SEARCH} {str(BotStrings.SCHEDULE_SELECT_PROMPT).format(mission=curr_mission)}",
                view=view
            )
            return

        clean_input = mission_name.strip()
        if clean_input.lower() in ["авто", "auto", "сброс", "reset", "clear"]:
            previous_override = self.config_manager.config.get("legendary_override")
            self.config_manager.config["legendary_override"] = None
            if not await self.config_manager.save_module_config_async():
                self.config_manager.config["legendary_override"] = previous_override
                await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}")
                return
            curr_mission = get_current_legendary_mission(
                rotation=self.config_manager.config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION),
                ref_date_str=self.config_manager.config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE),
                start_index=self.config_manager.config.get("legendary_start_index", 0)
            )
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_OVERRIDE_CLEARED).format(mission=curr_mission)}")
            return

        success, selected_m, reset_date, preview_text = await self._set_active_legendary_mission(clean_input)
        if not success:
            await ctx.send(f"{ScheduleEmojis.ERROR} {preview_text}")
            return

        item = self.config_manager.get_schedule_item("legendary_mission")
        embed = self.build_event_embed(item) if item else None

        await ctx.send(
            content=(
                f"{ScheduleEmojis.SUCCESS} **{BotStrings.SCHEDULE_ROTATION_TITLE}**\n\n"
                f"{str(BotStrings.SCHEDULE_ROTATION_CURRENT).format(mission=selected_m)}\n"
                f"{str(BotStrings.SCHEDULE_ROTATION_RESET_TUE).format(reset_date=reset_date)}\n\n"
                f"**{BotStrings.SCHEDULE_ROTATION_PREVIEW_HEADER}**\n{preview_text}"
            ),
            embed=embed
        )

    @app_commands.command(name="schedule_set_legendary", description=str(BotStrings.HELP_DESC_SCHEDULE_SET_LEGENDARY))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(mission=str(BotStrings.SCHEDULE_PARAM_MISSION))
    @app_commands.choices(mission=[
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_1), value="1"),
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_2), value="2"),
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_3), value="3"),
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_4), value="4"),
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_5), value="5"),
        app_commands.Choice(name=str(BotStrings.SCHEDULE_CHOICE_MISSION_AUTO), value="авто")
    ])
    async def schedule_set_legendary_slash(self, interaction: discord.Interaction, mission: str):
        """Слэш-команда установки текущей легендарной миссии недели."""
        await interaction.response.defer(ephemeral=True)
        clean_input = mission.strip()
        if clean_input.lower() in ["авто", "auto", "сброс", "reset", "clear"]:
            previous_override = self.config_manager.config.get("legendary_override")
            self.config_manager.config["legendary_override"] = None
            if not await self.config_manager.save_module_config_async():
                self.config_manager.config["legendary_override"] = previous_override
                await self._send_followup(
                    interaction,
                    f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
                )
                return
            curr_mission = get_current_legendary_mission(
                rotation=self.config_manager.config.get("legendary_missions_rotation", DEFAULT_LEGENDARY_ROTATION),
                ref_date_str=self.config_manager.config.get("legendary_reference_date", DEFAULT_REFERENCE_DATE),
                start_index=self.config_manager.config.get("legendary_start_index", 0)
            )
            await self._send_followup(interaction,
                f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_OVERRIDE_CLEARED).format(mission=curr_mission)}"
            )
            return

        success, selected_m, reset_date, preview_text = await self._set_active_legendary_mission(clean_input)
        if not success:
            await self._send_followup(interaction, f"{ScheduleEmojis.ERROR} {preview_text}")
            return

        item = self.config_manager.get_schedule_item("legendary_mission")
        embed = self.build_event_embed(item) if item else None

        await self._send_followup(interaction,
            content=(
                f"{ScheduleEmojis.SUCCESS} **{BotStrings.SCHEDULE_ROTATION_TITLE}**\n\n"
                f"{str(BotStrings.SCHEDULE_ROTATION_CURRENT).format(mission=selected_m)}\n"
                f"{str(BotStrings.SCHEDULE_ROTATION_RESET_TUE).format(reset_date=reset_date)}\n\n"
                f"**{BotStrings.SCHEDULE_ROTATION_PREVIEW_HEADER}**\n{preview_text}"
            ),
            embed=embed
        )

    # --- Команды ручной отправки конкретных видов сообщений ---

    @commands.command(name="schedule_send_paradise", aliases=["отправить_рай", "paradise_send"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_paradise_cmd(self, ctx: commands.Context):
        """Ручная отправка сообщения: Сброс 'Потерянного рая'."""
        item = self.config_manager.get_schedule_item("paradise_reset")
        if not item:
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING_CONFIG).format(event_id='paradise_reset')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_PARADISE)}")
        else:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL}")

    @app_commands.command(name="schedule_send_paradise", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND_PARADISE))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_send_paradise_slash(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        item = self.config_manager.get_schedule_item("paradise_reset")
        if not item:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING).format(event_id='paradise_reset')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_PARADISE)}")
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL_SHORT}")

    @commands.command(name="schedule_send_legendary", aliases=["отправить_легендарку", "legendary_send"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_legendary_cmd(self, ctx: commands.Context):
        """Ручная отправка сообщения: Еженедельная Легендарная миссия."""
        item = self.config_manager.get_schedule_item("legendary_mission")
        if not item:
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING_CONFIG).format(event_id='legendary_mission')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_LEGENDARY)}")
        else:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL}")

    @app_commands.command(name="schedule_send_legendary", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND_LEGENDARY))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_send_legendary_slash(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        item = self.config_manager.get_schedule_item("legendary_mission")
        if not item:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING).format(event_id='legendary_mission')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_LEGENDARY)}")
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL_SHORT}")

    @commands.command(name="schedule_send_college", aliases=["отправить_колледж", "college_send"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_college_cmd(self, ctx: commands.Context):
        """Ручная отправка сообщения: Обновление Колледжа Kenly."""
        item = self.config_manager.get_schedule_item("college_reset")
        if not item:
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING_CONFIG).format(event_id='college_reset')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_COLLEGE)}")
        else:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL}")

    @app_commands.command(name="schedule_send_college", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND_COLLEGE))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_send_college_slash(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        item = self.config_manager.get_schedule_item("college_reset")
        if not item:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING).format(event_id='college_reset')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_COLLEGE)}")
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL_SHORT}")

    @commands.command(name="schedule_send_clan", aliases=["отправить_клан", "clan_send"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_clan_cmd(self, ctx: commands.Context):
        """Ручная отправка сообщения: Доступен контейнер за клан."""
        item = self.config_manager.get_schedule_item("clan_container")
        if not item:
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING_CONFIG).format(event_id='clan_container')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_CLAN)}")
        else:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL}")

    @app_commands.command(name="schedule_send_clan", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND_CLAN))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_send_clan_slash(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        item = self.config_manager.get_schedule_item("clan_container")
        if not item:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_MISSING).format(event_id='clan_container')}")
            return
        success = await self.send_event_notification(item)
        if success:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_SUCCESS).format(title=BotStrings.SCHEDULE_EVENT_TITLE_CLAN)}")
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_FAIL_SHORT}")

    @commands.command(name="schedule_preview", aliases=["превью_расписания", "schedule_view"])
    @commands.has_permissions(administrator=True)
    async def schedule_preview_cmd(self, ctx: commands.Context, event_id: Optional[str] = None):
        """Префиксная команда для предпросмотра карточки события из расписания."""
        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        if event_id:
            target_item = self.config_manager.get_schedule_item(event_id)
            if not target_item:
                await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=sanitize_text(event_id))}")
                return
            embed, files = self.build_event_embed_and_files(target_item)
            view = SchedulePreviewActionView(self, target_item.get("id", ""))
            await ctx.send(
                content=f"{ScheduleEmojis.SEARCH} {str(BotStrings.SCHEDULE_PREVIEW_CARD).format(event_id=target_item.get('id'))}",
                embed=embed,
                files=refresh_discord_files(files) or discord.utils.MISSING,
                view=view
            )
        else:
            for item in schedule:
                e_id = item.get("id", "")
                embed, files = self.build_event_embed_and_files(item)
                view = SchedulePreviewActionView(self, e_id)
                await ctx.send(
                    content=f"{ScheduleEmojis.SEARCH} {str(BotStrings.SCHEDULE_PREVIEW_CARD).format(event_id=e_id)}",
                    embed=embed,
                    files=refresh_discord_files(files) or discord.utils.MISSING,
                    view=view
                )

    @app_commands.command(name="schedule_preview", description=str(BotStrings.HELP_DESC_SCHEDULE_PREVIEW))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(event_id=str(BotStrings.SCHEDULE_PARAM_EVENT_PREVIEW))
    @app_commands.autocomplete(event_id=schedule_event_id_autocomplete)
    async def schedule_preview_slash(self, interaction: discord.Interaction, event_id: Optional[str] = None):
        """Слэш-команда для предпросмотра оформления события из расписания."""
        await interaction.response.defer(ephemeral=True)
        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        if event_id:
            target_item = self.config_manager.get_schedule_item(event_id)
            if not target_item:
                await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=sanitize_text(event_id))}")
                return
        else:
            target_item = schedule[0]

        e_id = target_item.get("id", "")
        embed, files = self.build_event_embed_and_files(target_item)
        view = SchedulePreviewActionView(self, e_id)
        await self._send_followup(interaction,
            content=f"{ScheduleEmojis.SEARCH} {str(BotStrings.SCHEDULE_PREVIEW_CARD).format(event_id=e_id)}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING,
            view=view
        )

    @commands.command(name="schedule_send", aliases=["отправить_расписание", "schedule_test"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_cmd(self, ctx: commands.Context, event_id: Optional[str] = None):
        """Префиксная команда для принудительной отправки события из расписания."""
        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        target_item = self.config_manager.get_schedule_item(event_id) if event_id else schedule[0]
        if event_id and not target_item:
            safe_event_id = sanitize_text(event_id)
            await ctx.send(
                f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=safe_event_id)}"
            )
            return

        success = await self.send_event_notification(target_item)
        if success:
            await ctx.send(f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_EVENT_OK).format(event_id=target_item.get('id'))}")
        else:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_EVENT_FAIL}")

    @app_commands.command(name="schedule_send", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(event_id=str(BotStrings.SCHEDULE_PARAM_EVENT))
    @app_commands.autocomplete(event_id=schedule_event_id_autocomplete)
    async def schedule_send_slash(self, interaction: discord.Interaction, event_id: Optional[str] = None):
        """Слэш-команда принудительной отправки тестового сообщения расписания."""
        await interaction.response.defer(ephemeral=True)

        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        target_item = self.config_manager.get_schedule_item(event_id) if event_id else schedule[0]
        if event_id and not target_item:
            safe_event_id = sanitize_text(event_id)
            await self._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=safe_event_id)}",
            )
            return

        success = await self.send_event_notification(target_item)
        if success:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_EVENT_OK).format(event_id=target_item.get('id'))}")
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_SEND_EVENT_FAIL}")

    @commands.command(name="schedule_send_week", aliases=["отправить_неделю", "schedule_send_all"])
    @commands.has_permissions(administrator=True)
    async def schedule_send_week_cmd(self, ctx: commands.Context):
        """Префиксная команда для отправки всех активных событий расписания текущей недели одной командой."""
        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        status_msg = await ctx.send(f"{ScheduleEmojis.INFO} {BotStrings.SCHEDULE_SEND_WEEK_START}")
        sent_count, total, failed_titles = await self.send_week_schedule()

        if failed_titles:
            failed_list = ", ".join(f"`{t}`" for t in failed_titles)
            await status_msg.edit(content=(
                f"{ScheduleEmojis.WARNING} {str(BotStrings.SCHEDULE_SEND_WEEK_PARTIAL).format(sent=sent_count, total=total, failed=failed_list)}"
            ))
        else:
            await status_msg.edit(content=f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_WEEK_OK).format(sent=sent_count, total=total)}")

    @app_commands.command(name="schedule_send_week", description=str(BotStrings.HELP_DESC_SCHEDULE_SEND_WEEK))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_send_week_slash(self, interaction: discord.Interaction):
        """Слэш-команда для отправки всех активных событий расписания текущей недели."""
        await interaction.response.defer(ephemeral=True)

        schedule = self.config_manager.config.get("schedule", [])
        if not schedule:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_EMPTY}")
            return

        sent_count, total, failed_titles = await self.send_week_schedule()

        if failed_titles:
            failed_list = ", ".join(f"`{t}`" for t in failed_titles)
            await self._send_followup(interaction,
                f"{ScheduleEmojis.WARNING} {str(BotStrings.SCHEDULE_SEND_WEEK_PARTIAL).format(sent=sent_count, total=total, failed=failed_list)}"
            )
        else:
            await self._send_followup(interaction,f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_SEND_WEEK_OK).format(sent=sent_count, total=total)}")

    @commands.command(name="schedule_config", aliases=["настройка_расписания", "schedule_setup"])
    @commands.has_permissions(administrator=True)
    async def schedule_config_cmd(self, ctx: commands.Context):
        """Префиксная команда просмотра и настройки параметров игрового расписания."""
        embed, files = self.get_config_embed_and_files()
        view = ScheduleConfigView(self)
        await ctx.send(embed=embed, files=refresh_discord_files(files) or discord.utils.MISSING, view=view)

    @app_commands.command(name="schedule_config", description=str(BotStrings.HELP_DESC_SCHEDULE_CONFIG))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        auto_publish=str(BotStrings.SCHEDULE_PARAM_AUTO_PUBLISH),
        webhook_url=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_URL),
        webhook_username=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_USERNAME),
        webhook_avatar_url=str(BotStrings.SCHEDULE_PARAM_WEBHOOK_AVATAR),
        author_name=str(BotStrings.SCHEDULE_PARAM_AUTHOR),
        footer_text=str(BotStrings.SCHEDULE_PARAM_FOOTER),
        color=str(BotStrings.SCHEDULE_PARAM_COLOR),
        channel=str(BotStrings.SCHEDULE_PARAM_CHANNEL),
        ping_role=str(BotStrings.SCHEDULE_PARAM_PING_ROLE)
    )
    async def schedule_config_slash(
        self,
        interaction: discord.Interaction,
        auto_publish: Optional[bool] = None,
        webhook_url: Optional[str] = None,
        webhook_username: Optional[str] = None,
        webhook_avatar_url: Optional[str] = None,
        author_name: Optional[str] = None,
        footer_text: Optional[str] = None,
        color: Optional[str] = None,
        channel: Optional[Union[discord.TextChannel, discord.Thread]] = None,
        ping_role: Optional[discord.Role] = None
    ):
        """Слэш-команда настройки параметров вебхука и канала игрового расписания."""
        await interaction.response.defer(ephemeral=True)
        guild_perms = getattr(interaction.user, "guild_permissions", None)
        if not guild_perms or not guild_perms.administrator:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_NO_PERMS}")
            return

        previous_config = deepcopy(self.config_manager.config)
        updated = False
        if auto_publish is not None:
            self.config_manager.config["auto_publish"] = auto_publish
            updated = True
        if webhook_url is not None:
            self.config_manager.config["webhook_url"] = webhook_url.strip()
            updated = True
        if webhook_username is not None:
            self.config_manager.config["webhook_username"] = webhook_username.strip()
            updated = True
        if webhook_avatar_url is not None:
            self.config_manager.config["webhook_avatar_url"] = webhook_avatar_url.strip()
            updated = True
        if author_name is not None:
            self.config_manager.config["author_name"] = author_name.strip()
            updated = True
        if footer_text is not None:
            self.config_manager.config["footer_text"] = footer_text.strip()
            updated = True
        if color is not None:
            self.config_manager.config["color"] = color.strip()
            updated = True
        if channel is not None:
            self.config_manager.config["channel_id"] = channel.id
            updated = True
        if ping_role is not None:
            self.config_manager.config["ping_role_id"] = ping_role.id
            updated = True

        if updated:
            if not await self.config_manager.save_module_config_async():
                self.config_manager.config.clear()
                self.config_manager.config.update(previous_config)
                await self._send_followup(
                    interaction,
                    f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
                )
                return
            if self.bot and self.bot.is_ready():
                try:
                    await self.config_manager.ensure_webhook(self.bot)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/gaming/game_schedule/cog.py:schedule_config_slash")

        embed, files = self.get_config_embed_and_files()
        view = ScheduleConfigView(self)
        msg = f"{ScheduleEmojis.SUCCESS} {BotStrings.SCHEDULE_CONFIG_UPDATED}" if updated else f"{ScheduleEmojis.GEAR} {BotStrings.SCHEDULE_CONFIG_CURRENT}"
        await self._send_followup(interaction,content=msg, embed=embed, files=refresh_discord_files(files) or discord.utils.MISSING, view=view)

    @commands.command(name="schedule_reload", aliases=["перезагрузить_расписание", "reload_schedule"])
    @commands.has_permissions(administrator=True)
    async def schedule_reload_cmd(self, ctx: commands.Context):
        """Перезагружает конфигурацию расписания и все индивидуальные JSON правила из папки."""
        await self.config_manager.load_module_config_async()
        embed, files = self.get_config_embed_and_files()
        rules_count = len(self.config_manager.config.get("schedule", []))
        await ctx.send(
            content=f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_RELOAD_OK).format(count=rules_count)}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING
        )

    @app_commands.command(name="schedule_reload", description=str(BotStrings.HELP_DESC_SCHEDULE_RELOAD))
    @app_commands.checks.has_permissions(administrator=True)
    async def schedule_reload_slash(self, interaction: discord.Interaction):
        """Слэш-команда перезагрузки конфигурации расписания."""
        await interaction.response.defer(ephemeral=True)
        await self.config_manager.load_module_config_async()
        embed, files = self.get_config_embed_and_files()
        rules_count = len(self.config_manager.config.get("schedule", []))
        await self._send_followup(interaction,
            content=f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_RELOAD_OK).format(count=rules_count)}",
            embed=embed,
            files=refresh_discord_files(files) or discord.utils.MISSING
        )

    @commands.command(name="schedule_set_event_role", aliases=["установить_роль_события", "schedule_role", "event_role"])
    @commands.has_permissions(administrator=True)
    async def schedule_set_event_role_cmd(self, ctx: commands.Context, event_id: str, role: Optional[discord.Role] = None):
        """Префиксная команда для установки индивидуальной роли для конкретного события."""
        item = self.config_manager.get_schedule_item(event_id)
        if not item:
            await ctx.send(f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=sanitize_text(event_id))}")
            return

        previous_role = item.get("ping_role_id")
        if role:
            item["ping_role_id"] = role.id
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_SET).format(event_id=item.get('id'), role=role.mention)}"
        else:
            item["ping_role_id"] = None
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_CLEARED).format(event_id=item.get('id'))}"
        if not await self.config_manager.save_module_config_async():
            item["ping_role_id"] = previous_role
            await ctx.send(f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}")
            return
        await ctx.send(msg_text)

    @app_commands.command(name="schedule_set_event_role", description=str(BotStrings.HELP_DESC_SCHEDULE_SET_EVENT_ROLE))
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        event_id=str(BotStrings.SCHEDULE_PARAM_EVENT),
        role=str(BotStrings.SCHEDULE_PARAM_ROLE_RESET)
    )
    @app_commands.autocomplete(event_id=schedule_event_id_autocomplete)
    async def schedule_set_event_role_slash(
        self,
        interaction: discord.Interaction,
        event_id: str,
        role: Optional[discord.Role] = None
    ):
        """Слэш-команда установки индивидуальной роли события."""
        await interaction.response.defer(ephemeral=True)
        item = self.config_manager.get_schedule_item(event_id)
        if not item:
            await self._send_followup(interaction,f"{ScheduleEmojis.ERROR} {str(BotStrings.SCHEDULE_EVENT_NOT_FOUND).format(event_id=sanitize_text(event_id))}")
            return

        previous_role = item.get("ping_role_id")
        if role:
            item["ping_role_id"] = role.id
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_SET).format(event_id=item.get('id'), role=role.mention)}"
        else:
            item["ping_role_id"] = None
            msg_text = f"{ScheduleEmojis.SUCCESS} {str(BotStrings.SCHEDULE_ROLE_CLEARED).format(event_id=item.get('id'))}"
        if not await self.config_manager.save_module_config_async():
            item["ping_role_id"] = previous_role
            await self._send_followup(
                interaction,
                f"{ScheduleEmojis.ERROR} {BotStrings.SCHEDULE_CONFIG_SAVE_FAILED}",
            )
            return
        await self._send_followup(interaction, msg_text)


async def setup(bot):
    cog = GameScheduleModule(bot)
    await bot.add_cog(cog)
    if hasattr(bot, 'app'):
        bot.app.game_schedule_module = cog
