# modules/discord_features/moderation/protection/config.py
from __future__ import annotations
import asyncio
import json
import os
from typing import Any, Set, List, Dict, Optional

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.cache_utils import save_json_cache_async, load_json_cache, save_json_cache
from modules_utils.core.async_utils import safe_create_task
from settings.config import Config
from settings.data_files import Files

_EMBED_VISUAL_KEYS = (
    "author_name",
    "author_icon_url",
    "thumbnail_url",
    "image_url",
    "footer_text",
    "footer_icon_url",
)

def _default_protection_visual() -> Dict[str, str]:
    return {
        "author_name": str(BotStrings.PROTECTION_DEFAULT_AUTHOR),
        "author_icon_url": "assets/images/bot-image/botava.jpg",
        "thumbnail_url": "assets/images/bot-image/botava.jpg",
        "image_url": "",
        "footer_text": str(BotStrings.PROTECTION_DEFAULT_FOOTER),
        "footer_icon_url": "assets/images/bot-image/botava.jpg",
    }


def _load_id_set(value: Any) -> Set[int]:
    if not isinstance(value, list):
        return set()
    result: Set[int] = set()
    for raw_id in value:
        if isinstance(raw_id, bool):
            continue
        if isinstance(raw_id, float):
            if not raw_id.is_integer():
                continue
            raw_id = int(raw_id)
        if not isinstance(raw_id, (int, str)):
            continue
        try:
            channel_id = int(raw_id.strip()) if isinstance(raw_id, str) else raw_id
        except (TypeError, ValueError):
            continue
        if channel_id > 0:
            result.add(channel_id)
    return result


def _merge_visual_keys(path: str, payload: dict) -> dict:
    """Сохраняет author/thumbnail/footer при перезаписи JSON списков защиты."""
    existing = load_json_cache(path) if os.path.exists(path) else {}
    if not isinstance(existing, dict):
        existing = {}
    merged = dict(payload)
    for key in _EMBED_VISUAL_KEYS:
        if key not in merged and key in existing:
            merged[key] = existing[key]
    return merged


class ProtectionConfigManager:
    """Управляет загрузкой, сохранением и состоянием списков каналов защиты."""

    def __init__(
        self,
        list_path: Optional[str] = None,
        unprotected_list_path: Optional[str] = None,
        voice_list_path: Optional[str] = None,
        blocked_channels_path: Optional[str] = None
    ):
        self.enabled: bool = Config.ENABLE_DISCORD_CHANNEL_PROTECTION
        self.disable_chat_in_voice: bool = getattr(Config, 'DISABLE_CHAT_IN_VOICE', True)
        self.block_sending_instead_of_delete: bool = getattr(Config, 'BLOCK_SENDING_INSTEAD_OF_DELETE', False)
        self.protect_everyone_here_mentions: bool = getattr(Config, 'PROTECT_EVERYONE_HERE_MENTIONS', True)
        # Флаг очистки «мёртвых» ID из JSON-списков защиты (env PROTECTION_PRUNE_DEAD_IDS)
        self.prune_dead_ids: bool = getattr(Config, 'PROTECTION_PRUNE_DEAD_IDS', True)
        self.everyone_here_bypass_role_ids: List[int] = []

        self.list_path: str = list_path or Files.CHANNEL_PROTECTION_LIST_PATH
        self.unprotected_list_path: str = unprotected_list_path or Files.UNPROTECTED_CHANNELS_LIST_PATH
        self.voice_list_path: str = voice_list_path or Files.VOICE_CHANNEL_LIST_PATH
        self.blocked_channels_path: str = blocked_channels_path or os.path.join(os.path.dirname(self.list_path), "permission_blocked_channels.json")

        self.protected_channels: Set[int] = set()
        self.auto_protected_channels: Set[int] = set()
        self.unprotected_channels: Set[int] = set()
        self.voice_channels: Set[int] = set()
        self.currently_blocked_channels: Set[int] = set()
        # Исходный tri-state перезаписываемого права: None/False/True.
        # Хранится вместе с currently_blocked_channels и переживает restart.
        self.permission_overwrite_snapshots: Dict[int, Dict[str, Optional[bool]]] = {}

    def load_all(self, verbose: bool = True):
        """Создает и загружает все списки каналов."""
        self._ensure_protection_list()
        self._ensure_unprotected_list()
        self._ensure_voice_list()
        self.load_protected_channels(verbose=verbose)
        self.load_unprotected_channels(verbose=verbose)
        self.load_voice_channels(verbose=verbose)
        self.load_currently_blocked_channels(verbose=verbose)

    def _ensure_protection_list(self):
        """Создает файл со списком защищенных каналов если его нет."""
        if not os.path.exists(self.list_path):
            try:
                os.makedirs(os.path.dirname(self.list_path), exist_ok=True)
                example_data = {
                    "description": str(BotStrings.PROT_LIST_DESCRIPTION),
                    "protected_channels": [],
                    **_default_protection_visual(),
                }
                save_json_cache(self.list_path, example_data)
                safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_B3DF.format(self_list_path=self.list_path), emoji=LogEmojis.SUCCESS))
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_24C2.format(e=e), emoji=LogEmojis.ERROR))

    def _ensure_unprotected_list(self):
        """Создает отдельный файл со списком каналов-исключений (unprotected_channels) если его нет."""
        if not os.path.exists(self.unprotected_list_path):
            try:
                os.makedirs(os.path.dirname(self.unprotected_list_path), exist_ok=True)
                example_data = {
                    "description": str(BotStrings.PROT_UNPROTECTED_DESCRIPTION),
                    "unprotected_channels": [],
                    "everyone_here_bypass_role_ids": [],
                }
                save_json_cache(self.unprotected_list_path, example_data)
                safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_CBB6.format(self_unprotected_list_path=self.unprotected_list_path), emoji=LogEmojis.SUCCESS))
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_33FE.format(e=e), emoji=LogEmojis.ERROR))

    def _ensure_voice_list(self):
        """Создает файл со списком голосовых каналов если его нет."""
        if not os.path.exists(self.voice_list_path):
            try:
                os.makedirs(os.path.dirname(self.voice_list_path), exist_ok=True)
                save_json_cache(self.voice_list_path, _merge_visual_keys(self.voice_list_path, {"voice_channels": []}))
                safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_900E.format(self_voice_list_path=self.voice_list_path), emoji=LogEmojis.SUCCESS))
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_F6DA.format(e=e), emoji=LogEmojis.ERROR))

    def load_protected_channels(self, verbose: bool = True):
        """Загружает список защищенных каналов из JSON файла."""
        try:
            if os.path.exists(self.list_path):
                data = load_json_cache(self.list_path)
                self.protected_channels = _load_id_set(data.get('protected_channels', []))
                if verbose:
                    safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_219A.format(v0=len(self.protected_channels)), emoji=LogEmojis.SUCCESS))
            else:
                self.protected_channels = set()
                if verbose:
                    safe_create_task(send_to_any_log("warning", BotStrings.LOG_PROTECTION_MSG_9110, emoji=LogEmojis.WARNING))
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_BAE7.format(e=e), emoji=LogEmojis.ERROR))
            self.protected_channels = set()

    def load_unprotected_channels(self, verbose: bool = True):
        """Загружает исключения и bypass-роли из JSON."""
        try:
            data = load_json_cache(self.unprotected_list_path) if os.path.exists(self.unprotected_list_path) else {}
            if not isinstance(data, dict):
                data = {}
            self.unprotected_channels = _load_id_set(data.get("unprotected_channels", []))
            self.everyone_here_bypass_role_ids = sorted(
                _load_id_set(data.get("everyone_here_bypass_role_ids", []))
            )
            if verbose:
                safe_create_task(send_to_any_log(
                    "success",
                    BotStrings.LOG_PROTECTION_MSG_517D.format(v0=len(self.unprotected_channels)),
                    emoji=LogEmojis.SUCCESS
                ))
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_146D.format(e=e), emoji=LogEmojis.ERROR))
            self.unprotected_channels = set()
            self.everyone_here_bypass_role_ids = []

    def load_voice_channels(self, verbose: bool = True):
        """Загружает список голосовых каналов из JSON файла."""
        try:
            if os.path.exists(self.voice_list_path):
                data = load_json_cache(self.voice_list_path)
                self.voice_channels = _load_id_set(data.get('voice_channels', []))
                if verbose:
                    safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_957D.format(v0=len(self.voice_channels)), emoji=LogEmojis.SUCCESS))
            else:
                self.voice_channels = set()
                if verbose:
                    safe_create_task(send_to_any_log("warning", BotStrings.LOG_PROTECTION_MSG_1044, emoji=LogEmojis.WARNING))
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_FB86.format(e=e), emoji=LogEmojis.ERROR))
            self.voice_channels = set()

    def load_currently_blocked_channels(self, verbose: bool = True):
        """Загружает каналы с изменёнными правами и исходные значения overwrite."""
        try:
            if os.path.exists(self.blocked_channels_path):
                data = load_json_cache(self.blocked_channels_path)
                self.currently_blocked_channels = _load_id_set(data.get('blocked_channels', []))

                snapshots: Dict[int, Dict[str, Optional[bool]]] = {}
                raw_snapshots = data.get("permission_overwrite_snapshots", {})
                if isinstance(raw_snapshots, dict):
                    for raw_channel_id, raw_permissions in raw_snapshots.items():
                        try:
                            channel_id = int(raw_channel_id)
                        except (TypeError, ValueError):
                            continue
                        if channel_id not in self.currently_blocked_channels or not isinstance(raw_permissions, dict):
                            continue
                        for permission_name in ("send_messages", "send_messages_in_threads"):
                            if permission_name not in raw_permissions:
                                continue
                            value = raw_permissions[permission_name]
                            if value is None or isinstance(value, bool):
                                snapshots.setdefault(channel_id, {})[permission_name] = value
                self.permission_overwrite_snapshots = snapshots

                if verbose:
                    safe_create_task(send_to_any_log("success", BotStrings.LOG_PROTECTION_MSG_78CE.format(v0=len(self.currently_blocked_channels)), emoji=LogEmojis.SUCCESS))
            else:
                self.currently_blocked_channels = set()
                self.permission_overwrite_snapshots = {}
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_8482.format(e=e), emoji=LogEmojis.ERROR))
            self.currently_blocked_channels = set()
            self.permission_overwrite_snapshots = {}

    def save_currently_blocked_channels(self):
        """Сохраняет каналы с изменёнными правами и их исходные tri-state значения."""
        try:
            os.makedirs(os.path.dirname(self.blocked_channels_path), exist_ok=True)
            snapshots = {
                str(channel_id): permissions
                for channel_id, permissions in self.permission_overwrite_snapshots.items()
                if channel_id in self.currently_blocked_channels and permissions
            }
            save_json_cache(
                self.blocked_channels_path,
                _merge_visual_keys(self.blocked_channels_path, {
                    "blocked_channels": list(self.currently_blocked_channels),
                    "permission_overwrite_snapshots": snapshots,
                }),
            )
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_BA38.format(e=e), emoji=LogEmojis.ERROR))

    def save_voice_channels(self):
        """Сохраняет список голосовых каналов."""
        async def _do_save():
            try:
                await save_json_cache_async(
                    self.voice_list_path,
                    _merge_visual_keys(self.voice_list_path, {"voice_channels": list(self.voice_channels)}),
                )
                await send_to_any_log("success",
                    BotStrings.LOG_PROTECTION_MSG_ECAD.format(self_voice_list_path=self.voice_list_path),
                    emoji=LogEmojis.SUCCESS)
            except Exception as e:
                await send_to_any_log("error",
                    BotStrings.LOG_PROTECTION_MSG_E3B9.format(e=e),
                    emoji=LogEmojis.ERROR)
        safe_create_task(_do_save())

    async def load_protected_channels_async(self, verbose: bool = True):
        await asyncio.to_thread(self.load_protected_channels, verbose)

    async def load_unprotected_channels_async(self, verbose: bool = True):
        await asyncio.to_thread(self.load_unprotected_channels, verbose)

    async def load_voice_channels_async(self, verbose: bool = True):
        await asyncio.to_thread(self.load_voice_channels, verbose)

    async def prune_dead_channels_async(self, bot: Any) -> Dict[str, int]:
        """Удаляет «мёртвые» ID каналов из списков защиты и пересохраняет JSON.

        Conservative: канал удаляется только при однозначном discord.NotFound
        (или невалидном ID). Нет доступа/ошибка сети/нет клиента — ID сохраняем.
        Темы/посты внутри форумов проверяются так же (resolve по ID).
        """
        from modules_utils.discord.dead_id_cleaner import (
            _client_from_bot,
            prune_dead_channel_ids,
        )

        removed: Dict[str, int] = {
            "protected_channels": 0,
            "unprotected_channels": 0,
            "voice_channels": 0,
            "auto_protected_channels": 0,
        }
        # Выключено через env PROTECTION_PRUNE_DEAD_IDS=false -> ничего не трогаем и не пересохраняем
        if not self.prune_dead_ids:
            return removed

        client = _client_from_bot(bot)
        if client is None:
            return removed

        def _file_ids(path: str, key: str) -> Set[int]:
            data = load_json_cache(path) if os.path.exists(path) else {}
            if not isinstance(data, dict):
                return set()
            return _load_id_set(data.get(key, []))

        def _file_raw(path: str, key: str):
            data = load_json_cache(path) if os.path.exists(path) else {}
            if not isinstance(data, dict):
                return None
            return data.get(key, [])

        def _raw_json(path: str, key: str, current: Set[int]) -> bool:
            """True, если сырое содержимое файла отличается от нормализованного sorted(alive)."""
            return json.dumps(_file_raw(path, key), sort_keys=True, default=str) != json.dumps(sorted(current))

        # protected_channels.json -> protected_channels (память ∪ файл)
        before = set(self.protected_channels) | _file_ids(self.list_path, "protected_channels")
        if before or _file_raw(self.list_path, "protected_channels"):
            alive = await prune_dead_channel_ids(client, before)
            dirty = alive != before or _raw_json(self.list_path, "protected_channels", alive)
            if dirty:
                removed["protected_channels"] += len(before - alive)
                self.protected_channels = alive
                await self._save_id_list(self.list_path, key="protected_channels", ids=sorted(alive))

        # unprotected_channels.json -> unprotected_channels (память ∪ файл)
        before = set(self.unprotected_channels) | _file_ids(self.unprotected_list_path, "unprotected_channels")
        if before or _file_raw(self.unprotected_list_path, "unprotected_channels"):
            alive = await prune_dead_channel_ids(client, before)
            dirty = alive != before or _raw_json(self.unprotected_list_path, "unprotected_channels", alive)
            if dirty:
                removed["unprotected_channels"] += len(before - alive)
                self.unprotected_channels = alive
                await self._save_id_list(self.unprotected_list_path, key="unprotected_channels", ids=sorted(alive))

        # auto_protected_channels (in-memory, НЕ сохраняется в JSON)
        before = set(self.auto_protected_channels)
        if before:
            alive = await prune_dead_channel_ids(client, before)
            if alive != before:
                removed["auto_protected_channels"] = len(before - alive)
                self.auto_protected_channels = alive

        # protected_channels_voice.json -> voice_channels (память ∪ файл)
        before = set(self.voice_channels) | _file_ids(self.voice_list_path, "voice_channels")
        if before or _file_raw(self.voice_list_path, "voice_channels"):
            alive = await prune_dead_channel_ids(client, before)
            dirty = alive != before or _raw_json(self.voice_list_path, "voice_channels", alive)
            if dirty:
                removed["voice_channels"] += len(before - alive)
                self.voice_channels = alive
                await self._save_id_list(self.voice_list_path, key="voice_channels", ids=sorted(alive))

        return removed

    async def prune_dead_roles_async(self, bot: Any) -> int:
        """Удаляет удалённые роли из everyone_here_bypass_role_ids."""
        from modules_utils.discord.dead_id_cleaner import _client_from_bot, prune_dead_role_ids

        if not self.prune_dead_ids:
            return 0

        client = _client_from_bot(bot)
        if client is None:
            return 0

        memory_ids = _load_id_set(list(self.everyone_here_bypass_role_ids))
        file_ids: Set[int] = set()
        if os.path.exists(self.unprotected_list_path):
            data = load_json_cache(self.unprotected_list_path)
            if isinstance(data, dict):
                file_ids = _load_id_set(data.get("everyone_here_bypass_role_ids", []))
        before = memory_ids | file_ids
        if not before:
            return 0

        alive = await prune_dead_role_ids(client, before)
        removed = len(before - alive)
        raw_now: Any = None
        if os.path.exists(self.unprotected_list_path):
            data = load_json_cache(self.unprotected_list_path)
            if isinstance(data, dict):
                raw_now = data.get("everyone_here_bypass_role_ids", [])
        raw_dirty = json.dumps(raw_now, sort_keys=True, default=str) != json.dumps(sorted(alive))
        if removed or raw_dirty:
            self.everyone_here_bypass_role_ids = sorted(alive)
            await self._save_id_list(
                self.unprotected_list_path,
                key="everyone_here_bypass_role_ids",
                ids=self.everyone_here_bypass_role_ids,
            )
        # removed = удалённые мёртвые; raw_dirty = была переписана мусорная/невалидная запись
        return removed + (1 if (raw_dirty and not removed) else 0)

    async def _save_id_list(self, path: str, *, key: str, ids: List[int]) -> None:
        """Атомарно пересохраняет один id-список, сохраняя остальные ключи файла."""
        existing = load_json_cache(path) if os.path.exists(path) else {}
        if not isinstance(existing, dict):
            existing = {}
        payload = dict(existing)  # сохраняем остальные ключи файла (description, visual, соседи), не трогаем соседей
        payload[key] = ids
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            await save_json_cache_async(path, _merge_visual_keys(path, payload))
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_PROTECTION_MSG_BA38.format(e=e), emoji=LogEmojis.ERROR))

    def reload_flags_from_config(self):
        """Перезагружает флаги из глобального Config."""
        self.block_sending_instead_of_delete = getattr(Config, 'BLOCK_SENDING_INSTEAD_OF_DELETE', False)
        self.protect_everyone_here_mentions = getattr(Config, 'PROTECT_EVERYONE_HERE_MENTIONS', True)
        self.prune_dead_ids = getattr(Config, 'PROTECTION_PRUNE_DEAD_IDS', True)
        self.enabled = getattr(Config, 'ENABLE_DISCORD_CHANNEL_PROTECTION', True)
        self.disable_chat_in_voice = getattr(Config, 'DISABLE_CHAT_IN_VOICE', True)

    async def is_channel_protected(self, channel_id: int) -> bool:
        """
        Проверяет, защищен ли канал (явно или автоматически).
        ПРИОРИТЕТ: если канал есть в списке unprotected_channels (не защищать),
        то защита на нем ПОЛНОСТЬЮ ОТКЛЮЧЕНА, даже если он указан в защищенных или используется ботом.
        """
        if channel_id in self.unprotected_channels:
            return False
        return channel_id in self.protected_channels or channel_id in self.auto_protected_channels

    async def is_voice_channel(self, channel_id: int) -> bool:
        """Проверяет, является ли канал голосовым."""
        return channel_id in self.voice_channels

    async def get_protected_channels(self) -> List[int]:
        """Возвращает список фактически активных защищенных каналов (за вычетом каналов-исключений)."""
        return list((self.protected_channels | self.auto_protected_channels) - self.unprotected_channels)
