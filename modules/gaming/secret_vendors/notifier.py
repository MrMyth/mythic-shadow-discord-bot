# modules/gaming/secret_vendors/notifier.py
from __future__ import annotations
from typing import Dict, Any


from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.discord.notification_dispatcher import dispatch_webhook_or_channel
from modules.gaming.secret_vendors.config import VendorsConfigManager
from modules.gaming.secret_vendors.database import SecretVendorsDatabase
from modules.gaming.secret_vendors.embeds import VendorsEmbedBuilder
from modules_utils.core.suppressed_log import log_suppressed_exception


class VendorsNotifier:
    """
    Компонент отправки уведомлений о секретных торговцах через Discord Webhook или текстовый канал.
    Механика (вебхук → фоллбэк) — в modules_utils.discord.notification_dispatcher.
    """

    def __init__(
        self,
        bot: Any,
        config_manager: VendorsConfigManager,
        database: SecretVendorsDatabase,
        embed_builder: VendorsEmbedBuilder
    ):
        self.bot = bot
        self.config_manager = config_manager
        self.db = database
        self.embed_builder = embed_builder
        self._pending_event_states: Dict[str, Dict[str, Any]] = {}

    async def _persist_event_state(self, state: Dict[str, Any]) -> bool:
        try:
            saved = await self.db.save_event_state(**state)
        except Exception as exc:
            log_suppressed_exception(exc, "modules/gaming/secret_vendors/notifier.py:_persist_event_state")
            saved = False
        if not saved:
            await send_to_any_log(
                "error",
                BotStrings.LOG_SECRET_VENDORS_STATE_PENDING.format(
                    event_key=state["event_key"]
                ),
                emoji=LogEmojis.ERROR,
            )
        return bool(saved)

    async def retry_pending_states(self) -> None:
        """Повторяет только сохранение уже доставленных событий."""
        for event_key, state in list(self._pending_event_states.items()):
            if await self._persist_event_state(state):
                self._pending_event_states.pop(event_key, None)
                self.config_manager.cache.update({
                    "last_triggered_event": state["event_key"],
                    "last_status": state["status"],
                    "last_message_id": state["message_id"],
                    "updated_at": state["dt_str"],
                })
                try:
                    await self.config_manager.save_cache()
                except Exception as exc:
                    log_suppressed_exception(exc, "modules/gaming/secret_vendors/notifier.py:retry_pending_states")

    async def post_status_notification(self, info: Dict[str, Any]) -> bool:
        """
        Отправляет уведомление о статусе торговцев в Discord через Webhook (если задан)
        или напрямую в текстовый канал.
        """
        await self.retry_pending_states()

        # reload_config() перечитывал файл с диска при КАЖДОЙ отправке и подменял
        # живой dict module_config; используем уже загруженный конфиг (обновление
        # — через admin /reload)
        cfg = self.config_manager.module_config
        embed, files = self.embed_builder.build_vendors_embed_and_files(info, cfg)

        ping_role_id = self.config_manager.get_ping_role_id()
        role_ping_str = f"<@&{ping_role_id}>" if ping_role_id else ""
        content_template = cfg.get("content_template", "{role_ping}")

        if content_template:
            try:
                content = content_template.format(ping_role_id=ping_role_id or "", role_ping=role_ping_str)
            except Exception:
                content = role_ping_str if role_ping_str else None
        else:
            content = role_ping_str if role_ping_str else None

        if not content or not content.strip():
            content = None

        channel_id = self.config_manager.get_target_channel_id()
        webhook_url = self.config_manager.get_webhook_url()
        if not webhook_url and channel_id and self.bot and self.bot.is_ready():
            try:
                webhook_url = await self.config_manager.ensure_webhook(self.bot)
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/secret_vendors/notifier.py:post_status_notification")

        if webhook_url:
            from modules_utils.discord.discord_utils import get_embed_visual
            username = get_embed_visual(cfg, "webhook_username") or str(BotStrings.VENDOR_DEFAULT_NAME)
            avatar_url = get_embed_visual(cfg, "webhook_avatar_url")
        else:
            username = None
            avatar_url = None

        status_ru = str(BotStrings.VENDOR_STATUS_OPEN if info["is_open"] else BotStrings.VENDOR_STATUS_CLOSED)

        async def _on_sent(sent_msg: Any, channel: Any) -> None:
            state = {
                "event_key": info["last_event_key"],
                "status": info["status"],
                "message_id": getattr(sent_msg, "id", None),
                "channel_id": channel.id if channel else channel_id,
                "dt_str": info["now_dt_msk"].isoformat(),
            }
            self._pending_event_states[state["event_key"]] = state
            # Кэш подавляет повторную отправку уже сейчас, даже если БД недоступна.
            self.config_manager.cache.update({
                "last_triggered_event": state["event_key"],
                "last_status": state["status"],
                "last_message_id": state["message_id"],
                "updated_at": state["dt_str"],
            })
            if await self._persist_event_state(state):
                self._pending_event_states.pop(state["event_key"], None)
            try:
                await self.config_manager.save_cache()
            except Exception as exc:
                log_suppressed_exception(exc, "modules/gaming/secret_vendors/notifier.py:_on_sent")

        return await dispatch_webhook_or_channel(
            self.bot,
            webhook_url=webhook_url,
            channel_id=channel_id,
            cfg=cfg,
            config_file=self.config_manager.config_file,
            content=content,
            embed=embed,
            files=files,
            username=username,
            avatar_url=avatar_url,
            context="secret_vendors",
            log_success_webhook=lambda: send_to_any_log(
                "success", BotStrings.LOG_SECRET_VENDORS_WEBHOOK.format(status_ru=status_ru), emoji=LogEmojis.SUCCESS),
            log_success_channel=lambda channel: send_to_any_log(
                "success", BotStrings.LOG_SECRET_VENDORS_MSG_7ABB.format(status_ru=status_ru, channel_name=channel.name), emoji=LogEmojis.SUCCESS),
            log_fallback_warning=lambda: send_to_any_log(
                "warning", BotStrings.LOG_SECRET_VENDORS_WEBHOOK_CE9D, emoji=LogEmojis.WARNING),
            log_fallback_disabled=lambda: send_to_any_log(
                "error", BotStrings.LOG_SECRET_VENDORS_WEBHOOK_ENABLE_WEBHOOK_FALLBACK_BOT_FALSE, emoji=LogEmojis.ERROR),
            log_webhook_error=lambda e: send_to_any_log(
                "error", BotStrings.LOG_SECRET_VENDORS_WEBHOOK_3C0F.format(e=e), emoji=LogEmojis.ERROR),
            log_channel_error=lambda e: send_to_any_log(
                "error", BotStrings.LOG_SECRET_VENDORS_MSG_6094.format(channel_id=channel_id, e=e), emoji=LogEmojis.ERROR),
            log_no_destination=lambda: send_to_any_log(
                "warning",
                BotStrings.LOG_SECRET_VENDORS_WEBHOOK_URL_CHANNEL_ID.format(
                    config_file=self.config_manager.config_file
                ),
                emoji=LogEmojis.WARNING),
            on_sent=_on_sent,
            refresh_files_on_fallback=True,
            on_webhook_url_updated=lambda url: self.config_manager.module_config.__setitem__("webhook_url", url),
        )
