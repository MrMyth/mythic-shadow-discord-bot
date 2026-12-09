# modules/integrations/vk_wall/database_wall.py
import asyncio
import aiosqlite
import os
from typing import Optional
from settings.config import Config
from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.sqlite_recovery import backup_sqlite_files, is_sqlite_corruption

def get_db_path() -> str:
    """Возвращает актуальный путь к базе данных."""
    return Files.DATABASE_FILE

# ─── Общее соединение с БД ───────────────────────────────────────────────────
# Вместо открытия нового соединения на каждый запрос используем одно постоянное
# соединение с asyncio.Lock для сериализации записей.
# Правило: _reset_conn_unsafe() вызывать ТОЛЬКО под _get_lock()!

_conn: Optional[aiosqlite.Connection] = None
_conn_loop: Optional[asyncio.AbstractEventLoop] = None
_lock: Optional[asyncio.Lock] = None
# Отдельная ссылка на loop: в Python >=3.10 Lock._loop остаётся None
# до первого contention. Поэтому проверка
# getattr(_lock, "_loop", None) is not loop пересоздавала бы лок на КАЖДОМ
# вызове и никакой сериализации DB-операций не было бы.
_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_lock() -> asyncio.Lock:
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock = asyncio.Lock()
        _lock_loop = loop
    return _lock


async def _get_conn() -> aiosqlite.Connection:
    """Возвращает общее соединение. Вызывать только под _get_lock()!"""
    global _conn, _conn_loop
    loop = asyncio.get_running_loop()
    if _conn is not None and _conn_loop is not None and _conn_loop is not loop:
        # Соединение было открыто в другом (уже закрытом) event loop-е — например,
        # после пересоздания loop-а в рамках auto-restart без полного перезапуска
        # процесса. Использовать его в новом loop-е нельзя, поэтому пересоздаём.
        await _reset_conn_unsafe()

    if _conn is None:
        _conn = await aiosqlite.connect(get_db_path(), timeout=30)
        _conn_loop = loop
        await _conn.execute("PRAGMA journal_mode=WAL")
        await _conn.execute("PRAGMA synchronous=NORMAL")
    return _conn


async def _reset_conn_unsafe():
    """Закрывает и обнуляет соединение. Вызывать только под _get_lock()!"""
    global _conn, _conn_loop
    if _conn is not None:
        try:
            await _conn.close()
        except Exception as e:
            await send_to_any_log(
                "warning", BotStrings.LOG_VK_WALL_MSG_6E85.format(e=e),
                emoji=LogEmojis.WARNING
            )
        _conn = None
    _conn_loop = None


# ─── Инициализация ────────────────────────────────────────────────────────────


async def _init_db_internal(db_path: str) -> None:
    """Создаёт соединение и инициализирует схему БД постов.

    Использует временное соединение для выполнения всей схемы, и только после
    успешного коммита присваивает его к глобальному _conn. Это гарантирует, что
    при ошибке (в т.ч. malformed) _conn не остаётся в частично открытом состоянии.
    """
    global _conn, _conn_loop
    tmp = await aiosqlite.connect(db_path, timeout=30)
    try:
        await tmp.execute("PRAGMA journal_mode=WAL")
        await tmp.execute("PRAGMA synchronous=NORMAL")
        await tmp.execute('''
            CREATE TABLE IF NOT EXISTS processed_posts (
                post_id INTEGER,
                group_id TEXT,
                text TEXT,
                attachments_hash TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (post_id, group_id)
            )
        ''')
        await tmp.execute(
            'CREATE INDEX IF NOT EXISTS idx_group_id ON processed_posts (group_id)'
        )
        await tmp.execute(
            'CREATE INDEX IF NOT EXISTS idx_timestamp ON processed_posts (timestamp)'
        )
        await tmp.execute('''
            CREATE TABLE IF NOT EXISTS group_seed_markers (
                group_id TEXT PRIMARY KEY,
                seeded_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await tmp.commit()
    except Exception:
        try:
            await tmp.close()
        except Exception as _exc:
            log_suppressed_exception(_exc, "modules/integrations/vk_wall/database_wall.py:_init_db_internal")
        raise
    _conn = tmp
    _conn_loop = asyncio.get_running_loop()


async def init_db():
    """Инициализирует базу данных для постов и открывает общее соединение."""
    global _conn, _conn_loop
    db_path = get_db_path()
    try:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        async with _get_lock():
            # Безопасно закрываем предыдущее соединение если оно уже открыто
            if _conn is not None:
                try:
                    await _conn.close()
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/integrations/vk_wall/database_wall.py:init_db")
                _conn = None
                _conn_loop = None

            try:
                await _init_db_internal(db_path)
            except Exception as e:
                if is_sqlite_corruption(e):
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_VK_WALL_MSG_E9A0.format(LogEmojis_WARNING=LogEmojis.WARNING, db_path=db_path),
                        emoji=LogEmojis.WARNING
                    )
                    await backup_sqlite_files(db_path)
                    await _init_db_internal(db_path)
                else:
                    raise

        await send_to_any_log(
            "success", BotStrings.LOG_VK_WALL_MSG.format(db_path=db_path),
            emoji=LogEmojis.DATABASE
        )
    except Exception as e:
        await send_to_any_log(
            "critical", BotStrings.LOG_VK_WALL_MSG_B594.format(e=e),
            emoji=LogEmojis.CRITICAL
        )
        raise


# ─── Операции с постами ───────────────────────────────────────────────────────

async def update_post_timestamp(post_id: int, group_id: str):
    """Обновляет временную метку поста, чтобы он не был удалён при очистке."""
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                await conn.execute(
                    "UPDATE processed_posts SET timestamp = datetime('now') "
                    "WHERE post_id = ? AND group_id = ?",
                    (post_id, group_id)
                )
                await conn.commit()
            except Exception as e:
                await _reset_conn_unsafe()
                # Не критично для основного потока обработки, но оставляем след в логах
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_VK_WALL_MSG_F3CC.format(post_id=post_id, group_id=group_id, e=e),
                    emoji=LogEmojis.WARNING
                )
    except Exception as e:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_VK_WALL_MSG_BEB4.format(post_id=post_id, group_id=group_id, e=e),
            emoji=LogEmojis.WARNING
        )


async def is_post_processed(post_id: int, group_id: str) -> bool:
    """Проверяет, был ли пост уже обработан."""
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                cursor = await conn.execute(
                    "SELECT 1 FROM processed_posts WHERE post_id = ? AND group_id = ?",
                    (post_id, group_id)
                )
                row = await cursor.fetchone()
                return row is not None
            except Exception:
                await _reset_conn_unsafe()
                raise
    except Exception as e:
        await send_to_any_log(
            "error", BotStrings.LOG_VK_WALL_MSG_0506.format(post_id=post_id, group_id=group_id, e=e),
            emoji=LogEmojis.ERROR
        )
        raise


async def mark_post_as_processed(
    post_id: int,
    group_id: str,
    text: str = "",
    attachments: list = None,
    group_name: str = None,
) -> bool:
    """
    Отмечает пост как обработанный.
    Возвращает True, если пост новый, False — если существующий обновлён.
    Ошибка БД различается и пробрасывается вызывающему коду.

    Использует INSERT OR IGNORE + UPDATE вместо предварительного SELECT:
    устраняет лишний round-trip к SQLite для новых постов.
    """
    from modules.integrations.vk_wall.hash_utils import get_attachments_hash, normalize_text
    attachments_hash = get_attachments_hash(attachments)
    normalized_text = normalize_text(text)
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()

                # Пытаемся вставить. Если запись уже есть — IGNORE (rowcount=0).
                cursor = await conn.execute(
                    '''INSERT OR IGNORE INTO processed_posts
                       (post_id, group_id, text, attachments_hash, timestamp)
                       VALUES (?, ?, ?, ?, datetime('now'))''',
                    (post_id, group_id, normalized_text, attachments_hash)
                )
                is_new = cursor.rowcount == 1

                if not is_new:
                    # Обновляем существующую запись
                    await conn.execute(
                        '''UPDATE processed_posts
                           SET text = ?, attachments_hash = ?, timestamp = datetime('now')
                           WHERE post_id = ? AND group_id = ?''',
                        (normalized_text, attachments_hash, post_id, group_id)
                    )

                await conn.commit()
            except Exception:
                await _reset_conn_unsafe()
                raise

        action = "New" if is_new else "Updated"
        name_info = f"'{group_name}' ({group_id})" if group_name else group_id
        await send_to_any_log(
            "success", BotStrings.LOG_VK_WALL_POST_SAVED_DB_GROUP.format(action=action, post_id=post_id, name_info=name_info),
            emoji=LogEmojis.PROCESSED
        )
        return is_new
    except Exception as e:
        await send_to_any_log(
            "error", BotStrings.LOG_VK_WALL_ERROR_SAVING_POST.format(post_id=post_id, e=e),
            emoji=LogEmojis.ERROR
        )
        raise


async def get_processed_post(post_id: int, group_id: str) -> dict | None:
    """Возвращает сохранённый текст и хеш вложений поста."""
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                cursor = await conn.execute(
                    "SELECT text, attachments_hash FROM processed_posts "
                    "WHERE post_id = ? AND group_id = ?",
                    (post_id, group_id)
                )
                row = await cursor.fetchone()
                if row:
                    return {
                        "text": row[0] if row[0] is not None else "",
                        "attachments_hash": row[1] if row[1] is not None else "",
                    }
                return None
            except Exception:
                await _reset_conn_unsafe()
                raise
    except Exception as e:
        await send_to_any_log(
            "error", BotStrings.LOG_VK_WALL_ERROR_GETTING_POST_DATA.format(post_id=post_id, e=e),
            emoji=LogEmojis.ERROR
        )
        raise


async def cleanup_old_posts():
    """Очищает старые записи из базы данных постов."""
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                retention_days = Config.RETENTION_POSTS_DAYS
                if retention_days is None or retention_days <= 0:
                    retention_days = 120
                cursor = await conn.execute(
                    "DELETE FROM processed_posts WHERE timestamp < datetime('now', ?)",
                    (f"-{retention_days} days",)
                )
                deleted_count = cursor.rowcount
                await conn.commit()
                # VACUUM нельзя выполнять внутри транзакции — выполняем отдельно
                await conn.execute("VACUUM")
            except Exception:
                await _reset_conn_unsafe()
                raise

        if deleted_count > 0:
            await send_to_any_log(
                "success",
                BotStrings.LOG_VK_WALL_CLEANED_UP_OLD_POST_RECORDS_OLDER.format(deleted_count=deleted_count, Config_RETENTION_POSTS_DAYS=retention_days),
                emoji=LogEmojis.CLEANUP
            )
    except Exception as e:
        await send_to_any_log(
            "error", BotStrings.LOG_VK_WALL_ERROR_CLEANING_UP_OLD_POSTS.format(e=e), emoji=LogEmojis.ERROR
        )


async def get_post_counts() -> dict:
    """Возвращает число постов за последние 24 часа и 7 дней."""
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                cursor_24h = await conn.execute(
                    "SELECT COUNT(*) FROM processed_posts "
                    "WHERE timestamp >= datetime('now', '-1 day')"
                )
                count_24h = (await cursor_24h.fetchone())[0]

                cursor_7d = await conn.execute(
                    "SELECT COUNT(*) FROM processed_posts "
                    "WHERE timestamp >= datetime('now', '-7 days')"
                )
                count_7d = (await cursor_7d.fetchone())[0]
            except Exception:
                await _reset_conn_unsafe()
                raise

        return {"24h": count_24h, "7d": count_7d}
    except Exception as e:
        await send_to_any_log("error", BotStrings.LOG_VK_WALL_DB_ERROR_GETTING_POST_STATS.format(e=e), emoji=LogEmojis.ERROR)
        return {"24h": 0, "7d": 0}


async def get_latest_post_timestamp(group_id: str) -> float | None:
    """Возвращает временную метку последнего опубликованного поста для группы."""
    import datetime
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                cursor = await conn.execute(
                    "SELECT max(timestamp) FROM processed_posts WHERE group_id = ?",
                    (group_id,)
                )
                row = await cursor.fetchone()
            except Exception:
                await _reset_conn_unsafe()
                raise

        if row and row[0]:
            raw = row[0].split(".")[0]  # убираем миллисекунды если есть
            try:
                dt = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
                return dt.replace(tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                await send_to_any_log("warning", BotStrings.LOG_VK_WALL_DB_UNKNOWN_DATE_FORMAT.format(v0=row[0]), emoji=LogEmojis.WARNING)
    except Exception as e:
        await send_to_any_log("error", BotStrings.LOG_VK_WALL_DB_ERROR_GETTING_LATEST_POST_TIME.format(group_id=group_id, e=e), emoji=LogEmojis.ERROR)
    return None


async def is_group_wall_initialized(group_id: str) -> bool:
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                cursor = await conn.execute(
                    "SELECT 1 FROM group_seed_markers WHERE group_id = ?",
                    (group_id,),
                )
                row = await cursor.fetchone()
                if row is not None:
                    return True
                cursor = await conn.execute(
                    "SELECT 1 FROM processed_posts WHERE group_id = ? LIMIT 1",
                    (group_id,),
                )
                row = await cursor.fetchone()
                return row is not None
            except Exception:
                await _reset_conn_unsafe()
                raise
    except Exception as e:
        await send_to_any_log(
            "error",
            BotStrings.LOG_VK_WALL_DB_ERROR_GROUP_INITIALIZED.format(group_id=group_id, e=e),
            emoji=LogEmojis.ERROR,
        )
        return False


async def mark_group_as_seeded(group_id: str) -> None:
    try:
        async with _get_lock():
            try:
                conn = await _get_conn()
                await conn.execute(
                    '''INSERT OR IGNORE INTO group_seed_markers (group_id, seeded_at)
                       VALUES (?, datetime('now'))''',
                    (group_id,),
                )
                await conn.commit()
            except Exception:
                await _reset_conn_unsafe()
                raise
    except Exception as e:
        await send_to_any_log(
            "error",
            BotStrings.LOG_VK_WALL_DB_ERROR_MARK_GROUP_SEEDED.format(group_id=group_id, e=e),
            emoji=LogEmojis.ERROR,
        )
