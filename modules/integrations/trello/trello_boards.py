# modules/integrations/trello/trello_boards.py
import asyncio
import glob
import json
import os
from typing import List, Dict, Any, Optional
from constants.strings import BotStrings
from settings.data_files import Files

DEFAULT_BOARDS = [
    {
        "name": str(BotStrings.TRELLO_BOARD_NAME_ENG),
        "shortlink": "F2RU9ia9",
        "channel_id": "",
        "screen_name": "trello_eng_Div2",
        "mention_role_id": "",
        "separate_notification": True,
        "notification_message": str(BotStrings.TRELLO_DEFAULT_NOTIFICATION),
        "debounce_seconds": 10,
        "reply_to_message": False
    },
    {
        "name": str(BotStrings.TRELLO_BOARD_NAME_RU),
        "shortlink": "olF64uYk",
        "channel_id": "",
        "screen_name": "trello_ru_Div2",
        "mention_role_id": "",
        "separate_notification": True,
        "notification_message": str(BotStrings.TRELLO_DEFAULT_NOTIFICATION),
        "debounce_seconds": 10,
        "reply_to_message": False
    }
]

DEFAULT_TRELLO_VISUALS = {
    "webhook_username": "Trello",
    "webhook_avatar_url": "assets/images/bot-image/Ubisoft_small.jpg",
    "author_name": "Trello",
    "author_icon_url": "assets/images/bot-image/Ubisoft_small.jpg",
    "thumbnail_url": "assets/images/bot-image/Ubisoft_small.jpg",
    "image_url": "",
    "footer_text": "Trello",
    "footer_icon_url": "assets/images/bot-image/Ubisoft_small.jpg",
}

_board_webhook_urls: Dict[str, str] = {}


def _trello_folder() -> str:
    return getattr(Files, "TRELLO_FOLDER", os.path.join(Files.JSON_FOLDER, "trello"))


def _board_key(board: Dict[str, Any]) -> str:
    return str(board.get("shortlink") or board.get("screen_name") or board.get("channel_id") or "")


def remember_board_webhook_url(board_config: Dict[str, Any], url: Optional[str]) -> None:
    if not url or not isinstance(url, str):
        return
    clean = url.strip()
    if not clean:
        return
    board_config["webhook_url"] = clean
    key = _board_key(board_config)
    if key:
        _board_webhook_urls[key] = clean


def _load_board_files() -> List[Dict[str, Any]]:
    """Папка data/json/trello/*.json — по одной доске в файле."""
    folder = _trello_folder()
    boards: List[Dict[str, Any]] = []
    if not os.path.exists(folder):
        return boards
    for fpath in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data["_file_path"] = fpath
                    boards.append(data)
        except Exception as e:
            from log_system.logger_helper import send_to_any_log
            from modules_utils.core.async_utils import safe_create_task
            from constants.emojis import LogEmojis
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.LOG_MONITOR_CONFIG_LOAD_ERROR.format(
                    filename=os.path.basename(fpath), platform_name="Trello", error=e
                ),
                emoji=LogEmojis.ERROR,
            ))
    return boards


def load_trello_config() -> Dict[str, Any]:
    """Монолит: visual/poll_interval. Доски — из папки data/json/trello/."""
    config_path = getattr(Files, "TRELLO_CONFIG_FILE", None)
    fallback = {
        **DEFAULT_TRELLO_VISUALS,
        "poll_interval": 1800,
    }
    if not config_path or not os.path.exists(config_path):
        return fallback

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                merged = dict(DEFAULT_TRELLO_VISUALS)
                merged.update(data)
                merged.pop("boards", None)
                return merged
    except Exception as e:
        from log_system.logger_helper import send_to_any_log
        from modules_utils.core.async_utils import safe_create_task
        from constants.emojis import LogEmojis
        safe_create_task(send_to_any_log(
            "error",
            BotStrings.LOG_MONITOR_CONFIG_LOAD_ERROR.format(
                filename=os.path.basename(config_path), platform_name="Trello", error=e
            ),
            emoji=LogEmojis.ERROR,
        ))

    return fallback


def save_board_config(board_config: Dict[str, Any]) -> None:
    """Сохраняет одну доску в data/json/trello/{key}.json."""
    key = _board_key(board_config)
    if not key:
        return
    persist = {k: v for k, v in board_config.items() if not str(k).startswith("_")}
    persist.pop("webhook", None)
    fpath = board_config.get("_file_path") or os.path.join(_trello_folder(), f"{key}.json")
    board_config["_file_path"] = fpath
    try:
        from modules_utils.core.cache_utils import _atomic_write
        _atomic_write(fpath, persist)
    except Exception as e:
        from modules_utils.core.async_utils import safe_create_task
        from log_system.logger_helper import send_to_any_log
        from constants.emojis import LogEmojis
        safe_create_task(send_to_any_log(
            "error",
            BotStrings.LOG_TRELLO_SAVE_CONFIG_ERROR.format(error=e),
            emoji=LogEmojis.ERROR,
        ))


def persist_board_webhook_meta(board_config: Dict[str, Any]) -> None:
    url = board_config.get("webhook_url")
    if isinstance(url, str) and url.strip():
        remember_board_webhook_url(board_config, url)
    webhook_id = board_config.get("webhook_id")
    if not webhook_id:
        return
    board_config["webhook_id"] = str(webhook_id)
    save_board_config(board_config)


def get_trello_boards() -> List[Dict[str, Any]]:
    """Возвращает настроенные доски из data/json/trello/ или дефолты."""
    boards = _load_board_files()
    if not boards:
        boards = [dict(b) for b in DEFAULT_BOARDS]

    result = []
    for board in boards:
        if not isinstance(board, dict):
            continue
        item = dict(board)
        key = _board_key(item)
        cached = _board_webhook_urls.get(key)
        if cached:
            item["webhook_url"] = cached
        result.append(item)
    return result or [dict(b) for b in DEFAULT_BOARDS]


# --- Асинхронные обёртки для вызовов из async-кода ---
async def load_trello_config_async() -> Dict[str, Any]:
    return await asyncio.to_thread(load_trello_config)


async def get_trello_boards_async() -> List[Dict[str, Any]]:
    return await asyncio.to_thread(get_trello_boards)


async def persist_board_webhook_meta_async(board_config: Dict[str, Any]) -> None:
    await asyncio.to_thread(persist_board_webhook_meta, board_config)


async def ensure_board_webhook(bot, board_config: Dict[str, Any], recreate: bool = False) -> Optional[str]:
    cached = board_config.get("webhook_url") or _board_webhook_urls.get(_board_key(board_config))
    channel_id = board_config.get("channel_id")
    if not channel_id or not bot or not getattr(bot, "is_ready", lambda: False)():
        return cached.strip() if isinstance(cached, str) and cached.strip() else None
    try:
        from modules_utils.discord.webhook_manager import WebhookManager
        root = await load_trello_config_async()
        visual = dict(DEFAULT_TRELLO_VISUALS)
        visual.update(root)
        ensure_cfg = {
            "channel_id": channel_id,
            "webhook_id": board_config.get("webhook_id"),
            "webhook_url": cached,
            "webhook_username": visual.get("webhook_username") or "Trello",
            "webhook_avatar_url": visual.get("webhook_avatar_url"),
            "name": visual.get("webhook_username") or "Trello",
        }
        wh_url = await WebhookManager.ensure_config_webhook(
            bot=bot,
            config=ensure_cfg,
            file_path=None,
            recreate=recreate,
        )
        if wh_url:
            remember_board_webhook_url(board_config, wh_url)
            if ensure_cfg.get("webhook_id"):
                board_config["webhook_id"] = str(ensure_cfg["webhook_id"])
            await persist_board_webhook_meta_async(board_config)
        return wh_url or (cached.strip() if isinstance(cached, str) and cached.strip() else None)
    except Exception as e:
        from log_system.logger_helper import send_to_any_log
        from constants.emojis import LogEmojis
        await send_to_any_log(
            "error",
            BotStrings.LOG_TRELLO_WEBHOOK_ENSURE_ERROR.format(error=e),
            emoji=LogEmojis.ERROR,
        )
        return cached.strip() if isinstance(cached, str) and cached.strip() else None
