# modules_utils/discord/presence_manager.py
from typing import Optional

import discord
from settings.data_files import Files
from constants.emojis import Emojis, LogEmojis
from constants.strings import BotStrings
from modules_utils.core.cache_utils import load_json_cache_async, save_json_cache_async
from log_system.logger_helper import send_to_any_log

CONFIG_PATH = Files.BOT_PRESENCE_CONFIG_PATH

# Дефолтная ссылка для streaming-активности (Discord принимает только http(s)).
DEFAULT_STREAMING_URL = "https://www.twitch.tv/twitch"

# Единый справочник синонимов: раньше parse_activity и update_activity
# понимали разные наборы ("стереть", "играть", "трансляция", "видео",
# "соревнование" и др.), из-за чего команда сохраняла "custom" вместо
# выбранного типа.
_ACTIVITY_ALIASES = {
    "none": ("none", "remove", "clear", "нет", "убрать", "стереть"),
    "playing": ("playing", "play", "играет", "игра", "играть"),
    "streaming": ("streaming", "stream", "стримит", "стрим", "трансляция"),
    "listening": ("listening", "listen", "слушает", "слушать", "музыка"),
    "watching": ("watching", "watch", "смотрит", "смотреть", "видео"),
    "competing": ("competing", "compete", "соревнуется", "соревнование"),
    "custom": ("custom", "кастомный", "пользовательский", "статус"),
}


def _normalize_activity_type(value: Optional[str]) -> str:
    """Возвращает канонический тип активности или 'custom'."""
    if not value:
        return "custom"
    cleaned = value.lower().strip()
    for canonical, aliases in _ACTIVITY_ALIASES.items():
        if cleaned in aliases:
            return canonical
    return "custom"


class PresenceManager:
    @classmethod
    async def load_presence(cls):
        """ Загружает настройки присутствия из JSON асинхронно и безопасно. """
        data = await load_json_cache_async(CONFIG_PATH)
        if not data:
            # Создаем файл с дефолтными значениями, если его нет
            data = {
                "status": "online",
                "activity_type": "custom",
                "activity_name": f"{BotStrings.PRESENCE_DEFAULT_ACTIVITY} {Emojis.SHIELD}",
                "streaming_url": DEFAULT_STREAMING_URL
            }
            await save_json_cache_async(CONFIG_PATH, data)
        return data

    @classmethod
    async def save_presence(cls, data):
        """ Сохраняет настройки присутствия в JSON асинхронно и безопасно. """
        await save_json_cache_async(CONFIG_PATH, data)

    @staticmethod
    def parse_status(status_str: str) -> discord.Status:
        """ Преобразует строковый статус в discord.Status. """
        status_str = status_str.lower().strip()
        if status_str in ["online", "в сети", "зеленый", "зелёный", "on", "active"]:
            return discord.Status.online
        elif status_str in ["idle", "неактивен", "афк", "afk", "желтый", "жёлтый"]:
            return discord.Status.idle
        elif status_str in ["dnd", "не беспокоить", "do_not_disturb", "красный"]:
            return discord.Status.dnd
        elif status_str in ["invisible", "offline", "невидимка", "серый", "оффлайн", "выкл"]:
            return discord.Status.invisible
        return discord.Status.online

    @staticmethod
    def parse_activity(activity_type: str, name: str, streaming_url: str = None) -> discord.Activity:
        """ Создает объект discord.Activity (или Game/Streaming/CustomActivity) на основе параметров. """
        if not activity_type or not name:
            return None

        act_type = _normalize_activity_type(activity_type)
        name = name.strip()

        if act_type == "none":
            return None
        elif act_type == "playing":
            return discord.Game(name=name)
        elif act_type == "streaming":
            url = streaming_url or DEFAULT_STREAMING_URL
            return discord.Streaming(name=name, url=url)
        elif act_type == "listening":
            return discord.Activity(type=discord.ActivityType.listening, name=name)
        elif act_type == "watching":
            return discord.Activity(type=discord.ActivityType.watching, name=name)
        elif act_type == "competing":
            return discord.Activity(type=discord.ActivityType.competing, name=name)

        # По умолчанию считаем это CustomActivity
        return discord.CustomActivity(name=name)

    @classmethod
    async def _apply_presence_data(cls, client: discord.Client, data: dict) -> bool:
        if not client or not client.is_ready():
            return False

        status_obj = cls.parse_status(data.get("status", "online"))
        act_type = data.get("activity_type")
        act_name = data.get("activity_name")
        stream_url = data.get("streaming_url")
        activity_obj = cls.parse_activity(act_type, act_name, stream_url)

        try:
            await client.change_presence(status=status_obj, activity=activity_obj)
            await send_to_any_log("success", BotStrings.LOG_PRESENCE_MANAGER_PRESENCEMANAGER.format(status_obj=status_obj, act_type=act_type, act_name=act_name), emoji=LogEmojis.SUCCESS)
            return True
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_PRESENCE_MANAGER_PRESENCEMANAGER_7184.format(e=e), emoji=LogEmojis.ERROR)
            raise

    @classmethod
    async def apply_presence(cls, client: discord.Client) -> bool:
        """Считывает текущие настройки из файла и применяет их к боту."""
        return await cls._apply_presence_data(client, await cls.load_presence())

    @classmethod
    async def update_status(cls, client: discord.Client, status_str: str) -> str:
        """ Обновляет статус сети бота, сохраняет его и сразу применяет. """
        data = await cls.load_presence()
        
        # Проверяем валидность статуса
        status_str_clean = status_str.lower().strip()
        valid_status = "online"
        
        # Списки синонимов синхронизированы с parse_status: раньше "active"/"выкл"
        # принимались парсером, но команда смены статуса бросала на них ValueError.
        if status_str_clean in ["online", "в сети", "зеленый", "зелёный", "on", "active"]:
            valid_status = "online"
        elif status_str_clean in ["idle", "неактивен", "афк", "afk", "желтый", "жёлтый"]:
            valid_status = "idle"
        elif status_str_clean in ["dnd", "не беспокоить", "do_not_disturb", "красный"]:
            valid_status = "dnd"
        elif status_str_clean in ["invisible", "offline", "невидимка", "серый", "оффлайн", "выкл"]:
            valid_status = "invisible"
        else:
            raise ValueError(BotStrings.PRESENCE_INVALID_STATUS.format(status=status_str))

        data["status"] = valid_status
        if not await cls._apply_presence_data(client, data):
            raise RuntimeError("Discord client is not ready")
        await cls.save_presence(data)
        return valid_status

    @classmethod
    async def update_activity(cls, client: discord.Client, activity_type: str, name: str, streaming_url: str = None) -> tuple:
        """ Обновляет активность / кастомный статус бота, сохраняет и применяет. """
        data = await cls.load_presence()
        
        act_type = _normalize_activity_type(activity_type)
        data["activity_type"] = act_type
        data["activity_name"] = "" if act_type == "none" else name
        if act_type == "streaming" and streaming_url:
            data["streaming_url"] = streaming_url

        if not await cls._apply_presence_data(client, data):
            raise RuntimeError("Discord client is not ready")
        await cls.save_presence(data)
        return data["activity_type"], data["activity_name"]
