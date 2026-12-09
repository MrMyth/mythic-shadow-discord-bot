# modules_utils/discord/discord_asset_storage.py
import os
import io
import sqlite3
import asyncio
import hashlib
import time
import urllib.parse
from typing import Dict, Any, Optional
import discord
from settings.config import Config
from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.discord.discord_assets_database import DiscordAssetsDatabase
from modules_utils.discord.discord_utils import media_max_download_bytes
from modules_utils.core.suppressed_log import log_suppressed_exception


class DiscordAssetStorage:
    """
    Модуль для синхронизации и хранения локальных ассетов в специальном служебном канале Discord.
    Полученные постоянные ссылки Discord CDN кэшируются в базе данных SQLite (discord_assets.db)
    и подставляются в эмбеды (включая author.icon_url, footer.icon_url, thumbnail, image),
    исключая появление лишних файлов/вложений в целевых каналах.
    Автоматически отслеживает истечение срока действия временных Discord CDN ссылок (параметр ?ex=)
    и обновляет их при синхронизации или фоновой проверке.
    """

    _cache: Dict[str, str] = {}
    _metadata: Dict[str, Dict[str, Any]] = {}
    _is_synced: bool = False
    _sync_lock = asyncio.Lock()
    _bg_task: Optional[asyncio.Task] = None
    # single-flight загрузки кэша: без этого каждое обращение к пустому кэшу
    # поднимало новую задачу и могло затереть параллельные обновления CDN-ссылок.
    _load_task: Optional[asyncio.Task] = None
    _load_task_loop: Optional[asyncio.AbstractEventLoop] = None
    _DELETE_MAX_ATTEMPTS = 3
    _DELETE_MAX_HISTORY_PAGES = 100
    _DELETE_MAX_BACKOFF_SECONDS = 60.0
    db = DiscordAssetsDatabase()

    @staticmethod
    def is_url_expired_or_near(url: Optional[str], margin_seconds: int = 3600) -> bool:
        """
        Проверяет, истекла ли ссылка Discord CDN или истекает ли она в течение margin_seconds.
        Параметр ex= в ссылках Discord CDN содержит HEX-представление Unix timestamp истечения.
        """
        if not url or not isinstance(url, str):
            return False
        try:
            parsed = urllib.parse.urlparse(url)
            params = urllib.parse.parse_qs(parsed.query)
            ex_list = params.get("ex")
            if not ex_list:
                return False
            ex_hex = ex_list[0]
            exp_ts = int(ex_hex, 16)
            return (exp_ts - time.time()) < margin_seconds
        except Exception:
            return False

    @staticmethod
    def _collect_asset_files(assets_dir: str, valid_extensions: set) -> list:
        """Обход папки ассетов (вызывается через asyncio.to_thread)."""
        found = []
        for root, _, filenames in os.walk(assets_dir):
            for filename in filenames:
                if os.path.splitext(filename)[1].lower() not in valid_extensions:
                    continue
                full_path = os.path.join(root, filename)
                rel_to_assets = os.path.relpath(full_path, assets_dir).replace("\\", "/")
                found.append((full_path, filename, rel_to_assets))
        return found

    @classmethod
    def _compute_file_hash(cls, filepath: str) -> str:
        """Вычисляет MD5-хэш файла для проверки изменений."""
        hasher = hashlib.md5()
        try:
            with open(filepath, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    hasher.update(chunk)
            return hasher.hexdigest()
        except Exception:
            return ""

    @classmethod
    def _load_cache_sync(cls) -> Dict[str, str]:
        """Синхронная часть загрузки кэша (вызывается только вне event loop или в to_thread)."""
        db_path = getattr(Files, "DISCORD_ASSETS_DATABASE_FILE", "data/db/discord_assets.db")

        if os.path.exists(db_path):
            conn = None
            try:
                conn = sqlite3.connect(db_path, timeout=5.0)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='discord_assets'")
                if cursor.fetchone():
                    cursor.execute("SELECT * FROM discord_assets")
                    rows = cursor.fetchall()
                    cache: Dict[str, str] = {}
                    metadata: Dict[str, Dict[str, Any]] = {}
                    for row in rows:
                        k = row["asset_key"]
                        url = row["cdn_url"]
                        cache[k] = url
                        if not k.startswith("assets/"):
                            cache[f"assets/{k}"] = url
                        else:
                            cache[k[len("assets/"): ]] = url
                        fname = os.path.basename(k)
                        cache[fname] = url

                        metadata[k] = {
                            "url": url,
                            "filename": row["filename"],
                            "hash": row["file_hash"],
                            "message_id": int(row["message_id"]) if (row["message_id"] and str(row["message_id"]).isdigit()) else row["message_id"],
                            "channel_id": int(row["channel_id"]) if (row["channel_id"] and str(row["channel_id"]).isdigit()) else row["channel_id"],
                            "updated_at": row["updated_at"]
                        }
                    # Не переприсваиваем словари: пока шёл io_thread, в них
                    # могли появиться свежие URL из get_or_upload_asset().
                    cls._cache.clear()
                    cls._cache.update(cache)
                    cls._metadata.clear()
                    cls._metadata.update(metadata)
                    return cls._cache
            except Exception as e:
                safe_create_task(send_to_any_log("warning", BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_SQLITE_A744.format(db_path=db_path, e=e), emoji=LogEmojis.WARNING))
            finally:
                # Раньше conn.close() вызывался только на успешном пути и только
                # после чтения строк — при ошибке соединение утекало.
                if conn is not None:
                    try:
                        conn.close()
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/discord/discord_asset_storage.py:_load_cache_sync")

        return cls._cache

    @classmethod
    async def load_cache(cls) -> Dict[str, str]:
        """Асинхронная загрузка кэша: блокирующий SQLite выполняется в потоке."""
        return await asyncio.to_thread(cls._load_cache_sync)

    @classmethod
    def _normalize_key(cls, path: str) -> str:
        """Нормализует путь к файлу для поиска в кэше."""
        if not path:
            return ""
        clean = path.replace("\\", "/").strip().lstrip("./").lstrip("/")
        return clean

    @classmethod
    def get_asset_url(cls, path: Optional[str]) -> Optional[str]:
        """
        Возвращает Discord CDN URL для переданного пути к локальному ассету, если он есть в кэше.
        """
        if not path or not isinstance(path, str):
            return None
        
        # Если кэш ещё пуст, пробуем загрузить из БД/файла. В event loop
        # запускаем фоновую загрузку: синхронный sqlite3 блокировал бы bot.
        if not cls._cache:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                cls._load_cache_sync()
            else:
                if (cls._load_task is None or cls._load_task.done()
                        or cls._load_task_loop is not loop):
                    cls._load_task = safe_create_task(cls.load_cache(), name="asset-cache-load")
                    cls._load_task_loop = loop

        norm = cls._normalize_key(path)
        if not norm:
            return None

        # 1. Прямое совпадение
        if norm in cls._cache:
            return cls._cache[norm]

        # 2. Вариант с префиксом assets/
        if not norm.startswith("assets/") and f"assets/{norm}" in cls._cache:
            return cls._cache[f"assets/{norm}"]

        # 3. Вариант без префикса assets/
        if norm.startswith("assets/"):
            sub = norm[len("assets/"):]
            if sub in cls._cache:
                return cls._cache[sub]

        # 4. Поиск по имени файла
        fname = os.path.basename(norm)
        if fname in cls._cache:
            return cls._cache[fname]

        return None

    @classmethod
    async def sync_assets(cls, bot: discord.Client, force: bool = False) -> int:
        """
        Сканирует папку assets/ и синхронизирует локальные файлы со служебным каналом Discord.
        Загружает недостающие, изменённые или с истекшим сроком CDN-ссылки файлы
        и обновляет SQLite базу данных CDN ссылок.
        """
        channel_id = getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None)
        if not channel_id:
            return 0

        async with cls._sync_lock:
            await cls.db.init_db()
            await cls.load_cache()

            try:
                channel = bot.get_channel(int(channel_id))
                if not channel:
                    channel = await bot.fetch_channel(int(channel_id))
            except Exception as ch_err:
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_ID.format(channel_id=channel_id, ch_err=ch_err),
                    emoji=LogEmojis.WARNING
                )
                return 0

            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_ID_DISCORD.format(channel_id=channel_id),
                    emoji=LogEmojis.WARNING
                )
                return 0

            # 1. Сканируем историю сообщений канала, чтобы восстановить свежие ссылки
            try:
                async for msg in channel.history(limit=500):
                    if msg.attachments and msg.content.startswith("asset:"):
                        key = msg.content[len("asset:"):].strip()
                        norm_key = cls._normalize_key(key)
                        cdn_url = msg.attachments[0].url
                        if norm_key and cdn_url and not cls.is_url_expired_or_near(cdn_url):
                            cls._cache[norm_key] = cdn_url
                            cls._cache[f"assets/{norm_key}" if not norm_key.startswith("assets/") else norm_key] = cdn_url
                            cls._cache[os.path.basename(norm_key)] = cdn_url
                            if norm_key not in cls._metadata:
                                cls._metadata[norm_key] = {
                                    "url": cdn_url,
                                    "message_id": msg.id,
                                    "filename": msg.attachments[0].filename
                                }
                            # Сохраняем в SQLite БД
                            await cls.db.save_asset(
                                asset_key=norm_key,
                                cdn_url=cdn_url,
                                filename=msg.attachments[0].filename,
                                message_id=msg.id,
                                channel_id=channel.id
                            )
            except Exception as hist_err:
                await send_to_any_log("debug", BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_3635.format(hist_err=hist_err), emoji=LogEmojis.DEBUG)

            # 2. Сканируем локальную папку assets/
            assets_dir = Files.ASSETS_FOLDER
            if not os.path.exists(assets_dir):
                return 0

            valid_extensions = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg"}
            uploaded_count = 0
            existing_count = 0

            # os.walk и чтение файлов для хэша — блокирующие операции: в потоке.
            asset_files = await asyncio.to_thread(
                cls._collect_asset_files, assets_dir, valid_extensions
            )
            for full_path, filename, rel_to_assets in asset_files:
                    rel_full = f"assets/{rel_to_assets}"

                    norm_key = cls._normalize_key(rel_full)
                    current_hash = await asyncio.to_thread(cls._compute_file_hash, full_path)

                    cached_meta = cls._metadata.get(norm_key, {})
                    cached_hash = cached_meta.get("hash")
                    current_url = cls._cache.get(norm_key)
                    has_url = bool(current_url)
                    is_expired = cls.is_url_expired_or_near(current_url)

                    # Если файл уже загружен, ссылка валидна и хэш не изменился (и не force) — пропускаем
                    if not force and has_url and not is_expired and cached_hash == current_hash:
                        existing_count += 1
                        continue

                    # Выгружаем файл в служебный канал
                    try:
                        if await asyncio.to_thread(os.path.getsize, full_path) > media_max_download_bytes():
                            raise ValueError(str(BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_TOO_LARGE))
                        # discord.File открывает файл синхронно — создаём в потоке.
                        discord_file = await asyncio.to_thread(
                            discord.File, full_path, filename=filename
                        )
                        sent_msg = await channel.send(
                            content=f"asset:{norm_key}",
                            file=discord_file
                        )
                        if sent_msg.attachments:
                            cdn_url = sent_msg.attachments[0].url
                            cls._cache[norm_key] = cdn_url
                            cls._cache[rel_to_assets] = cdn_url
                            cls._cache[filename] = cdn_url
                            cls._metadata[norm_key] = {
                                "url": cdn_url,
                                "message_id": sent_msg.id,
                                "filename": filename,
                                "hash": current_hash
                            }
                            # Сохраняем в SQLite БД
                            await cls.db.save_asset(
                                asset_key=norm_key,
                                cdn_url=cdn_url,
                                filename=filename,
                                file_hash=current_hash,
                                message_id=sent_msg.id,
                                channel_id=channel.id
                            )
                            uploaded_count += 1
                            # Фиксированная пауза во избежание рейт-лимита Discord
                            # при массовой загрузке ассетов (намеренно оставлена).
                            await asyncio.sleep(0.5)
                    except Exception as upload_err:
                        await send_to_any_log(
                            "error",
                            BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_E889.format(norm_key=norm_key, upload_err=upload_err),
                            emoji=LogEmojis.ERROR
                        )

            cls._is_synced = True

            total_count = await cls.db.get_total_count()
            channel_name = getattr(channel, "name", str(channel_id))
            await send_to_any_log(
                "success",
                BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_SQLITE.format(channel_name=channel_name, uploaded_count=uploaded_count, existing_count=existing_count, total_count=total_count),
                emoji=LogEmojis.SUCCESS,
                targets=["console", "file"]
            )

            # Запускаем фоновую периодическую проверку срока ссылок (каждые 6 часов), если ещё не запущена
            cls.start_periodic_refresh(bot)

            return uploaded_count

    @classmethod
    def start_periodic_refresh(cls, bot: discord.Client, interval_seconds: int = 21600):
        """Запускает фоновую задачу периодического обновления ассетов при приближении к истечению срока CDN."""
        if cls._bg_task is not None and not cls._bg_task.done():
            return

        async def _periodic_loop():
            while True:
                try:
                    await asyncio.sleep(interval_seconds)
                    await bot.wait_until_ready()
                    # Проверяем, есть ли истекающие ссылки
                    any_expired = any(cls.is_url_expired_or_near(u, margin_seconds=7200) for u in cls._cache.values())
                    if any_expired:
                        await send_to_any_log("info", BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_CDN, emoji=LogEmojis.INFO, targets=["console", "file"])
                        await cls.sync_assets(bot, force=False)
                except asyncio.CancelledError:
                    break
                except Exception as loop_err:
                    await send_to_any_log("warning", BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_7097.format(loop_err=loop_err), emoji=LogEmojis.WARNING)

        cls._bg_task = safe_create_task(_periodic_loop())

    @classmethod
    async def clear_cache(cls):
        """Очищает кэш ассетов в памяти."""
        cls._cache.clear()
        cls._metadata.clear()
        cls._is_synced = False

    @classmethod
    async def _delete_message_with_retries(cls, msg: discord.Message) -> bool:
        """Deletes one owned message with bounded retries; NotFound means success."""
        for attempt in range(1, cls._DELETE_MAX_ATTEMPTS + 1):
            try:
                await msg.delete()
                return True
            except discord.NotFound as exc:
                log_suppressed_exception(exc, "modules_utils/discord/discord_asset_storage.py:clear_storage")
                return True
            except discord.HTTPException as exc:
                retryable = exc.status == 429 or (isinstance(exc.status, int) and exc.status >= 500)
                if retryable and attempt < cls._DELETE_MAX_ATTEMPTS:
                    if exc.status == 429:
                        try:
                            delay = float(getattr(exc, "retry_after", 0.0) or 0.0) + 0.5
                        except (TypeError, ValueError):
                            delay = float(2 ** attempt)
                        delay = max(0.1, min(delay, cls._DELETE_MAX_BACKOFF_SECONDS))
                    else:
                        delay = min(float(2 ** attempt), cls._DELETE_MAX_BACKOFF_SECONDS)
                    await asyncio.sleep(delay)
                    continue
                # Постоянные 4xx (включая 403) не ретраим: состояние сохранится,
                # а следующий запуск сможет повторить очистку после исправления прав.
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_5294.format(msg_id=msg.id, http_err=exc),
                    emoji=LogEmojis.WARNING,
                )
                return False
            except Exception as exc:
                if attempt < cls._DELETE_MAX_ATTEMPTS:
                    await asyncio.sleep(min(float(2 ** attempt), cls._DELETE_MAX_BACKOFF_SECONDS))
                    continue
                await send_to_any_log(
                    "warning",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_5294.format(msg_id=msg.id, http_err=exc),
                    emoji=LogEmojis.WARNING,
                )
                return False
        return False

    @classmethod
    async def clear_storage(cls, bot: discord.Client, batch_delay: float = 1.2) -> Optional[int]:
        """
        Очищает служебный канал ассетов Discord от всех старых сообщений.

        Возвращает число удалённых сообщений только после полной очистки канала
        и БД; None означает неполную/ошибочную очистку. DB и кэш очищаются только
        после подтверждённого пустого канала.
        """
        channel_id = getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None)
        if not channel_id:
            # Без доступа к каналу успешное удаление подтвердить нельзя.
            return None

        async with cls._sync_lock:
            deleted_count = 0
            try:
                try:
                    delay = max(0.0, float(batch_delay))
                except (TypeError, ValueError):
                    delay = 1.2

                channel = bot.get_channel(int(channel_id))
                if not channel:
                    channel = await bot.fetch_channel(int(channel_id))
                if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_ID_DISCORD.format(channel_id=channel_id),
                        emoji=LogEmojis.WARNING,
                    )
                    return None

                await send_to_any_log(
                    "info",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_ID_0EAD.format(channel_name=channel.name, channel_id=channel_id),
                    emoji=LogEmojis.INFO,
                    targets=["console", "file"],
                )

                seen_message_ids = set()
                channel_empty = False
                for _page in range(cls._DELETE_MAX_HISTORY_PAGES):
                    messages = []
                    async for msg in channel.history(limit=100):
                        messages.append(msg)
                        if len(messages) >= 100:
                            break
                    if not messages:
                        channel_empty = True
                        break

                    new_messages = []
                    for msg in messages:
                        message_key = str(msg.id)
                        if message_key not in seen_message_ids:
                            seen_message_ids.add(message_key)
                            new_messages.append(msg)
                    if not new_messages:
                        raise RuntimeError(str(BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_NO_PROGRESS))

                    for msg in new_messages:
                        if not await cls._delete_message_with_retries(msg):
                            return None
                        deleted_count += 1
                        if delay:
                            await asyncio.sleep(delay)

                if not channel_empty:
                    await send_to_any_log(
                        "warning",
                        BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_B47A.format(
                            channel_id=channel_id,
                            e=BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_CLEANUP_LIMIT,
                        ),
                        emoji=LogEmojis.WARNING,
                    )
                    return None

                # Сначала Discord подтвердил отсутствие сообщений, только затем
                # очищаются постоянное владение и резервный JSON-кэш.
                cleared_db_count = await cls.db.clear_all()
                if cleared_db_count is None:
                    return None
                await cls.clear_cache()
                await send_to_any_log(
                    "success",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_3F03.format(channel_name=channel.name, deleted_count=deleted_count),
                    emoji=LogEmojis.SUCCESS,
                    targets=["console", "file"],
                )
                return deleted_count
            except Exception as exc:
                await send_to_any_log(
                    "error",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_B47A.format(channel_id=channel_id, e=exc),
                    emoji=LogEmojis.ERROR,
                    targets=["console", "file"],
                )
                return None

    @classmethod
    async def get_or_upload_asset(cls, bot: discord.Client, path: str) -> Optional[str]:
        """
        Возвращает CDN URL или загружает ассет на лету, если он отсутствует в кэше.
        """
        cached_url = cls.get_asset_url(path)
        if cached_url and not cls.is_url_expired_or_near(cached_url):
            return cached_url

        norm_key = cls._normalize_key(path)
        assets_dir = Files.ASSETS_FOLDER
        
        # Ищем локальный файл
        norm_no_prefix = norm_key[len("assets/"):] if norm_key.startswith("assets/") else norm_key
        candidate_paths = [
            norm_key,
            os.path.join(assets_dir, norm_key),
            os.path.join(assets_dir, norm_no_prefix)
        ]
        
        target_file = None
        for cand in candidate_paths:
            if os.path.isfile(cand):
                target_file = cand
                break

        if not target_file:
            return None

        channel_id = getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None)
        if not channel_id or not bot:
            return None

        async with cls._sync_lock:
            # Пока эта корутина ждала lock, параллельная могла загрузить тот же asset.
            cached_url = cls.get_asset_url(norm_key)
            if cached_url and not cls.is_url_expired_or_near(cached_url):
                return cached_url
            try:
                channel = bot.get_channel(int(channel_id))
                if not channel:
                    channel = await bot.fetch_channel(int(channel_id))
                if channel:
                    if await asyncio.to_thread(os.path.getsize, target_file) > media_max_download_bytes():
                        raise ValueError(str(BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_TOO_LARGE))
                    fname = os.path.basename(target_file)
                    discord_file = await asyncio.to_thread(discord.File, target_file, filename=fname)
                    sent_msg = await channel.send(content=f"asset:{norm_key}", file=discord_file)
                    if sent_msg.attachments:
                        cdn_url = sent_msg.attachments[0].url
                        cls._cache[norm_key] = cdn_url
                        cls._cache[fname] = cdn_url
                        current_hash = await asyncio.to_thread(cls._compute_file_hash, target_file)
                        cls._metadata[norm_key] = {
                            "url": cdn_url,
                            "message_id": sent_msg.id,
                            "filename": fname,
                            "hash": current_hash
                        }
                        await cls.db.save_asset(
                            asset_key=norm_key,
                            cdn_url=cdn_url,
                            filename=fname,
                            file_hash=current_hash,
                            message_id=sent_msg.id,
                            channel_id=channel.id
                        )
                        return cdn_url
            except Exception as e:
                safe_create_task(send_to_any_log("error", BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_UPLOAD_DEMAND.format(norm_key=norm_key, e=e), emoji=LogEmojis.ERROR))

        return None

    @classmethod
    async def upload_bytes(cls, bot: discord.Client, data: bytes, filename: str, asset_key: Optional[str] = None) -> Optional[str]:
        """Загружает байты изображения в служебный канал и возвращает Discord CDN URL."""
        if not bot or not data:
            return None
        channel_id = getattr(Config, "ASSETS_STORAGE_CHANNEL_ID", None)
        if not channel_id:
            return None

        fname = os.path.basename(filename or "avatar.jpg") or "avatar.jpg"
        key = cls._normalize_key(asset_key or f"rehost/{fname}")
        if not key:
            key = f"rehost/{fname}"
        if len(data) > media_max_download_bytes():
            safe_create_task(send_to_any_log(
                "error",
                BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_UPLOAD_DEMAND.format(
                    norm_key=key, e="asset exceeds the configured media download limit"
                ),
                emoji=LogEmojis.ERROR,
            ))
            return None

        cached_url = cls.get_asset_url(key)
        if cached_url and not cls.is_url_expired_or_near(cached_url):
            return cached_url

        current_hash = hashlib.md5(data).hexdigest()
        async with cls._sync_lock:
            cached_url = cls.get_asset_url(key)
            if cached_url and not cls.is_url_expired_or_near(cached_url):
                return cached_url
            try:
                channel = bot.get_channel(int(channel_id))
                if not channel:
                    channel = await bot.fetch_channel(int(channel_id))
                if not channel:
                    return None
                discord_file = await asyncio.to_thread(
                    discord.File, io.BytesIO(data), filename=fname
                )
                sent_msg = await channel.send(content=f"asset:{key}", file=discord_file)
                if sent_msg.attachments:
                    cdn_url = sent_msg.attachments[0].url
                    cls._cache[key] = cdn_url
                    cls._cache[fname] = cdn_url
                    cls._metadata[key] = {
                        "url": cdn_url,
                        "message_id": sent_msg.id,
                        "filename": fname,
                        "hash": current_hash,
                    }
                    await cls.db.save_asset(
                        asset_key=key,
                        cdn_url=cdn_url,
                        filename=fname,
                        file_hash=current_hash,
                        message_id=sent_msg.id,
                        channel_id=channel.id,
                    )
                    return cdn_url
            except Exception as e:
                safe_create_task(send_to_any_log(
                    "error",
                    BotStrings.LOG_ASSET_DISCORDASSETSTORAGE_UPLOAD_DEMAND.format(norm_key=key, e=e),
                    emoji=LogEmojis.ERROR,
                ))
        return None

