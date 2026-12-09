from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone
from typing import List


def is_sqlite_corruption(error: BaseException) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in (
        "malformed", "corrupt", "not a database", "database disk image",
    ))


def backup_sqlite_files_sync(db_path: str) -> List[str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    token = f"{stamp}-{uuid.uuid4().hex[:8]}"
    backups: List[str] = []
    for suffix in ("", "-wal", "-shm"):
        source = db_path + suffix
        if not os.path.exists(source):
            continue
        target = f"{source}.corrupt-{token}{suffix}"
        os.replace(source, target)
        backups.append(target)
    return backups


async def backup_sqlite_files(db_path: str) -> List[str]:
    return await asyncio.to_thread(backup_sqlite_files_sync, db_path)
