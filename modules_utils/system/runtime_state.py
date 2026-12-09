# modules_utils/system/runtime_state.py
from __future__ import annotations

import json
import time
from typing import Any, Optional

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.sqlite_store import SQLiteStore
from modules_utils.core.suppressed_log import log_suppressed_exception
from settings.data_files import Files


class RuntimeStateStore(SQLiteStore):
    """Small persistent runtime state: dedup keys with TTL and JSON state blobs."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or Files.RUNTIME_STATE_DATABASE_FILE

    async def _log_corruption(self) -> None:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_RUNTIME_STATE_DB_CORRUPTED.format(path=self.db_path),
            emoji=LogEmojis.WARNING,
        )

    async def _log_init_retry_error(self, retry_err: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_RUNTIME_STATE_DB_INIT_RETRY_ERROR.format(error=retry_err),
            emoji=LogEmojis.ERROR,
        )

    async def _log_init_error(self, e: Exception) -> None:
        await send_to_any_log(
            "error",
            BotStrings.LOG_RUNTIME_STATE_DB_INIT_ERROR.format(path=self.db_path, error=e),
            emoji=LogEmojis.ERROR,
        )

    async def _init_db_internal(self):
        async with self._connect() as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS runtime_dedup (
                    namespace TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY(namespace, dedup_key)
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS runtime_state (
                    state_key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            await db.execute("CREATE INDEX IF NOT EXISTS idx_runtime_dedup_expires ON runtime_dedup(expires_at)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_runtime_state_updated ON runtime_state(updated_at)")
            await db.commit()

    @staticmethod
    def _now() -> int:
        return int(time.time())

    async def cleanup_expired(self, namespace: Optional[str] = None) -> int:
        now = self._now()
        try:
            async with self._connect() as db:
                if namespace:
                    cur = await db.execute(
                        "DELETE FROM runtime_dedup WHERE namespace = ? AND expires_at <= ?",
                        (namespace, now),
                    )
                else:
                    cur = await db.execute(
                        "DELETE FROM runtime_dedup WHERE expires_at <= ?",
                        (now,),
                    )
                await db.commit()
                return max(0, cur.rowcount or 0)
        except Exception as e:
            log_suppressed_exception(e, "modules_utils/system/runtime_state.py:cleanup_expired")
            raise

    async def mark_seen(self, namespace: str, key: str, ttl_seconds: int) -> bool:
        """Returns True when key is newly marked, False when it already existed and not expired."""
        if not namespace or not key:
            return False
        ttl = max(1, int(ttl_seconds))
        now = self._now()
        expires_at = now + ttl
        try:
            async with self._connect() as db:
                cur = await db.execute(
                    """
                    INSERT INTO runtime_dedup(namespace, dedup_key, expires_at, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(namespace, dedup_key) DO UPDATE SET
                        expires_at = CASE
                            WHEN runtime_dedup.expires_at <= excluded.created_at THEN excluded.expires_at
                            ELSE runtime_dedup.expires_at
                        END
                    WHERE runtime_dedup.expires_at <= excluded.created_at
                    """,
                    (namespace, str(key), expires_at, now),
                )
                await db.commit()
                return (cur.rowcount or 0) > 0
        except Exception as e:
            log_suppressed_exception(e, "modules_utils/system/runtime_state.py:mark_seen")
            raise

    async def has_seen(self, namespace: str, key: str) -> bool:
        if not namespace or not key:
            return False
        now = self._now()
        try:
            async with self._connect() as db:
                cur = await db.execute(
                    "SELECT 1 FROM runtime_dedup WHERE namespace = ? AND dedup_key = ? AND expires_at > ? LIMIT 1",
                    (namespace, str(key), now),
                )
                row = await cur.fetchone()
                return bool(row)
        except Exception as e:
            log_suppressed_exception(e, "modules_utils/system/runtime_state.py:has_seen")
            raise

    async def set_state(self, state_key: str, value: Any) -> None:
        if not state_key:
            return
        try:
            payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            payload = json.dumps(str(value), ensure_ascii=False)
        now = self._now()
        try:
            async with self._connect() as db:
                await db.execute(
                    """
                    INSERT INTO runtime_state(state_key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(state_key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (state_key, payload, now),
                )
                await db.commit()
        except Exception as e:
            log_suppressed_exception(e, "modules_utils/system/runtime_state.py:set_state")
            raise

    async def get_state(self, state_key: str, default: Any = None) -> Any:
        if not state_key:
            return default
        try:
            async with self._connect() as db:
                cur = await db.execute(
                    "SELECT value_json FROM runtime_state WHERE state_key = ? LIMIT 1",
                    (state_key,),
                )
                row = await cur.fetchone()
                if not row:
                    return default
                return json.loads(row[0])
        except Exception as e:
            log_suppressed_exception(e, "modules_utils/system/runtime_state.py:get_state")
            raise

_runtime_state_store: Optional[RuntimeStateStore] = None


def get_runtime_state_store() -> RuntimeStateStore:
    global _runtime_state_store
    if _runtime_state_store is None:
        _runtime_state_store = RuntimeStateStore()
    return _runtime_state_store
