# modules_utils/discord/webhook_manager.py
import os
import json
import asyncio
import random
import aiohttp
from typing import Optional, Dict, Any, List, Tuple
import discord

from settings.config import Config
from modules_utils.core.files import get_config_path
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception

# Задержки: retry_after от Discord обязателен к соблюдению (не срезаем до 5 сек),
# небольшой jitter снижает вероятность синхронного повтора нескольких вебхуков.
RETRY_AFTER_MIN = 0.1
RETRY_JITTER_MIN = 0.05
RETRY_JITTER_MAX = 0.25

# Адаптивная пауза между массовыми проверками/созданием вебхуков при старте.
WEBHOOK_BATCH_BASE_DELAY = 0.3
WEBHOOK_BATCH_BACKOFF_FACTOR = 1.5
WEBHOOK_BATCH_MAX_DELAY = 2.0


def _retry_delay(retry_after: Any) -> float:
    """Реальное значение retry_after + небольшой jitter (без обрезания до 5 сек)."""
    try:
        delay = float(retry_after)
    except (TypeError, ValueError):
        delay = 1.5
    return max(delay, RETRY_AFTER_MIN) + random.uniform(RETRY_JITTER_MIN, RETRY_JITTER_MAX)


def _read_json_file(file_path: str) -> Any:
    """Синхронное чтение JSON (вызывается только через asyncio.to_thread)."""
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


class WebhookManager:
    """
    Централизованный менеджер управления вебхуками Discord.
        Автоматически проверяет и создает вебхуки и атомарно сохраняет их конфигурацию.
    """

    _webhook_cache: Dict[str, discord.Webhook] = {}
    # Блокировка создаётся лениво и привязана к текущему event loop (как в HttpClient).
    # Отдельная ссылка на loop нужна потому, что asyncio.Lock._loop в 3.14 остаётся
    # None до первого contention — проверять его нельзя, lock пересоздавался бы
    # при каждом вызове и не сериализовал бы доступ к кэшу.
    _cache_lock: Optional[asyncio.Lock] = None
    _cache_lock_loop: Optional[asyncio.AbstractEventLoop] = None
    # Обратный индекс webhook_id -> URL: после рестарта в конфиге лежит только
    # ID, поэтому инвалидация должна уметь находить кэш и по нему тоже.
    _webhook_urls_by_id: Dict[str, str] = {}
    # Отдельная блокировка создания/поиска вебхука: _cache_lock защищает только
    # словарь объектов, но не гонку «два вызова одновременно не нашли и создали
    # по вебхуку». Без неё в канале копятся дубликаты с одинаковым именем.
    _ensure_lock: Optional[asyncio.Lock] = None
    _ensure_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    CONFIG_DIRECTORIES = [
        "live_configs",
        "group_configs",
        "youtube_configs",
        "twitch_configs",
        "vk_com_live_configs",
        "rutube_configs",
        "kick_configs",
        "goodgame_configs",
        "vk_asset_configs",
    ]

    SYSTEM_CONFIG_FILES = [
        "secret_vendors_config.json",
        "game_schedule_config.json",
        "twitch_drops_config.json",
        "div2_wendors_week_config.json",
    ]

    @classmethod
    async def _get_cache_lock(cls) -> asyncio.Lock:
        """Возвращает Lock кэша, созданный для текущего event loop."""
        loop = asyncio.get_running_loop()
        if cls._cache_lock is None or cls._cache_lock_loop is not loop:
            cls._cache_lock = asyncio.Lock()
            cls._cache_lock_loop = loop
        return cls._cache_lock

    @classmethod
    async def _get_ensure_lock(cls) -> asyncio.Lock:
        """Lock сериализует поиск/создание вебхука в рамках одного event loop."""
        loop = asyncio.get_running_loop()
        if cls._ensure_lock is None or cls._ensure_lock_loop is not loop:
            cls._ensure_lock = asyncio.Lock()
            cls._ensure_lock_loop = loop
        return cls._ensure_lock

    @staticmethod
    def _is_usable_webhook(webhook: Any) -> bool:
        """Проверяет, что у вебхука есть токен для выполнения запросов.

        channel.webhooks() возвращает также Channel Follower (type 2) и
        Application (type 3) вебхуки — у них token=None, а discord.py всё равно
        строит url вида '.../None'. Такой URL не проходит валидацию from_url(),
        поэтому отправка тихо обрывалась, хотя вебхук «найден».
        """
        if webhook is None:
            return False
        token = getattr(webhook, "token", None)
        if not isinstance(token, str) or len(token.strip()) < 60:
            return False
        url = getattr(webhook, "url", None)
        return isinstance(url, str) and bool(url.strip()) and not url.rstrip("/").endswith("/None")

    @classmethod
    def _remember_webhook_id(cls, webhook: Any, url: str) -> None:
        """Запоминает соответствие ID и URL для инвалидации по ID."""
        wh_id = getattr(webhook, "id", None)
        if wh_id is not None:
            cls._webhook_urls_by_id[str(wh_id)] = url

    @classmethod
    async def clear_cache(cls) -> None:
        """Очищает кэш объектов Webhook (только централизованный shutdown)."""
        async with await cls._get_cache_lock():
            cls._webhook_cache.clear()
            cls._webhook_urls_by_id.clear()

    @classmethod
    async def get_webhook(
        cls,
        url: str,
        session: Optional[aiohttp.ClientSession] = None,
        bot: Optional[discord.Client] = None,
    ) -> Optional[discord.Webhook]:
        """Возвращает кэшированный инстанс discord.Webhook или создает новый."""
        if not url or not isinstance(url, str) or not url.strip():
            return None
        clean_url = url.strip()
        lock = await cls._get_cache_lock()
        async with lock:
            # Привязываем вебхук к боту (client=bot), чтобы у него было состояние (state):
            # discord.py не позволяет отправлять view с интерактивными компонентами (кнопками)
            # через вебхук без состояния — интеракции кликов некому диспетчить.
            bot_connection = getattr(bot, "_connection", None) if bot is not None else None
            bot_bindable = (
                bot_connection is not None
                and getattr(getattr(bot, "http", None), "token", None) is not None
            )
            if bot_bindable:
                wh = cls._webhook_cache.get(clean_url)
                if wh is not None:
                    if getattr(wh, "_state", None) is bot_connection:
                        return wh
                    cls._webhook_cache.pop(clean_url, None)
                try:
                    wh = discord.Webhook.from_url(clean_url, client=bot)
                    cls._webhook_cache[clean_url] = wh
                    cls._remember_webhook_id(wh, clean_url)
                    return wh
                except Exception:
                    cls._webhook_cache.pop(clean_url, None)

            from modules_utils.net.http_client import HttpClient
            curr_session = session if (session is not None and not session.closed) else await HttpClient.get_session()

            wh = cls._webhook_cache.get(clean_url)
            if wh is not None:
                wh_session = getattr(wh, "session", None)
                if wh_session is None:
                    adapter = getattr(wh, "_adapter", None)
                    wh_session = getattr(adapter, "session", None) if adapter else None

                if wh_session is not None and not wh_session.closed and (session is None or wh_session is curr_session):
                    return wh
                cls._webhook_cache.pop(clean_url, None)

            try:
                wh = discord.Webhook.from_url(clean_url, session=curr_session)
                cls._webhook_cache[clean_url] = wh
                cls._remember_webhook_id(wh, clean_url)
                return wh
            except Exception:
                return None

    @classmethod
    async def invalidate_webhook(cls, url: Optional[str]) -> None:
        """Инвалидирует кэшированный инстанс вебхука при удалении или ошибке 404."""
        if url and isinstance(url, str):
            lock = await cls._get_cache_lock()
            async with lock:
                clean_url = url.strip()
                cls._webhook_cache.pop(clean_url, None)
                for wh_id, cached_url in list(cls._webhook_urls_by_id.items()):
                    if cached_url == clean_url:
                        cls._webhook_urls_by_id.pop(wh_id, None)

    @classmethod
    async def invalidate_webhook_id(cls, webhook_id: Optional[Any]) -> None:
        """Инвалидирует кэш по ID вебхука (для конфигов, где URL не хранится)."""
        if webhook_id is None:
            return
        lock = await cls._get_cache_lock()
        async with lock:
            url = cls._webhook_urls_by_id.pop(str(webhook_id), None)
            if url:
                cls._webhook_cache.pop(url, None)

    @classmethod
    async def send_webhook_safely(
        cls,
        bot: discord.Client,
        webhook_url: str,
        config: Dict[str, Any],
        config_file: Optional[str] = None,
        files: Optional[List[Any]] = None,
        max_retries: int = 2,
        **send_kwargs: Any
    ) -> Tuple[Optional[Any], Optional[str]]:
        """
        Безопасно отправляет сообщение через Webhook с поддержкой:
        - In-memory кэширования объекта Webhook
        - Graceful Rate Limit Handling (перехват 429 / RateLimited с паузой retry_after)
        - Автоматического пересоздания вебхука при 404 NotFound
        (сброс файловых дескрипторов при повторных попытках делает refresh_discord_files)
        Возвращает кортеж (sent_message, effective_webhook_url).
        """
        current_url = webhook_url
        from modules_utils.discord.discord_utils import refresh_discord_files, prepare_embed_local_files

        # Если включен DONT_CHANGE_AVATARS_WEBHOOK, не переопределяем аватар при отправке
        if getattr(Config, "DONT_CHANGE_AVATARS_WEBHOOK", False) and "avatar_url" in send_kwargs:
            send_kwargs.pop("avatar_url", None)
        elif "avatar_url" in send_kwargs and send_kwargs["avatar_url"] is not discord.utils.MISSING:
            raw_av = send_kwargs["avatar_url"]
            if raw_av:
                from modules_utils.discord.discord_utils import resolve_webhook_avatar_url
                media_ctx = (config or {}).get("name") or (config or {}).get("platform_id") or "webhook"
                hosted_av = await resolve_webhook_avatar_url(bot, raw_av, context=media_ctx)
                if hosted_av:
                    send_kwargs["avatar_url"] = hosted_av
                else:
                    send_kwargs.pop("avatar_url", None)
            else:
                send_kwargs.pop("avatar_url", None)

        # Проверяем эмбеды и подготавливаем файлы / нормализуем ссылки
        target_embeds = []
        embeds_arg = send_kwargs.get("embeds")
        embed_arg = send_kwargs.get("embed")
        if embeds_arg and embeds_arg is not discord.utils.MISSING:
            target_embeds = list(embeds_arg) if isinstance(embeds_arg, (list, tuple)) else [embeds_arg]
        elif embed_arg and embed_arg is not discord.utils.MISSING:
            target_embeds = [embed_arg]

        if target_embeds:
            from modules_utils.discord.discord_utils import collect_embed_media_files
            extra_files = []
            media_ctx = (config or {}).get("name") or (config or {}).get("platform_id") or "webhook"
            media_files = await collect_embed_media_files(target_embeds, context=media_ctx)
            if media_files:
                extra_files.extend(media_files)
            for emb in target_embeds:
                if isinstance(emb, discord.Embed):
                    emb_files = prepare_embed_local_files(emb)
                    if emb_files:
                        extra_files.extend(emb_files)
            if extra_files:
                files = (files or []) + extra_files

        auth_recreated = False
        for attempt in range(max_retries + 1):
            webhook = await cls.get_webhook(current_url, bot=bot)
            if not webhook:
                # Раньше тихий break: пользователь видел «бот перестал слать»,
                # хотя причина была в невалидном URL/токене вебхука.
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_WEBHOOKS_INVALID_TOKEN.format(
                        webhook_id=(config or {}).get("webhook_id", "?"),
                        channel_id=(config or {}).get("discord_channel_id") or (config or {}).get("channel_id") or "?",
                    ),
                    emoji=LogEmojis.WARNING,
                    targets=["console", "file"]
                )
                break

            destination_id = (config or {}).get("discord_channel_id") or (config or {}).get("channel_id")
            webhook_channel_id = getattr(webhook, "channel_id", None)
            destination = None
            if destination_id and not webhook_channel_id:
                fetch_webhook = getattr(webhook, "fetch", None)
                if callable(fetch_webhook):
                    try:
                        fetched_webhook = await fetch_webhook()
                        if fetched_webhook is not None:
                            webhook = fetched_webhook
                            webhook_channel_id = getattr(webhook, "channel_id", None)
                            lock = await cls._get_cache_lock()
                            async with lock:
                                cls._webhook_cache[current_url] = webhook
                                cls._remember_webhook_id(webhook, current_url)
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:send_webhook_safely:fetch_webhook")

            if destination_id:
                if not webhook_channel_id:
                    # Без channel_id старого вебхука нельзя доказать, что он
                    # всё ещё принадлежит текущему назначению.
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOKS_DESTINATION_UNVERIFIED.format(
                            webhook_id=(config or {}).get("webhook_id", "?"),
                        ),
                        emoji=LogEmojis.WARNING,
                    )
                    await cls.invalidate_webhook(current_url)
                    await cls.invalidate_webhook_id((config or {}).get("webhook_id"))
                    new_wh_url = await cls.ensure_config_webhook(bot, config, file_path=config_file, recreate=True)
                    if new_wh_url and new_wh_url != current_url:
                        current_url = new_wh_url
                        continue
                    break

                from modules_utils.discord.discord_utils import resolve_discord_channel
                expected_channel_id = None
                try:
                    destination = await resolve_discord_channel(bot, destination_id)
                    if isinstance(destination, discord.Thread):
                        parent = getattr(destination, "parent", None)
                        expected_channel_id = getattr(destination, "parent_id", None) or getattr(parent, "id", None)
                    elif destination is not None:
                        expected_channel_id = getattr(destination, "id", None)
                except (TypeError, ValueError):
                    expected_channel_id = None
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:send_webhook_safely")

                if destination is None or expected_channel_id is None:
                    # Особенно важно при смене A -> B: None не означает «совпало»,
                    # поэтому старый вебхук нельзя отправлять в A.
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOK_DESTINATION_UNRESOLVED.format(
                            destination_id=destination_id
                        ),
                        emoji=LogEmojis.WARNING,
                    )
                    await cls.invalidate_webhook(current_url)
                    await cls.invalidate_webhook_id((config or {}).get("webhook_id"))
                    break

                configured_thread_id = (config or {}).get("thread_id")
                if configured_thread_id and (
                    not isinstance(destination, discord.Thread)
                    or str(destination.id) != str(configured_thread_id)
                ):
                    try:
                        configured_thread = await resolve_discord_channel(bot, configured_thread_id)
                        thread_parent_id = getattr(configured_thread, "parent_id", None)
                        if not isinstance(configured_thread, discord.Thread) or str(thread_parent_id) != str(expected_channel_id):
                            raise ValueError(str(BotStrings.ERR_DISCORD_THREAD_WRONG_PARENT))
                        destination = configured_thread
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:send_webhook_safely:thread")
                        await send_to_any_log(
                            "warning",
                            BotStrings.LOG_WEBHOOK_THREAD_UNVERIFIED.format(
                                thread_id=configured_thread_id
                            ),
                            emoji=LogEmojis.WARNING,
                        )
                        break

                thread_arg = send_kwargs.get("thread", discord.utils.MISSING)
                if thread_arg is discord.utils.MISSING or thread_arg is None:
                    if isinstance(destination, discord.Thread):
                        send_kwargs["thread"] = discord.Object(id=destination.id)

                # URL из JSON мог остаться от старого канала после смены назначения.
                if str(webhook_channel_id) != str(expected_channel_id):
                    await cls.invalidate_webhook(current_url)
                    await cls.invalidate_webhook_id((config or {}).get("webhook_id"))
                    new_wh_url = await cls.ensure_config_webhook(bot, config, file_path=config_file, recreate=True)
                    if new_wh_url and new_wh_url != current_url:
                        current_url = new_wh_url
                        continue
                    break

            current_files = refresh_discord_files(files)
            try:
                sent_msg = await webhook.send(files=current_files or discord.utils.MISSING, wait=True, **send_kwargs)
                return sent_msg, current_url
            except discord.NotFound:
                # 404: Вебхук был удален на сервере
                await cls.invalidate_webhook(current_url)
                await cls.invalidate_webhook_id((config or {}).get("webhook_id"))
                new_wh_url = await cls.ensure_config_webhook(bot, config, file_path=config_file, recreate=True)
                if new_wh_url and new_wh_url != current_url:
                    current_url = new_wh_url
                    continue
                break
            except (RuntimeError, discord.ClientException) as r_err:
                # Перехват ошибки закрытой сессии aiohttp/discord.py (RuntimeError / ClientException: Session is closed).
                # Глобальную сессию НЕ закрываем: её lifecycle управляется централизованным shutdown.
                err_str = str(r_err).lower()
                await cls.invalidate_webhook(current_url)
                if "session is closed" in err_str or "session" in err_str:
                    if attempt < max_retries:
                        await asyncio.sleep(0.5)
                        continue
                await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_AF9D.format(v0=type(r_err).__name__, r_err=r_err), emoji=LogEmojis.ERROR)
                break
            except aiohttp.ClientError as c_err:
                await cls.invalidate_webhook(current_url)
                if attempt < max_retries:
                    await asyncio.sleep(1.0)
                    continue
                await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_CLIENTERROR.format(c_err=c_err), emoji=LogEmojis.ERROR)
                break
            except (discord.RateLimited, discord.HTTPException) as err:
                status = getattr(err, "status", None)
                code = getattr(err, "code", None)
                # discord.py 2.7.1: 403 -> Forbidden, но 401 -> обычный
                # HTTPException (discord.Unauthorized в этой версии нет).
                # Поэтому проверяем status, а не только тип исключения.
                if isinstance(err, discord.Forbidden) or status in (401, 403):
                    await cls.invalidate_webhook(current_url)
                    await cls.invalidate_webhook_id((config or {}).get("webhook_id"))
                    if auth_recreated:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_WEBHOOKS_WEBHOOKS_HTTP_CODE.format(status=status, code=code, err=err),
                            emoji=LogEmojis.ERROR,
                            targets=["console", "file"]
                        )
                        break
                    auth_recreated = True
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOKS_AUTH_RECREATE.format(
                            webhook_id=(config or {}).get("webhook_id", "?"),
                            status=status,
                        ),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
                    new_wh_url = await cls.ensure_config_webhook(bot, config, file_path=config_file, recreate=True)
                    if new_wh_url and new_wh_url != current_url:
                        current_url = new_wh_url
                        continue
                    break
                elif isinstance(err, discord.RateLimited) or status == 429:
                    # Старый код обрезал retry_after до 5 сек — Discord мог вернуть
                    # больше, и следующий запрос снова упирался в лимит.
                    raw_retry_after = getattr(err, "retry_after", 1.5)
                    delay = _retry_delay(raw_retry_after)
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOKS_WEBHOOKS_RATE_LIMIT.format(retry_after=delay),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
                    await asyncio.sleep(delay)
                    continue
                else:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_WEBHOOKS_WEBHOOKS_HTTP_CODE.format(status=status, code=code, err=err),
                        emoji=LogEmojis.ERROR,
                        targets=["console", "file"]
                    )
                    break
            except Exception as e:
                err_str = str(e).lower()
                if "session is closed" in err_str or "session" in err_str:
                    await cls.invalidate_webhook(current_url)
                    if attempt < max_retries:
                        await asyncio.sleep(0.5)
                        continue
                await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_DC87.format(e=e), emoji=LogEmojis.ERROR)
                break

        return None, current_url

    @classmethod
    async def edit_webhook_message_safely(
        cls,
        bot: discord.Client,
        webhook_url: str,
        message_id: int,
        config: Dict[str, Any],
        content: Optional[str] = None,
        embeds: Optional[List[discord.Embed]] = None,
        view: Optional[discord.ui.View] = None,
        max_retries: int = 2
    ) -> bool:
        """
        Безопасно редактирует сообщение вебхука по ID сообщения (In-place update).
        Эмбеды подготавливаются так же, как при отправке (send_webhook_safely):
        нормализация URL, рехост внешних картинок, локальные файлы -> attachment://,
        отбрасывание невалидных ссылок. Иначе Discord отвечает
        50035 "Invalid Form Body: embeds.N.image.url: Not a well formed URL".
        Работаем с копиями эмбедов, чтобы резервное редактирование через бота
        (discord_client.edit_message_async) получило оригиналы без attachment://.
        """
        current_url = webhook_url
        thread_id = config.get("thread_id")
        thread_obj = discord.Object(id=int(thread_id)) if thread_id else discord.utils.MISSING

        # Подготовка эмбедов: копируем и санитизируем (как в send-пути)
        target_embeds: List[discord.Embed] = []
        prepared_attachments: List[Any] = []
        if embeds is not None:
            from modules_utils.discord.discord_utils import collect_embed_media_files, prepare_embed_local_files, refresh_discord_files
            raw_list = list(embeds) if isinstance(embeds, (list, tuple)) else [embeds]
            media_ctx = (config or {}).get("name") or (config or {}).get("platform_id") or "webhook_edit"
            for emb in raw_list:
                if isinstance(emb, discord.Embed):
                    try:
                        target_embeds.append(discord.Embed.from_dict(emb.to_dict()))
                    except Exception:
                        target_embeds.append(emb)
                else:
                    target_embeds.append(emb)

            media_files = await collect_embed_media_files(target_embeds, context=media_ctx)
            if media_files:
                prepared_attachments.extend(media_files)
            for emb in target_embeds:
                if isinstance(emb, discord.Embed):
                    emb_files = prepare_embed_local_files(emb)
                    if emb_files:
                        prepared_attachments.extend(emb_files)

        for attempt in range(1, max_retries + 1):
            try:
                webhook = await cls.get_webhook(current_url, bot=bot)
                if not webhook:
                    # Как в send_webhook_safely: нет вебхука — выходим, вызывающий
                    # код выполнит фоллбэк на бота; раньше падало с AttributeError.
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOKS_INVALID_TOKEN.format(
                            webhook_id=config.get("webhook_id", "?"),
                            channel_id=config.get("discord_channel_id") or config.get("channel_id") or "?",
                        ),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
                    return False
                # refresh_discord_files сбрасывает файловые дескрипторы перед повторной отправкой
                current_files = refresh_discord_files(prepared_attachments) if prepared_attachments else None
                await webhook.edit_message(
                    message_id=int(message_id),
                    content=content if content is not None else discord.utils.MISSING,
                    embeds=target_embeds if embeds is not None else discord.utils.MISSING,
                    attachments=current_files if current_files else discord.utils.MISSING,
                    view=view if view is not None else discord.utils.MISSING,
                    thread=thread_obj
                )
                return True
            except discord.NotFound:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_WEBHOOKS_WEBHOOKS_NOT_FOUND.format(message_id=message_id),
                    emoji=LogEmojis.WARNING
                )
                return False
            except (discord.RateLimited, discord.HTTPException) as err:
                status = getattr(err, "status", None)
                code = getattr(err, "code", None)
                if isinstance(err, discord.RateLimited) or status == 429:
                    delay = _retry_delay(getattr(err, "retry_after", 1.5))
                    await asyncio.sleep(delay)
                    continue
                else:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_WEBHOOKS_WEBHOOKS_HTTP_CODE_606A.format(message_id=message_id, status=status, code=code, err=err),
                        emoji=LogEmojis.ERROR
                    )
                    return False
            except Exception as e:
                err_str = str(e).lower()
                if "session is closed" in err_str or "session" in err_str:
                    # Сессия закрывается только централизованным shutdown —
                    # здесь достаточно инвалидировать конкретный вебхук.
                    await cls.invalidate_webhook(current_url)
                    if attempt < max_retries:
                        await asyncio.sleep(0.5)
                        continue
                await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_1F8B.format(e=e), emoji=LogEmojis.ERROR)
                return False

        return False

    @classmethod
    async def get_avatar_bytes(cls, avatar_setting: Optional[str]) -> Optional[bytes]:
        """
        Загружает байты аватара:
        - Если включен флаг DONT_CHANGE_AVATARS_WEBHOOK, возвращает None (не меняем аватар).
        - Из локального файла, если путь указывает на существующий файл.
        - Через HTTP/HTTPS запрос, если указан полный веб-URL.
        """
        if getattr(Config, "DONT_CHANGE_AVATARS_WEBHOOK", False):
            return None

        if not avatar_setting or not isinstance(avatar_setting, str):
            return None

        avatar_setting = avatar_setting.strip()
        if not avatar_setting:
            return None

        from modules_utils.core.media_paths import resolve_local_media_file
        from modules_utils.discord.discord_utils import download_media_bytes, read_local_media_file

        local_path = resolve_local_media_file(avatar_setting)
        if local_path:
            try:
                return await read_local_media_file(local_path)
            except Exception as e:
                await send_to_any_log("warning", BotStrings.LOG_WEBHOOKS_WEBHOOKS_74DE.format(local_path=local_path, e=e), emoji=LogEmojis.WARNING)

        from modules_utils.core.url_utils import normalize_url
        norm_url = normalize_url(avatar_setting)
        if norm_url:
            try:
                data, status, error = await download_media_bytes(norm_url)
                if data is not None:
                    return data
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_WEBHOOKS_WEBHOOKS_D1AA.format(norm_url=norm_url, e=error or f"HTTP {status}"),
                    emoji=LogEmojis.WARNING,
                )
            except Exception as e:
                await send_to_any_log("warning", BotStrings.LOG_WEBHOOKS_WEBHOOKS_D1AA.format(norm_url=norm_url, e=e), emoji=LogEmojis.WARNING)

        return None

    @classmethod
    async def save_config_file(cls, file_path: str, config: Dict[str, Any]) -> bool:
        """Сохраняет обновленную конфигурацию обратно в JSON-файл (без блокировки event loop)."""
        if not file_path or not os.path.exists(file_path):
            return False
        # Строим persist один раз, до try: раньше при падении _atomic_write блок
        # except обращался к переменной, которая могла быть ещё не определена.
        persist = {
            k: v for k, v in config.items()
            if k not in ("schedule", "chains", "rules")
        }
        persist.pop("webhook", None)
        try:
            from modules_utils.core.cache_utils import _atomic_write
            await asyncio.to_thread(_atomic_write, file_path, persist)
            return True
        except Exception as write_err:
            await send_to_any_log(
                "error",
                BotStrings.LOG_WEBHOOKS_WEBHOOKS_F60E.format(
                    file_path=file_path,
                    write_err=write_err,
                ),
                emoji=LogEmojis.ERROR,
            )
            return False

    @classmethod
    async def ensure_config_webhook(
        cls,
        bot: discord.Client,
        config: Dict[str, Any],
        file_path: Optional[str] = None,
        recreate: bool = False
    ) -> Optional[str]:
        """Сериализованная обёртка: ищет/создаёт вебхук без гонки дубликатов."""
        lock = await cls._get_ensure_lock()
        async with lock:
            return await cls._ensure_config_webhook_impl(bot, config, file_path, recreate)

    @classmethod
    async def _ensure_config_webhook_impl(
        cls,
        bot: discord.Client,
        config: Dict[str, Any],
        file_path: Optional[str] = None,
        recreate: bool = False
    ) -> Optional[str]:
        """
        Проверяет наличие и валидность вебхука для переданной конфигурации.
        Если вебхук отсутствует, невалиден или удален — находит существующий вебхук бота
        или автоматически создает новый вебхук в целевом канале Discord.
        Обновляет словарь config и (при наличии file_path) сохраняет изменения в JSON.
        """
        if not bot or not bot.is_ready():
            return config.get("webhook_url")

        channel_id = config.get("discord_channel_id") or config.get("channel_id")
        if not channel_id:
            return config.get("webhook_url")

        try:
            channel_id_int = int(channel_id)
        except (ValueError, TypeError):
            return config.get("webhook_url")

        # Получаем целевой канал Discord
        from modules_utils.discord.discord_utils import resolve_discord_channel
        try:
            channel = await resolve_discord_channel(bot, channel_id_int)
        except (TypeError, ValueError):
            channel = None
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:ensure_config_webhook")
            channel = None

        if not channel:
            return config.get("webhook_url")

        # Если это тред (Thread), вебхуки создаются на родительском текстовом канале
        target_channel = channel
        if isinstance(channel, discord.Thread):
            target_channel = channel.parent
            if not target_channel:
                return config.get("webhook_url")

        if not hasattr(target_channel, "webhooks") or not hasattr(target_channel, "create_webhook"):
            return config.get("webhook_url")

        guild = getattr(target_channel, "guild", None)
        if guild:
            me = guild.me
            if not me and bot.user:
                try:
                    me = await guild.fetch_member(bot.user.id)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:ensure_config_webhook")
            if me:
                perms = target_channel.permissions_for(me)
                if not perms.manage_webhooks:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_WEBHOOKS_WEBHOOKS_MANAGE_WEBHOOKS.format(target_channel_name=target_channel.name, target_channel_id=target_channel.id),
                        emoji=LogEmojis.WARNING,
                        targets=["console", "file"]
                    )
                    return config.get("webhook_url")

        # Имя вебхука
        from modules_utils.discord.discord_utils import get_embed_visual
        desired_name = (
            get_embed_visual(config, "webhook_username")
            or config.get("name")
            or config.get("platform_id")
            or str(BotStrings.WEBHOOK_FALLBACK_NAME)
        )
        desired_name = str(desired_name).strip()
        if not desired_name:
            desired_name = str(BotStrings.WEBHOOK_FALLBACK_NAME)
        if len(desired_name) > 80:
            desired_name = desired_name[:80]

        # Аватар вебхука
        desired_avatar = (
            get_embed_visual(config, "webhook_avatar_url")
            or get_embed_visual(config, "author_icon_url")
        )

        current_url = config.get("webhook_url")
        current_id = str(config.get("webhook_id") or "").strip()

        try:
            existing_webhooks = await target_channel.webhooks()
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_2286.format(target_channel_name=target_channel.name, e=e), emoji=LogEmojis.ERROR)
            return current_url

        # 1. Ищем текущий вебхук по URL (рантайм) или webhook_id (JSON).
        # ОБЯЗАТЕЛЬНО проверяем токен: channel.webhooks() отдаёт и follower-,
        # и application-вебхуки, у которых token=None и url заканчивается на
        # '/None'. Раньше такой вебхук попадал в конфиг и все отправки тихо
        # обрывались в discord.Webhook.from_url().
        matching_wh = None
        rejected_id = None
        if not recreate:
            if current_url:
                matching_wh = next((w for w in existing_webhooks if w.url == current_url), None)
            if matching_wh is None and current_id:
                matching_wh = next((w for w in existing_webhooks if str(w.id) == current_id), None)
            if matching_wh is not None and not cls._is_usable_webhook(matching_wh):
                rejected_id = str(matching_wh.id)
                matching_wh = None
            if matching_wh:
                config["webhook_url"] = matching_wh.url
                config["webhook_id"] = str(matching_wh.id)
                config["webhook_username"] = desired_name
                if desired_avatar:
                    config["webhook_avatar_url"] = desired_avatar
                    if not matching_wh.avatar and not getattr(Config, "DONT_CHANGE_AVATARS_WEBHOOK", False):
                        avatar_bytes = await cls.get_avatar_bytes(desired_avatar)
                        if avatar_bytes:
                            try:
                                await matching_wh.edit(avatar=avatar_bytes)
                            except Exception as _exc:
                                log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:ensure_config_webhook")
                if file_path:
                    await cls.save_config_file(file_path, config)
                return matching_wh.url

        if rejected_id:
            await cls.invalidate_webhook_id(rejected_id)
            await send_to_any_log(
                "warning",
                BotStrings.LOG_WEBHOOKS_INVALID_TOKEN.format(
                    webhook_id=rejected_id,
                    channel_id=target_channel.id,
                ),
                emoji=LogEmojis.WARNING,
                targets=["console", "file"]
            )

        # 2. Ищем существующий вебхук, созданный ботом на этом канале с совпадающим именем.
        # При recreate пропускаем только текущий битый ID: если в канале уже есть
        # другой валидный дубль, используем его вместо создания нового.
        bot_user_id = bot.user.id if bot.user else None
        matching_wh = next(
            (w for w in existing_webhooks
             if (w.user and bot_user_id and w.user.id == bot_user_id and w.name == desired_name
                 and cls._is_usable_webhook(w)
                 and (not recreate or str(w.id) != current_id))),
            None
        )
        if matching_wh:
            config["webhook_url"] = matching_wh.url
            config["webhook_id"] = str(matching_wh.id)
            config["webhook_username"] = desired_name
            if desired_avatar:
                config["webhook_avatar_url"] = desired_avatar
                if not matching_wh.avatar and not getattr(Config, "DONT_CHANGE_AVATARS_WEBHOOK", False):
                    avatar_bytes = await cls.get_avatar_bytes(desired_avatar)
                    if avatar_bytes:
                        try:
                            await matching_wh.edit(avatar=avatar_bytes)
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "modules_utils/discord/webhook_manager.py:ensure_config_webhook")
            if file_path:
                await cls.save_config_file(file_path, config)
            return matching_wh.url

        # 3. Если подходящий вебхук не найден или запрошено пересоздание — создаем новый
        avatar_bytes = await cls.get_avatar_bytes(desired_avatar)
        try:
            new_wh = await target_channel.create_webhook(
                name=desired_name,
                avatar=avatar_bytes,
                reason=str(BotStrings.WEBHOOK_CREATE_REASON).format(name=desired_name)
            )
            config["webhook_url"] = new_wh.url
            config["webhook_id"] = str(new_wh.id)
            config["webhook_username"] = desired_name
            if desired_avatar:
                config["webhook_avatar_url"] = desired_avatar

            if file_path:
                await cls.save_config_file(file_path, config)

            await send_to_any_log(
                "success",
                BotStrings.LOG_WEBHOOKS_WEBHOOKS_285F.format(desired_name=desired_name, target_channel_name=target_channel.name, target_channel_id=target_channel.id),
                emoji=LogEmojis.SUCCESS,
                targets=["console", "file", "discord"]
            )
            return new_wh.url
        except Exception as create_err:
            await send_to_any_log(
                "error",
                BotStrings.LOG_WEBHOOKS_WEBHOOKS_8D5E.format(desired_name=desired_name, target_channel_name=target_channel.name, create_err=create_err),
                emoji=LogEmojis.ERROR,
                targets=["console", "file", "discord"]
            )
            return current_url

    @classmethod
    async def ensure_all_webhooks(cls, bot: discord.Client) -> int:
        """
        Сканирует все директории конфигураций и системные файлы.
        Для каждого файла подписки проверяет и создает вебхук в Discord,
        сохраняя webhook_id и оформление в JSON; URL остаётся только в памяти.
        """
        if not bot or not bot.is_ready():
            return 0

        total_processed = 0
        total_created_or_updated = 0
        # Фиксированная пауза 0.3 с на каждый конфиг заменена адаптивной:
        # при частых успешных операциях пауза растёт, при отсутствии изменений —
        # возвращается к базовому значению.
        consecutive_changes = 0

        async def _batch_pause(changed: bool) -> None:
            nonlocal consecutive_changes
            consecutive_changes = consecutive_changes + 1 if changed else 0
            delay = min(
                WEBHOOK_BATCH_BASE_DELAY * (WEBHOOK_BATCH_BACKOFF_FACTOR ** consecutive_changes),
                WEBHOOK_BATCH_MAX_DELAY,
            )
            await asyncio.sleep(delay)

        # 1. Сканируем папки подписок
        for dir_name in cls.CONFIG_DIRECTORIES:
            dir_path = get_config_path(dir_name)
            if not os.path.exists(dir_path):
                continue

            for fname in os.listdir(dir_path):
                if not fname.endswith(".json") or fname.startswith("."):
                    continue

                fpath = os.path.join(dir_path, fname)
                try:
                    config_data = await asyncio.to_thread(_read_json_file, fpath)
                except Exception as read_err:
                    await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_F8E5.format(fpath=fpath, read_err=read_err), emoji=LogEmojis.ERROR)
                    continue

                if not isinstance(config_data, dict):
                    continue

                channel_id = config_data.get("discord_channel_id") or config_data.get("channel_id")
                if not channel_id:
                    continue

                total_processed += 1
                old_url = config_data.get("webhook_url")
                new_url = await cls.ensure_config_webhook(bot, config_data, file_path=fpath)
                if new_url and new_url != old_url:
                    total_created_or_updated += 1

                await _batch_pause(bool(new_url and new_url != old_url))

        # 2. Сканируем системные конфигурации
        for sys_file in cls.SYSTEM_CONFIG_FILES:
            sys_path = get_config_path("system_configs", sys_file)
            if not os.path.exists(sys_path):
                continue

            try:
                config_data = await asyncio.to_thread(_read_json_file, sys_path)
            except Exception as read_err:
                await send_to_any_log("error", BotStrings.LOG_WEBHOOKS_WEBHOOKS_9938.format(sys_path=sys_path, read_err=read_err), emoji=LogEmojis.ERROR)
                continue

            if not isinstance(config_data, dict):
                continue

            channel_id = config_data.get("discord_channel_id") or config_data.get("channel_id")
            if not channel_id:
                continue

            total_processed += 1
            old_url = config_data.get("webhook_url")
            new_url = await cls.ensure_config_webhook(bot, config_data, file_path=sys_path)
            if new_url and new_url != old_url:
                total_created_or_updated += 1

            await _batch_pause(bool(new_url and new_url != old_url))

        try:
            from modules.integrations.trello.trello_boards import get_trello_boards, ensure_board_webhook
            for board_config in get_trello_boards():
                channel_id = board_config.get("channel_id")
                if not channel_id:
                    continue
                total_processed += 1
                old_url = board_config.get("webhook_url")
                new_url = await ensure_board_webhook(bot, board_config)
                if new_url and new_url != old_url:
                    total_created_or_updated += 1
                await _batch_pause(bool(new_url and new_url != old_url))
        except Exception as trello_err:
            await send_to_any_log(
                "error",
                BotStrings.LOG_TRELLO_WEBHOOK_ENSURE_ERROR.format(error=trello_err),
                emoji=LogEmojis.ERROR,
            )

        await send_to_any_log(
            "success",
            BotStrings.LOG_WEBHOOKS_WEBHOOKS.format(total_processed=total_processed, total_created_or_updated=total_created_or_updated),
            emoji=LogEmojis.SUCCESS,
            targets=["console", "file"]
        )
        return total_created_or_updated
