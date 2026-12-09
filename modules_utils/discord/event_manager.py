# modules_utils/discord/event_manager.py
import asyncio
import discord
import ntpath
import time
import urllib.parse
from typing import Dict, Any, Optional
from datetime import timedelta
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.random_resolver import resolve_random_value
from modules_utils.core.media_paths import resolve_local_media_file
from modules_utils.core.suppressed_log import log_suppressed_exception
from settings.config import Config
from settings.data_files import Files
from modules_utils.discord.discord_utils import download_media_bytes, read_local_media_file


class EventManager:
    """Универсальный менеджер Discord событий для всех модулей."""

    _active_events = {}  # { stream_id: { "event_id", "guild_id", "config", "event_data", "extension_count" } }
    _state_loaded = False
    _state_lock: Optional[asyncio.Lock] = None
    _RUNTIME_STATE_KEY = "discord:event_manager:active_events"

    @staticmethod
    def _event_duration_minutes(config: Optional[Dict[str, Any]]) -> int:
        raw = (config or {}).get("event_duration_minutes")
        if raw is None:
            raw = getattr(Config, "STREAM_EVENT_DURATION_MINUTES", 60)
        try:
            minutes = int(raw)
        except (TypeError, ValueError):
            minutes = 60
        if minutes <= 0:
            minutes = 60
        return minutes

    @staticmethod
    async def wait_after_stream_notification() -> None:
        delay = max(0, int(getattr(Config, "STREAM_EVENT_CREATE_DELAY_SECONDS", 30)))
        if delay > 0:
            await asyncio.sleep(delay)

    @staticmethod
    async def create_discord_event(
        guild: discord.Guild,
        event_data: Dict[str, Any],
        config: Dict[str, Any],
        recreating: bool = False
    ) -> Optional[str]:
        """
        Создаёт мероприятие в Discord с автоматическим продлением.
        
        :param guild: Discord сервер
        :param event_data: Данные события (название, описание и т.д.)
        :param config: Конфигурация модуля
        :param recreating: Флаг повторного создания (если старое удалено)
        """
        if not config.get("create_discord_event", True):
            return None

        if not guild:
            guild = await EventManager._get_guild_from_config(config)
            if not guild:
                await send_to_any_log("error", BotStrings.LOG_EVENT_GUILD, emoji=LogEmojis.ERROR)
                return None
    
        try:
            raw_stream_id = event_data.get("stream_id")
            if raw_stream_id is None:
                raw_stream_id = event_data.get("id")
            if raw_stream_id is None:
                return None
            stream_id = str(raw_stream_id)
            if not stream_id or stream_id == "None":
                return None

            event_name = event_data.get("title") or str(BotStrings.STREAM_WITHOUT_TITLE)
            description = config.get("event_description") or str(BotStrings.EVENT_LIVE_STARTED)
            
            approx_notice = str(BotStrings.EVENT_APPROX_END_NOTICE)
            if approx_notice not in description:
                description = f"{description}{approx_notice}"
            
            location = event_data.get("url")
            if not location or location == "#" or not isinstance(location, str):
                location = str(BotStrings.FIELD_STATUS_VALUE_LIVE)
            
            # Гарантируем, что location — строка и не слишком длинная
            location = str(location)[:100]

            # СТРАТЕГИЯ "СКОЛЬЗЯЩЕГО ОКНА":
            # Начальная длительность берётся из конфига в минутах (по умолчанию из Config).
            # Будем продлевать, поддерживая всегда запас.
            event_duration_minutes = EventManager._event_duration_minutes(config)

            from modules_utils.discord.embed_builder_video import EmbedBuilderVideo
            
            preview_mode = str(config.get("preview_mode", "auto")).lower().strip()
            
            raw_event_image = None
            if preview_mode not in ("local_only", "config_only", "config", "local"):
                for field in ["photo_1280", "photo_800", "photo_640", "image", "images", "thumbnail"]:
                    val = event_data.get(field)
                    if val:
                        url = EmbedBuilderVideo._get_best_image_url(val)
                        if url:
                            raw_event_image = url
                            break
            
            if not raw_event_image and preview_mode not in ("platform_only", "platform"):
                from modules_utils.discord.discord_utils import get_embed_visual
                raw_event_image = config.get("event_image") or get_embed_visual(config, "image_url") or get_embed_visual(config, "thumbnail_url")
                
            selected_image_url = resolve_random_value(raw_event_image)
            image_bytes = None
            if selected_image_url:
                image_bytes = await EventManager._download_image(selected_image_url)

            def _schedule_window():
                start = discord.utils.utcnow() + timedelta(seconds=60)
                return start, start + timedelta(minutes=event_duration_minutes)

            start_time, end_time = _schedule_window()
            event_kwargs = {
                "name": str(event_name)[:100],
                "description": str(description)[:1000],
                "location": location,
                "start_time": start_time,
                "end_time": end_time,
                "privacy_level": discord.PrivacyLevel.guild_only,
                "entity_type": discord.EntityType.external
            }
            if image_bytes is not None:
                event_kwargs["image"] = image_bytes

            try:
                event = await guild.create_scheduled_event(**event_kwargs)
            except discord.HTTPException as e:
                if e.code != 50035:
                    raise
                start_time, end_time = _schedule_window()
                event_kwargs["start_time"] = start_time
                event_kwargs["end_time"] = end_time
                event = await guild.create_scheduled_event(**event_kwargs)

            # Сохраняем полное состояние для возможности пересоздания
            await EventManager.store_event(stream_id, {
                "event_id": str(event.id),
                "guild_id": guild.id,
                "config": config,
                "event_data": event_data,
                "extension_count": 0,
            })

            log_prefix = str(BotStrings.EVENT_RECREATED) if recreating else str(BotStrings.EVENT_CREATED)
            await send_to_any_log("success", BotStrings.LOG_EVENT_ID.format(log_prefix=log_prefix, v0=end_time.strftime('%H:%M:%S'), event_name=event.name, event_id=event.id), emoji=LogEmojis.SUCCESS)
            return str(event.id)

        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_AB33.format(e=e), emoji=LogEmojis.ERROR)
            return None

    @staticmethod
    async def _get_tracked_event_guild(event_data: Dict[str, Any]) -> Optional[discord.Guild]:
        """Resolves the guild for persisted or in-memory event tracking data."""
        guild = event_data.get("guild")
        if guild:
            return guild
        guild_id = event_data.get("guild_id")
        if guild_id:
            from clients.bot_instance import bot
            if bot:
                try:
                    guild = bot.get_guild(int(guild_id))
                except (TypeError, ValueError):
                    guild = None
                if guild:
                    return guild
        return await EventManager._get_guild_from_config(event_data.get("config") or {})

    @staticmethod
    async def monitor_stream_end(stream_id: str, video_owner_id: int, video_id: int):
        """Фоновый мониторинг завершения стрима для удаления мероприятия."""
        await EventManager.ensure_state_loaded()
        retry_count = 0
        max_retries = 3
        try:
            poll_interval = max(1, int(getattr(Config, "STREAM_EVENT_POLL_INTERVAL_SECONDS", 60)))
        except (TypeError, ValueError):
            poll_interval = 60
        try:
            max_hours = max(1, int(getattr(Config, "STREAM_EVENT_MAX_MONITOR_HOURS", 12)))
        except (TypeError, ValueError):
            max_hours = 12
        deadline = time.monotonic() + max_hours * 3600

        from modules_utils.net.vk_api_client import VKApiClient

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(poll_interval, remaining))
            if time.monotonic() >= deadline:
                break

            try:
                event_data = EventManager.get_event_data(stream_id)
                if not event_data:
                    return

                event_id = event_data.get("event_id")
                if not event_id:
                    await EventManager.remove_event(stream_id)
                    return
                guild = await EventManager._get_tracked_event_guild(event_data)
                is_live = await VKApiClient.is_live_video(video_owner_id, video_id)

                if is_live is False:
                    await send_to_any_log("info", BotStrings.LOG_EVENT_MSG_6C8E.format(stream_id=stream_id, event_id=event_id), emoji=LogEmojis.INFO)
                    if event_id and await EventManager.delete_discord_event(guild, str(event_id)):
                        await EventManager.remove_event(stream_id)
                    # При ошибке Discord API запись остаётся для следующей попытки.
                    return

                await EventManager.extend_event_if_needed(stream_id, str(event_id))
                retry_count = 0
            except Exception as exc:
                retry_count += 1
                await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_46D7.format(stream_id=stream_id, e=exc), emoji=LogEmojis.ERROR)
                if retry_count >= max_retries:
                    break

        # Лимит времени/ошибок сам по себе не доказывает завершение стрима.
        # Выполняем последнюю живую проверку; при неизвестном/ошибочном статусе
        # сохраняем tracking, а у живого длинного стрима продлеваем мероприятие.
        final_data = EventManager.get_event_data(stream_id)
        if not final_data:
            return
        final_event_id = final_data.get("event_id")
        if not final_event_id:
            await EventManager.remove_event(stream_id)
            return

        try:
            final_is_live = await VKApiClient.is_live_video(video_owner_id, video_id)
        except Exception as exc:
            await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_46D7.format(stream_id=stream_id, e=exc), emoji=LogEmojis.ERROR)
            return

        if final_is_live is not False:
            if final_is_live is True:
                await EventManager.extend_event_if_needed(stream_id, str(final_event_id))
            return

        final_guild = await EventManager._get_tracked_event_guild(final_data)
        if await EventManager.delete_discord_event(final_guild, str(final_event_id)):
            await EventManager.remove_event(stream_id)

    @staticmethod
    async def extend_event_if_needed(stream_id: str, event_id: str) -> Optional[str]:
        """
        Продлевает мероприятие или пересоздаёт его, если оно было удалено.
        
        :param stream_id: ID стрима
        :param event_id: Текущий ID мероприятия Discord
        :return: (Новый или старый) ID мероприятия, или None если всё плохо
        """
        try:
            await EventManager.ensure_state_loaded()
            state = EventManager._active_events.get(str(stream_id))
            if not state:
                return None

            from clients.bot_instance import bot
            if not bot:
                return None

            guild = bot.get_guild(state["guild_id"])
            if not guild:
                guild = await EventManager._get_guild_from_config(state["config"])
            
            if not guild:
                return event_id

            # Пытаемся получить событие
            event = None
            try:
                event = await guild.fetch_scheduled_event(int(event_id))
            except discord.NotFound:
                # СОБЫТИЕ УДАЛЕНО РУКАМИ ИЛИ БАГ
                await send_to_any_log("warning", BotStrings.LOG_EVENT_MSG_5138.format(event_id=event_id, stream_id=stream_id), emoji=LogEmojis.WARNING)
                new_id = await EventManager.create_discord_event(guild, state["event_data"], state["config"], recreating=True)
                return new_id

            # Если мероприятие завершено или отменено
            if event.status in (discord.EventStatus.completed, discord.EventStatus.cancelled):
                await send_to_any_log("warning", BotStrings.LOG_EVENT_MSG_1527.format(event_id=event_id, event_status=event.status), emoji=LogEmojis.WARNING)
                new_id = await EventManager.create_discord_event(guild, state["event_data"], state["config"], recreating=True)
                return new_id

            # ПРОВЕРЯЕМ НУЖНО ЛИ ПРОДЛИТЬ (если до конца меньше порога из конфига в минутах)
            raw_threshold = state.get("config", {}).get("event_extension_threshold_minutes")
            if raw_threshold is None:
                raw_threshold = getattr(Config, "STREAM_EVENT_EXTENSION_THRESHOLD_MINUTES", 30)
            try:
                extension_threshold_minutes = int(raw_threshold)
            except (TypeError, ValueError):
                extension_threshold_minutes = 30
            if extension_threshold_minutes <= 0:
                extension_threshold_minutes = 30
            extension_threshold_secs = extension_threshold_minutes * 60
            event_duration_minutes = EventManager._event_duration_minutes(state.get("config"))

            time_until_end = event.end_time - discord.utils.utcnow()
            if time_until_end.total_seconds() > extension_threshold_secs:
                return event_id

            # Продлеваем на event_duration_minutes от текущего момента
            new_end_time = discord.utils.utcnow() + timedelta(minutes=event_duration_minutes)
            await event.edit(
                end_time=new_end_time,
                reason=str(BotStrings.EVENT_EXTEND_REASON.format(stream_id=stream_id))
            )

            state["extension_count"] = int(state.get("extension_count", 0) or 0) + 1
            await EventManager._persist_state()
            await send_to_any_log(
                "debug",
                BotStrings.LOG_EVENT_MSG.format(event_id=event_id, v0=new_end_time.strftime('%H:%M:%S'), event_duration_minutes=event_duration_minutes),
                emoji=LogEmojis.INFO
            )
            return event_id

        except discord.HTTPException as e:
            if e.code == 50035:
                await send_to_any_log("warning", BotStrings.LOG_EVENT_DISCORD_API.format(event_id=event_id), emoji=LogEmojis.WARNING)
            else:
                await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_16E5.format(event_id=event_id, e=e), emoji=LogEmojis.ERROR)
            return event_id
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_219C.format(stream_id=stream_id, e=e), emoji=LogEmojis.ERROR)
            return event_id

    @staticmethod
    async def cleanup_extension_data(stream_id: str = None, event_id: str = None):
        """Очищает данные после завершения мероприятия."""
        await EventManager.ensure_state_loaded()
        changed = False
        if stream_id:
            if EventManager._active_events.pop(str(stream_id), None) is not None:
                changed = True
        elif event_id:
            # Ищем по event_id если stream_id не передан
            for sid, state in list(EventManager._active_events.items()):
                if str(state.get("event_id")) == str(event_id):
                    EventManager._active_events.pop(sid, None)
                    changed = True
                    break
        if changed:
            await EventManager._persist_state()

    @staticmethod
    async def _get_guild_from_config(config: Dict[str, Any]) -> Optional[discord.Guild]:
        """
        Получает сервер по SERVER_ID из конфигурации (.env → config.py → Config.SERVER_ID).
        """
        from clients.bot_instance import bot

        if bot is None:
            await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_9D49, emoji=LogEmojis.ERROR)
            return None

        guild_id = Config.SERVER_ID
        if guild_id is None:
            await send_to_any_log("warning", BotStrings.LOG_EVENT_SERVER_ID_ENV, emoji=LogEmojis.WARNING)
            return None

        guild = bot.get_guild(guild_id)
        if guild is None:
            await send_to_any_log(
                "error",
                BotStrings.LOG_EVENT_ID_65B1.format(guild_id=guild_id),
                emoji=LogEmojis.ERROR
            )
            return None

        return guild

    @staticmethod
    async def delete_discord_event(guild: discord.Guild, event_id: str) -> bool:
        """Deletes a Scheduled Event before dropping its persistent tracking data.

        Returns True only when the event was deleted or was already absent. Any
        API/connection failure returns False and leaves ownership intact for retry.
        """
        try:
            if not guild:
                guild = await EventManager._get_guild_from_config({})

            if not guild:
                await send_to_any_log("warning", BotStrings.LOG_EVENT_MSG_E22B.format(event_id=event_id), emoji=LogEmojis.WARNING)
                return False

            event = await guild.fetch_scheduled_event(int(event_id))
            await event.delete()
        except discord.NotFound:
            await send_to_any_log("warning", BotStrings.LOG_EVENT_MSG_D0EB.format(event_id=event_id), emoji=LogEmojis.WARNING)
            await EventManager.cleanup_extension_data(event_id=event_id)
            return True
        except Exception as exc:
            await send_to_any_log("error", BotStrings.LOG_EVENT_MSG_7381.format(event_id=event_id, e=exc), emoji=LogEmojis.ERROR)
            return False

        # Не очищаем tracking до успешного fetch/delete выше.
        await EventManager.cleanup_extension_data(event_id=event_id)
        await send_to_any_log("success", BotStrings.LOG_EVENT_MSG_9FA5.format(event_id=event_id), emoji=LogEmojis.SUCCESS)
        return True

    @staticmethod
    async def _download_image(path_or_url: Optional[str]) -> Optional[bytes]:
        """Загружает изображение для мероприятия (поддерживает URL и локальные пути)."""
        if not path_or_url or not isinstance(path_or_url, str):
            return None

        path_or_url = str(path_or_url).strip()
        
        # 1. Локальные файлы допускаются только из доверенных медиакatalogов.
        if not path_or_url.startswith(('http://', 'https://')):
            local_path = resolve_local_media_file(path_or_url)
            if local_path:
                try:
                    return await read_local_media_file(local_path)
                except Exception as e:
                    await send_to_any_log("warning", BotStrings.LOG_EVENT_MSG_E28F.format(p=local_path, e=e))

            try:
                scheme = urllib.parse.urlsplit(path_or_url).scheme.lower()
            except ValueError:
                return None
            path_parts = path_or_url.replace("\\", "/").split("/")
            is_host_path = (
                (ntpath.isabs(path_or_url) and not path_or_url.startswith("//"))
                or bool(ntpath.splitdrive(path_or_url)[0])
                or ".." in path_parts
                or bool(scheme and scheme not in ("http", "https"))
            )
            if is_host_path:
                return None

            from modules_utils.discord.discord_utils import resolve_asset_url
            resolved_url = resolve_asset_url(path_or_url)
            if resolved_url and resolved_url.startswith('http'):
                path_or_url = resolved_url
            else:
                return None

        # 2. Если это URL, загружаем с проверкой Content-Length и каждого чанка.
        try:
            data, status, error = await download_media_bytes(path_or_url)
            if data is not None:
                return data
            await send_to_any_log(
                "error",
                BotStrings.LOG_EMBED_IMG_FETCH_ERROR.format(
                    url=path_or_url, context="discord_event", status=status,
                    error=error or f"HTTP {status}"
                ),
                emoji=LogEmojis.ERROR,
            )
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_EVENT_URL.format(path_or_url=path_or_url, e=e), emoji=LogEmojis.ERROR)
        return None

    @staticmethod
    def _get_state_lock() -> asyncio.Lock:
        if EventManager._state_lock is None:
            EventManager._state_lock = asyncio.Lock()
        return EventManager._state_lock

    @staticmethod
    def _serialize_active_events() -> Dict[str, Any]:
        # guild объект не сериализуется; восстанавливаем по guild_id.
        out: Dict[str, Any] = {}
        for sid, data in (EventManager._active_events or {}).items():
            if not isinstance(data, dict):
                continue
            item = dict(data)
            item.pop("guild", None)
            gid = item.get("guild_id")
            try:
                item["guild_id"] = int(gid) if gid is not None else None
            except Exception:
                item["guild_id"] = None
            out[str(sid)] = item
        return out

    @staticmethod
    async def _persist_state() -> None:
        try:
            from modules_utils.system.runtime_state import get_runtime_state_store
            store = get_runtime_state_store()
            await store.init_db()
            await store.set_state(EventManager._RUNTIME_STATE_KEY, EventManager._serialize_active_events())
        except Exception as e:
            log_suppressed_exception(e, "EventManager:_persist_state")

    @staticmethod
    async def ensure_state_loaded() -> None:
        if EventManager._state_loaded:
            return
        async with EventManager._get_state_lock():
            if EventManager._state_loaded:
                return
            try:
                from modules_utils.system.runtime_state import get_runtime_state_store
                store = get_runtime_state_store()
                await store.init_db()
                raw = await store.get_state(EventManager._RUNTIME_STATE_KEY, {})
                if isinstance(raw, dict):
                    for sid, data in raw.items():
                        if not isinstance(data, dict):
                            continue
                        item = dict(data)
                        gid = item.get("guild_id")
                        try:
                            item["guild_id"] = int(gid) if gid is not None else None
                        except Exception:
                            item["guild_id"] = None
                        # guild восстановим лениво в extend/delete.
                        item.pop("guild", None)
                        EventManager._active_events[str(sid)] = item
            except Exception as e:
                log_suppressed_exception(e, "EventManager:ensure_state_loaded")
                raise
            EventManager._state_loaded = True

    @staticmethod
    async def store_event(stream_id: str, data: Dict[str, Any]):
        """Сохраняет данные о запущенном событии (память + runtime_state)."""
        await EventManager.ensure_state_loaded()
        existing = EventManager._active_events.get(str(stream_id)) or {}
        EventManager._active_events[str(stream_id)] = {**existing, **data}
        await EventManager._persist_state()

    @staticmethod
    def get_event_data(stream_id: str) -> Optional[Dict[str, Any]]:
        """Получает данные о событии по stream_id (только память; перед критичными операциями вызывать ensure_state_loaded)."""
        return EventManager._active_events.get(str(stream_id))

    @staticmethod
    async def remove_event(stream_id: str):
        """Удаляет запись о событии и сохраняет runtime state."""
        await EventManager.ensure_state_loaded()
        EventManager._active_events.pop(str(stream_id), None)
        await EventManager._persist_state()