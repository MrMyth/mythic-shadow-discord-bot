# modules/gaming/game_schedule/config.py
from __future__ import annotations
import asyncio
import glob
import hashlib
import json
import os
import re
from typing import Dict, Any, Optional, List, Tuple

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.cache_utils import (
    load_json_cache,
    save_json_cache_async,
    save_json_files_transaction,
)
from modules_utils.core.media_paths import resolve_local_media_file
from modules_utils.core.suppressed_log import log_suppressed_exception
from settings.data_files import Files
from modules.gaming.game_schedule.rotation import DEFAULT_LEGENDARY_ROTATION, DEFAULT_REFERENCE_DATE

DEFAULT_SCHEDULE_RULES = [
    {
        "id": "paradise_reset",
        "name": str(BotStrings.SCHEDULE_EVENT_PARADISE_NAME),
        "days": [0],
        "time": "11:00",
        "title": str(BotStrings.SCHEDULE_EVENT_PARADISE_TITLE),
        "description": str(BotStrings.SCHEDULE_EVENT_PARADISE_DESC),
        "thumbnail_url": "assets/images/bot-image/thedivision2-icon.png",
        "image_url": "assets/images/bot-image/paradise.jpg",
        "ping_role_id": None,
        "enabled": True
    },
    {
        "id": "legendary_mission",
        "name": str(BotStrings.SCHEDULE_EVENT_LEGENDARY_NAME),
        "days": [1],
        "time": "11:00",
        "title": str(BotStrings.SCHEDULE_EVENT_LEGENDARY_TITLE),
        "description": str(BotStrings.SCHEDULE_EVENT_LEGENDARY_DESC),
        "thumbnail_url": "assets/images/bot-image/thedivision2-icon.png",
        "image_url": "assets/images/bot-image/legendary.jpg",
        "ping_role_id": None,
        "enabled": True
    },
    {
        "id": "college_reset",
        "name": str(BotStrings.SCHEDULE_EVENT_COLLEGE_NAME),
        "days": [1],
        "time": "11:00",
        "title": str(BotStrings.SCHEDULE_EVENT_COLLEGE_TITLE),
        "description": str(BotStrings.SCHEDULE_EVENT_COLLEGE_DESC),
        "thumbnail_url": "assets/images/bot-image/thedivision2-icon.png",
        "image_url": "assets/images/bot-image/kenly.jpg",
        "ping_role_id": None,
        "enabled": True
    },
    {
        "id": "clan_container",
        "name": str(BotStrings.SCHEDULE_EVENT_CLAN_NAME),
        "days": [3],
        "time": "12:00",
        "title": str(BotStrings.SCHEDULE_EVENT_CLAN_TITLE),
        "description": str(BotStrings.SCHEDULE_EVENT_CLAN_DESC),
        "thumbnail_url": "assets/images/bot-image/thedivision2-icon.png",
        "image_url": "assets/images/bot-image/clan.jpg",
        "ping_role_id": None,
        "enabled": True
    }
]

ALIAS_MAP = {
    "paradise": "paradise_reset",
    "рай": "paradise_reset",
    "потерянный_рай": "paradise_reset",
    "legendary": "legendary_mission",
    "легендарка": "legendary_mission",
    "легендарная": "legendary_mission",
    "college": "college_reset",
    "колледж": "college_reset",
    "kenly": "college_reset",
    "clan": "clan_container",
    "клан": "clan_container",
    "контейнер": "clan_container",
}


def is_valid_asset_reference(
    path_or_url: str,
    config_file: Optional[str] = None,
    config_folder: Optional[str] = None,
) -> bool:
    """Проверяет URL или локальную ссылку до сохранения пользовательского ввода."""
    if not isinstance(path_or_url, str):
        return False
    clean = path_or_url.strip()
    if not clean:
        return True
    if clean.lower().startswith(("https://", "http://", "attachment://")):
        return True
    return resolve_local_media_file(clean, config_file, config_folder) is not None


class ScheduleConfigManager:
    """Управление конфигурацией расписания, индивидуальными JSON правилами и кэшем."""

    def __init__(
        self,
        config_file: Optional[str] = None,
        config_folder: Optional[str] = None,
        cache_file: Optional[str] = None
    ):
        self.config_file = config_file or Files.GAME_SCHEDULE_CONFIG_FILE
        self.config_folder = config_folder or getattr(
            Files, "GAME_SCHEDULE_FOLDER", os.path.join(Files.JSON_FOLDER, "game_schedule")
        )
        self.cache_file = cache_file or Files.GAME_SCHEDULE_CACHE_FILE
        self.runner_state_file = f"{self.cache_file}.runner.json"
        self.config: Dict[str, Any] = {}
        self.cache: Dict[str, Any] = {"sent_events": {}}

    def load_cache(self) -> Dict[str, Any]:
        """Загружает кэш отправленных событий."""
        data = load_json_cache(self.cache_file)
        self.cache = data if data else {"sent_events": {}}
        return self.cache

    async def save_cache_async(self) -> bool:
        """Атомарно сохраняет кэш и сообщает об ошибке вызывающей стороне."""
        try:
            await save_json_cache_async(self.cache_file, self.cache)
            return True
        except Exception as e:
            log_suppressed_exception(e, "modules/gaming/game_schedule/config.py:save_cache_async")
            return False

    def load_runner_state(self) -> Dict[str, Any]:
        """Загружает отдельный курсор минутных окон; dedup-состояние сюда не входит."""
        data = load_json_cache(self.runner_state_file)
        return data if isinstance(data, dict) else {}

    async def load_runner_state_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self.load_runner_state)

    async def save_runner_state_async(self, next_minute: str) -> bool:
        """Атомарно сохраняет только курсор планировщика."""
        try:
            await save_json_cache_async(self.runner_state_file, {"next_minute": next_minute})
            return True
        except Exception as e:
            log_suppressed_exception(e, "modules/gaming/game_schedule/config.py:save_runner_state_async")
            return False

    def load_module_config(self) -> Dict[str, Any]:
        """Загружает конфигурацию модуля и индивидуальные правила расписания из папки JSON файлов."""
        default_config = {
            "auto_publish": True,
            "webhook_url": "",
            "webhook_username": str(BotStrings.SCHEDULE_DEFAULT_USERNAME),
            "webhook_avatar_url": "assets/images/bot-image/thedivision2-icon.png",
            "author_name": str(BotStrings.SCHEDULE_DEFAULT_AUTHOR),
            "author_icon_url": "assets/images/bot-image/Div2Maskot1.jpg",
            "thumbnail_url": "assets/images/bot-image/thedivision2-icon.png",
            "image_url": "",
            "footer_text": str(BotStrings.SCHEDULE_DEFAULT_FOOTER),
            "footer_icon_url": "assets/images/bot-image/thedivision2-icon.png",
            "channel_id": None,
            "ping_role_id": None,
            "content_template": "{role_ping}",
            "color": "244, 102, 27",
            "schedule": DEFAULT_SCHEDULE_RULES,
            "legendary_missions_rotation": DEFAULT_LEGENDARY_ROTATION,
            "legendary_start_index": 0,
            "legendary_reference_date": DEFAULT_REFERENCE_DATE
        }

        # 1. Загрузка глобального файла настроек
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("schedule config must be a JSON object")
                for k, v in default_config.items():
                    if k not in data:
                        data[k] = v
                self.config = data
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_D4ED.format(self_config_file=self.config_file, e=e), emoji=LogEmojis.ERROR))
                self.config = default_config
        else:
            self.config = default_config

        # 2. Загрузка индивидуальных правил из папки (каждое правило - отдельный JSON)
        os.makedirs(self.config_folder, exist_ok=True)
        rules: List[Dict[str, Any]] = []
        rule_files = sorted(glob.glob(os.path.join(self.config_folder, "*.json")))

        for fpath in rule_files:
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    rule_data = json.load(f)
                    if isinstance(rule_data, dict):
                        if "id" not in rule_data:
                            rule_data["id"] = os.path.splitext(os.path.basename(fpath))[0]
                        rule_data["_file_path"] = fpath
                        if "ping_role_id" not in rule_data:
                            rule_data["ping_role_id"] = None
                        if "enabled" not in rule_data:
                            rule_data["enabled"] = True
                        rules.append(rule_data)
                    elif isinstance(rule_data, list):
                        for sub_item in rule_data:
                            if isinstance(sub_item, dict) and "id" in sub_item:
                                sub_item["_file_path"] = fpath
                                rules.append(sub_item)
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_EE25.format(v0=os.path.basename(fpath), e=e), emoji=LogEmojis.ERROR))

        if rules:
            self.config["schedule"] = rules
        else:
            existing_schedule = self.config.get("schedule", []) or default_config["schedule"]
            for item in existing_schedule:
                if isinstance(item, dict) and "id" in item:
                    item["_file_path"] = self._rule_path(item)
                    rules.append(item)
            self.config["schedule"] = rules

        return self.config

    def _rule_path(self, item: Dict[str, Any]) -> str:
        event_id = str(item.get("id") or "").strip()
        if not event_id:
            raise ValueError("schedule event id is required")

        folder = os.path.abspath(self.config_folder)
        existing_path = item.get("_file_path")
        if existing_path:
            path = os.path.abspath(os.fspath(existing_path))
            if os.path.commonpath((folder, path)) != folder or not path.lower().endswith(".json"):
                raise ValueError("schedule rule path is outside the rules folder")
            return path

        windows_reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
        if (
            re.fullmatch(r"[A-Za-z0-9_-]{1,100}", event_id)
            and event_id.upper() not in windows_reserved
        ):
            filename = f"{event_id}.json"
        else:
            digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
            filename = f"event-{digest}.json"
        return os.path.join(folder, filename)

    def _monolith_payload(self) -> Dict[str, Any]:
        payload = {k: v for k, v in self.config.items() if k != "schedule"}
        if not str(payload.get("webhook_url") or "").strip():
            payload.pop("webhook_url", None)
        return payload

    def save_module_config(self) -> bool:
        """Сохраняет настройки и правила, откатывая файлы при любой ошибке записи."""
        try:
            payload = self._monolith_payload()
            schedule = self.config.get("schedule", [])
            if not isinstance(schedule, list):
                raise ValueError("schedule must be a list")

            writes: List[Tuple[str, Dict[str, Any]]] = [(self.config_file, payload)]
            for item in schedule:
                if not isinstance(item, dict):
                    raise ValueError("schedule rule must be an object")
                path = self._rule_path(item)
                item["_file_path"] = path
                save_copy = {key: value for key, value in item.items() if not key.startswith("_")}
                writes.append((path, save_copy))

            save_json_files_transaction(writes)
            return True
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_GAMESCHEDULE_7282.format(self_config_file=self.config_file, e=e), emoji=LogEmojis.ERROR))
            return False

    # --- Асинхронные обёртки: весь file I/O уходит в executor ---
    async def load_module_config_async(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self.load_module_config)

    async def save_module_config_async(self) -> bool:
        return await asyncio.to_thread(self.save_module_config)

    async def _save_global_config_async(self) -> bool:
        """Атомарно сохраняет общий конфиг, не перезаписывая индивидуальные правила."""
        try:
            payload = self._monolith_payload()
            await save_json_cache_async(self.config_file, payload)
            return True
        except Exception as e:
            log_suppressed_exception(e, "modules/gaming/game_schedule/config.py:_save_global_config_async")
            return False

    def get_schedule_item(self, event_id: str) -> Optional[Dict[str, Any]]:
        """Поиск события расписания по ID или алиасу."""
        if not event_id:
            return None
        clean_id = str(event_id).lower().strip()
        target_id = ALIAS_MAP.get(clean_id, clean_id)
        for item in self.config.get("schedule", []):
            if item.get("id", "").lower() == target_id:
                return item
        return None

    async def prune_dead_ids_async(self, bot: Any, *, save: bool = True) -> Dict[str, int]:
        """Удаляет «мёртвые» Discord-ID из конфига game_schedule и пересохраняет JSON.

        Conservative (modules_utils.discord.dead_id_cleaner): ID удаляется только
        при однозначном discord.NotFound / невалидном числе; нет доступа / ошибка
        сети / нет клиента -> ID сохраняем. Темы/посты форума проверяются так же.

        Что чистится:
          глобально: channel_id, thread_id;
          per-rule (data/json/game_schedule/*.json + глобальные правила): channel_id, thread_id;
          роли: ping_role_id (глобально и per-rule).

        Возвращает счётчики удалённых ID.
        """
        from modules_utils.discord.dead_id_cleaner import (
            _client_from_bot,
            prune_dead_channel_ids,
            prune_dead_role_ids,
        )

        removed = {"channel_id": 0, "thread_id": 0, "ping_role_id": 0}
        client = _client_from_bot(bot)
        if client is None:
            return removed

        def _is_id(v: Any) -> bool:
            return v is not None and v is not False and str(v).strip() != ""

        async def _clean_channel_field(container: Dict[str, Any], key: str, bucket: str) -> None:
            if key not in container or not _is_id(container.get(key)):
                return
            raw = container.get(key)
            alive = await prune_dead_channel_ids(client, [raw])
            # alive содержит int; сырое значение могло быть строкой -> сравниваем по резолвингу
            if not alive:
                removed[bucket] += 1
                container.pop(key, None)

        async def _clean_role_field(container: Dict[str, Any], key: str, bucket: str) -> None:
            if key not in container or not _is_id(container.get(key)):
                return
            raw = container.get(key)
            alive = await prune_dead_role_ids(client, [raw])
            if not alive:
                removed[bucket] += 1
                container.pop(key, None)

        schedule = self.config.get("schedule", [])
        if not isinstance(schedule, list):
            schedule = []

        # глобальный конфиг
        await _clean_channel_field(self.config, "channel_id", "channel_id")
        await _clean_channel_field(self.config, "thread_id", "thread_id")
        await _clean_role_field(self.config, "ping_role_id", "ping_role_id")

        # per-rule
        for item in schedule:
            if not isinstance(item, dict):
                continue
            await _clean_channel_field(item, "channel_id", "channel_id")
            await _clean_channel_field(item, "thread_id", "thread_id")
            await _clean_role_field(item, "ping_role_id", "ping_role_id")

        changed = any(removed.values())
        if save and changed:
            # `_save_global_config_async` сохраняет только глобальный конфиг БЕЗ schedule;
            # `save_module_config_async` пересохраняет глобальный + каждый rule-файл.
            await self.save_module_config_async()

        return removed

    def get_target_channel_id(self) -> Optional[int]:
        ch_id = self.config.get("channel_id")
        if ch_id:
            try:
                return int(ch_id)
            except (TypeError, ValueError):
                return None
        return None

    def get_webhook_url(self) -> Optional[str]:
        url = self.config.get("webhook_url")
        return url.strip() if url and url.strip() else None

    async def ensure_webhook(self, bot: Any, recreate: bool = False) -> Optional[str]:
        """Автоматически создает или получает вебхук в целевом канале Discord."""
        channel_id = self.get_target_channel_id()
        if not channel_id or not bot or not bot.is_ready():
            return self.get_webhook_url()
        previous_url = self.config.get("webhook_url")
        try:
            from modules_utils.discord.webhook_manager import WebhookManager
            self.config["channel_id"] = channel_id
            wh_url = await WebhookManager.ensure_config_webhook(
                bot=bot,
                config=self.config,
                file_path=None,
                recreate=recreate
            )
            if wh_url:
                self.config["webhook_url"] = wh_url
                if not await self._save_global_config_async():
                    self.config["webhook_url"] = previous_url
                    return previous_url
            return wh_url
        except Exception as e:
            self.config["webhook_url"] = previous_url
            safe_create_task(send_to_any_log("error", BotStrings.LOG_GAME_SCHEDULE_GAME_SCHEDULE.format(e=e), emoji=LogEmojis.ERROR))
            return previous_url

    def validate_asset_reference(self, path_or_url: str) -> bool:
        return is_valid_asset_reference(path_or_url, self.config_file, self.config_folder)

    def resolve_file(self, path_or_url: str) -> Optional[str]:
        return resolve_local_media_file(path_or_url, self.config_file, self.config_folder)
