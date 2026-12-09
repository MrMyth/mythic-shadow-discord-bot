# modules/discord_features/management/channel_notify/config.py
from __future__ import annotations
import asyncio
import glob
import hashlib
import json
import os
import re
import shutil
from typing import Optional, List, Dict, Any, Union, Tuple

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.cache_utils import (
    _atomic_write,
    load_json_cache,
    save_json_files_transaction,
)
from modules_utils.core.async_utils import safe_create_task

_WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"COM{i}" for i in range(1, 10)
} | {
    f"LPT{i}" for i in range(1, 10)
}


def _safe_nonneg_int(raw, default: int = 0) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    if val < 0:
        return default
    return val


def _safe_nonneg_float(raw, default: float = 0.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if val < 0:
        return default
    return val


class ChannelNotifyConfigManager:
    """
    Менеджер конфигурации цепочек уведомлений.
    Папка channel_notify/*.json — цепочки; монолит — enabled/visual/discord_log.
    """

    def __init__(
        self,
        config_file: Optional[str] = None,
        config_folder: Optional[str] = None
    ):
        self.config_file = config_file or Files.CHANNEL_NOTIFY_CONFIG_FILE
        self.config_folder = config_folder or getattr(
            Files, "CHANNEL_NOTIFY_FOLDER", os.path.join(Files.JSON_FOLDER, "channel_notify")
        )
        self.module_config: Dict[str, Any] = {}
        self.chains: List[Dict[str, Any]] = []
        self._channel_chains: Dict[int, List[Dict[str, Any]]] = {}
        self.load_config()

    @staticmethod
    def extract_chains_from_obj(data: Any) -> List[Dict[str, Any]]:
        """Извлекает список цепочек из словаря или списка."""
        if isinstance(data, list):
            return [c for c in data if isinstance(c, dict)]
        elif isinstance(data, dict):
            if "chains" in data and isinstance(data["chains"], list):
                return [c for c in data["chains"] if isinstance(c, dict)]
            elif "channel_ids" in data or "id" in data or "message" in data:
                return [data]
        return []

    SETTINGS_KEYS = (
        "enabled", "discord_log",
        "author_name", "author_icon_url", "thumbnail_url",
        "image_url", "footer_text", "footer_icon_url",
    )

    @staticmethod
    def _safe_chain_filename(chain_id: Any) -> str:
        raw = str(chain_id)
        if (
            re.fullmatch(r"[A-Za-z0-9_-]{1,100}", raw)
            and raw.upper() not in _WINDOWS_RESERVED_NAMES
        ):
            return f"{raw}.json"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return f"chain_{digest}.json"

    def _chain_path(self, chain: Dict[str, Any]) -> str:
        chain_id = chain.get("id")
        if not chain_id:
            raise ValueError("channel notification chain id is required")
        folder = os.path.abspath(self.config_folder)
        existing_path = chain.get("_file_path")
        if existing_path:
            path = os.path.abspath(os.fspath(existing_path))
            if os.path.commonpath((folder, path)) != folder or not path.lower().endswith(".json"):
                raise ValueError("channel notification chain path is outside the rules folder")
            return path
        return os.path.join(folder, self._safe_chain_filename(chain_id))

    def _trash_dir(self) -> str:
        return os.path.join(Files.PROJECT_ROOT, "trash", "channel_notify")

    def _archive_to_trash(self, src_path: str) -> Optional[str]:
        if not src_path or not os.path.isfile(src_path):
            return None
        trash_dir = self._trash_dir()
        os.makedirs(trash_dir, exist_ok=True)
        dest = os.path.join(trash_dir, os.path.basename(src_path))
        if os.path.exists(dest):
            stem, ext = os.path.splitext(os.path.basename(src_path))
            n = 1
            while os.path.exists(dest):
                dest = os.path.join(trash_dir, f"{stem}.{n}{ext}")
                n += 1
        shutil.move(src_path, dest)
        return dest

    def load_config(self):
        """Папка channel_notify/*.json — одно правило на файл. Монолит — enabled/visual/discord_log."""
        chains: List[Dict[str, Any]] = []
        os.makedirs(self.config_folder, exist_ok=True)

        for fpath in sorted(glob.glob(os.path.join(self.config_folder, "*.json"))):
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                safe_create_task(send_to_any_log(
                    "error",
                    BotStrings.LOG_CHANNEL_NOTIFY_CHANNEL_NOTIFY_ERROR_LOADING_CHAIN.format(v0=os.path.basename(fpath), e=e),
                    emoji=LogEmojis.ERROR
                ))
                continue

            extracted = self.extract_chains_from_obj(data)
            if not extracted:
                continue
            chain = extracted[0]
            if "id" not in chain:
                chain["id"] = os.path.splitext(os.path.basename(fpath))[0]
            chain["_file_path"] = fpath
            chains.append(chain)

        existing = load_json_cache(self.config_file)
        settings: Dict[str, Any] = {}
        if isinstance(existing, dict):
            settings = {k: existing[k] for k in self.SETTINGS_KEYS if k in existing}

        self.module_config = {
            "enabled": settings.get("enabled", True),
            "discord_log": settings.get("discord_log", True),
            "chains": chains,
        }
        for k, v in settings.items():
            if k != "enabled":
                self.module_config[k] = v

        self.rebuild_lookup_map()

    def rebuild_lookup_map(self):
        """Перестраивает быстрый индекс channel_id -> [chain, ...] для мгновенной маршрутизации."""
        raw_chains = self.module_config.get("chains", [])
        normalized_chains: List[Dict[str, Any]] = []
        channel_map: Dict[int, List[Dict[str, Any]]] = {}

        for idx, chain in enumerate(raw_chains):
            if not isinstance(chain, dict):
                continue

            chain_id = str(chain.get("id") or f"chain_{idx + 1}")
            chain_name = str(chain.get("name") or BotStrings.CN_CHAIN_DEFAULT_NAME.format(idx=idx + 1))
            enabled = bool(chain.get("enabled", True))

            raw_channel_ids = chain.get("channel_ids", [])
            if not isinstance(raw_channel_ids, list):
                raw_channel_ids = []

            parsed_channel_ids: List[int] = []
            for ch in raw_channel_ids:
                try:
                    cid = int(str(ch).strip().replace("<#", "").replace(">", ""))
                    if cid > 0 and cid not in parsed_channel_ids:
                        parsed_channel_ids.append(cid)
                except (ValueError, TypeError):
                    continue

            raw_role_ids = chain.get("role_ids", [])
            if not isinstance(raw_role_ids, list):
                raw_role_ids = []

            parsed_role_ids: List[Union[int, str]] = []
            for r in raw_role_ids:
                r_str = str(r).strip()
                if not r_str:
                    continue
                clean_r = r_str.replace("<@&", "").replace(">", "").replace("@", "").strip()
                if clean_r.isdigit():
                    rid = int(clean_r)
                    if rid > 0 and rid not in parsed_role_ids:
                        parsed_role_ids.append(rid)
                elif r_str.lower() in ("everyone", "@everyone", "here", "@here"):
                    parsed_role_ids.append(f"@{r_str.lower().lstrip('@')}")

            message_text = chain.get("message", "")

            norm_chain = {
                "id": chain_id,
                "name": chain_name,
                "channel_ids": parsed_channel_ids,
                "role_ids": parsed_role_ids,
                "message": str(message_text),
                "enabled": enabled,
                "trigger_on_bot": bool(chain.get("trigger_on_bot", True)),
                "trigger_on_webhook": bool(chain.get("trigger_on_webhook", True)),
                "trigger_on_news": bool(chain.get("trigger_on_news", True)),
                "trigger_on_user": bool(chain.get("trigger_on_user", False)),
                "reply_to_message": bool(chain.get("reply_to_message", True)),
                "delete_after_seconds": chain.get("delete_after_seconds"),
                "debounce_seconds": _safe_nonneg_float(chain.get("debounce_seconds"), 0.0),
                "cooldown_seconds": _safe_nonneg_int(chain.get("cooldown_seconds"), 0),
                "_file_path": chain.get("_file_path"),
            }
            normalized_chains.append(norm_chain)

            if enabled:
                for cid in parsed_channel_ids:
                    if cid not in channel_map:
                        channel_map[cid] = []
                    channel_map[cid].append(norm_chain)

        self.chains = normalized_chains
        self._channel_chains = channel_map

    def _monolith_payload(self) -> Dict[str, Any]:
        return {k: v for k, v in self.module_config.items() if k != "chains"}

    def save_chain_file(self, chain: Dict[str, Any]):
        """Сохраняет одну цепочку в data/json/channel_notify/{id}.json."""
        chain_id = chain.get("id")
        if not chain_id:
            return
        fpath = self._chain_path(chain)
        persist = {k: v for k, v in chain.items() if not str(k).startswith("_")}
        # channel_ids/role_ids НЕ вырезаем: rebuild_lookup_map поддерживает их
        # при загрузке, а вырезание теряло привязку цепочки к каналам после
        # первого же сохранения.
        _atomic_write(fpath, persist)
        chain["_file_path"] = fpath

    async def load_config_async(self):
        """Загрузка конфигурации без блокировки event loop."""
        return await asyncio.to_thread(self.load_config)

    async def save_chain_file_async(self, chain: Dict[str, Any]) -> None:
        """Асинхронная запись одной цепочки."""
        await asyncio.to_thread(self.save_chain_file, chain)

    async def save_config_async(self):
        """Настройки/visual → монолит; цепочки → папка с общим откатом."""
        self.rebuild_lookup_map()
        writes: List[Tuple[str, Dict[str, Any]]] = [
            (self.config_file, self._monolith_payload())
        ]
        chain_writes: List[Tuple[Dict[str, Any], str, Dict[str, Any]]] = []
        for chain in self.module_config.get("chains", []):
            if not isinstance(chain, dict) or not chain.get("id"):
                continue
            path = self._chain_path(chain)
            persist = {k: v for k, v in chain.items() if not str(k).startswith("_")}
            chain_writes.append((chain, path, persist))
            writes.append((path, persist))

        await asyncio.to_thread(save_json_files_transaction, writes)
        for chain, path, _ in chain_writes:
            chain["_file_path"] = path
