# modules/integrations/trello/notifier.py
from __future__ import annotations
from datetime import datetime
from typing import Dict, List, Any, Optional

import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from settings.config import Config
from modules.integrations.trello.client import TrelloClient
from modules.integrations.trello.trello_database import TrelloDatabase
from modules.integrations.trello.trello_boards import (
    ensure_board_webhook,
    persist_board_webhook_meta_async,
    remember_board_webhook_url,
)
from modules_utils.core.suppressed_log import log_suppressed_exception


class TrelloNotifier:
    """
    Отвечает за форматирование Embeds, отправку сообщений через webhook Discord,
    сохранение карточек в SQLite и интеграцию с batch_notifier.
    """

    def __init__(self, bot: discord.Client, db: TrelloDatabase):
        self.bot = bot
        self.db = db

    @staticmethod
    async def _visual_config(board_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from modules.integrations.trello.trello_boards import load_trello_config_async
        merged = dict(await load_trello_config_async())
        merged.pop("boards", None)
        if isinstance(board_config, dict):
            merged.update(board_config)
        return merged

    @staticmethod
    def _apply_visuals(embed: discord.Embed, config: Optional[Dict[str, Any]]) -> discord.Embed:
        from modules_utils.discord.discord_utils import apply_embed_visuals
        return apply_embed_visuals(embed, config)

    def _get_discord_bot_manager(self):
        app = getattr(self.bot, "app", None)
        if app and getattr(app, "discord_bot", None):
            return app.discord_bot
        if hasattr(self.bot, "discord_bot") and self.bot.discord_bot:
            return self.bot.discord_bot
        return None

    @staticmethod
    def create_header_embed(board_name: str, config: Optional[Dict[str, Any]] = None) -> discord.Embed:
        """Создает шапку-эмбед уведомления о новых карточках доски."""
        embed = discord.Embed(
            description=f"{Emojis.MAIL} {BotStrings.TRELLO_HEADER_DESC.format(board_name=board_name)}",
            color=0x0079BF
        )
        return TrelloNotifier._apply_visuals(embed, config)

    @staticmethod
    def create_card_embed(card: Dict[str, Any], config: Optional[Dict[str, Any]] = None) -> discord.Embed:
        """Создает эмбед отдельной карточки Trello."""
        embed = discord.Embed(
            title=card.get("name") or str(BotStrings.TRELLO_UNTITLED_CARD),
            description=card.get("desc", "")[:2000] or str(BotStrings.TRELLO_NO_DESCRIPTION),
            url=card.get("url"),
            color=0x0079BF
        )
        last_activity = card.get("dateLastActivity")
        if last_activity:
            try:
                embed.timestamp = datetime.fromisoformat(last_activity.replace('Z', '+00:00'))
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/integrations/trello/notifier.py:create_card_embed")
        return TrelloNotifier._apply_visuals(embed, config)

    async def _resolve_channel(self, channel_id) -> Optional[Any]:
        if not channel_id or not self.bot:
            return None
        from modules_utils.discord.discord_utils import resolve_discord_channel
        try:
            return await resolve_discord_channel(self.bot, channel_id)
        except (TypeError, ValueError):
            return None
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/integrations/trello/notifier.py:_resolve_channel")
            return None

    async def _send_via_webhook(
        self,
        board_config: Dict[str, Any],
        visual_cfg: Dict[str, Any],
        webhook_url: str,
        embed: discord.Embed,
        content: Optional[str] = None,
    ):
        from modules_utils.discord.discord_utils import get_embed_visual
        from modules_utils.discord.webhook_manager import WebhookManager

        username = get_embed_visual(visual_cfg, "webhook_username") or "Trello"
        avatar_url = get_embed_visual(visual_cfg, "webhook_avatar_url")
        send_cfg = dict(visual_cfg)
        send_cfg["channel_id"] = board_config.get("channel_id")
        send_cfg["webhook_id"] = board_config.get("webhook_id")
        send_cfg["webhook_url"] = webhook_url
        send_cfg["name"] = username
        send_cfg.pop("boards", None)
        target_channel = await self._resolve_channel(send_cfg.get("channel_id"))
        webhook_kwargs = {}
        if isinstance(target_channel, discord.Thread):
            webhook_kwargs["thread"] = discord.Object(id=target_channel.id)
        sent_msg, updated_url = await WebhookManager.send_webhook_safely(
            bot=self.bot,
            webhook_url=webhook_url,
            config=send_cfg,
            config_file=None,
            content=content or None,
            embed=embed,
            username=username,
            avatar_url=avatar_url,
            **webhook_kwargs,
        )
        if send_cfg.get("webhook_id"):
            board_config["webhook_id"] = str(send_cfg["webhook_id"])
        if updated_url:
            remember_board_webhook_url(board_config, updated_url)
            await persist_board_webhook_meta_async(board_config)
        return sent_msg, updated_url or webhook_url

    async def send_aggregated_notification(self, board_config: Dict[str, Any], cards: List[Dict[str, Any]]):
        """Отправляет уведомления о новых/обновлённых карточках и сохраняет их в базу данных SQLite."""
        channel_id = board_config.get("channel_id")
        board_name = board_config.get("name") or str(BotStrings.TRELLO_UNKNOWN_BOARD)
        if not channel_id:
            await send_to_any_log(
                "error",
                BotStrings.LOG_TRELLO_NO_CHANNEL_ID.format(name=board_name),
                emoji=LogEmojis.ERROR
            )
            return

        mention_role_id = board_config.get("mention_role_id")
        separate_notification = bool(board_config.get("separate_notification", True))
        content = f"<@&{mention_role_id}>" if (mention_role_id and not separate_notification) else ""
        visual_cfg = await self._visual_config(board_config)
        discord_bot = self._get_discord_bot_manager()
        fallback_enabled = getattr(Config, "ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)

        webhook_url = board_config.get("webhook_url")
        if not webhook_url and self.bot and getattr(self.bot, "is_ready", lambda: False)():
            try:
                webhook_url = await ensure_board_webhook(self.bot, board_config)
            except Exception:
                webhook_url = None

        header_embed = self.create_header_embed(board_name, visual_cfg)
        header_sent = False
        last_sent_msg: Optional[discord.Message] = None
        channel = await self._resolve_channel(channel_id)
        sent_count = 0
        failed_count = 0

        if webhook_url:
            try:
                header_msg, webhook_url = await self._send_via_webhook(
                    board_config, visual_cfg, webhook_url, header_embed, content=content
                )
                if header_msg:
                    header_sent = True
                    last_sent_msg = header_msg
                    if discord_bot:
                        await discord_bot._handle_auto_publish(header_msg, channel, visual_cfg)
                elif not fallback_enabled:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRELLO_WEBHOOK_FALLBACK_DISABLED.format(name=board_name),
                        emoji=LogEmojis.ERROR,
                    )
                    return
                else:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_TRELLO_WEBHOOK_FALLBACK.format(name=board_name),
                        emoji=LogEmojis.WARNING,
                    )
            except Exception as e:
                if not fallback_enabled:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRELLO_HEADER_SEND_ERROR.format(error=e),
                        emoji=LogEmojis.ERROR,
                    )
                    return
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_TRELLO_HEADER_SEND_ERROR.format(error=e),
                    emoji=LogEmojis.WARNING,
                )

        if not header_sent:
            channel = await self._resolve_channel(channel_id)
            if not channel:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TRELLO_CHANNEL_NOT_FOUND.format(channel_id=channel_id, name=board_name),
                    emoji=LogEmojis.ERROR
                )
                return
            try:
                from modules_utils.discord.discord_utils import collect_embed_media_files
                header_files = await collect_embed_media_files(header_embed, context=f"trello:{board_name}")
                last_sent_msg = await channel.send(
                    content=content,
                    embed=header_embed,
                    files=header_files or discord.utils.MISSING,
                )
                header_sent = bool(last_sent_msg)
                if not header_sent:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRELLO_HEADER_SEND_ERROR.format(error="send returned no message", name=board_name),
                        emoji=LogEmojis.ERROR
                    )
                    return
                if discord_bot:
                    await discord_bot._handle_auto_publish(last_sent_msg, channel, visual_cfg)
            except Exception as e:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TRELLO_HEADER_SEND_ERROR.format(error=e),
                    emoji=LogEmojis.ERROR
                )
                return

        for card in cards:
            embed = self.create_card_embed(card, visual_cfg)
            sent_msg: Optional[discord.Message] = None
            card_name = card.get("name") or str(BotStrings.TRELLO_UNTITLED_CARD)

            if webhook_url:
                try:
                    sent_msg, webhook_url = await self._send_via_webhook(
                        board_config, visual_cfg, webhook_url, embed
                    )
                    if sent_msg:
                        last_sent_msg = sent_msg
                        if discord_bot:
                            target_ch = channel or await self._resolve_channel(channel_id)
                            await discord_bot._handle_auto_publish(sent_msg, target_ch, visual_cfg)
                except Exception as e:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRELLO_CARD_SEND_ERROR.format(error=e, card_name=card_name),
                        emoji=LogEmojis.ERROR
                    )

            if not sent_msg and fallback_enabled:
                if channel is None:
                    channel = await self._resolve_channel(channel_id)
                if channel:
                    try:
                        from modules_utils.discord.discord_utils import collect_embed_media_files
                        card_files = await collect_embed_media_files(embed, context=f"trello:{board_name}")
                        sent_msg = await channel.send(
                            embed=embed,
                            files=card_files or discord.utils.MISSING,
                        )
                        if sent_msg:
                            last_sent_msg = sent_msg
                            if discord_bot:
                                await discord_bot._handle_auto_publish(sent_msg, channel, visual_cfg)
                    except Exception as e:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_TRELLO_CARD_SEND_ERROR.format(error=e, card_name=card_name),
                            emoji=LogEmojis.ERROR
                        )
                elif not webhook_url:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TRELLO_CHANNEL_NOT_FOUND.format(channel_id=channel_id, name=board_name),
                        emoji=LogEmojis.ERROR
                    )

            if not sent_msg:
                failed_count += 1
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TRELLO_CARD_SEND_ERROR.format(error="send returned no message", card_name=card_name),
                    emoji=LogEmojis.ERROR
                )
                continue

            sent_count += 1
            board_id = card.get("_board_id") or str(board_config.get("shortlink"))
            card_id = str(card.get("id"))
            checksum = card.get("_calculated_checksum") or TrelloClient.checksum_card(card)
            try:
                saved = await self.db.save_card(
                    board_id=board_id,
                    card_id=card_id,
                    checksum=checksum,
                    name=card.get("name"),
                    last_activity=card.get("dateLastActivity"),
                    message_id=sent_msg.id,
                    channel_id=str(getattr(getattr(sent_msg, "channel", None), "id", channel_id))
                )
                if saved is False:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_TRELLO_TRELLO_BATCH_NOTIFIER.format(
                            notif_err=BotStrings.TRELLO_CARD_STATE_SAVE_FAILED.format(card_name=card_name)
                        ),
                        emoji=LogEmojis.WARNING
                    )
            except Exception as db_error:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_TRELLO_TRELLO_BATCH_NOTIFIER.format(
                        notif_err=BotStrings.TRELLO_CARD_STATE_SAVE_ERROR.format(
                            card_name=card_name,
                            error=db_error,
                        )
                    ),
                    emoji=LogEmojis.WARNING
                )

        if sent_count:
            await send_to_any_log(
                "success",
                BotStrings.LOG_TRELLO_NOTIFICATION_SENT.format(count=sent_count, name=board_name),
                emoji=LogEmojis.SUCCESS
            )
        if failed_count:
            await send_to_any_log(
                "warning",
                BotStrings.LOG_TRELLO_TRELLO_BATCH_NOTIFIER.format(
                    notif_err=BotStrings.TRELLO_CARDS_DELIVERY_FAILED.format(
                        failed_count=failed_count,
                        total=len(cards),
                    )
                ),
                emoji=LogEmojis.WARNING
            )

        if separate_notification and mention_role_id and sent_count:
            try:
                from modules_utils.discord.batch_notifier import batch_notifier
                ping_channel = channel or await self._resolve_channel(channel_id)
                if ping_channel:
                    await batch_notifier.record_trello_event(
                        board_config=board_config,
                        channel=ping_channel,
                        count=sent_count,
                        last_message=last_sent_msg
                    )
            except Exception as notif_err:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_TRELLO_TRELLO_BATCH_NOTIFIER.format(notif_err=notif_err),
                    emoji=LogEmojis.WARNING
                )
