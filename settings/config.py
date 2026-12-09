# settings/config.py
import os
import sys

from startup.env_bootstrap import load_environment

load_environment(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules_utils.core.type_utils import (
    _get_str,
    _get_bool,
    _get_int,
    _get_float,
    _get_int_or_none,
    _get_int_list,
    _get_secret,
    clean_vk_token
)
from modules_utils.core.type_utils import _get_str_tuple
from constants.colors import LoggerColors


_DEFAULT_ACCEPT_LANGUAGE = "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"


class Config:
    # --- Основные настройки ---
    COMMAND_PREFIX = _get_str("COMMAND_PREFIX", "!")
    VK_TOKEN = clean_vk_token(_get_secret("VK_TOKEN", ""))
    VK_SERVICE_TOKEN = clean_vk_token(_get_secret("VK_SERVICE_TOKEN", ""))
    DISCORD_BOT_TOKEN = _get_secret("DISCORD_BOT_TOKEN", "")
    BOT_USERNAME = _get_str("BOT_USERNAME", "")
    BOT_NICKNAME = _get_str("BOT_NICKNAME", "")
    DISCORD_SEND_CONCURRENCY = _get_int("DISCORD_SEND_CONCURRENCY", 3)
    DISCORD_SEND_THROTTLE_SEC = _get_float("DISCORD_SEND_THROTTLE_SEC", 0.5)
    SERVER_ID = _get_int_or_none("SERVER_ID")
    
    # --- Модули ---
    ENABLE_VK_WALL_MONITORING = _get_bool("ENABLE_VK_WALL_MONITORING", True)
    ENABLE_VK_LIVE_MONITORING = _get_bool("ENABLE_VK_LIVE_MONITORING", True)
    ENABLE_USER_ACTIVITY_MODULE = _get_bool("ENABLE_USER_ACTIVITY_MODULE", True)
    ENABLE_DISCORD_CHANNEL_PROTECTION = _get_bool("ENABLE_DISCORD_CHANNEL_PROTECTION", True)
    AUTO_PROTECT_POSTING_CHANNELS = _get_bool("AUTO_PROTECT_POSTING_CHANNELS", True)
    # Очистка «мёртвых» ID каналов/ролей из JSON-списков защиты (protected/unprotected/voice/...)
    PROTECTION_PRUNE_DEAD_IDS = _get_bool("PROTECTION_PRUNE_DEAD_IDS", True)
    DISABLE_CHAT_IN_VOICE = _get_bool("DISABLE_CHAT_IN_VOICE", True)
    BLOCK_SENDING_INSTEAD_OF_DELETE = _get_bool("BLOCK_SENDING_INSTEAD_OF_DELETE", False)
    PROTECT_EVERYONE_HERE_MENTIONS = _get_bool("PROTECT_EVERYONE_HERE_MENTIONS", True)
    ENABLE_TRELLO_MODULE = _get_bool("ENABLE_TRELLO_MODULE", False)
    ENABLE_DIV2_WENDORS_WEEK = _get_bool("ENABLE_DIV2_WENDORS_WEEK", False)
    ENABLE_ROLE_DEPENDENCY_MODULE = _get_bool("ENABLE_ROLE_DEPENDENCY_MODULE", False)
    ENABLE_YOUTUBE_MONITORING = _get_bool("ENABLE_YOUTUBE_MONITORING", False)
    ENABLE_RUTUBE_MONITORING = _get_bool("ENABLE_RUTUBE_MONITORING", False)
    ENABLE_TWITCH_LIVE_MONITORING = _get_bool("ENABLE_TWITCH_LIVE_MONITORING", False)
    ENABLE_KICK_LIVE_MONITORING = _get_bool("ENABLE_KICK_LIVE_MONITORING", False)
    ENABLE_VK_COM_LIVE_MONITORING = _get_bool("ENABLE_VK_COM_LIVE_MONITORING", False)
    ENABLE_GOODGAME_MONITORING = _get_bool("ENABLE_GOODGAME_MONITORING", False)
    ENABLE_VK_ASSETS_MONITORING = _get_bool("ENABLE_VK_ASSETS_MONITORING", False)
    ENABLE_VOICE_REGION_MODULE = _get_bool("ENABLE_VOICE_REGION_MODULE", True)
    ENABLE_NO_ROLE_NOTIFICATION = _get_bool("ENABLE_NO_ROLE_NOTIFICATION", True)
    NO_ROLE_NOTIFICATION_ROLE_ID = _get_int_or_none("NO_ROLE_NOTIFICATION_ROLE_ID")
    ENABLE_GAME_TRACKER_MODULE = _get_bool("ENABLE_GAME_TRACKER_MODULE", True)
    GAME_TRACKER_CHANNEL_ID = _get_int_or_none("GAME_TRACKER_CHANNEL_ID")
    GAME_TRACKER_IGNORE_ROLE_IDS = _get_int_list("GAME_TRACKER_IGNORE_ROLE_IDS", [])
    ENABLE_SECRET_VENDORS_MODULE = _get_bool("ENABLE_SECRET_VENDORS_MODULE", True)

    ENABLE_GAME_SCHEDULE_MODULE = _get_bool("ENABLE_GAME_SCHEDULE_MODULE", True)

    ENABLE_TWITCH_DROPS_MODULE = _get_bool("ENABLE_TWITCH_DROPS_MODULE", True)

    ENABLE_AUTO_PUBLISH_MODULE = _get_bool("ENABLE_AUTO_PUBLISH_MODULE", True)

    ENABLE_CHANNEL_NOTIFY_MODULE = _get_bool("ENABLE_CHANNEL_NOTIFY_MODULE", True)

    # --- Настройки Стриминга (Live) ---
    DEFAULT_LIVE_ROLE_ID = _get_int_or_none("DEFAULT_LIVE_ROLE_ID")
    DEFAULT_LIVE_PING_ROLE_ID = _get_int_or_none("DEFAULT_LIVE_PING_ROLE_ID")
    USE_ACTION_BUTTONS = _get_bool("USE_ACTION_BUTTONS", True)
    HIDE_MIRRORS_FIELD_IF_BUTTONS = _get_bool("HIDE_MIRRORS_FIELD_IF_BUTTONS", True)
    ENABLE_RELATIVE_TIMESTAMPS = _get_bool("ENABLE_RELATIVE_TIMESTAMPS", True)

    # --- Настройки Модуля Активности (User Activity) ---
    USER_ACTIVITY_LOG_CHANNEL_ID = _get_int_or_none("USER_ACTIVITY_LOG_CHANNEL_ID")
    USER_ACTIVITY_IGNORE_ROLE_IDS = _get_int_list("USER_ACTIVITY_IGNORE_ROLE_IDS", [])
    USER_ACTIVITY_MANAGE_ROLES = _get_bool("USER_ACTIVITY_MANAGE_ROLES", True)
    USER_ACTIVITY_SEED_EXISTING_ROLES = _get_bool("USER_ACTIVITY_SEED_EXISTING_ROLES", False)
    AFK_DAYS_THRESHOLD = _get_int("AFK_DAYS_THRESHOLD", 180)
    ACTIVE_ROLE_ID = _get_int_or_none("ACTIVE_ROLE_ID")
    AFK_ROLE_ID = _get_int_or_none("AFK_ROLE_ID")
    USER_ACTIVITY_REQUIRED_ROLE_ID = _get_int_or_none("USER_ACTIVITY_REQUIRED_ROLE_ID")
    FULL_LOG_USER_ACTIVITY = _get_bool("FULL_LOG_USER_ACTIVITY", False)

    # --- Настройки VK Assets модуля ---
    YOUTUBE_API_KEY = _get_secret("YOUTUBE_API_KEY", "")

    # --- Настройки Twitch модуля ---
    TWITCH_CLIENT_ID = _get_secret("TWITCH_CLIENT_ID", "")
    TWITCH_CLIENT_SECRET = _get_secret("TWITCH_CLIENT_SECRET", "")
    TWITCH_USE_SCRAPER_PRIMARY = _get_bool("TWITCH_USE_SCRAPER_PRIMARY", True)
    TWITCH_KEYS_MISSING_NOTICED = False

    # --- Настройки Trello модуля ---
    TRELLO_POLL_INTERVAL = _get_int_or_none("TRELLO_POLL_INTERVAL", 1800)  # 30 минут

    # --- Пути ---
    DATA_FOLDER = _get_str("DATA_FOLDER", "data")
    SAVE_STREAM_PREVIEW_FOLDER = _get_str("SAVE_STREAM_PREVIEW_FOLDER", "save_stream_preview")
    SAVE_STREAM_PREVIEW_RETENTION_DAYS = _get_int("SAVE_STREAM_PREVIEW_RETENTION_DAYS", 365)
    LOG_FILE_NAME = _get_str("LOG_FILE_NAME", "bot.log")
    MENTIONS_LOG_FILE_NAME = _get_str("MENTIONS_LOG_FILE_NAME", "mentions.log")
    VK_POSTS_DB_FILE_NAME = _get_str("VK_POSTS_DB_FILE_NAME", "processed_posts.db")
    VK_LIVE_DB_FILE_NAME = _get_str("VK_LIVE_DB_FILE_NAME", "vk_live.db")
    VOICE_CHANNEL_FILE_NAME = _get_str("VOICE_CHANNEL_FILE_NAME", "protected_channels_voice.json")
    CHANNEL_PROTECTION_LIST_FILE_NAME = _get_str("CHANNEL_PROTECTION_LIST_FILE_NAME", "protected_channels.json")
    UNPROTECTED_CHANNELS_FILE_NAME = _get_str("UNPROTECTED_CHANNELS_FILE_NAME", "unprotected_channels.json")
    CACHE_FILE_NAME = _get_str("CACHE_FILE_NAME", "group_cache.json")
    TRELLO_CACHE_FILE_NAME = _get_str("TRELLO_CACHE_FILE_NAME", "trello_cache.json")
    DIV2_WENDORS_WEEK_DATABASE_FILE_NAME = _get_str("DIV2_WENDORS_WEEK_DATABASE_FILE_NAME", "div2_wendors_week.db")
    YOUTUBE_DATABASE_FILE_NAME = _get_str("YOUTUBE_DATABASE_FILE_NAME", "youtube_live.db")
    RUTUBE_DATABASE_FILE_NAME = _get_str("RUTUBE_DATABASE_FILE_NAME", "rutube_live.db")
    TWITCH_DATABASE_FILE_NAME = _get_str("TWITCH_DATABASE_FILE_NAME", "twitch_live.db")
    KICK_DATABASE_FILE_NAME = _get_str("KICK_DATABASE_FILE_NAME", "kick_live.db")
    VK_COM_LIVE_DATABASE_FILE_NAME = _get_str("VK_COM_LIVE_DATABASE_FILE_NAME", "vk_com_live.db")
    GOODGAME_DATABASE_FILE_NAME = _get_str("GOODGAME_DATABASE_FILE_NAME", "goodgame_live.db")
    TWITCH_DROPS_DATABASE_FILE_NAME = _get_str("TWITCH_DROPS_DATABASE_FILE_NAME", "twitch_drops.db")
    TRELLO_DATABASE_FILE_NAME = _get_str("TRELLO_DATABASE_FILE_NAME", "trello.db")
    DISCORD_ASSETS_DATABASE_FILE_NAME = _get_str("DISCORD_ASSETS_DATABASE_FILE_NAME", "discord_assets.db")
    SECRET_VENDORS_DATABASE_FILE_NAME = _get_str("SECRET_VENDORS_DATABASE_FILE_NAME", "secret_vendors.db")
    GAME_SCHEDULE_DATABASE_FILE_NAME = _get_str("GAME_SCHEDULE_DATABASE_FILE_NAME", "game_schedule.db")
    DIV2_WENDORS_WEEK_CONFIG_FILE_NAME = _get_str("DIV2_WENDORS_WEEK_CONFIG_FILE_NAME", "div2_wendors_week_config.json")
    AUTO_PUBLISH_DATABASE_FILE_NAME = _get_str("AUTO_PUBLISH_DATABASE_FILE_NAME", "auto_publish.db")
    VK_ASSETS_DATABASE_FILE_NAME = _get_str("VK_ASSETS_DATABASE_FILE_NAME", "vk_assets.db")
    GROUP_CACHE_DATABASE_FILE_NAME = _get_str("GROUP_CACHE_DATABASE_FILE_NAME", "group_cache.db")
    RUNTIME_STATE_DATABASE_FILE_NAME = _get_str("RUNTIME_STATE_DATABASE_FILE_NAME", "runtime_state.db")
    USER_ACTIVITY_DATABASE_FILE_NAME = _get_str("USER_ACTIVITY_DATABASE_FILE_NAME", "user_activity.db")
    ROLE_DEPENDENCY_CONFIG_FILE_NAME = _get_str("ROLE_DEPENDENCY_CONFIG_FILE_NAME", "role_dependencies.json")
    ROLE_DEPENDENCY_CHECK_INTERVAL = _get_int("ROLE_DEPENDENCY_CHECK_INTERVAL", 1800)
    ROLE_DEPENDENCY_IMMEDIATE_CHECK = _get_bool("ROLE_DEPENDENCY_IMMEDIATE_CHECK", True)
    
    # --- Настройки мониторов ---

    # --- Circuit breaker для VK-мониторов ---
    VK_CIRCUIT_BREAKER_ENABLED = _get_bool("VK_CIRCUIT_BREAKER_ENABLED", True)
    VK_CIRCUIT_BREAKER_THRESHOLD = _get_int("VK_CIRCUIT_BREAKER_THRESHOLD", 5)
    VK_CIRCUIT_BREAKER_PAUSE_MINUTES = _get_int("VK_CIRCUIT_BREAKER_PAUSE_MINUTES", 30)

    # --- Адаптивный интервал polling ---
    VK_ADAPTIVE_POLLING_ENABLED = _get_bool("VK_ADAPTIVE_POLLING_ENABLED", True)
    VK_ADAPTIVE_POLLING_MAX_MULTIPLIER = _get_int("VK_ADAPTIVE_POLLING_MAX_MULTIPLIER", 6)
    VK_ADAPTIVE_POLLING_IDLE_HOURS = _get_int("VK_ADAPTIVE_POLLING_IDLE_HOURS", 2)

    # --- Настройки логов ---
    DISABLE_LOGGER = _get_bool("DISABLE_LOGGER", False)
    LOG_FILE_ENCODING = _get_str("LOG_FILE_ENCODING", "utf-8")
    CONSOLE_INFO_COLOR = _get_str("CONSOLE_INFO_COLOR", LoggerColors.INFO)
    CONSOLE_SUCCESS_COLOR = _get_str("CONSOLE_SUCCESS_COLOR", LoggerColors.SUCCESS)
    CONSOLE_WARNING_COLOR = _get_str("CONSOLE_WARNING_COLOR", LoggerColors.WARNING)
    CONSOLE_ERROR_COLOR = _get_str("CONSOLE_ERROR_COLOR", LoggerColors.ERROR)
    GLOBAL_LOG_CHANNEL_ID = _get_int_or_none("GLOBAL_LOG_CHANNEL_ID")
    ERROR_LOG_CHANNEL_ID = _get_int_or_none("ERROR_LOG_CHANNEL_ID")
    DISCORD_LOG_WARNINGS = _get_bool("DISCORD_LOG_WARNINGS", True)
    ALERT_ROLE_ID = _get_int_or_none("ALERT_ROLE_ID")
    
    # --- Настройки ловушки бана (Auto-Ban Trap) ---
    AUTO_BAN_CHANNEL_ID = _get_int_or_none("AUTO_BAN_CHANNEL_ID")
    AUTO_BAN_ROLE_ID = _get_int_or_none("AUTO_BAN_ROLE_ID")
    
    # --- Монитор молчания / health ---
    ENABLE_SILENCE_WATCHDOG = _get_bool("ENABLE_SILENCE_WATCHDOG", True)
    SILENCE_WATCHDOG_CHECK_INTERVAL_SECONDS = _get_int("SILENCE_WATCHDOG_CHECK_INTERVAL_SECONDS", 300)
    SILENCE_WATCHDOG_DEFAULT_MINUTES = _get_int("SILENCE_WATCHDOG_DEFAULT_MINUTES", 120)
    SILENCE_WATCHDOG_ALERT_COOLDOWN_SECONDS = _get_int("SILENCE_WATCHDOG_ALERT_COOLDOWN_SECONDS", 1800)
    SILENCE_WATCHDOG_STARTUP_GRACE_SECONDS = _get_int("SILENCE_WATCHDOG_STARTUP_GRACE_SECONDS", 600)

    # --- Остальные настройки ---
    EMBED_COLOR = _get_str("EMBED_COLOR", "lime")
    VK_MAX_SILENCE_DAYS = _get_int("VK_MAX_SILENCE_DAYS", 7)
    TIMEZONE_REGION = _get_str("TIMEZONE_REGION", "Europe/Moscow")
    LOCALE = _get_str("LOCALE", "ru").lower()
    
    # --- JSON ---
    JSON_ENSURE_ASCII = _get_bool("JSON_ENSURE_ASCII", False)
    JSON_INDENT = _get_int_or_none("JSON_INDENT", 2)
    
    # --- Флаги ---
    ENABLE_WEBHOOK_FALLBACK_TO_BOT = _get_bool("ENABLE_WEBHOOK_FALLBACK_TO_BOT", True)
    DONT_CHANGE_AVATARS_WEBHOOK = _get_bool("DONT_CHANGE_AVATARS_WEBHOOK", False)
    KEYBOARD_INTERRUPT_MODE = _get_str("KEYBOARD_INTERRUPT_MODE", "stop") # stop, restart, ignore
    CONSOLE_STOP_COMMANDS = _get_str_tuple(
        "CONSOLE_STOP_COMMANDS", ("stop", "s", "exit", "q", "quit")
    )
    # Поведение при неперехваченной критической ошибке в run_forever():
    # interactive — текущее поведение (ждать ~6 мин + спросить в консоли stop/restart, актуально для локального запуска);
    # restart — короткая пауза и автоматический перезапуск без ожидания/stdin (для серверного/headless режима);
    # stop — короткая пауза и остановка без ожидания/stdin.
    CRITICAL_ERROR_MODE = _get_str("CRITICAL_ERROR_MODE", "interactive")
    CRITICAL_ERROR_AUTO_DELAY = _get_int_or_none("CRITICAL_ERROR_AUTO_DELAY", 10)

    # Политики хранения (дней) для фоновой чистки БД (db_maintenance).
    # Раньше были магическими числами в SQL-строках.
    RETENTION_POSTS_DAYS = _get_int("RETENTION_POSTS_DAYS", 120)
    RETENTION_STREAMS_DAYS = _get_int("RETENTION_STREAMS_DAYS", 45)  # Единый срок для всех stream-БД.
    RETENTION_DROPS_DAYS = _get_int("RETENTION_DROPS_DAYS", 60)
    RETENTION_MODULES_DAYS = _get_int("RETENTION_MODULES_DAYS", 90)
    DISABLE_EMOJI_CONSOLE = _get_bool("DISABLE_EMOJI_CONSOLE", False)
    DISABLE_EMOJI_FILE = _get_bool("DISABLE_EMOJI_FILE", False)
    DISABLE_EMOJI_DISCORD = _get_bool("DISABLE_EMOJI_DISCORD", False)
    # Диагностика: писать в консоль/файл проглоченные исключения (except ...: pass).
    # По умолчанию выключено, чтобы не засорять логи.
    LOG_SUPPRESSED_EXCEPTIONS = _get_bool("LOG_SUPPRESSED_EXCEPTIONS", False)
    CHECK_POST_EDITS = _get_bool("CHECK_POST_EDITS", True)
    SILENT_DUPLICATES = _get_bool("SILENT_DUPLICATES", True)
    DISABLE_BOT = _get_bool("DISABLE_BOT", False)
    BOT_START_DELAY_SECONDS = _get_int("BOT_START_DELAY_SECONDS", 15)
    
    # --- Discord intents ---
    INTENTS_MESSAGE_CONTENT = _get_bool("INTENTS_MESSAGE_CONTENT", True)
    INTENTS_PRESENCES = _get_bool("INTENTS_PRESENCES", True)
    INTENTS_MEMBERS = _get_bool("INTENTS_MEMBERS", True)
    INTENTS_VOICE_STATES = _get_bool("INTENTS_VOICE_STATES", True)
    ENABLE_GUILD_CHUNKING = _get_bool("ENABLE_GUILD_CHUNKING", True)
    ASSETS_BASE_URL = _get_str("ASSETS_BASE_URL", "")
    ASSETS_STORAGE_MODE = _get_str("ASSETS_STORAGE_MODE", "remote").lower().strip()
    ASSETS_STORAGE_CHANNEL_ID = _get_int_or_none("ASSETS_STORAGE_CHANNEL_ID")
    HEARTBEAT_INTERVAL = _get_int("HEARTBEAT_INTERVAL", 900)
    ENABLE_HEARTBEAT_EDIT = _get_bool("ENABLE_HEARTBEAT_EDIT", False)

    # --- Настройки HTTP-клиента ---
    HTTP_ACCEPT_LANGUAGE = _get_str("HTTP_ACCEPT_LANGUAGE", _DEFAULT_ACCEPT_LANGUAGE)
    HTTP_TIMEOUT_TOTAL = _get_int("HTTP_TIMEOUT_TOTAL", 45)
    HTTP_TIMEOUT_CONNECT = _get_int("HTTP_TIMEOUT_CONNECT", 10)
    HTTP_VERIFY_SSL = _get_bool("HTTP_VERIFY_SSL", True)
    HTTP_MAX_RESPONSE_BYTES = _get_int("HTTP_MAX_RESPONSE_BYTES", 10 * 1024 * 1024)
    MEDIA_MAX_DOWNLOAD_BYTES = _get_int("MEDIA_MAX_DOWNLOAD_BYTES", 25 * 1024 * 1024)
    HTTP_ALLOW_PRIVATE_HOSTS = _get_bool("HTTP_ALLOW_PRIVATE_HOSTS", False)

    # --- Настройки VK API ---
    VK_RATE_LIMIT_RETRY_DELAY = _get_int("VK_RATE_LIMIT_RETRY_DELAY", 1)

    # --- Настройки Discord-мероприятий (Events) ---
    STREAM_EVENT_DURATION_MINUTES = _get_int("STREAM_EVENT_DURATION_MINUTES", 60)
    STREAM_EVENT_EXTENSION_THRESHOLD_MINUTES = _get_int("STREAM_EVENT_EXTENSION_THRESHOLD_MINUTES", 30)
    STREAM_EVENT_CREATE_DELAY_SECONDS = _get_int("STREAM_EVENT_CREATE_DELAY_SECONDS", 30)
    STREAM_EVENT_POLL_INTERVAL_SECONDS = _get_int("STREAM_EVENT_POLL_INTERVAL_SECONDS", 60)
    STREAM_EVENT_MAX_MONITOR_HOURS = _get_int("STREAM_EVENT_MAX_MONITOR_HOURS", 12)

    # --- Настройки Twitch EventSub ---
    TWITCH_EVENTSUB_MAX_RETRIES = _get_int("TWITCH_EVENTSUB_MAX_RETRIES", 3)

    # --- Внутренние флаги состояния и ОС ---
    MODULES_STARTUP_DELAY_SECONDS = _get_int("MODULES_STARTUP_DELAY_SECONDS", 10)
    USE_AUTO_RESTART = _get_bool("USE_AUTO_RESTART", True)
    AUTO_RESTART_INTERVAL_MINUTES = _get_int_or_none("AUTO_RESTART_INTERVAL_MINUTES")
    ZERO_MONITORS_STARTUP_GRACE_SECONDS = _get_int("ZERO_MONITORS_STARTUP_GRACE_SECONDS", 300)
    ZERO_MONITORS_CHECK_INTERVAL_SECONDS = _get_int("ZERO_MONITORS_CHECK_INTERVAL_SECONDS", 60)
    ZERO_MONITORS_RESTART_DELAY_SECONDS = _get_int("ZERO_MONITORS_RESTART_DELAY_SECONDS", 30)
    ENABLE_GATEWAY_WATCHDOG = _get_bool("ENABLE_GATEWAY_WATCHDOG", True)
    GATEWAY_WATCHDOG_CHECK_INTERVAL_SECONDS = _get_int("GATEWAY_WATCHDOG_CHECK_INTERVAL_SECONDS", 30)
    GATEWAY_WATCHDOG_DOWN_MINUTES = _get_int("GATEWAY_WATCHDOG_DOWN_MINUTES", 5)
    GATEWAY_WATCHDOG_RESTART_DELAY_SECONDS = _get_int("GATEWAY_WATCHDOG_RESTART_DELAY_SECONDS", 10)
    ENABLE_PRESENCE_ON_RECONNECT = _get_bool("ENABLE_PRESENCE_ON_RECONNECT", True)
    PRESENCE_ON_RECONNECT_DELAY_SECONDS = _get_int("PRESENCE_ON_RECONNECT_DELAY_SECONDS", 2)
    IS_WINDOWS = _get_bool("IS_WINDOWS", sys.platform.startswith("win"))
