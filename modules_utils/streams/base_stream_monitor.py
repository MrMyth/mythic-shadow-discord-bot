# modules_utils/streams/base_stream_monitor.py
import asyncio
from typing import Dict, Any, Optional, List
from abc import abstractmethod
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, LiveEmojis, Emojis
from constants.strings import BotStrings
from modules_utils.discord.event_manager import EventManager
from modules_utils.streams.stream_notification_helper import StreamNotificationHelper
from modules_utils.streams.base_monitor import BaseMonitor

from modules_utils.streams.generic_stream_database import GenericStreamDatabase

from modules_utils.core.text_filter import TextFilter
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.system.runtime_state import get_runtime_state_store
from modules_utils.system.silence_watchdog import get_silence_watchdog


def default_check_interval(platform_name: str) -> int:
    """Значение по умолчанию, если check_interval отсутствует в JSON монитора."""
    return 420 if platform_name == "YouTube" else 300


def resolve_check_interval(raw, fallback: int) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = fallback
    if val <= 0:
        val = fallback if fallback > 0 else 300
    return val


def resolve_stream_end_mode(config: Dict[str, Any]) -> str:
    if not config.get("notify_stream_end", True):
        return "none"

    mode = str(config.get("stream_end_mode", "edit_start")).strip().lower()
    if mode == "send_new":
        return "send_new"
    if mode == "none":
        return "none"
    return "edit_start"


class BaseStreamMonitor(BaseMonitor):
    """Базовый класс для мониторинга стримов на различных платформах.

    Наследует общие поля и жизненный цикл от BaseMonitor.
    Добавляет стрим-специфичную логику: circuit breaker, fetch-цикл,
    обработку новых/активных/завершённых стримов.
    """

    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(
            platform_name=platform_name,
            platform_id=config.get("platform_id", ""),
            discord_bot=discord_bot,
        )

        self.config = config
        self.db_helper = db_helper

        # Параметры из конфига
        fallback_interval = default_check_interval(self.platform_name)
        self.check_interval = resolve_check_interval(
            config.get("check_interval", fallback_interval),
            fallback_interval,
        )
        self.send_channel_notification = config.get("send_channel_notification", True)
        self.create_discord_event = config.get("create_discord_event", True)
        self.discord_channel_id = config.get("discord_channel_id")
        self.active_streams_data: Dict[str, Any] = {}  # { stream_id: stream_data }
        self._live_role_tokens: Dict[str, str] = {}
        self._pending_event_ids: set = set()
        self._pending_event_deletions: Dict[str, str] = {}
        # Персистентное состояние (pending/missed/active data) переживает рестарты.
        self._runtime_state = get_runtime_state_store()
        self._runtime_state_loaded = False
        self._runtime_state_lock: Optional[asyncio.Lock] = None
        # Общий lock для scheduler-проверок и EventSub. stop() его не берёт,
        # поэтому остановка не ждёт сетевой запрос или Discord-доставку.
        self._status_check_lock = asyncio.Lock()

        # Подтверждение завершения стрима: одна неудачная проверка (сетевой сбой,
        # временная ошибка API, лаг RSS-ленты и т.п.) не должна сразу считаться
        # завершением стрима. Стрим считается завершённым только если он отсутствует
        # в нескольких проверках подряд.
        raw_end = config.get("end_confirmation_checks", 2)
        try:
            end_checks = int(raw_end)
        except (TypeError, ValueError):
            end_checks = 2
        if end_checks <= 0:
            end_checks = 2
        self.end_confirmation_checks = end_checks
        self._missed_checks: Dict[str, int] = {}  # { stream_id: количество проверок подряд без стрима }

        # Circuit Breaker: пауза монитора при серии последовательных ошибок
        from settings.config import Config
        self.consecutive_errors = 0
        self.circuit_open = False
        cfg_threshold = Config.VK_CIRCUIT_BREAKER_THRESHOLD
        if cfg_threshold is None or cfg_threshold <= 0:
            cfg_threshold = 5
        raw_th = config.get("circuit_breaker_threshold", cfg_threshold)
        try:
            th = int(raw_th)
        except (TypeError, ValueError):
            th = cfg_threshold
        if th <= 0:
            th = cfg_threshold
        self.circuit_breaker_threshold = th
        cfg_pause_min = Config.VK_CIRCUIT_BREAKER_PAUSE_MINUTES
        if cfg_pause_min is None or cfg_pause_min <= 0:
            cfg_pause_min = 30
        cfg_pause = cfg_pause_min * 60
        raw_pause = config.get("circuit_breaker_pause", cfg_pause)
        try:
            pause = int(raw_pause)
        except (TypeError, ValueError):
            pause = cfg_pause
        if pause <= 0:
            pause = cfg_pause
        self.circuit_breaker_pause = pause

    def _runtime_state_key(self) -> str:
        return f"stream_monitor:{self.platform_name}:{self.platform_id}"

    def _get_runtime_state_lock(self) -> asyncio.Lock:
        if self._runtime_state_lock is None:
            self._runtime_state_lock = asyncio.Lock()
        return self._runtime_state_lock

    async def _ensure_runtime_state_loaded(self) -> None:
        if self._runtime_state_loaded:
            return
        async with self._get_runtime_state_lock():
            if self._runtime_state_loaded:
                return
            try:
                await self._runtime_state.init_db()
                raw = await self._runtime_state.get_state(self._runtime_state_key(), {})
                if isinstance(raw, dict):
                    active = raw.get("active_streams_data")
                    missed = raw.get("missed_checks")
                    pending_deletions = raw.get("pending_event_deletions")
                    if isinstance(active, dict):
                        self.active_streams_data = {str(k): v for k, v in active.items() if isinstance(v, dict)}
                    if isinstance(missed, dict):
                        clean = {}
                        for k, v in missed.items():
                            try:
                                clean[str(k)] = max(0, int(v))
                            except Exception:
                                continue
                        self._missed_checks = clean
                    if isinstance(pending_deletions, dict):
                        self._pending_event_deletions = {
                            str(k): str(v)
                            for k, v in pending_deletions.items()
                            if k and v
                        }
                    # pending_event_ids намеренно не восстанавливаем: после рестарта
                    # фоновые задачи создания Discord-событий потеряны, а check_status
                    # пересоздаст их при следующей проверке, если event_id отсутствует.
                    self._pending_event_ids = set()
            except Exception as e:
                log_suppressed_exception(e, f"BaseStreamMonitor:_ensure_runtime_state_loaded:{self.platform_name}:{self.platform_id}")
                raise
            self._runtime_state_loaded = True

    async def _persist_runtime_state(self) -> None:
        try:
            await self._runtime_state.init_db()
            payload = {
                "active_streams_data": self.active_streams_data,
                "missed_checks": self._missed_checks,
                "pending_event_ids": sorted(self._pending_event_ids),
                "pending_event_deletions": dict(self._pending_event_deletions),
                "saved_at": int(asyncio.get_running_loop().time()),
            }
            await self._runtime_state.set_state(self._runtime_state_key(), payload)
        except Exception as e:
            log_suppressed_exception(e, f"BaseStreamMonitor:_persist_runtime_state:{self.platform_name}:{self.platform_id}")

    async def _delete_event_tracking(self, stream_id: str, event_id: str, display_name: str) -> bool:
        try:
            deleted = await EventManager.delete_discord_event(None, event_id)
        except Exception as event_error:
            self._pending_event_deletions[stream_id] = str(event_id)
            await send_to_any_log(
                "warning",
                BotStrings.LOG_STREAM_MONITOR_CHECK_ERROR.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                    error=self._safe_error_text(event_error),
                ),
                emoji=LogEmojis.WARNING,
            )
            await self._persist_runtime_state()
            return False

        if not deleted:
            self._pending_event_deletions[stream_id] = str(event_id)
            await send_to_any_log(
                "warning",
                BotStrings.LOG_STREAM_MONITOR_CHECK_ERROR.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                    error=BotStrings.STREAM_EVENT_DELETE_UNCONFIRMED,
                ),
                emoji=LogEmojis.WARNING,
            )
            await self._persist_runtime_state()
            return False

        self._pending_event_deletions.pop(stream_id, None)
        try:
            await EventManager.cleanup_extension_data(stream_id=stream_id)
        except Exception as cleanup_error:
            log_suppressed_exception(
                cleanup_error,
                f"BaseStreamMonitor:_delete_event_tracking:{self.platform_name}:{self.platform_id}",
            )
        await send_to_any_log(
            "success",
            BotStrings.LOG_STREAM_MONITOR_DISCORD_EVENT_DELETED.format(
                platform_name=self.platform_name,
                display_name=display_name,
                stream_id=stream_id,
            ),
            emoji=LogEmojis.SUCCESS,
        )
        await self._persist_runtime_state()
        return True

    async def _retry_pending_event_deletions(self) -> None:
        for stream_id, event_id in list(self._pending_event_deletions.items()):
            await self._delete_event_tracking(
                stream_id,
                event_id,
                self.config.get("name", self.platform_id),
            )

    @staticmethod
    def _safe_error_text(error: BaseException) -> str:
        """Не выводит сырой текст SQLite corruption-ошибок и внутренние пути."""
        text = str(error).lower()
        if any(marker in text for marker in (
            "malformed", "corrupt", "not a database", "database disk image",
        )):
            return str(BotStrings.STREAM_DB_SAFE_ERROR)
        return str(error)

    def _silence_threshold_seconds(self) -> int:
        try:
            base = int(self.check_interval)
        except Exception:
            base = 300
        # Молчание = нет успешной проверки заметно дольше обычного интервала.
        return max(900, base * 6)

    def _register_silence_watchdog(self) -> None:
        try:
            wd = get_silence_watchdog()
            name = f"{self.platform_name}:{self.config.get('name', self.platform_id)}"
            wd.register(self._runtime_state_key(), name, self._silence_threshold_seconds(), enabled=bool(self.is_running))
        except Exception as e:
            log_suppressed_exception(e, f"BaseStreamMonitor:_register_silence_watchdog:{self.platform_name}:{self.platform_id}")

    def _mark_silence_activity(self) -> None:
        try:
            wd = get_silence_watchdog()
            wd.mark_activity(self._runtime_state_key(), f"{self.platform_name}:{self.config.get('name', self.platform_id)}")
        except Exception as e:
            log_suppressed_exception(e, f"BaseStreamMonitor:_mark_silence_activity:{self.platform_name}:{self.platform_id}")

    @abstractmethod
    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает список текущих активных стримов с платформы."""
        pass

    async def get_active_streams_from_db(self) -> List[str]:
        """Получает список ID активных стримов из локальной БД."""
        if self.db_helper:
            return await self.db_helper.get_active_stream_ids(self.platform_id)
        return []

    async def get_all_processed_ids_from_db(self) -> List[str]:
        """Получает список всех ID (активных и завершенных) из локальной БД."""
        if self.db_helper:
            if hasattr(self.db_helper, "get_all_processed_ids"):
                return await self.db_helper.get_all_processed_ids(self.platform_id)
            return await self.db_helper.get_active_stream_ids(self.platform_id)
        return []

    async def save_stream_to_db(
        self,
        stream_id: str,
        event_id: Optional[str],
        message_id: Optional[str] = None,
        channel_id: Optional[str] = None,
        start_time: Optional[int] = None
    ):
        """Сохраняет данные о новом стриме в БД."""
        if self.db_helper:
            try:
                await self.db_helper.save_stream(
                    stream_id,
                    self.platform_id,
                    event_id,
                    message_id=message_id,
                    channel_id=channel_id,
                    start_time=start_time
                )
            except TypeError:
                await self.db_helper.save_stream(stream_id, self.platform_id, event_id)

    async def update_event_id_in_db(self, stream_id: str, event_id: str):
        """Пишет event_id в уже существующую запись стрима, не затирая message_id."""
        if self.db_helper and hasattr(self.db_helper, "update_event_id"):
            await self.db_helper.update_event_id(stream_id, event_id)
        else:
            await self.save_stream_to_db(stream_id, event_id)

    async def get_stream_details_from_db(self, stream_id: str) -> Optional[Dict[str, Any]]:
        """Получает расширенную информацию о стриме из БД."""
        if self.db_helper and hasattr(self.db_helper, "get_stream_details"):
            return await self.db_helper.get_stream_details(stream_id)
        return None

    async def mark_stream_finished_in_db(self, stream_id: str):
        """Помечает стрим как завершенный в БД."""
        if self.db_helper:
            await self.db_helper.mark_finished(stream_id)

    async def get_event_id_from_db(self, stream_id: str) -> Optional[str]:
        """Получает ID мероприятия Discord из БД."""
        if self.db_helper:
            return await self.db_helper.get_event_id(stream_id)
        return None

    async def start(self):
        """Starts the monitoring loop with jitter."""
        if not self.platform_id:
            await send_to_any_log("critical", BotStrings.LOG_STREAM_MONITOR_NO_PLATFORM_ID.format(platform_name=self.platform_name), emoji=LogEmojis.CRITICAL)
            return

        self.is_running = True
        try:
            self._register_silence_watchdog()
            await self._ensure_runtime_state_loaded()

            # Spread monitor startup in time (jitter) to prevent load spikes
            import random
            await asyncio.sleep(random.uniform(0, 30))

            from modules_utils.net.http_client import HttpClient
            self.session = await HttpClient.get_session()
        except BaseException:
            self.is_running = False
            try:
                get_silence_watchdog().unregister(self._runtime_state_key())
            except Exception as _exc:
                log_suppressed_exception(_exc, f"BaseStreamMonitor:start:failed:unregister:{self.platform_name}:{self.platform_id}")
            raise

        from modules_utils.system.task_scheduler import scheduler
        try:
            _outer_errors = 0
            while self.is_running:
                try:
                    lock = scheduler.get_check_lock()

                    async with lock:
                        try:
                            await asyncio.wait_for(self.check_status(), timeout=300)
                        except asyncio.TimeoutError:
                            await send_to_any_log("error", BotStrings.LOG_STREAM_MONITOR_TIMEOUT.format(platform_name=self.platform_name, platform_id=self.platform_id), emoji=LogEmojis.ERROR)
                        except Exception as e:
                            await send_to_any_log("error", BotStrings.LOG_STREAM_MONITOR_UNEXPECTED_LOOP_ERR.format(platform_name=self.platform_name, platform_id=self.platform_id, error=e), emoji=LogEmojis.ERROR)

                    if self.circuit_open:
                        await asyncio.sleep(self.circuit_breaker_pause)
                        self.circuit_open = False
                        self.consecutive_errors = 0

                    _outer_errors = 0

                    jittered_interval = self.check_interval * random.uniform(0.9, 1.1)
                    await asyncio.sleep(jittered_interval)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    _outer_errors += 1
                    self.error_count += 1
                    from modules_utils.system.stats_manager import stats_manager
                    stats_manager.log_error()
                    backoff = min(60 * (2 ** min(_outer_errors - 1, 4)), 900)
                    await send_to_any_log("error",
                        BotStrings.LOG_STREAM_MONITOR_MSG.format(self_platform_name=self.platform_name, self_platform_id=self.platform_id, e=e, backoff=backoff, _outer_errors=_outer_errors),
                        emoji=LogEmojis.ERROR)
                    await asyncio.sleep(backoff)
        except asyncio.CancelledError:
            self.is_running = False
            try:
                from modules_utils.discord.live_role_helper import LiveRoleHelper
                for stream_id in list(self.active_streams_data.keys()):
                    await LiveRoleHelper.manage_role(
                        self.discord_bot, self.config, self.platform_name, stream_id,
                        assign=False, generation=self._live_role_tokens.get(stream_id),
                    )
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/streams/base_stream_monitor.py:start")
            try:
                get_silence_watchdog().unregister(self._runtime_state_key())
            except Exception as _exc:
                log_suppressed_exception(_exc, f"BaseStreamMonitor:start:cancel:unregister:{self.platform_name}:{self.platform_id}")
            await self._persist_runtime_state()
            raise

    async def check_status(self, force_end: bool = False):
        """Сериализует периодические и EventSub-проверки одного монитора."""
        async with self._status_check_lock:
            await self._check_status(force_end=force_end)

    async def _check_status(self, force_end: bool = False):
        """Main status check logic for streams.

        Args:
            force_end: If True, streams missing from the current check are ended
                immediately without waiting for confirmation checks.
        """
        from datetime import datetime
        self.last_check_time = datetime.now()
        try:
            await self._retry_pending_event_deletions()
            await send_to_any_log("info", BotStrings.LOG_STREAM_MONITOR_NEW_CHECK.format(platform_name=self.platform_name, display_name=self.config.get('name', self.platform_id)), emoji=LogEmojis.INFO, targets=["console", "file"])
            current_streams = await self.fetch_current_streams()
            
            self.last_success_time = datetime.now()
            self.consecutive_errors = 0
            self.circuit_open = False
            self._mark_silence_activity()

            display_name = self.config.get('name', self.platform_id)
            filtered_streams = []
            for stream in current_streams:
                title = stream.get("title", "")
                description = stream.get("description", "")
                if TextFilter.should_skip(title, self.config, context=f"{self.platform_name}:{display_name}", second_text=description):
                    continue
                filtered_streams.append(stream)
            
            current_streams = filtered_streams
            active_in_db = await self.get_active_streams_from_db()
            
            current_ids = {str(s.get("stream_id")) for s in current_streams if s.get("stream_id")}
            
            state_changed = False
            for stream in current_streams:
                stream_id = str(stream.get("stream_id"))
                if stream_id not in active_in_db:
                    cached = self.active_streams_data.get(stream_id)
                    if cached is not None:
                        await self.save_stream_to_db(
                            stream_id=stream_id,
                            event_id=cached.get("event_id"),
                            message_id=cached.get("message_id"),
                            channel_id=str(cached.get("channel_id")) if cached.get("channel_id") else None,
                            start_time=cached.get("start_timestamp"),
                        )
                        await self._persist_runtime_state()
                        active_in_db.append(stream_id)
                    else:
                        handled = await self._handle_new_stream(stream)
                        if handled is not False:
                            active_in_db.append(stream_id)
                else:
                    await self._handle_existing_stream(stream_id, stream)
                if self._missed_checks.pop(stream_id, None) is not None:
                    state_changed = True

            for db_id in active_in_db:
                if db_id not in current_ids:
                    misses = self._missed_checks.get(db_id, 0) + 1
                    self._missed_checks[db_id] = misses
                    state_changed = True
                    if force_end or misses >= self.end_confirmation_checks:
                        ended = await self._handle_ended_stream(db_id)
                        # Failed/uncertain end delivery keeps the stream active and
                        # its confirmation counter intact for the next check.
                        if ended is not False:
                            if self._missed_checks.pop(db_id, None) is not None:
                                state_changed = True
                    else:
                        display_name = self.config.get('name', self.platform_id)
                        await send_to_any_log(
                            "info",
                            BotStrings.LOG_STREAM_MONITOR_MSG_DCC7.format(self_platform_name=self.platform_name, db_id=db_id, display_name=display_name, misses=misses, self_end_confirmation_checks=self.end_confirmation_checks),
                            emoji=LogEmojis.INFO,
                            targets=["console", "file"],
                        )
            if state_changed:
                await self._persist_runtime_state()
                    
        except Exception as e:
            self.error_count += 1
            from modules_utils.system.stats_manager import stats_manager
            stats_manager.log_error()
            self.consecutive_errors += 1
            await send_to_any_log("error", BotStrings.LOG_STREAM_MONITOR_CHECK_ERROR.format(platform_name=self.platform_name, platform_id=self.platform_id, error=self._safe_error_text(e)), emoji=LogEmojis.ERROR)

            if self.consecutive_errors >= self.circuit_breaker_threshold:
                self.circuit_open = True
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_STREAM_MONITOR_CIRCUIT_BREAKER.format(self_platform_name=self.platform_name, self_platform_id=self.platform_id, self_consecutive_errors=self.consecutive_errors, self_circuit_breaker_pause=self.circuit_breaker_pause),
                    emoji=LogEmojis.WARNING
                )

    async def _handle_new_stream(self, stream_data: Dict[str, Any]):
        """Logic when a new stream is detected."""
        stream_id = str(stream_data.get("stream_id"))
        title = stream_data.get("title") or str(BotStrings.DEFAULT_STREAM_TITLE)
        display_name = self.config.get('name', self.platform_id)
        
        import time
        start_timestamp = int(time.time())
        stream_data["start_timestamp"] = start_timestamp

        # 1. Manage role via helper FIRST
        # Выдаем спецроль стримера ДО отправки уведомления в Discord.
        # Это обновляет данные участника на сервере Discord и рассылает Gateway-событие GUILD_MEMBER_UPDATE,
        # благодаря чему клиентский кэш участников Discord подгружает профиль стримера до получения сообщения с упоминанием <@ID>.
        from modules_utils.discord.live_role_helper import LiveRoleHelper
        role_token = await LiveRoleHelper.manage_role(self.discord_bot, self.config, self.platform_name, stream_id, assign=True)
        if role_token:
            self._live_role_tokens[stream_id] = role_token

        # Небольшая пауза, чтобы Discord успел обновить кэш участников на клиентах
        await asyncio.sleep(1.0)

        # 2. Channel notification first, save to DB, then Discord Event after env delay
        message_id = None
        sent_channel_id = self.discord_channel_id
        if self.send_channel_notification and self.discord_channel_id:
            notification = await StreamNotificationHelper.build_stream_start_notification(
                stream_info=stream_data,
                config=self.config,
                context=f"{self.platform_name.lower()}_stream"
            )
            if not notification:
                await send_to_any_log(
                    "warning",
                    BotStrings.STREAM_START_NOTIFICATION_BUILD_FAILED.format(
                        platform_name=self.platform_name,
                        stream_id=stream_id,
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return False
            sent_msg = await self._send_notification(notification_data=notification, return_message=True)
            if not sent_msg:
                await send_to_any_log(
                    "warning",
                    BotStrings.STREAM_START_NOTIFICATION_UNCONFIRMED.format(
                        platform_name=self.platform_name,
                        stream_id=stream_id,
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return False

            self.processed_count += 1
            from modules_utils.system.stats_manager import stats_manager
            stats_manager.log_stream(self.platform_name.lower())
            if hasattr(sent_msg, "id"):
                message_id = str(sent_msg.id)
                if hasattr(sent_msg, "channel") and hasattr(sent_msg.channel, "id"):
                    sent_channel_id = sent_msg.channel.id
            elif isinstance(sent_msg, (list, tuple)) and sent_msg and hasattr(sent_msg[0], "id"):
                message_id = str(sent_msg[0].id)
                if hasattr(sent_msg[0], "channel") and hasattr(sent_msg[0].channel, "id"):
                    sent_channel_id = sent_msg[0].channel.id

            channel = self.discord_bot.bot.get_channel(self.discord_channel_id)
            channel_info = f"'{channel.name}'" if channel else str(self.discord_channel_id)
            await send_to_any_log("success", BotStrings.LOG_STREAM_MONITOR_START_NOTIF_SENT.format(platform_name=self.platform_name, display_name=display_name, channel_info=channel_info), emoji=LogEmojis.SUCCESS)

        await send_to_any_log("info", BotStrings.LOG_STREAM_MONITOR_NEW_STREAM.format(platform_name=self.platform_name, display_name=display_name, title=title, stream_id=stream_id), emoji=LogEmojis.INFO)
        stream_data["message_id"] = message_id
        stream_data["channel_id"] = sent_channel_id
        self.active_streams_data[stream_id] = stream_data
        await self.save_stream_to_db(
            stream_id=stream_id,
            event_id=None,
            message_id=message_id,
            channel_id=str(sent_channel_id) if sent_channel_id else None,
            start_time=start_timestamp
        )
        await self._persist_runtime_state()

        if self.create_discord_event:
            self._pending_event_ids.add(stream_id)
            await self._persist_runtime_state()
            safe_create_task(self._create_discord_event_after_delay(stream_id, stream_data, display_name))
        return True

    async def _create_discord_event_after_delay(self, stream_id: str, stream_data: Dict[str, Any], display_name: str) -> None:
        try:
            await EventManager.wait_after_stream_notification()
            if stream_id not in self.active_streams_data:
                return
            details = await self.get_stream_details_from_db(stream_id)
            if details and details.get("is_finished"):
                return
            if details and details.get("event_id"):
                return
            event_id = await EventManager.create_discord_event(None, stream_data, self.config)
            if event_id:
                if stream_id not in self.active_streams_data:
                    await self._delete_event_tracking(stream_id, event_id, display_name)
                    return
                stream_data["event_id"] = event_id
                cached = self.active_streams_data.get(stream_id)
                if cached is not None:
                    cached["event_id"] = event_id
                await self.update_event_id_in_db(stream_id, event_id)
                await send_to_any_log("success", BotStrings.LOG_STREAM_MONITOR_DISCORD_EVENT_CREATED.format(platform_name=self.platform_name, display_name=display_name, stream_id=stream_id), emoji=LogEmojis.SUCCESS)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_STREAM_MONITOR_CHECK_ERROR.format(platform_name=self.platform_name, platform_id=self.platform_id, error=e), emoji=LogEmojis.ERROR)
        finally:
            if stream_id in self._pending_event_ids:
                self._pending_event_ids.discard(stream_id)
                await self._persist_runtime_state()

    async def _handle_existing_stream(self, stream_id: str, stream_data: Optional[Dict[str, Any]] = None):
        """Logic for an already running stream (extend, recreate, or delayed-create missing event)."""
        event_id = await self.get_event_id_from_db(stream_id)
        if event_id:
            new_event_id = await EventManager.extend_event_if_needed(stream_id, event_id)
            if new_event_id and new_event_id != event_id:
                await self.update_event_id_in_db(stream_id, new_event_id)
        elif self.create_discord_event and stream_id not in self._pending_event_ids:
            data = stream_data or self.active_streams_data.get(stream_id)
            if data:
                if stream_id not in self.active_streams_data:
                    self.active_streams_data[stream_id] = data
                    await self._persist_runtime_state()
                display_name = self.config.get("name", self.platform_id)
                self._pending_event_ids.add(stream_id)
                await self._persist_runtime_state()
                safe_create_task(self._create_discord_event_after_delay(stream_id, data, display_name))

        from modules_utils.discord.live_role_helper import LiveRoleHelper
        if stream_id not in self._live_role_tokens:
            role_token = await LiveRoleHelper.manage_role(self.discord_bot, self.config, self.platform_name, stream_id, assign=True)
            if role_token:
                self._live_role_tokens[stream_id] = role_token

    async def _handle_ended_stream(self, stream_id: str):
        """Logic when stream ends."""
        display_name = self.config.get('name', self.platform_id)
        role_generation = self._live_role_tokens.get(stream_id)

        stream_data = self.active_streams_data.get(stream_id, {"title": BotStrings.DEFAULT_STREAM_TITLE, "stream_id": stream_id})
        db_details = await self.get_stream_details_from_db(stream_id)
        event_id = (db_details.get("event_id") if db_details else None) or stream_data.get("event_id")
        if db_details:
            if not stream_data.get("message_id") and db_details.get("message_id"):
                stream_data["message_id"] = db_details["message_id"]
            if not stream_data.get("channel_id") and db_details.get("channel_id"):
                stream_data["channel_id"] = db_details["channel_id"]
            if not stream_data.get("start_timestamp") and db_details.get("start_time"):
                stream_data["start_timestamp"] = db_details["start_time"]

        mode = resolve_stream_end_mode(self.config)
        inplace_enabled = mode == "edit_start"
        send_end_notification = mode != "none"
        msg_id = stream_data.get("message_id")
        ch_id = stream_data.get("channel_id") or self.discord_channel_id
        end_config = dict(self.config)
        if ch_id:
            end_config["discord_channel_id"] = ch_id
            end_config["thread_id"] = None

        if self.send_channel_notification and ch_id and send_end_notification:
            notification = await StreamNotificationHelper.build_stream_end_notification(
                stream_info=stream_data,
                config=self.config,
                context=f"{self.platform_name.lower()}_stream"
            )
            if not notification:
                await send_to_any_log(
                    "warning",
                    BotStrings.STREAM_END_NOTIFICATION_BUILD_FAILED.format(
                        platform_name=self.platform_name,
                        stream_id=stream_id,
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return False
            updated_inplace = False
            if inplace_enabled and msg_id and ch_id:
                try:
                    updated_inplace = await self.discord_bot.edit_message_async(
                        channel_id=int(ch_id),
                        message_id=int(msg_id),
                        notification_data=notification,
                        config=end_config,
                        screen_name=f"{self.platform_name.lower()}_{self.platform_id}"
                    )
                    if updated_inplace:
                        channel = self.discord_bot.bot.get_channel(int(ch_id))
                        channel_info = f"'{channel.name}'" if channel else str(ch_id)
                        await send_to_any_log("success", BotStrings.LOG_STREAM_MONITOR_PLACE_ID.format(self_platform_name=self.platform_name, display_name=display_name, channel_info=channel_info, msg_id=msg_id), emoji=LogEmojis.SUCCESS)
                except Exception as edit_err:
                    await send_to_any_log("warning", BotStrings.LOG_STREAM_MONITOR_PLACE.format(self_platform_name=self.platform_name, edit_err=edit_err), emoji=LogEmojis.WARNING)
                    updated_inplace = False

            if not updated_inplace:
                sent = await self._send_notification(notification, config=end_config)
                if not sent:
                    await send_to_any_log(
                        "warning",
                        BotStrings.STREAM_END_NOTIFICATION_UNCONFIRMED.format(
                            platform_name=self.platform_name,
                            stream_id=stream_id,
                        ),
                        emoji=LogEmojis.WARNING,
                    )
                    return False
                try:
                    channel = self.discord_bot.bot.get_channel(int(ch_id))
                    channel_info = f"'{channel.name}'" if channel else str(ch_id)
                except (TypeError, ValueError):
                    channel_info = str(ch_id)
                await send_to_any_log("success", BotStrings.LOG_STREAM_MONITOR_END_NOTIF_SENT.format(platform_name=self.platform_name, display_name=display_name, channel_info=channel_info), emoji=LogEmojis.SUCCESS)

        await send_to_any_log("info", BotStrings.LOG_STREAM_MONITOR_STREAM_ENDED.format(platform_name=self.platform_name, display_name=display_name, stream_id=stream_id), emoji=LiveEmojis.STREAM_END)
        # Commit completion immediately after confirmed delivery. Event cleanup
        # is best-effort afterwards so its failure cannot repeat the end message.
        await self.mark_stream_finished_in_db(stream_id)
        self.active_streams_data.pop(stream_id, None)
        self._pending_event_ids.discard(stream_id)
        self._missed_checks.pop(stream_id, None)
        await self._persist_runtime_state()

        from modules_utils.discord.live_role_helper import LiveRoleHelper
        try:
            await LiveRoleHelper.manage_role(
                self.discord_bot, self.config, self.platform_name, stream_id,
                assign=False, generation=role_generation,
            )
            if self._live_role_tokens.get(stream_id) == role_generation:
                self._live_role_tokens.pop(stream_id, None)
        except Exception as role_error:
            await send_to_any_log(
                "warning",
                BotStrings.LOG_STREAM_MONITOR_CHECK_ERROR.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                    error=self._safe_error_text(role_error),
                ),
                emoji=LogEmojis.WARNING,
            )

        if event_id:
            await self._delete_event_tracking(stream_id, str(event_id), display_name)
        return True

    async def _send_notification(self, notification_data: dict, return_message: bool = False, config: Optional[Dict[str, Any]] = None) -> Any:
        """Sends notification to Discord."""
        send_config = config or self.config
        channel_id = send_config.get("discord_channel_id") or self.discord_channel_id
        if not channel_id:
            return None if return_message else False

        return await self.discord_bot.send_message_async(
            screen_name=f"{self.platform_name.lower()}_{self.platform_id}",
            message_data=[notification_data],
            override_channel_id=channel_id,
            config=send_config,
            return_message=return_message
        )

    async def fetch_current_videos(self) -> List[Dict[str, Any]]:
        """Fetches current videos from platform. Overridden by subclasses."""
        return []

    async def _check_videos(self):
        """Logic for checking new videos."""
        try:
            current_videos = await self.fetch_current_videos()
            display_name = self.config.get('name', self.platform_id)

            if self.db_helper and hasattr(self.db_helper, "is_platform_initialized"):
                is_first_run = not await self.db_helper.is_platform_initialized(self.platform_id)
                if not current_videos:
                    # Успешное пустое первое сканирование тоже задаёт baseline.
                    if is_first_run:
                        await self.db_helper.mark_platform_initialized(self.platform_id)
                    return
                processed_ids = set(await self.get_all_processed_ids_from_db())
            else:
                # Совместимость с альтернативными db_helper-реализациями.
                processed_ids = set(await self.get_all_processed_ids_from_db())
                is_first_run = len(processed_ids) == 0
                if not current_videos:
                    return

            if is_first_run:
                await send_to_any_log("info", BotStrings.LOG_STREAM_MONITOR_VIDEO_FIRST_RUN.format(platform_name=self.platform_name, display_name=display_name, count=len(current_videos)), emoji=LogEmojis.INFO)

            for video in reversed(current_videos):
                video_id = video.get("video_id")
                if video_id and video_id not in processed_ids:
                    title = video.get("title", "")
                    description = video.get("description", "")
                    
                    if TextFilter.should_skip(title, self.config, context=f"{self.platform_name} Video:{display_name}", second_text=description):
                        continue

                    if is_first_run:
                        if self.db_helper:
                            await self.db_helper.save_video(video_id, self.platform_id)
                            processed_ids.add(video_id)
                    else:
                        handled = await self._handle_new_video(video)
                        if handled is not False:
                            processed_ids.add(video_id)

            if is_first_run and self.db_helper and hasattr(self.db_helper, "mark_platform_initialized"):
                await self.db_helper.mark_platform_initialized(self.platform_id)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_STREAM_MONITOR_VIDEO_CHECK_ERROR.format(platform_name=self.platform_name, platform_id=self.platform_id, error=self._safe_error_text(e)), emoji=LogEmojis.ERROR)

    async def _handle_new_video(self, video_data: Dict[str, Any]):
        """Отправляет видео и только затем сохраняет processed-state."""
        video_id = video_data["video_id"]
        if self.send_channel_notification and self.discord_channel_id:
            notification = await StreamNotificationHelper.build_stream_start_notification(
                stream_info=video_data,
                config=self.config,
                context=f"{self.platform_name.lower()}_video"
            )
            if not notification:
                await send_to_any_log(
                    "warning",
                    BotStrings.STREAM_VIDEO_NOTIFICATION_BUILD_FAILED.format(
                        platform_name=self.platform_name,
                        video_id=video_id,
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return False
            success = await self._send_notification(notification)
            if not success:
                await send_to_any_log(
                    "warning",
                    BotStrings.STREAM_VIDEO_NOTIFICATION_UNCONFIRMED.format(
                        platform_name=self.platform_name,
                        video_id=video_id,
                    ),
                    emoji=LogEmojis.WARNING,
                )
                return False
            from modules_utils.system.stats_manager import stats_manager
            stats_manager.log_video(self.platform_name.lower())

        if self.db_helper:
            await self.db_helper.save_video(video_id, self.platform_id)
        await send_to_any_log("info", BotStrings.LOG_STREAM_MONITOR_NEW_VIDEO.format(platform_name=self.platform_name, title=video_data['title'], video_id=video_id), emoji=Emojis.VIDEO)
        return True

    async def stop(self):
        """Останавливает мониторинг."""
        await super().stop()
        try:
            get_silence_watchdog().unregister(self._runtime_state_key())
        except Exception as e:
            log_suppressed_exception(e, f"BaseStreamMonitor:stop:{self.platform_name}:{self.platform_id}")
        await self._persist_runtime_state()
