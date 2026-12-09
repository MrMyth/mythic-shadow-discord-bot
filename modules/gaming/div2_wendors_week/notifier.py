# modules/gaming/div2_wendors_week/notifier.py
from __future__ import annotations
from typing import Optional, Dict, Any

import discord

from settings.config import Config
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from modules.gaming.div2_wendors_week.config import VendorsWeekConfigManager
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.discord.notification_dispatcher import dispatch_webhook_or_channel


class VendorsWeekNotifier:
    """
    Формирует Embed и отправляет уведомление о новом Last updated: через webhook или канал.
    Механика (вебхук → фоллбэк) — в modules_utils.discord.notification_dispatcher.
    """

    def __init__(self, bot: discord.Client, config_manager: VendorsWeekConfigManager):
        self.bot = bot
        self.config_manager = config_manager

    def _get_discord_bot_manager(self):
        app = getattr(self.bot, "app", None)
        if app and getattr(app, "discord_bot", None):
            return app.discord_bot
        if hasattr(self.bot, "discord_bot") and self.bot.discord_bot:
            return self.bot.discord_bot
        return None

    def _build_embed(self, date_value: str, config: Dict[str, Any]) -> discord.Embed:
        embed = discord.Embed()
        embed.title = f"{config.get('emoji', Emojis.POLL)} {config.get('name', BotStrings.DIV2_WW_EMBED_DEFAULT_NAME)}"
        embed.url = config.get("url")
        embed.description = BotStrings.DIV2_WW_NEW_UPDATE_MSG.format(date=date_value)

        from modules_utils.core.color_utils import parse_color_to_int
        color_val = config.get("color")
        if color_val:
            embed.color = parse_color_to_int(color_val, 0xFF4500)
        else:
            embed.color = parse_color_to_int(Config.EMBED_COLOR, 0x0099FF)

        from modules_utils.core.url_utils import clean_embed_urls
        from modules_utils.discord.discord_utils import resolve_asset_url, get_embed_visual
        author_name = get_embed_visual(config, "author_name")
        if author_name:
            author_icon = resolve_asset_url(get_embed_visual(config, "author_icon_url"))
            embed.set_author(name=author_name, icon_url=author_icon or None)

        thumb = resolve_asset_url(get_embed_visual(config, "thumbnail_url"))
        if thumb:
            embed.set_thumbnail(url=thumb)

        preview = resolve_asset_url(get_embed_visual(config, "image_url"))
        if isinstance(preview, str) and preview:
            embed.set_image(url=preview)

        footer = get_embed_visual(config, "footer_text") or BotStrings.DIV2_WW_EMBED_DEFAULT_NAME
        footer_icon = resolve_asset_url(get_embed_visual(config, "footer_icon_url"))
        embed.set_footer(text=footer, icon_url=footer_icon or None)

        clean_embed_urls(embed)

        if config.get("use_base_info_field", False):
            from constants.base import Text
            from constants.emojis import EmojisFields
            embed.add_field(name=f"{EmojisFields.INFO} {BotStrings.DIV2_WW_INFO_FIELD}", value=Text.INFO_EMBED, inline=False)

        return embed

    async def send_notification(self, date_value: str, config: Optional[Dict[str, Any]] = None) -> bool:
        cfg = config or self.config_manager.module_config
        channel_id = self.config_manager.get_target_channel_id()
        role_id = self.config_manager.get_ping_role_id()
        content = f"<@&{role_id}>" if role_id else None
        embed = self._build_embed(date_value, cfg)

        webhook_url = self.config_manager.get_webhook_url()
        if not webhook_url and channel_id and self.bot and self.bot.is_ready():
            try:
                webhook_url = await self.config_manager.ensure_webhook(self.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/div2_wendors_week/notifier.py:send_notification")

        if webhook_url:
            from modules_utils.discord.discord_utils import get_embed_visual
            username = get_embed_visual(cfg, "webhook_username") or BotStrings.DIV2_WW_EMBED_DEFAULT_NAME
            avatar_url = get_embed_visual(cfg, "webhook_avatar_url")
        else:
            username = None
            avatar_url = None

        # channel_info различается по путям: webhook vs канал
        webhook_channel_info = f"webhook ({channel_id})" if channel_id else "webhook"

        return await dispatch_webhook_or_channel(
            self.bot,
            webhook_url=webhook_url,
            channel_id=channel_id,
            cfg=cfg,
            config_file=self.config_manager.config_file,
            content=content,
            embed=embed,
            files=None,
            username=username,
            avatar_url=avatar_url,
            context="div2_wendors_week",
            log_success_webhook=lambda: send_to_any_log(
                "success",
                BotStrings.DIV2_WW_NOTIF_SENT.format(channel_info=webhook_channel_info),
                emoji=LogEmojis.SUCCESS,
            ),
            log_success_channel=lambda channel: send_to_any_log(
                "success",
                BotStrings.DIV2_WW_NOTIF_SENT.format(channel_info=f"'{channel.name}' ({channel_id})"),
                emoji=LogEmojis.SUCCESS,
            ),
            log_fallback_warning=None,  # в оригинале div2 проваливался в канал без warning-лога
            log_fallback_disabled=lambda: send_to_any_log(
                "error",
                BotStrings.DIV2_WW_NOTIF_SEND_ERROR.format(error="webhook returned no message"),
                emoji=LogEmojis.ERROR,
            ),
            log_webhook_error=lambda e: send_to_any_log(
                "warning",
                BotStrings.DIV2_WW_NOTIF_SEND_ERROR.format(error=e),
                emoji=LogEmojis.WARNING,
            ),
            log_channel_error=lambda e: send_to_any_log(
                "error",
                BotStrings.DIV2_WW_NOTIF_SEND_ERROR.format(error=e),
                emoji=LogEmojis.ERROR,
            ),
            log_no_destination=lambda: send_to_any_log(
                "error",
                BotStrings.DIV2_WW_INVALID_CHANNEL_ID.format(channel_id=repr(channel_id)),
                emoji=LogEmojis.ERROR,
            ),
            on_webhook_url_updated=lambda url: self.config_manager.module_config.__setitem__("webhook_url", url),
        )
