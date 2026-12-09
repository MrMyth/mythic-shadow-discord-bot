# modules/integrations/streams/twitch_live/eventsub_websocket.py
import asyncio
import json
import aiohttp
from typing import Dict, Any, Optional, List
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config
from modules_utils.core.suppressed_log import log_suppressed_exception

class TwitchEventSubWS:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(TwitchEventSubWS, cls).__new__(cls)
        return cls._instance

    def __init__(self, discord_bot=None):
        if getattr(self, "_initialized", False):
            # Singleton сохраняется между перезапусками бота: обязательно
            # обновляем ссылку, иначе события уходят в устаревший discord_bot.
            if discord_bot is not None:
                self.discord_bot = discord_bot
            self.client_id = getattr(Config, "TWITCH_CLIENT_ID", self.client_id)
            self.client_secret = getattr(Config, "TWITCH_CLIENT_SECRET", self.client_secret)
            return
        self._initialized = True
        self.discord_bot = discord_bot
        self.client_id = Config.TWITCH_CLIENT_ID
        self.client_secret = Config.TWITCH_CLIENT_SECRET
        self.ws_url = "wss://eventsub.wss.twitch.tv/ws"
        self._session_id: Optional[str] = None
        self._user_id_map: Dict[str, str] = {}  # login -> user_id
        self._connect_task: Optional[asyncio.Task] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.manager = None
        self.is_running = False
        self._token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._token_lock: Optional[asyncio.Lock] = None
        # Singleton живёт между перезапусками: лок, созданный в старом loop-е,
        # нельзя использовать в новом. Храним привязку явно (Lock._loop в 3.14
        # остаётся None до contention, проверять его бессмысленно).
        self._token_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    def set_manager(self, manager):
        """Регистрирует TwitchLiveManager для прямого вызова проверок."""
        self.manager = manager

    async def start(self):
        """Запускает WebSocket-клиент EventSub."""
        if not self.client_id or not self.client_secret:
            if not Config.TWITCH_KEYS_MISSING_NOTICED:
                Config.TWITCH_KEYS_MISSING_NOTICED = True
                await send_to_any_log("info", BotStrings.LOG_TWITCH_MISSING_KEYS_NOTICE, emoji=LogEmojis.INFO)
            return
        Config.TWITCH_KEYS_MISSING_NOTICED = False
        if self.is_running:
            # Singleton: повторный вызов не должен поднимать второй цикл.
            return

        self.is_running = True
        retry_delay = 5
        
        while self.is_running:
            try:
                await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_CONNECTING_WEBSOCKET.format(self_ws_url=self.ws_url), emoji=LogEmojis.INFO)
                
                from modules_utils.net.http_client import HttpClient
                session = await HttpClient.get_session()
                
                # heartbeat: при тихой потере TCP соединение детектится и пересоздаётся
                async with session.ws_connect(self.ws_url, heartbeat=30) as ws:
                    self._ws = ws
                    retry_delay = 5  # Сброс задержки при успешном коннекте
                    await self._handle_ws_loop(ws)
                    
            except asyncio.CancelledError:
                break
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_WEBSOCKET.format(e=e), emoji=LogEmojis.ERROR)
            
            if self.is_running:
                await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB.format(retry_delay=retry_delay), emoji=LogEmojis.INFO)
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 120)

    async def stop(self):
        """Полная остановка WebSocket-клиента, включая ожидающий reconnect."""
        self.is_running = False
        task = self._connect_task
        self._connect_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/integrations/streams/twitch_live/eventsub_websocket.py:stop:task")
        if self._ws:
            try:
                await self._ws.close()
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/integrations/streams/twitch_live/eventsub_websocket.py:stop")
            self._ws = None
        # Иначе следующий start() получит старый session_id и подпишется повторно.
        self._session_id = None
        await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_TWITCH_EVENTSUB, emoji=LogEmojis.INFO)

    async def _handle_ws_loop(self, ws):
        """Основной цикл приема сообщений из сокета."""
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                    await self._process_message(data)
                except Exception as e:
                    await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_E370.format(e=e), emoji=LogEmojis.ERROR)
            elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                break

    async def _process_message(self, data: Dict[str, Any]):
        """Обработка различных типов EventSub сообщений."""
        metadata = data.get("metadata", {})
        msg_type = metadata.get("message_type")
        payload = data.get("payload", {})

        if msg_type == "session_welcome":
            session = payload.get("session", {})
            self._session_id = session.get("id")
            status = session.get("status")
            await send_to_any_log("success", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_EVENTSUB_SESSION_WELCOMED_ID.format(self__session_id=self._session_id, status=status), emoji=LogEmojis.SUCCESS)
            
            if status == "connected":
                # Новая сессия — подписываемся на все зарегистрированные каналы
                await self._subscribe_all()
            elif status == "reconnecting":
                # Сессия успешно переехала на новый сокет
                # Возвращаем стандартный адрес для будущих подключений
                self.ws_url = "wss://eventsub.wss.twitch.tv/ws"
                
        elif msg_type == "session_keepalive":
            # Просто проверка связи (ping-pong)
            pass
            
        elif msg_type == "session_reconnect":
            reconnect_url = payload.get("session", {}).get("reconnect_url")
            if reconnect_url:
                await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_RECONNECT_REQUEST_RECEIVED_N.format(reconnect_url=reconnect_url), emoji=LogEmojis.INFO)
                self.ws_url = reconnect_url
                if self._ws:
                    await self._ws.close()  # Закрываем старый сокет, запускаемся заново по новому URL

        elif msg_type == "notification":
            sub_type = payload.get("subscription", {}).get("type")
            event = payload.get("event", {})
            broadcaster_login = event.get("broadcaster_user_login")
            
            if not broadcaster_login:
                return
                
            await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_RECEIVED_EVENT.format(sub_type=sub_type, broadcaster_login=broadcaster_login), emoji=LogEmojis.INFO)
            
            if self.manager:
                # Находим соответствующий монитор по platform_id (без учета регистра)
                monitor = None
                for pid, mon in self.manager.monitors.items():
                    if pid.lower() == broadcaster_login.lower():
                        monitor = mon
                        break
                        
                if monitor:
                    if sub_type == "stream.online":
                        # Когда стрим начинается, даем Twitch Helix 3 - 5 секунд на синхронизацию кэша перед проверкой
                        async def delayed_check():
                            await asyncio.sleep(4)
                            await monitor.check_status()
                        safe_create_task(delayed_check())
                    elif sub_type == "stream.offline":
                        # При завершении стрима запускаем проверку незамедлительно.
                        # force_end=True — Twitch уже авторитетно сообщил о завершении,
                        # поэтому не ждём подтверждения через несколько проверок подряд.
                        safe_create_task(monitor.check_status(force_end=True))

    async def _subscribe_all(self):
        """Подписывается на все активные мониторы Twitch."""
        if not self.manager:
            return
            
        logins = list(self.manager.monitors.keys())
        if not logins:
            await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_TWITCH_80C9, emoji=LogEmojis.INFO)
            return

        await send_to_any_log("info", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_ID.format(logins=logins), emoji=LogEmojis.INFO)
        self._user_id_map = await self._resolve_user_ids(logins)
        
        sub_count = 0
        for login in logins:
            user_id = self._user_id_map.get(login.lower())
            if not user_id:
                await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_ID_8828.format(login=login), emoji=LogEmojis.ERROR)
                continue
                
            success_online = await self._subscribe_to_channel(user_id, "stream.online")
            success_offline = await self._subscribe_to_channel(user_id, "stream.offline")
            if success_online and success_offline:
                sub_count += 1
                
        all_subscribed = sub_count == len(logins)
        await send_to_any_log(
            "success" if all_subscribed else "warning",
            BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_TWITCH.format(sub_count=sub_count, v0=len(logins)),
            emoji=LogEmojis.SUCCESS if all_subscribed else LogEmojis.WARNING,
        )

    async def subscribe_new_monitor(self, login: str):
        """Динамически регистрирует подписку для вновь добавленного или перезапущенного монитора."""
        if not self.is_running or not self._session_id:
            return
            
        login_lower = login.lower()
        if login_lower in self._user_id_map:
            user_id = self._user_id_map[login_lower]
        else:
            resolved = await self._resolve_user_ids([login])
            user_id = resolved.get(login_lower)
            if user_id:
                self._user_id_map[login_lower] = user_id
                
        if not user_id:
            await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_ID_F861.format(login=login), emoji=LogEmojis.ERROR)
            return
            
        subscribed_online = await self._subscribe_to_channel(user_id, "stream.online")
        subscribed_offline = await self._subscribe_to_channel(user_id, "stream.offline")
        if subscribed_online and subscribed_offline:
            await send_to_any_log("success", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_ID_B163.format(login=login, user_id=user_id), emoji=LogEmojis.SUCCESS)

    async def _resolve_user_ids(self, logins: List[str]) -> Dict[str, str]:
        """Пакетно запрашивает Twitch Helix API для получения внутренних user ID по логинам."""
        if not logins:
            return {}
        
        token = await self._get_token()
        if not token:
            return {}
            
        from modules_utils.net.http_client import HttpClient
        url = "https://api.twitch.tv/helix/users"
        resolved = {}
        
        # Twitch разрешает максимум 100 логинов за раз
        for i in range(0, len(logins), 100):
            chunk = logins[i:i+100]
            params = [("login", login) for login in chunk]
            headers = {
                "Client-ID": self.client_id,
                "Authorization": f"Bearer {token}"
            }
            try:
                data = await HttpClient.get(url, params=params, headers=headers)
                if not data or not isinstance(data, dict) or "data" not in data:
                    await send_to_any_log(
                        "error",
                        BotStrings.LOG_TWITCH_HELIX_UNEXPECTED_RESPONSE.format(
                            platform_id=chunk, payload=data
                        ),
                        emoji=LogEmojis.ERROR,
                    )
                    continue
                users = data.get("data") or []
                if isinstance(users, list):
                    for user in users:
                        if not isinstance(user, dict):
                            continue
                        login = str(user.get("login") or "").lower()
                        uid = user.get("id")
                        if login and uid:
                            resolved[login] = str(uid)
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_HELIX_USERS_API.format(chunk=chunk, e=e), emoji=LogEmojis.ERROR)
        return resolved

    async def _get_token(self) -> Optional[str]:
        """Получает и сохраняет App Access token (с учётом срока жизни expires_in)."""
        import time
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token
        # Lock: одновременные подписки иначе запрашивали токен параллельно
        loop = asyncio.get_running_loop()
        if self._token_lock is None or self._token_lock_loop is not loop:
            self._token_lock = asyncio.Lock()
            self._token_lock_loop = loop
        async with self._token_lock:
            return await self._get_token_locked()

    async def _get_token_locked(self) -> Optional[str]:
        import time
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token
        # Протухший токен не используем: после истечения все подписки получали
        # бы 401 вплоть до перезапуска бота.
        self._token = None

        from modules_utils.net.http_client import HttpClient
        url = "https://id.twitch.tv/oauth2/token"
        params = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials"
        }
        max_retries = Config.TWITCH_EVENTSUB_MAX_RETRIES
        if max_retries is None or max_retries <= 0:
            max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                data = await HttpClient.post(url, params=params)
                if data and isinstance(data, dict) and data.get("access_token"):
                    self._token = data.get("access_token")
                    try:
                        expires_in = int(data.get("expires_in") or 0)
                    except (TypeError, ValueError):
                        expires_in = 0
                    # Запас в час, чтобы не ловить границу истечения
                    self._token_expires_at = time.monotonic() + max(expires_in - 3600, 300)
                    return self._token
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_TWITCH_FAILED_OBTAIN_TWITCH_API_TOKEN,
                    emoji=LogEmojis.ERROR,
                )
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_OAUTH_A7F5.format(attempt=attempt, max_retries=max_retries, e=e), emoji=LogEmojis.ERROR)
            if attempt < max_retries:
                await asyncio.sleep(2 ** attempt)
        await send_to_any_log("error", BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_OAUTH.format(max_retries=max_retries), emoji=LogEmojis.ERROR)
        return None

    async def _subscribe_to_channel(self, user_id: str, event_type: str) -> bool:
        """Регистрирует подписку на определенный тип событий на сессию WebSocket."""
        max_retries = Config.TWITCH_EVENTSUB_MAX_RETRIES
        if max_retries is None or max_retries <= 0:
            max_retries = 3
        for attempt in range(1, max_retries + 1):
            token = await self._get_token()
            if not token or not self._session_id:
                return False

            from modules_utils.net.http_client import HttpClient
            url = "https://api.twitch.tv/helix/eventsub/subscriptions"
            headers = {
                "Client-ID": self.client_id,
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json"
            }
            payload = {
                "type": event_type,
                "version": "1",
                "condition": {
                    "broadcaster_user_id": user_id
                },
                "transport": {
                    "method": "websocket",
                    "session_id": self._session_id
                }
            }
            try:
                res = await HttpClient.post(url, json=payload, headers=headers)
                # HttpClient возвращает None при 4xx/5xx
                if res is not None:
                    return True
                # Ошибка подписки может быть из-за битого/истёкшего токена (401):
                # сбрасываем, чтобы ретрай взял свежий (получение токена дешёвое).
                self._token = None
                self._token_expires_at = 0.0
                await send_to_any_log("warning",
                    BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_7E3C.format(event_type=event_type, user_id=user_id, attempt=attempt, max_retries=max_retries),
                    emoji=LogEmojis.WARNING)
            except Exception as e:
                await send_to_any_log("error",
                    BotStrings.LOG_TWITCH_EVENTSUB_TWITCH_EVENTSUB_ID_DBB6.format(event_type=event_type, user_id=user_id, attempt=attempt, max_retries=max_retries, e=e),
                    emoji=LogEmojis.ERROR)
            if attempt < max_retries:
                await asyncio.sleep(2 ** attempt)
        return False
