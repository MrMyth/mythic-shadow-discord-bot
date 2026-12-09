# modules/discord_features/commands/status_commands.py
import asyncio
import os
import json
from datetime import datetime
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import LogEmojis, StartupEmojis, Emojis, EmojisFields, StatusEmojis, LiveEmojis
from constants.strings import BotStrings
from modules_utils.system.stats_manager import stats_manager
from modules_utils.core.color_utils import hex_to_color_int, parse_color_to_int
from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
from modules_utils.core.async_utils import safe_create_task
from log_system.logger_helper import send_to_any_log
from settings.config import Config
from settings.data_files import Files
from modules_utils.core.suppressed_log import log_suppressed_exception


# Кэш аватаров VK-групп для /status: без него каждый вызов команды делал
# по одному HTTP-запросу на монитор (N сетевых задержек + риск 429)
_AVATAR_CACHE: dict = {}
_AVATAR_TTL_SECONDS = 1800.0


class StatusCommandsMixin:
    """Миксин команд мониторинга статуса бота, метрик модулей и управления профилем/присутствием."""

    def _load_status_config(self):
        """Загружает настройки эмбеда статуса из JSON."""
        config_path = Files.STATUS_CONFIG_PATH
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    self.status_config = json.load(f)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_STATUS_COMMANDS_COMMANDS_ERROR_LOADING_STATUS_CONFIG.format(e=e), emoji=LogEmojis.ERROR))
                self.status_config = {}
        else:
            self.status_config = {}

    @commands.command(name="status", aliases=["статус", "bot_status"])
    async def status_cmd(self, ctx: commands.Context):
        """Префиксная команда статуса."""
        await self._send_status(ctx)

    @app_commands.command(name="status", description=str(BotStrings.CMD_STATUS_DESC))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def status(self, interaction: discord.Interaction):
        """Слэш-команда статуса."""
        await interaction.response.defer(thinking=True)
        await self._send_status(interaction)

    @commands.command(name="health", aliases=["здоровье", "bot_health"])
    async def health_cmd(self, ctx: commands.Context):
        """Префиксная команда health."""
        await self._send_health(ctx)

    @app_commands.command(name="health", description=str(BotStrings.CMD_HEALTH_DESC))
    @app_commands.checks.cooldown(1, 10.0, key=lambda i: (i.guild_id, i.user.id))
    async def health(self, interaction: discord.Interaction):
        """Слэш-команда health."""
        await interaction.response.defer(ephemeral=True)
        await self._send_health(interaction)

    async def _send_status(self, target):
        if isinstance(target, discord.Interaction) and not target.response.is_done():
            await target.response.defer(thinking=True)

        # get_stats собирает метрики синхронно (включая обращения к состоянию
        # других подсистем): в async-команде выполняем его в отдельном потоке.
        stats = await asyncio.to_thread(stats_manager.get_stats)
        
        # Получаем статистику постов за 24 часа и 7 дней
        posts_24h = 0
        posts_7d = 0
        try:
            from modules.integrations.vk_wall.database_wall import get_post_counts
            counts = await get_post_counts()
            posts_24h = counts.get("24h", 0)
            posts_7d = counts.get("7d", 0)
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/discord_features/commands/status_commands.py:_send_status")

        # Данные для подстановки
        replacements = {
            "uptime": stats["uptime"],
            "queue_size": str(stats.get("queue_size", 0)),
            "errors": str(stats["errors"]),
            "processed_posts": str(stats["processed_posts"]),
            "processed_streams": str(stats["processed_streams"]),
            "processed_videos": str(stats["processed_videos"]),
            "processed_assets": str(stats["processed_assets"]),
            "posts_24h": str(posts_24h),
            "posts_7d": str(posts_7d),
            "avg_processing_time": f"{stats.get('avg_processing_time', stats.get('avg_processing_time_ms', 0.0) / 1000.0):.2f}s",
            "circuit_breakers_triggered": str(stats.get('circuit_breakers_triggered', 0)),
            "start_time": f"{stats['start_time']} ({stats.get('timezone_human')})" if stats.get('timezone_human') else stats["start_time"],
            "emoji_info": Emojis.INFO,
            "emoji_success": Emojis.SUCCESS,
            "emoji_error": Emojis.ERROR,
            "emoji_processed": LogEmojis.PROCESSED,
            "emoji_uptime": LogEmojis.UPTIME,
            "emoji_queue": Emojis.PROCESSED,
            "emoji_start": LogEmojis.STARTUP,
            "emoji_posts": StartupEmojis.POSTS,
            "emoji_videos": Emojis.VIDEO,
            "emoji_streams": StartupEmojis.STREAMERS,
            "emoji_assets": StartupEmojis.COVER_PREVIEW,
            "emoji_status": LogEmojis.BOT_STATUS,
            "emoji_online": StatusEmojis.ONLINE,
            "emoji_offline": StatusEmojis.OFFLINE
        }

        # Кастомизация через JSON
        cfg = getattr(self, "status_config", {}).get("embed", {})
        
        def _fmt(text):
            if not isinstance(text, str):
                return text
            for k, v in replacements.items():
                text = text.replace(f"{{{k}}}", v)
            return text

        title = _fmt(cfg.get("title", f"{LogEmojis.INFO} {BotStrings.CMD_STATUS_BOT_TITLE}"))
        description = _fmt(cfg.get("description", ""))
        color_hex = cfg.get("color")
        if color_hex:
            color = hex_to_color_int(color_hex)
        else:
            color = parse_color_to_int(Config.EMBED_COLOR, 0x4568DC)
        
        embed = discord.Embed(
            title=title,
            description=description,
            color=color,
            timestamp=discord.utils.utcnow()
        )
        
        raw_thumb = get_embed_visual(cfg, "thumbnail_url")
        if raw_thumb:
            t_url = resolve_asset_url(_fmt(raw_thumb))
            if t_url:
                embed.set_thumbnail(url=t_url)

        raw_image = get_embed_visual(cfg, "image_url")
        if raw_image:
            i_url = resolve_asset_url(_fmt(raw_image))
            if i_url:
                embed.set_image(url=i_url)

        author_name = get_embed_visual(cfg, "author_name")
        if author_name:
            raw_a_icon = _fmt(get_embed_visual(cfg, "author_icon_url") or "")
            a_icon = resolve_asset_url(raw_a_icon) if raw_a_icon else None
            raw_a_url = _fmt(get_embed_visual(cfg, "author_url") or "")
            embed.set_author(
                name=_fmt(author_name),
                icon_url=a_icon or None,
                url=raw_a_url or None,
            )

        raw_f_icon = _fmt(get_embed_visual(cfg, "footer_icon_url") or "")
        f_icon = resolve_asset_url(raw_f_icon) if raw_f_icon else None
        embed.set_footer(
            text=_fmt(get_embed_visual(cfg, "footer_text") or f"{BotStrings.CMD_STATUS_BOT_TITLE} • {BotStrings.DEFAULT_FOOTER_TEXT}"),
            icon_url=f_icon or None
        )

        # Fields from Config
        sections = cfg.get("sections", {})
        
        # Main Stats (Fields list)
        main_stats = sections.get("main_stats", {})
        if main_stats.get("fields"):
            for field in main_stats["fields"]:
                embed.add_field(
                    name=_fmt(field.get("name", "---")),
                    value=_fmt(field.get("value", "---")),
                    inline=field.get("inline", True)
                )
        else:
            # Fallback if no config
            embed.add_field(name=f"{EmojisFields.DURATION} {BotStrings.CMD_STATUS_UPTIME}", value=stats["uptime"], inline=True)
            embed.add_field(name=f"{Emojis.PROCESSED} {BotStrings.CMD_STATUS_QUEUE}", value=str(stats.get("queue_size", 0)), inline=True)
            embed.add_field(name=f"{Emojis.WARNING} {BotStrings.CMD_STATUS_ERRORS}", value=str(stats["errors"]), inline=True)
            embed.add_field(name=f"{Emojis.EVENT} {BotStrings.CMD_STATUS_START_TIME}", value=stats["start_time"], inline=False)

        # Content Stats (Value text)
        content_stats = sections.get("content_stats", {})
        if content_stats.get("value"):
            embed.add_field(
                name=_fmt(content_stats.get("title", str(BotStrings.CMD_STATUS_PROCESSED))),
                value=_fmt(content_stats["value"]),
                inline=False
            )
        else:
            avg_sec = stats.get("avg_processing_time", stats.get("avg_processing_time_ms", 0.0) / 1000.0)
            summary = BotStrings.CMD_STATUS_PROCESSED_SUMMARY.format(
                posts_icon=StartupEmojis.POSTS,
                posts=stats["processed_posts"],
                posts_24h=posts_24h,
                posts_7d=posts_7d,
                time_icon=Emojis.TIME_REMAINING,
                avg_time=f"{avg_sec:.2f}",
                plug_icon=Emojis.PLUG,
                cb_triggered=stats.get("circuit_breakers_triggered", 0),
                video_icon=Emojis.VIDEO,
                videos=stats["processed_videos"],
                stream_icon=LiveEmojis.STREAM_START,
                streams=stats["processed_streams"],
                sticker_icon=Emojis.STICKER,
                assets=stats["processed_assets"],
            )
            embed.add_field(name=str(BotStrings.CMD_STATUS_PROCESSED_TITLE), value=summary, inline=False)

        # Monitors Detail Embeds
        monitor_embeds = []
        app = getattr(self.bot, "app", None)
        if app:
            managers = [
                ("VK Wall", getattr(app, "vk_wall_manager", None)),
                ("VK Live", getattr(app, "vk_live_manager", None)),
                ("YouTube", getattr(app, "youtube_manager", None)),
                ("Rutube", getattr(app, "rutube_manager", None)),
                ("Twitch", getattr(app, "twitch_live_manager", None)),
                ("Kick", getattr(app, "kick_live_manager", None)),
                ("VK.com", getattr(app, "vk_com_live_manager", None)),
                ("GoodGame", getattr(app, "goodgame_live_manager", None)),
                ("VK Assets", getattr(app, "vk_asset_manager", None))
            ]
            for platform, manager in managers:
                if manager and hasattr(manager, "monitors"):
                    for pid, monitor in manager.monitors.items():
                        mon_embed = await self._create_monitor_embed(platform, pid, monitor)
                        monitor_embeds.append(mon_embed)

        from modules_utils.core.url_utils import clean_embed_urls
        clean_embed_urls(embed)

        if isinstance(target, discord.Interaction):
            await target.edit_original_response(embed=embed)
            if monitor_embeds:
                for i in range(0, len(monitor_embeds), 5):
                    chunk = monitor_embeds[i:i+5]
                    await target.followup.send(embeds=chunk)
        else:
            await target.send(embed=embed)
            if monitor_embeds:
                for i in range(0, len(monitor_embeds), 5):
                    chunk = monitor_embeds[i:i+5]
                    await target.send(embeds=chunk)

    async def _send_health(self, target):
        if isinstance(target, discord.Interaction) and not target.response.is_done():
            await target.response.defer(ephemeral=True)

        stats = await asyncio.to_thread(stats_manager.get_stats)
        health = dict(stats.get("health") or {})
        try:
            from modules_utils.discord.event_manager import EventManager
            await EventManager.ensure_state_loaded()
            health["event_manager_active"] = len(getattr(EventManager, "_active_events", {}) or {})
        except Exception:
            pass
        gateway_up = health.get("gateway_up")
        scheduler_stopped = health.get("scheduler_tasks_stopped") or []
        logger_ok = health.get("discord_logger_available")
        eventsub = health.get("eventsub") or {}
        silence_alerts = health.get("silence_alerts") or []
        event_manager_active = health.get("event_manager_active", 0)

        issues = []
        if gateway_up is False:
            issues.append(str(BotStrings.CMD_HEALTH_GATEWAY))
        if scheduler_stopped:
            issues.append(str(BotStrings.CMD_HEALTH_SCHEDULER))
        if logger_ok is False:
            issues.append(str(BotStrings.CMD_HEALTH_DISCORD_LOGGER))
        if silence_alerts:
            issues.append(str(BotStrings.CMD_HEALTH_SILENCE))

        color = 0x2ECC71 if not issues else 0xFF9900
        embed = discord.Embed(
            title=f"{LogEmojis.BOT_STATUS} {BotStrings.CMD_HEALTH_TITLE}",
            color=color,
            timestamp=discord.utils.utcnow(),
        )

        gw_text = str(BotStrings.VALUE_UNKNOWN)
        if gateway_up is True:
            gw_text = f"{Emojis.SUCCESS} {BotStrings.STATUS_ONLINE}"
        elif gateway_up is False:
            gw_text = f"{Emojis.FAILURE} {BotStrings.STATUS_OFFLINE}"
        lat = health.get("gateway_latency_ms")
        if lat is not None:
            gw_text += f" ({lat} ms)"
        embed.add_field(name=str(BotStrings.CMD_HEALTH_GATEWAY), value=gw_text, inline=True)

        sched_total = health.get("scheduler_tasks_total", 0)
        sched_val = f"{Emojis.SUCCESS} {sched_total}"
        if scheduler_stopped:
            names = ", ".join(str(x) for x in scheduler_stopped[:5])
            more = "" if len(scheduler_stopped) <= 5 else f" (+{len(scheduler_stopped)-5})"
            sched_val = f"{Emojis.WARNING} {len(scheduler_stopped)}/{sched_total}: {names}{more}"
        embed.add_field(name=str(BotStrings.CMD_HEALTH_SCHEDULER), value=sched_val, inline=False)

        logger_val = str(BotStrings.VALUE_UNKNOWN)
        unavailable = getattr(BotStrings, "CMD_HEALTH_UNAVAILABLE", str(BotStrings.STATUS_OFFLINE))
        if logger_ok is True:
            logger_val = f"{Emojis.SUCCESS} {BotStrings.CMD_HEALTH_OK}"
        elif logger_ok is False:
            logger_val = f"{Emojis.FAILURE} {unavailable}"
        embed.add_field(name=str(BotStrings.CMD_HEALTH_DISCORD_LOGGER), value=logger_val, inline=True)

        if eventsub:
            es_ok = eventsub.get("connected")
            es_val = f"{Emojis.SUCCESS} {BotStrings.STATUS_ONLINE}" if es_ok else f"{Emojis.WARNING} {BotStrings.STATUS_OFFLINE}"
            counts_format = getattr(BotStrings, "CMD_HEALTH_EVENTSUB_COUNTS", "{subs} / {monitors}")
            es_val += " | " + str(counts_format.format(
                subs=eventsub.get("subscribed_count", 0),
                monitors=eventsub.get("monitors_count", 0),
            ))
        else:
            es_val = str(BotStrings.VALUE_UNKNOWN)
        embed.add_field(name=str(BotStrings.CMD_HEALTH_EVENTSUB), value=es_val, inline=False)

        if silence_alerts:
            s_val = f"{Emojis.WARNING} " + ", ".join(str(x) for x in silence_alerts[:8])
            if len(silence_alerts) > 8:
                s_val += f" (+{len(silence_alerts)-8})"
        else:
            s_val = f"{Emojis.SUCCESS} {BotStrings.CMD_HEALTH_OK}"
        embed.add_field(name=str(BotStrings.CMD_HEALTH_SILENCE), value=s_val, inline=False)

        embed.add_field(name=str(BotStrings.CMD_HEALTH_EVENTS), value=str(event_manager_active), inline=True)
        embed.add_field(
            name=str(BotStrings.CMD_HEALTH_ISSUES),
            value=", ".join(issues) if issues else str(BotStrings.CMD_HEALTH_OK),
            inline=True,
        )

        from modules_utils.core.url_utils import clean_embed_urls
        clean_embed_urls(embed)
        if isinstance(target, discord.Interaction):
            await target.edit_original_response(embed=embed)
        else:
            await target.send(embed=embed)

    async def _create_monitor_embed(self, platform: str, pid: str, monitor) -> discord.Embed:
        """Создает красивый и подробный Embed для статуса конкретного монитора."""
        from modules_utils.net.vk_api_client import VKApiClient
        
        # Получаем данные о статусе
        status_data = {}
        if hasattr(monitor, "get_status"):
            try:
                status_data = monitor.get_status()
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/commands/status_commands.py:_create_monitor_embed")

        # Идентификация источника
        config = getattr(monitor, "config", getattr(monitor, "group_config", {}))
        name = status_data.get("group_name") or config.get("name") or pid
        
        # Определение статуса и circuit breaker
        is_running = status_data.get("running", getattr(monitor, "is_running", False))
        is_circuit_open = status_data.get("circuit_open", False)
        
        if not is_running:
            color = 0xFF4F4F
            status_text = f"{Emojis.CLOSED} {BotStrings.CMD_STATUS_DISABLED}"
        elif is_circuit_open:
            color = 0xFF9900
            status_text = f"{LogEmojis.CRITICAL} {BotStrings.CMD_STATUS_PAUSED}"
        else:
            color = 0x2ECC71
            status_text = f"{Emojis.OPEN} {BotStrings.CMD_STATUS_ACTIVE}"

        embed = discord.Embed(
            title=f"{platform}: {name}",
            color=color,
            timestamp=discord.utils.utcnow()
        )
        
        # Поля основной информации
        embed.add_field(name=str(BotStrings.CMD_STATUS_ID_SOURCE), value=f"`{pid}`", inline=True)
        if status_data.get("group_id"):
            embed.add_field(name=str(BotStrings.CMD_STATUS_ID_GROUP), value=f"`{status_data['group_id']}`", inline=True)
        embed.add_field(name=str(BotStrings.CMD_STATUS_CURRENT), value=status_text, inline=True)

        # Статистика элементов
        proc_count = status_data.get("processed_count", getattr(monitor, "processed_count", 0))
        err_count = status_data.get("error_count", getattr(monitor, "error_count", 0))
        embed.add_field(name=str(BotStrings.CMD_STATUS_PROCESSED), value=f"{Emojis.SUCCESS} {proc_count}", inline=True)
        embed.add_field(name=str(BotStrings.CMD_STATUS_ERRORS_ALL), value=f"{Emojis.FAILURE} {err_count}", inline=True)
        
        # Ошибки подряд (consecutive errors)
        consecutive_errs = status_data.get("consecutive_errors", getattr(monitor, "_consecutive_errors", 0))
        embed.add_field(name=str(BotStrings.CMD_STATUS_CONSECUTIVE_ERRORS), value=f"{Emojis.WARNING} {consecutive_errs}" if consecutive_errs > 0 else f"0 {Emojis.SUCCESS}", inline=True)

        # Тайминги проверок
        last_check = status_data.get("last_check", getattr(monitor, "last_check_time", None))
        last_success = status_data.get("last_success", getattr(monitor, "last_success_time", None))
        
        def fmt_time(t):
            if not t:
                return str(BotStrings.CMD_STATUS_NEVER)
            if isinstance(t, datetime):
                return f"<t:{int(t.timestamp())}:R>"
            return str(t)

        embed.add_field(name=str(BotStrings.CMD_STATUS_LAST_CHECK), value=fmt_time(last_check), inline=True)
        embed.add_field(name=str(BotStrings.CMD_STATUS_LAST_SUCCESS), value=fmt_time(last_success), inline=True)

        # Адаптивный интервал (Interval Multiplier)
        mult = status_data.get("interval_multiplier", getattr(monitor, "_interval_multiplier", 1.0))
        if mult != 1.0:
            base_interval = getattr(monitor, "check_interval", None)
            if base_interval is None:
                base_interval = config.get("check_interval", 300)
            try:
                base_interval = int(base_interval)
            except (TypeError, ValueError):
                base_interval = 300
            if base_interval <= 0:
                base_interval = 300
            effective_interval = int(base_interval * mult)
            embed.add_field(
                name=str(BotStrings.CMD_STATUS_ADAPTIVE_INTERVAL),
                value=BotStrings.CMD_STATUS_ADAPTIVE_VALUE.format(
                    emoji=Emojis.SEARCH, mult=f"{mult:.1f}", effective=effective_interval, base=base_interval
                ),
                inline=False
            )
        else:
            embed.add_field(
                name=str(BotStrings.CMD_STATUS_ADAPTIVE_INTERVAL),
                value=BotStrings.CMD_STATUS_ADAPTIVE_STANDARD_VALUE.format(
                    emoji=Emojis.SEARCH, standard=BotStrings.CMD_STATUS_STANDARD
                ),
                inline=True
            )

        # Сообщение о последней ошибке, если есть
        last_err = status_data.get("last_error_msg", getattr(monitor, "last_error_msg", None))
        if last_err:
            embed.add_field(name=str(BotStrings.CMD_STATUS_LAST_ERROR), value=f"```\n{last_err[:900]}\n```", inline=False)
            
        # Аватар (с кэшем на 30 минут)
        avatar_url = None
        group_id = status_data.get("group_id") or config.get("id")
        if group_id and platform == "VK Wall":
            import time as _time
            cache_key = str(group_id)
            cached = _AVATAR_CACHE.get(cache_key)
            if cached and (_time.monotonic() - cached[0]) < _AVATAR_TTL_SECONDS:
                avatar_url = cached[1]
            else:
                try:
                    avatar_url = await VKApiClient.get_group_avatar(group_id, token=config.get("vk_token"))
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/commands/status_commands.py:_create_monitor_embed")
                if avatar_url:
                    _AVATAR_CACHE[cache_key] = (_time.monotonic(), avatar_url)

        if not avatar_url:
            avatar_url = get_embed_visual(config, "author_icon_url") or get_embed_visual(config, "webhook_avatar_url")

        monitor_thumb = None
        if avatar_url:
            norm_av = resolve_asset_url(str(avatar_url))
            if norm_av and (norm_av.startswith("http://") or norm_av.startswith("https://") or norm_av.startswith("attachment://")):
                monitor_thumb = norm_av

        embed.set_footer(text=BotStrings.CMD_STATUS_MONITOR_FOOTER.format(platform=platform))
        from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.STATUS_CONFIG_PATH),
            keep_footer_text=True,
        )
        if monitor_thumb:
            embed.set_thumbnail(url=monitor_thumb)
        return embed

    @app_commands.command(name="set_status", description=str(BotStrings.CMD_SET_STATUS_DESC))
    @app_commands.describe(status=str(BotStrings.CMD_SET_STATUS_PARAM))
    @app_commands.choices(status=[
        app_commands.Choice(name=str(BotStrings.CMD_SET_STATUS_CHOICE_ONLINE), value="online"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_STATUS_CHOICE_IDLE), value="idle"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_STATUS_CHOICE_DND), value="dnd"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_STATUS_CHOICE_INVISIBLE), value="invisible")
    ])
    async def set_status_slash(self, interaction: discord.Interaction, status: app_commands.Choice[str]):
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            new_status = await PresenceManager.update_status(self.bot, status.value)
            await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_STATUS_SUCCESS.format(status=new_status.upper())}", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_STATUS_ERROR.format(error=e)}", ephemeral=True)

    @commands.command(name="set_status", aliases=["botstatus", "statusset"])
    @commands.is_owner()
    async def set_status_prefix(self, ctx, *, status: str):
        """Установить сетевой статус бота (online, idle, dnd, invisible)."""
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            new_status = await PresenceManager.update_status(self.bot, status)
            await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_STATUS_SUCCESS.format(status=new_status.upper())}")
        except Exception as e:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_STATUS_ERROR.format(error=e)}")

    @app_commands.command(name="set_activity", description=str(BotStrings.CMD_SET_ACT_DESC))
    @app_commands.describe(
        type=str(BotStrings.CMD_SET_ACT_PARAM_TYPE),
        text=str(BotStrings.CMD_SET_ACT_PARAM_TEXT),
        streaming_url=str(BotStrings.CMD_SET_ACT_PARAM_URL)
    )
    @app_commands.choices(type=[
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_CUSTOM), value="custom"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_PLAYING), value="playing"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_STREAMING), value="streaming"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_LISTENING), value="listening"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_WATCHING), value="watching"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_COMPETING), value="competing"),
        app_commands.Choice(name=str(BotStrings.CMD_SET_ACT_CHOICE_NONE), value="none")
    ])
    async def set_activity_slash(
        self, 
        interaction: discord.Interaction, 
        type: app_commands.Choice[str], 
        text: str = "", 
        streaming_url: str = None
    ):
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            act_type, act_name = await PresenceManager.update_activity(self.bot, type.value, text, streaming_url)
            if act_type == "none":
                await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_ACT_REMOVED}", ephemeral=True)
            else:
                await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_ACT_SUCCESS.format(type=act_type.upper(), name=act_name)}", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_ACT_ERROR.format(error=e)}", ephemeral=True)

    @commands.command(name="set_activity", aliases=["botactivity", "activityset"])
    @commands.is_owner()
    async def set_activity_prefix(self, ctx, type: str, *, text: str = ""):
        """Установить активность бота.
        Использование: !set_activity <playing/streaming/listening/watching/competing/custom/none> [текст]
        """
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            act_type, act_name = await PresenceManager.update_activity(self.bot, type, text)
            if act_type == "none":
                await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_ACT_REMOVED}")
            else:
                await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_ACT_SUCCESS.format(type=act_type.upper(), name=act_name)}")
        except Exception as e:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_ACT_ERROR.format(error=e)}")

    @app_commands.command(name="set_stream", description=str(BotStrings.CMD_SET_STREAM_DESC))
    @app_commands.describe(url=str(BotStrings.CMD_SET_STREAM_PARAM_URL), text=str(BotStrings.CMD_SET_STREAM_PARAM_TEXT))
    async def set_stream_slash(self, interaction: discord.Interaction, url: str, text: str):
        is_owner = await self.bot.is_owner(interaction.user)
        if not is_owner:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.CMD_OWNER_ONLY}", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            act_type, act_name = await PresenceManager.update_activity(self.bot, "streaming", text, url)
            await interaction.followup.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_STREAM_SUCCESS.format(url=url, text=act_name)}", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_STREAM_ERROR.format(error=e)}", ephemeral=True)

    @commands.command(name="set_stream", aliases=["streamset", "botstream"])
    @commands.is_owner()
    async def set_stream_prefix(self, ctx, url: str, *, text: str = str(BotStrings.DEFAULT_STREAM_TITLE)):
        """Установить статус трансляции (стрима) с указанным URL.
        Использование: !set_stream <ссылка_на_twitch_или_youtube> <текст>
        """
        try:
            from modules_utils.discord.presence_manager import PresenceManager
            act_type, act_name = await PresenceManager.update_activity(self.bot, "streaming", text, url)
            await ctx.send(f"{Emojis.SUCCESS} {BotStrings.CMD_SET_STREAM_SUCCESS.format(url=url, text=act_name)}")
        except Exception as e:
            await ctx.send(f"{Emojis.FAILURE} {BotStrings.CMD_SET_STREAM_ERROR.format(error=e)}")
