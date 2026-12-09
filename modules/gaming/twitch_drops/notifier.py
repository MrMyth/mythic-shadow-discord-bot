# modules/gaming/twitch_drops/notifier.py
from __future__ import annotations
from datetime import datetime, timezone
from typing import Dict, Any, Optional

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.discord.notification_dispatcher import dispatch_webhook_or_channel
from modules_utils.discord.discord_utils import get_embed_visual
from modules.gaming.twitch_drops.config import TwitchDropsConfigManager
from modules.gaming.twitch_drops.database import TwitchDropsDatabase
from modules.gaming.twitch_drops.embeds import TwitchDropsEmbedBuilder
from modules_utils.core.suppressed_log import log_suppressed_exception


class TwitchDropsNotifier:
    """Управляет отправкой уведомлений о Twitch Drops через Webhook или канал бота.
    Механика (вебхук → фоллбэк) — в modules_utils.discord.notification_dispatcher."""

    def __init__(
        self,
        bot: Any,
        config_manager: TwitchDropsConfigManager,
        database: TwitchDropsDatabase
    ):
        self.bot = bot
        self.config_manager = config_manager
        self.db = database

    async def post_drop_notification(
        self,
        campaign: Dict[str, Any],
        content: Optional[str] = None,
        persist_state: bool = True,
    ) -> bool:
        """
        Отправляет уведомление о кампании Twitch Drops через Webhook или напрямую в канал.
        Параметр content задает текст сообщения (упоминание роли и уведомление).
        """
        game = campaign.get("game") or {}
        game_name = game.get("displayName") or game.get("name") or "Game"
        camp_name = campaign.get("name") or "Drops"
        camp_id = campaign.get("id")

        cfg = self.config_manager.config
        embed, files = TwitchDropsEmbedBuilder.build_drops_embed_and_files(
            config=cfg,
            campaign=campaign,
            resolve_file_fn=self.config_manager.resolve_file
        )

        webhook_url = self.config_manager.get_webhook_url()
        channel_id = self.config_manager.get_target_channel_id()

        if not webhook_url and channel_id and self.bot and self.bot.is_ready():
            try:
                webhook_url = await self.config_manager.ensure_webhook(self.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/twitch_drops/notifier.py:post_drop_notification")

        if webhook_url:
            username = get_embed_visual(cfg, "webhook_username") or "Twitch Drops"
            avatar_url = get_embed_visual(cfg, "webhook_avatar_url")
        else:
            username = None
            avatar_url = None

        delivery_confirmed = False
        webhook_state_before = {
            key: cfg.get(key)
            for key in ("webhook_url", "webhook_id")
        }

        async def _on_sent(sent_msg: Any, channel: Any) -> None:
            nonlocal delivery_confirmed
            # Диспетчер может вернуть True даже при пустом результате send;
            # campaign-state разрешён только после реально подтверждённой отправки.
            if not sent_msg:
                return
            delivery_confirmed = True
            # Синтетический /test не должен создавать реальной campaign-state.
            if not persist_state:
                return
            msg_id = getattr(sent_msg, "id", None)
            try:
                saved = await self.db.save_campaign(
                    campaign,
                    message_id=msg_id,
                    channel_id=channel.id if channel else channel_id,
                )
            except Exception as exc:
                log_suppressed_exception(exc, "modules/gaming/twitch_drops/notifier.py:_on_sent:db")
                saved = False
            if not saved:
                await send_to_any_log(
                    "warning",
                    BotStrings.TWITCH_DROPS_CACHE_SAVE_ERROR.format(
                        error=BotStrings.TD_CAMPAIGN_DB_SAVE_FAILED.format(
                            campaign=camp_id or camp_name,
                        )
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return

            cache = self.config_manager.cache
            notified = cache.setdefault("notified_campaign_ids", [])
            active = cache.setdefault("active_campaigns", {})
            previous_notified = list(notified)
            previous_active = dict(active)
            if camp_id and camp_id not in notified:
                notified.append(camp_id)
            if camp_id:
                active[camp_id] = {
                    "name": camp_name,
                    "game": game_name,
                    "status": campaign.get("status") or "ACTIVE",
                    "start_at": campaign.get("startAt"),
                    "end_at": campaign.get("endAt"),
                    "notified_at": datetime.now(timezone.utc).isoformat(),
                }
            if not await self.config_manager.save_cache_async():
                notified[:] = previous_notified
                active.clear()
                active.update(previous_active)
                await send_to_any_log(
                    "warning",
                    BotStrings.TWITCH_DROPS_CACHE_SAVE_ERROR.format(
                        error=BotStrings.TD_CACHE_SAVE_AFTER_DB_FAILED,
                    ),
                    emoji=LogEmojis.WARNING,
                )

        def _on_webhook_url_updated(updated_url: str) -> None:
            cfg["webhook_url"] = updated_url

        sent = await dispatch_webhook_or_channel(
            self.bot,
            webhook_url=webhook_url,
            channel_id=channel_id,
            cfg=cfg,
            config_file=None,
            content=content,
            embed=embed,
            files=files,
            username=username,
            avatar_url=avatar_url,
            context="twitch_drops",
            log_success_webhook=lambda: send_to_any_log(
                "success", BotStrings.TWITCH_DROPS_NOTIF_SENT_WEBHOOK.format(game_name=game_name, camp_name=camp_name), emoji=LogEmojis.SUCCESS),
            log_success_channel=lambda channel: send_to_any_log(
                "success", BotStrings.TWITCH_DROPS_NOTIF_SENT_CHANNEL.format(game_name=game_name, camp_name=camp_name, channel_name=channel.name), emoji=LogEmojis.SUCCESS),
            log_fallback_warning=lambda: send_to_any_log(
                "warning", BotStrings.LOG_TWITCH_DROPS_TWITCHDROPS_WEBHOOK, emoji=LogEmojis.WARNING),
            log_fallback_disabled=lambda: send_to_any_log(
                "error", BotStrings.LOG_TWITCH_DROPS_TWITCHDROPS_WEBHOOK_C38E, emoji=LogEmojis.ERROR),
            log_webhook_error=lambda e: send_to_any_log(
                "error", BotStrings.TWITCH_DROPS_SEND_WEBHOOK_ERROR.format(error=e), emoji=LogEmojis.ERROR),
            log_channel_error=lambda e: send_to_any_log(
                "error", BotStrings.TWITCH_DROPS_SEND_CHANNEL_ERROR.format(channel_id=channel_id, error=e), emoji=LogEmojis.ERROR),
            log_no_destination=lambda: send_to_any_log(
                "warning", BotStrings.TWITCH_DROPS_SKIP_NO_DESTINATION, emoji=LogEmojis.WARNING),
            on_sent=_on_sent,
            on_webhook_url_updated=_on_webhook_url_updated,
            refresh_files_on_fallback=True,
        )

        webhook_state_after = {
            key: cfg.get(key)
            for key in webhook_state_before
        }
        if webhook_state_after != webhook_state_before:
            if not await self.config_manager.save_module_config_async():
                for key, value in webhook_state_before.items():
                    if value is None:
                        cfg.pop(key, None)
                    else:
                        cfg[key] = value
                await send_to_any_log(
                    "warning",
                    BotStrings.TWITCH_DROPS_CONFIG_SAVE_ERROR.format(
                        file=self.config_manager.config_file,
                        error=BotStrings.TD_WEBHOOK_STATE_SAVE_FAILED,
                    ),
                    emoji=LogEmojis.WARNING,
                )

        return sent and delivery_confirmed
