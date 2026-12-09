# modules/gaming/twitch_drops/scheduler.py
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from settings.config import Config
from modules.gaming.twitch_drops.client import TwitchDropsClient
from modules.gaming.twitch_drops.config import TwitchDropsConfigManager
from modules.gaming.twitch_drops.database import TwitchDropsDatabase
from modules.gaming.twitch_drops.notifier import TwitchDropsNotifier
from modules_utils.core.suppressed_log import log_suppressed_exception


class TwitchDropsRunner:
    """Управляет фоновым мониторингом Twitch Drops и состоянием дедупликации."""

    MAX_NOTIFIED_CACHE_IDS = 500
    MAX_ACTIVE_CACHE_ITEMS = 200

    def __init__(
        self,
        bot: Any,
        config_manager: TwitchDropsConfigManager,
        database: TwitchDropsDatabase,
        client: TwitchDropsClient,
        notifier: TwitchDropsNotifier,
    ):
        self.bot = bot
        self.config_manager = config_manager
        self.db = database
        self.client = client
        self.notifier = notifier
        self.is_running = False
        self.loop_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    async def start(self):
        if self.is_running:
            return
        self.is_running = True
        try:
            await self.db.init_db()
            if self.bot and self.bot.is_ready():
                await self.config_manager.ensure_webhook(self.bot)

            webhook_url = self.config_manager.get_webhook_url()
            channel_id = self.config_manager.get_target_channel_id()
            if webhook_url:
                delivery_str = str(BotStrings.TD_DELIVERY_WEBHOOK).format(url="configured")
            elif channel_id:
                channel = self.bot.get_channel(channel_id)
                ch_name = f"'{channel.name}'" if channel else str(channel_id)
                delivery_str = str(BotStrings.TD_DELIVERY_CHANNEL).format(channel=ch_name)
            else:
                delivery_str = str(BotStrings.TD_DELIVERY_UNCONFIGURED)

            await send_to_any_log(
                "info",
                BotStrings.TWITCH_DROPS_MODULE_STARTED.format(delivery=delivery_str),
                emoji=LogEmojis.STARTUP,
            )
            from modules_utils.system.task_scheduler import scheduler
            await scheduler.add_monitor(
                "TwitchDrops",
                self._monitor_loop(),
                restart_factory=self._monitor_loop,
            )
            self.loop_task = scheduler.tasks.get("TwitchDrops")
        except BaseException:
            self.is_running = False
            raise

    async def stop(self):
        self.is_running = False
        from modules_utils.system.task_scheduler import scheduler
        await scheduler.remove_monitor("TwitchDrops")
        self.loop_task = None
        await self.config_manager.save_cache_async()
        await send_to_any_log("info", BotStrings.TWITCH_DROPS_MODULE_STOPPED, emoji=LogEmojis.SHUTDOWN)

    async def _monitor_loop(self):
        await asyncio.sleep(10)
        while self.is_running:
            try:
                await self.check_for_new_drops()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                await send_to_any_log(
                    "error",
                    BotStrings.TWITCH_DROPS_MONITOR_LOOP_ERROR.format(error=exc),
                    emoji=LogEmojis.ERROR,
                )
            interval = self.config_manager.get_check_interval()
            await asyncio.sleep(interval)

    @staticmethod
    def _active_campaign_meta(campaign: Dict[str, Any]) -> Dict[str, Any]:
        game = campaign.get("game") or {}
        return {
            "name": campaign.get("name") or "Twitch Drops",
            "game": game.get("displayName") or game.get("name") or "Game",
            "status": campaign.get("status") or "ACTIVE",
            "start_at": campaign.get("startAt"),
            "end_at": campaign.get("endAt"),
            "last_seen_at": datetime.now(timezone.utc).isoformat(),
        }

    async def _reconcile_cache(
        self,
        known_ids: Set[str],
        discovered: Dict[str, Dict[str, Any]],
    ) -> None:
        """Оставляет только актуальные ID и жёстко ограничивает размер JSON-кэша."""
        cache = self.config_manager.cache
        old_ids = cache.get("notified_campaign_ids", [])
        old_active = cache.get("active_campaigns", {})
        old_order = [str(item) for item in old_ids if isinstance(item, (str, int))]
        known = {str(item) for item in known_ids if item}
        ordered = list(dict.fromkeys(item for item in old_order if item in known))
        ordered.extend(sorted(known - set(ordered)))
        bounded_ids = ordered[-self.MAX_NOTIFIED_CACHE_IDS:]

        active: Dict[str, Dict[str, Any]] = {}
        for camp_id, campaign in discovered.items():
            if str(campaign.get("status") or "ACTIVE").upper() != "ACTIVE":
                continue
            active[str(camp_id)] = self._active_campaign_meta(campaign)
        bounded_active = dict(list(active.items())[-self.MAX_ACTIVE_CACHE_ITEMS:])

        if bounded_ids != old_ids or bounded_active != old_active:
            cache["notified_campaign_ids"] = bounded_ids
            cache["active_campaigns"] = bounded_active
            if not await self.config_manager.save_cache_async():
                cache["notified_campaign_ids"] = old_ids
                cache["active_campaigns"] = old_active
                await send_to_any_log(
                    "warning",
                    BotStrings.TD_CACHE_RECONCILE_SAVE_FAILED,
                    emoji=LogEmojis.WARNING,
                )

    async def check_for_new_drops(self, force_notify: bool = False) -> int:
        async with self._lock:
            monitored_games = self.config_manager.get_monitored_games()
            monitored_channels = self.config_manager.get_monitored_channels()
            discovered = await self.client.fetch_active_drops_campaigns(
                monitored_games=monitored_games,
                monitored_channels=monitored_channels,
            )
            if not isinstance(discovered, dict):
                discovered = {}

            # Cleanup выполняется даже при пустом ответе API. При ошибке чтения
            # DB IDs исключение уходит в monitor loop, а не превращается в set().
            try:
                await self.db.cleanup_old_campaigns(retention_days=Config.RETENTION_DROPS_DAYS)
            except Exception as exc:
                log_suppressed_exception(exc, "modules/gaming/twitch_drops/scheduler.py:cleanup")
            notified_ids = await self.db.get_notified_campaign_ids()
            cache_notified = {
                str(item)
                for item in self.config_manager.cache.get("notified_campaign_ids", [])
                if isinstance(item, (str, int))
            }
            # После миграции SQLite — источник истины. Старый JSON учитывается
            # только для кампаний, которые API всё ещё подтверждает как активные.
            all_known_ids = notified_ids | (cache_notified & {str(key) for key in discovered})

            new_campaigns: List[Dict[str, Any]] = []
            for camp_id, campaign in discovered.items():
                if str(campaign.get("status") or "ACTIVE").upper() != "ACTIVE":
                    continue
                game = campaign.get("game") or {}
                game_name = game.get("displayName") or game.get("name") or "Game"
                if monitored_games:
                    if not any(
                        isinstance(pattern, str) and pattern.lower() in game_name.lower()
                        for pattern in monitored_games
                    ):
                        continue
                if str(camp_id) not in all_known_ids or force_notify:
                    new_campaigns.append(campaign)

            if not new_campaigns:
                await self._reconcile_cache(notified_ids, discovered)
                return 0

            seed_on_first_run = bool(self.config_manager.config.get("seed_existing_on_first_run", True))
            if seed_on_first_run and not notified_ids and not force_notify:
                saved_count = 0
                seeded_ids: Set[str] = set()
                for campaign in new_campaigns:
                    camp_id = campaign.get("id")
                    if camp_id and await self.db.save_campaign(campaign):
                        seeded_ids.add(str(camp_id))
                        saved_count += 1
                await self._reconcile_cache(notified_ids | seeded_ids, discovered)
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_TWITCH_DROPS_TWITCH_DROPS_4E60.format(saved_count=saved_count),
                    emoji=LogEmojis.DATABASE,
                )
                return 0

            cfg = self.config_manager.config
            notification_text = cfg.get("notification_text", str(BotStrings.TD_DEFAULT_NOTIFICATION))
            content_template = cfg.get("content_template", "{role_ping} {notification_text}")
            ping_role_id = self.config_manager.get_ping_role_id()
            role_ping_str = f"<@&{ping_role_id}>" if ping_role_id else ""
            try:
                mention_content = content_template.format(
                    role_ping=role_ping_str,
                    notification_text=notification_text,
                    ping_role_id=ping_role_id or "",
                ).strip()
            except Exception:
                mention_content = f"{role_ping_str} {notification_text}".strip()
            if not mention_content:
                mention_content = None

            notified_count = 0
            delivered_ids: Set[str] = set()
            for idx, campaign in enumerate(new_campaigns):
                success = await self.notifier.post_drop_notification(
                    campaign,
                    content=mention_content if idx == 0 else None,
                )
                if success:
                    notified_count += 1
                    camp_id = campaign.get("id")
                    if camp_id:
                        delivered_ids.add(str(camp_id))
                    await asyncio.sleep(2)

            # Отправка и сохранение состояния — разные операции. Если БД не
            # приняла campaign-state, такой ID не должен попасть в JSON/cache
            # как отправленный (иначе следующая проверка ошибочно его подавит).
            if delivered_ids:
                persisted_ids = await self.db.get_notified_campaign_ids()
                delivered_ids.intersection_update(persisted_ids)

            await self._reconcile_cache(notified_ids | delivered_ids, discovered)
            return notified_count
