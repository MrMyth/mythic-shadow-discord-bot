# settings/data_files.py
import os
from settings.config import Config


class Files:
    # --- Base paths ---
    PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    # --- Subfolders ---
    DATA_PATH = os.path.abspath(os.path.join(PROJECT_ROOT, Config.DATA_FOLDER))
    DB_FOLDER = os.path.join(DATA_PATH, "db")
    JSON_FOLDER = os.path.join(DATA_PATH, "json")
    SYSTEM_CONFIGS_FOLDER = os.path.join(JSON_FOLDER, "system_configs")
    # Общеботовые конфиги переживают очистку data/.
    GLOBAL_CONFIGS_FOLDER = os.path.join(PROJECT_ROOT, "config")
    # Локализации — часть поставки/репозитория, не пользовательские данные.
    # Храним в корне проекта, чтобы очистка data/ не удаляла переводы.
    LANG_FOLDER = os.path.join(PROJECT_ROOT, "lang")
    CACHE_FOLDER = os.path.join(JSON_FOLDER, "caches")
    LOGS_FOLDER = os.path.join(DATA_PATH, "logs")
    ASSETS_FOLDER = os.path.join(PROJECT_ROOT, "assets")
    SELENIUM_CACHE_FOLDER = os.path.join(DATA_PATH, "selenium_cache")
    SAVE_STREAM_PREVIEW_FOLDER = os.path.abspath(os.path.join(DATA_PATH, Config.SAVE_STREAM_PREVIEW_FOLDER))

    # --- Logs ---
    LOG_FILE = os.path.join(LOGS_FOLDER, Config.LOG_FILE_NAME)
    MENTIONS_LOG_FILE = os.path.join(LOGS_FOLDER, Config.MENTIONS_LOG_FILE_NAME)

    # --- Databases ---
    DATABASE_FILE = os.path.join(DB_FOLDER, Config.VK_POSTS_DB_FILE_NAME)
    LIVE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.VK_LIVE_DB_FILE_NAME)
    YOUTUBE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.YOUTUBE_DATABASE_FILE_NAME)
    RUTUBE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.RUTUBE_DATABASE_FILE_NAME)
    TWITCH_DATABASE_FILE = os.path.join(DB_FOLDER, Config.TWITCH_DATABASE_FILE_NAME)
    KICK_DATABASE_FILE = os.path.join(DB_FOLDER, Config.KICK_DATABASE_FILE_NAME)
    VK_COM_LIVE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.VK_COM_LIVE_DATABASE_FILE_NAME)
    GOODGAME_DATABASE_FILE = os.path.join(DB_FOLDER, Config.GOODGAME_DATABASE_FILE_NAME)
    TWITCH_DROPS_DATABASE_FILE = os.path.join(DB_FOLDER, Config.TWITCH_DROPS_DATABASE_FILE_NAME)
    TRELLO_DATABASE_FILE = os.path.join(DB_FOLDER, Config.TRELLO_DATABASE_FILE_NAME)
    DISCORD_ASSETS_DATABASE_FILE = os.path.join(DB_FOLDER, Config.DISCORD_ASSETS_DATABASE_FILE_NAME)
    SECRET_VENDORS_DATABASE_FILE = os.path.join(DB_FOLDER, Config.SECRET_VENDORS_DATABASE_FILE_NAME)
    GAME_SCHEDULE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.GAME_SCHEDULE_DATABASE_FILE_NAME)
    DIV2_WENDORS_WEEK_DATABASE_FILE = os.path.join(DB_FOLDER, Config.DIV2_WENDORS_WEEK_DATABASE_FILE_NAME)
    AUTO_PUBLISH_DATABASE_FILE = os.path.join(DB_FOLDER, Config.AUTO_PUBLISH_DATABASE_FILE_NAME)
    VK_ASSETS_DATABASE_FILE = os.path.join(DB_FOLDER, Config.VK_ASSETS_DATABASE_FILE_NAME)
    GROUP_CACHE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.GROUP_CACHE_DATABASE_FILE_NAME)
    RUNTIME_STATE_DATABASE_FILE = os.path.join(DB_FOLDER, Config.RUNTIME_STATE_DATABASE_FILE_NAME)
    USER_ACTIVITY_DATABASE_FILE = os.path.join(DB_FOLDER, Config.USER_ACTIVITY_DATABASE_FILE_NAME)

    # --- System JSON configs ---
    STOP_REASON_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, "stop_reason.json")
    CHANNEL_PROTECTION_LIST_PATH = os.path.join(SYSTEM_CONFIGS_FOLDER, Config.CHANNEL_PROTECTION_LIST_FILE_NAME)
    UNPROTECTED_CHANNELS_LIST_PATH = os.path.join(SYSTEM_CONFIGS_FOLDER, Config.UNPROTECTED_CHANNELS_FILE_NAME)
    VOICE_CHANNEL_LIST_PATH = os.path.join(SYSTEM_CONFIGS_FOLDER, Config.VOICE_CHANNEL_FILE_NAME)
    ROLE_DEPENDENCY_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, Config.ROLE_DEPENDENCY_CONFIG_FILE_NAME)
    ROLE_DEPENDENCIES_FOLDER = os.path.join(JSON_FOLDER, "role_dependencies")
    CHANNEL_NOTIFY_FOLDER = os.path.join(JSON_FOLDER, "channel_notify")
    SECRET_VENDORS_CONFIG_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, "secret_vendors_config.json")
    DIV2_WENDORS_WEEK_CONFIG_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, Config.DIV2_WENDORS_WEEK_CONFIG_FILE_NAME)
    GAME_SCHEDULE_CONFIG_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, "game_schedule_config.json")
    GAME_SCHEDULE_FOLDER = os.path.join(JSON_FOLDER, "game_schedule")
    TWITCH_DROPS_CONFIG_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, "twitch_drops_config.json")
    AUTO_PUBLISH_CONFIG_FILE = os.path.join(SYSTEM_CONFIGS_FOLDER, "auto_publish_config.json")
    CHANNEL_NOTIFY_CONFIG_FILE = os.path.join(GLOBAL_CONFIGS_FOLDER, "channel_notify_config.json")
    TRELLO_CONFIG_FILE = os.path.join(GLOBAL_CONFIGS_FOLDER, "trello_config.json")
    TRELLO_FOLDER = os.path.join(JSON_FOLDER, "trello")
    BOT_PRESENCE_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "bot_presence.json")
    STATUS_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "status_config.json")
    TIMEZONES_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "timezones.json")
    DATE_NAMES_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "date_names.json")
    RESTART_SCHEDULE_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "restart_schedule.json")
    # Необязательный override для ASSETS_STORAGE_MODE=custom/direct/urls.
    CUSTOM_ASSETS_URLS_FILE = os.path.join(GLOBAL_CONFIGS_FOLDER, "custom_assets_urls.json")
    DEFAULT_EMBEDS_CONFIG_PATH = os.path.join(GLOBAL_CONFIGS_FOLDER, "default_embeds_config.json")

    # --- Cache files ---
    CACHE_FILE = os.path.join(CACHE_FOLDER, Config.CACHE_FILE_NAME)
    TRELLO_CACHE_FILE = os.path.join(CACHE_FOLDER, Config.TRELLO_CACHE_FILE_NAME)
    SECRET_VENDORS_CACHE_FILE = os.path.join(CACHE_FOLDER, "secret_vendors_cache.json")
    GAME_SCHEDULE_CACHE_FILE = os.path.join(CACHE_FOLDER, "game_schedule_cache.json")
    DISCORD_ASSETS_CACHE_FILE = os.path.join(CACHE_FOLDER, "discord_assets_cache.json")
    TWITCH_DROPS_CACHE_FILE = os.path.join(CACHE_FOLDER, "twitch_drops_cache.json")
    AUTO_PUBLISH_CACHE_FILE = os.path.join(CACHE_FOLDER, "auto_publish_cache.json")

    @staticmethod
    def ensure_directories():
        folders = [
            Files.DATA_PATH,
            Files.DB_FOLDER,
            Files.JSON_FOLDER,
            Files.SYSTEM_CONFIGS_FOLDER,
            Files.GLOBAL_CONFIGS_FOLDER,
            Files.LANG_FOLDER,
            Files.CACHE_FOLDER,
            Files.LOGS_FOLDER,
            Files.ASSETS_FOLDER,
            Files.SELENIUM_CACHE_FOLDER,
            Files.ROLE_DEPENDENCIES_FOLDER,
            Files.CHANNEL_NOTIFY_FOLDER,
            Files.GAME_SCHEDULE_FOLDER,
            Files.SAVE_STREAM_PREVIEW_FOLDER,
        ]
        for folder in folders:
            os.makedirs(folder, exist_ok=True)

