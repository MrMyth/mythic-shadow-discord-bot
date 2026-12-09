# modules/integrations/vk_assets/asset_database.py
import asyncio
from typing import Optional

import aiosqlite
from settings.data_files import Files
from settings.config import Config
from modules_utils.core.suppressed_log import log_suppressed_exception

# Общее соединение (было: новое aiosqlite-соединение + поток на каждый вызов —
# а вызовы идут на каждый ассет каждого цикла мониторинга).
_conn: Optional[aiosqlite.Connection] = None
_conn_lock = asyncio.Lock()


async def _get_db() -> aiosqlite.Connection:
    """Возвращает общее соединение, переподключаясь при необходимости."""
    global _conn
    async with _conn_lock:
        if _conn is None:
            _conn = await aiosqlite.connect(Files.VK_ASSETS_DATABASE_FILE)
            await _conn.execute("PRAGMA journal_mode=WAL")
            await _conn.execute("PRAGMA synchronous=NORMAL")
        return _conn


async def init_assets_db():
    """Инициализирует базу данных для отслеживания ассетов ВК (фото, аудио, видео)."""
    db = await _get_db()
    await db.execute('''
        CREATE TABLE IF NOT EXISTS processed_assets (
            asset_id TEXT PRIMARY KEY,
            asset_type TEXT,
            platform_id TEXT,
            processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    await db.execute('CREATE INDEX IF NOT EXISTS idx_platform_id ON processed_assets (platform_id)')
    await db.commit()


async def is_asset_processed(asset_id: str) -> bool:
    """Проверяет, был ли ассет уже обработан."""
    try:
        db = await _get_db()
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules/integrations/vk_assets/asset_database.py:is_asset_processed:get_db")
        return False
    try:
        async with db.execute(
            "SELECT 1 FROM processed_assets WHERE asset_id = ?",
            (asset_id,)
        ) as cursor:
            return await cursor.fetchone() is not None
    except Exception as _exc:
        # Таблицы может ещё не быть до init_assets_db — считаем необработанным
        log_suppressed_exception(_exc, "modules/integrations/vk_assets/asset_database.py:is_asset_processed:select")
        try:
            await init_assets_db()
        except Exception as _init_exc:
            log_suppressed_exception(_init_exc, "modules/integrations/vk_assets/asset_database.py:is_asset_processed:init_retry")
        return False


async def mark_asset_processed(asset_id: str, asset_type: str, platform_id: str):
    """Помечает ассет как обработанный."""
    db = await _get_db()
    try:
        await db.execute(
            "INSERT OR IGNORE INTO processed_assets (asset_id, asset_type, platform_id) VALUES (?, ?, ?)",
            (asset_id, asset_type, str(platform_id))
        )
        await db.commit()
    except Exception as _exc:
        # Таблицы ещё нет — создаём и повторяем один раз
        log_suppressed_exception(_exc, "modules/integrations/vk_assets/asset_database.py:mark_asset_processed:first_try")
        await init_assets_db()
        await db.execute(
            "INSERT OR IGNORE INTO processed_assets (asset_id, asset_type, platform_id) VALUES (?, ?, ?)",
            (asset_id, asset_type, str(platform_id))
        )
        await db.commit()


async def cleanup_old_assets(days: Optional[int] = None):
    """Удаляет старые записи об ассетах."""
    if days is None:
        days = Config.RETENTION_MODULES_DAYS
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 90
    if days <= 0:
        days = 90
    db = await _get_db()
    try:
        await db.execute(
            "DELETE FROM processed_assets WHERE processed_at < datetime('now', ?)",
            (f'-{days} days',)
        )
        await db.commit()
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules/integrations/vk_assets/asset_database.py:cleanup_old_assets:retry")
        await init_assets_db()
