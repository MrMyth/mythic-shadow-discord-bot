# modules_utils/system/db_maintenance.py
import asyncio
import os
import glob
import time
import contextlib
import sqlite3
import aiosqlite
from typing import Dict, Any, List, Optional, Tuple
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from settings.data_files import Files
from settings.config import Config
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception


class DatabaseMaintenanceManager:
    """
    Автоматический менеджер обслуживания баз данных SQLite:
    1. Auto-pruning: удаление устаревших исторических записей (посты, стримы, дропы, сообщения).
    2. WAL Checkpoint: сброс и усечение WAL-журналов (wal_checkpoint(TRUNCATE)).
    3. PRAGMA optimize: обновление статистики планировщика запросов и оптимизация индексов.
    4. VACUUM: освобождение неиспользуемого дискового пространства и дефрагментация.
    """

    _is_running: bool = False
    _bg_task: Optional[asyncio.Task] = None
    _active_maintenance_task: Optional[asyncio.Task] = None
    _stop_event: Optional[asyncio.Event] = None

    @staticmethod
    def get_all_db_files() -> List[str]:
        """Возвращает список всех существующих .db файлов в папке data/db."""
        db_folder = getattr(Files, "DB_FOLDER", "data/db")
        if not os.path.exists(db_folder):
            return []
        files = glob.glob(os.path.join(db_folder, "*.db"))
        runtime_db = getattr(Files, "RUNTIME_STATE_DATABASE_FILE", None)
        if runtime_db and os.path.exists(runtime_db) and runtime_db not in files:
            files.append(runtime_db)
        return sorted(set(files))

    @staticmethod
    def get_total_db_size_bytes() -> int:
        """Считает суммарный размер всех .db, -wal и -shm файлов на диске."""
        total = 0
        for db_path in DatabaseMaintenanceManager.get_all_db_files():
            for suffix in ["", "-wal", "-shm"]:
                p = db_path + suffix
                if os.path.exists(p):
                    try:
                        total += os.path.getsize(p)
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/system/db_maintenance.py:get_total_db_size_bytes")
        return total

    @staticmethod
    async def _delete_stale(db_path: str, sql: str, params: Tuple[Any, ...] = ()) -> int:
        async with aiosqlite.connect(db_path, timeout=20.0) as db:
            cursor = await db.execute(sql, params)
            count = max(0, cursor.rowcount or 0)
            await db.commit()
            return count

    @classmethod
    async def _prune_one(
        cls,
        pruned_stats: Dict[str, int],
        db_path: str,
        label: str,
        sql: str,
        params: Tuple[Any, ...] = (),
    ) -> bool:
        if not db_path or not os.path.exists(db_path):
            return True
        try:
            pruned_stats[label] = await cls._delete_stale(db_path, sql, params)
            return True
        except Exception as e:
            await send_to_any_log(
                "warning",
                BotStrings.LOG_DB_MAINT_PRUNE_ERROR.format(db_name=db_path, error=e),
                emoji=LogEmojis.WARNING,
            )
            return False

    @classmethod
    async def prune_stale_records(cls) -> Dict[str, int] | bool:
        """
        Удаляет устаревшие записи из таблиц в соответствии с заданными политиками хранения (TTL).
        Возвращает статистику удалённых строк или False, если хотя бы одна БД не обработана.
        """
        pruned_stats: Dict[str, int] = {}
        failed_databases: List[str] = []

        async def _prune(*args) -> None:
            if not await cls._prune_one(*args):
                failed_databases.append(args[1])

        # Политики хранения (были разбросаны магическими числами по SQL-строкам)
        retention_posts_days = getattr(Config, "RETENTION_POSTS_DAYS", 120)
        retention_streams_days = getattr(Config, "RETENTION_STREAMS_DAYS", 45)
        retention_drops_days = getattr(Config, "RETENTION_DROPS_DAYS", 60)
        retention_modules_days = getattr(Config, "RETENTION_MODULES_DAYS", 90)

        await _prune(
            pruned_stats,
            Files.DATABASE_FILE,
            os.path.basename(Files.DATABASE_FILE),
            f"DELETE FROM processed_posts WHERE timestamp < datetime('now', '-{int(retention_posts_days)} days')",
        )

        stream_dbs = [
            (Files.LIVE_DATABASE_FILE, "vk_active_streams"),
            (Files.TWITCH_DATABASE_FILE, "active_twitch_streams"),
            (Files.YOUTUBE_DATABASE_FILE, "active_youtube_streams"),
            (Files.RUTUBE_DATABASE_FILE, "active_rutube_streams"),
            (Files.KICK_DATABASE_FILE, "active_kick_streams"),
            (Files.VK_COM_LIVE_DATABASE_FILE, "active_vk_com_streams"),
            (Files.GOODGAME_DATABASE_FILE, "active_goodgame_streams"),
        ]
        stream_sql = (
            "DELETE FROM {table} WHERE is_finished = 1 "
            f"AND last_updated < datetime('now', '-{int(retention_streams_days)} days')"
        )
        for db_path, table in stream_dbs:
            await _prune(
                pruned_stats,
                db_path,
                os.path.basename(db_path),
                stream_sql.format(table=table),
            )

        await _prune(
            pruned_stats,
            Files.TWITCH_DROPS_DATABASE_FILE,
            os.path.basename(Files.TWITCH_DROPS_DATABASE_FILE),
            f"DELETE FROM twitch_drops_campaigns WHERE end_at < datetime('now', '-{int(retention_drops_days)} days')",
        )

        general_modules = [
            (
                Files.DIV2_WENDORS_WEEK_DATABASE_FILE,
                f"DELETE FROM vendor_week_history WHERE created_at < datetime('now', '-{int(retention_modules_days)} days')",
            ),
            (
                Files.AUTO_PUBLISH_DATABASE_FILE,
                f"DELETE FROM published_messages WHERE published_at < datetime('now', '-{int(retention_modules_days)} days')",
            ),
            (
                Files.TRELLO_DATABASE_FILE,
                f"DELETE FROM trello_cards WHERE updated_at < datetime('now', '-{int(retention_modules_days)} days')",
            ),
        ]
        for db_path, sql in general_modules:
            await _prune(pruned_stats, db_path, os.path.basename(db_path), sql)

        from modules_utils.system.group_cache import purge_expired_async
        try:
            cached_purged = await purge_expired_async()
            if cached_purged > 0:
                pruned_stats["group_cache.db"] = cached_purged
        except Exception as e:
            failed_databases.append("group_cache.db")
            await send_to_any_log(
                "warning",
                BotStrings.LOG_DB_MAINT_PRUNE_ERROR.format(db_name="group_cache.db", error=e),
                emoji=LogEmojis.WARNING,
            )

        try:
            from modules_utils.system.runtime_state import get_runtime_state_store
            rs = get_runtime_state_store()
            await rs.init_db()
            dedup_pruned = await rs.cleanup_expired()
            if dedup_pruned > 0:
                pruned_stats[os.path.basename(getattr(Files, "RUNTIME_STATE_DATABASE_FILE", "runtime_state.db"))] = dedup_pruned
        except Exception as e:
            failed_databases.append("runtime_state.db")
            await send_to_any_log(
                "warning",
                BotStrings.LOG_DB_MAINT_PRUNE_ERROR.format(db_name="runtime_state.db", error=e),
                emoji=LogEmojis.WARNING,
            )

        return False if failed_databases else pruned_stats

    @classmethod
    async def optimize_and_checkpoint_all(cls, run_vacuum: bool = False) -> Dict[str, Any] | bool:
        """
        Выполняет WAL Checkpoint (TRUNCATE), PRAGMA optimize и опциональный VACUUM для всех баз.
        Возвращает False, если обслуживание хотя бы одной БД завершилось ошибкой.
        """
        db_files = cls.get_all_db_files()
        results: Dict[str, str] = {}
        failed = False

        for db_path in db_files:
            db_name = os.path.basename(db_path)
            try:
                def _do_maintenance(path: str, vacuum: bool):
                    with contextlib.closing(sqlite3.connect(path, timeout=30.0)) as conn:
                        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
                        if not checkpoint or checkpoint[0] != 0:
                            busy = checkpoint[0] if checkpoint else "unknown"
                            raise RuntimeError(
                                BotStrings.LOG_DB_MAINT_CHECKPOINT_BUSY.format(busy=busy)
                            )
                        conn.execute("PRAGMA optimize;")
                        conn.commit()
                        if vacuum:
                            conn.isolation_level = None
                            conn.execute("VACUUM;")

                await asyncio.to_thread(_do_maintenance, db_path, run_vacuum)
                results[db_name] = "optimized" + ("+vacuum" if run_vacuum else "")
            except Exception as e:
                failed = True
                results[db_name] = f"error: {e}"
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_DB_MAINT_DATABASEMAINTENANCE.format(
                        e=f"{db_path}: {e}"
                    ),
                    emoji=LogEmojis.ERROR,
                )

        return False if failed else results

    @classmethod
    async def run_full_maintenance(cls, run_vacuum: bool = True) -> Dict[str, Any]:
        """
        Запускает полный цикл обслуживания баз данных:
        1. Замер начального размера.
        2. Очистка старых данных (Auto-pruning).
        3. Оптимизация, сброс WAL и VACUUM.
        4. Замер финального размера и логирование отчёта.
        """
        if cls._is_running:
            return {"status": "already_running"}

        cls._is_running = True
        cls._active_maintenance_task = asyncio.current_task()
        try:
            size_before = await asyncio.to_thread(cls.get_total_db_size_bytes)
            start_ts = time.time()

            pruned_stats = await cls.prune_stale_records()
            optimize_stats = await cls.optimize_and_checkpoint_all(run_vacuum=run_vacuum)
            maintenance_failed = pruned_stats is False or optimize_stats is False
            if pruned_stats is False:
                pruned_stats = {}

            size_after = await asyncio.to_thread(cls.get_total_db_size_bytes)
            duration = round(time.time() - start_ts, 2)
            freed_kb = round((size_before - size_after) / 1024, 2)

            total_deleted_rows = sum(v for v in pruned_stats.values() if isinstance(v, int))

            report_msg = BotStrings.LOG_DB_MAINT_COMPLETED.format(
                duration=duration,
                deleted=total_deleted_rows,
                size_before=round(size_before / 1024, 1),
                size_after=round(size_after / 1024, 1),
                freed=max(0, freed_kb),
            )

            if maintenance_failed:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_DB_MAINT_DATABASEMAINTENANCE.format(
                        e=str(BotStrings.LOG_DB_MAINT_PARTIAL_FAILURE)
                    ),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file"],
                )
            else:
                await send_to_any_log(
                    "success",
                    report_msg,
                    emoji=LogEmojis.DATABASE if hasattr(LogEmojis, "DATABASE") else LogEmojis.SUCCESS,
                    targets=["console", "file"]
                )

            return {
                "status": "error" if maintenance_failed else "success",
                "duration_seconds": duration,
                "total_deleted_rows": total_deleted_rows,
                "pruned_details": pruned_stats,
                "optimize_details": optimize_stats,
                "size_before_bytes": size_before,
                "size_after_bytes": size_after,
            }
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_DB_MAINT_DATABASEMAINTENANCE.format(e=e), emoji=LogEmojis.ERROR)
            return {"status": "error", "error": str(e)}
        finally:
            if cls._active_maintenance_task is asyncio.current_task():
                cls._active_maintenance_task = None
            cls._is_running = False

    @classmethod
    async def _wait_or_stop(cls, seconds: float, stop_event: asyncio.Event) -> bool:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(0.0, seconds))
            return True
        except asyncio.TimeoutError:
            return False

    @classmethod
    def start_periodic_scheduler(cls, interval_hours: int = 24):
        """
        Запускает периодическую фоновую задачу обслуживания баз данных (по умолчанию раз в 24 часа).
        """
        if cls._bg_task is not None and not cls._bg_task.done():
            return

        stop_event = asyncio.Event()
        cls._stop_event = stop_event

        async def _maintenance_loop():
            try:
                if await cls._wait_or_stop(60, stop_event):
                    return
                while not stop_event.is_set():
                    try:
                        # День VACUUM — по TZ проекта (Config.TIMEZONE_REGION, обычно
                        # Europe/Moscow); если pytz/TZ недоступны — по системному времени.
                        from datetime import datetime as _dt
                        try:
                            import pytz as _pytz
                            _tz = _pytz.timezone(Config.TIMEZONE_REGION)
                            run_vacuum = _dt.now(_tz).weekday() == 6
                        except Exception:
                            run_vacuum = _dt.now().weekday() == 6
                        result = await cls.run_full_maintenance(run_vacuum=run_vacuum)
                        if result.get("status") != "success":
                            await send_to_any_log(
                                "warning",
                                BotStrings.LOG_DB_MAINT_DATABASEMAINTENANCE_A553.format(
                                    loop_err=str(BotStrings.LOG_DB_MAINT_RETRY_HOUR)
                                ),
                                emoji=LogEmojis.WARNING,
                            )
                            delay = 3600
                        else:
                            delay = interval_hours * 3600
                        if await cls._wait_or_stop(delay, stop_event):
                            break
                    except asyncio.CancelledError:
                        break
                    except Exception as loop_err:
                        await send_to_any_log("warning", BotStrings.LOG_DB_MAINT_DATABASEMAINTENANCE_A553.format(loop_err=loop_err), emoji=LogEmojis.WARNING)
                        if await cls._wait_or_stop(3600, stop_event):
                            break
            finally:
                if cls._bg_task is asyncio.current_task():
                    cls._bg_task = None
                if cls._stop_event is stop_event:
                    cls._stop_event = None

        cls._bg_task = safe_create_task(_maintenance_loop())

    @classmethod
    async def stop(cls):
        """Stop scheduling and wait until active SQLite worker threads finish."""
        stop_event = cls._stop_event
        if stop_event is not None:
            stop_event.set()

        bg_task = cls._bg_task
        if bg_task is not None and bg_task is not asyncio.current_task():
            await asyncio.gather(bg_task, return_exceptions=True)

        active_task = cls._active_maintenance_task
        if active_task is not None and active_task is not asyncio.current_task():
            await asyncio.shield(active_task)

        if cls._bg_task is bg_task:
            cls._bg_task = None
        if cls._stop_event is stop_event:
            cls._stop_event = None
