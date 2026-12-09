# modules/integrations/vk_wall/content_processor/file_downloader.py
import io
import hashlib
import discord
from typing import Optional, Dict, Any
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from constants.base import DiscordLimits, PhotoExtensions, ContentTypes
from modules_utils.core.suppressed_log import log_suppressed_exception

class FileDownloader:
    """
    Статический класс для загрузки файлов (фото, аудио, документов) из интернета.
    НЕ должен импортировать ContentProcessor.
    """

    @staticmethod
    async def _download_single_photo_file(photo: Dict[str, Any], group_config: Dict[str, Any]) -> Optional[discord.File]:
        try:
            from modules_utils.core.url_utils import get_best_photo_url
            best_url = get_best_photo_url(photo)
            if not best_url:
                return None

            from modules_utils.net.http_client import HttpClient
            session = await HttpClient.get_session()
            async with session.get(best_url) as response:
                if response.status == 200:
                    # Превентивная проверка по заголовку Content-Length
                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        try:
                            size = int(content_length)
                            if size > DiscordLimits.MAX_FILE_SIZE:
                                await send_to_any_log("warning", BotStrings.LOG_VK_WALL_PHOTO_SIZE_HEADER_BYTES_EXCEEDS_MB.format(size=size), emoji=LogEmojis.WARNING)
                                return None
                        except ValueError as _exc:
                            log_suppressed_exception(_exc, "modules/integrations/vk_wall/content_processor/file_downloader.py:_download_single_photo_file")

                    image_data = await response.read()
                    if len(image_data) > DiscordLimits.MAX_FILE_SIZE:
                        await send_to_any_log("warning", BotStrings.LOG_VK_WALL_PHOTO_TOO_LARGE_BYTES.format(v0=len(image_data)))
                        return None
                    file_extension = best_url.split('.')[-1].split('?')[0].lower()
                    if file_extension not in PhotoExtensions.ALLOWED:
                        file_extension = PhotoExtensions.DEFAULT
                    filename = f"photo_{hashlib.md5(best_url.encode()).hexdigest()[:8]}.{file_extension}"
                    return discord.File(io.BytesIO(image_data), filename=filename)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_DOWNLOADING_PHOTO.format(v0=str(e)))
        return None

    @staticmethod
    async def _download_audio_file(audio: Dict[str, Any]) -> Optional[discord.File]:
        url = audio.get("url")
        if not url:
            return None
        try:
            from modules_utils.net.http_client import HttpClient
            session = await HttpClient.get_session()
            async with session.get(url) as response:
                if response.status != 200:
                    return None
                
                # Превентивная проверка по заголовку Content-Length
                content_length = response.headers.get("Content-Length")
                if content_length:
                    try:
                        size = int(content_length)
                        if size > DiscordLimits.MAX_FILE_SIZE:
                            await send_to_any_log("warning", BotStrings.LOG_VK_WALL_AUDIO_SIZE_HEADER_BYTES_EXCEEDS_MB.format(size=size), emoji=LogEmojis.WARNING)
                            return None
                    except ValueError as _exc:
                        log_suppressed_exception(_exc, "modules/integrations/vk_wall/content_processor/file_downloader.py:_download_audio_file")

                data = await response.read()
                if len(data) > DiscordLimits.MAX_FILE_SIZE:
                    await send_to_any_log("warning", BotStrings.LOG_VK_WALL_AUDIO_EXCEEDS_MB_BYTES.format(v0=len(data)))
                    return None
                filename = f"{audio['artist']} - {audio['title']}.mp3"
                return discord.File(io.BytesIO(data), filename)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_DOWNLOADING_AUDIO.format(v0=str(e)))
            return None

    @staticmethod
    async def _download_doc_file(doc: Dict[str, Any]) -> Optional[discord.File]:
        url = doc.get("url")
        if not url:
            return None
        try:
            from modules_utils.net.http_client import HttpClient
            session = await HttpClient.get_session()
            async with session.get(url) as response:
                if response.status != 200:
                    return None

                # Превентивная проверка по заголовку Content-Length
                content_length = response.headers.get("Content-Length")
                if content_length:
                    try:
                        size = int(content_length)
                        if size > DiscordLimits.MAX_FILE_SIZE:
                            await send_to_any_log("warning", BotStrings.LOG_VK_WALL_DOCUMENT_SIZE_HEADER_BYTES_EXCEEDS_MB.format(size=size), emoji=LogEmojis.WARNING)
                            return None
                    except ValueError as _exc:
                        log_suppressed_exception(_exc, "modules/integrations/vk_wall/content_processor/file_downloader.py:_download_doc_file")

                data = await response.read()
                if len(data) > DiscordLimits.MAX_FILE_SIZE:
                    await send_to_any_log("warning", BotStrings.LOG_VK_WALL_DOCUMENT_EXCEEDS_MB_BYTES.format(v0=len(data)))
                    return None
                filename = f"{doc['title']}.{doc['ext']}"
                return discord.File(io.BytesIO(data), filename)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_DOWNLOADING_DOCUMENT.format(v0=str(e)))
            return None

    @staticmethod
    async def _download_video_file(video: Dict[str, Any]) -> Optional[discord.File]:
        """Пытается скачать видеофайл. Если нет прямой ссылки или файл > 25 МБ, возвращает None."""
        files = video.get("files")
        url = None
        if isinstance(files, dict):
            # Перебираем разрешения в порядке убывания качества, чтобы получить лучшую прямую ссылку
            for quality in ["mp4_1080", "mp4_720", "mp4_480", "mp4_360", "mp4_240"]:
                if quality in files:
                    url = files[quality]
                    break
        if not url:
            # Fallback к основному url, если он не содержит iframe-страниц
            url = video.get("url") or video.get("player")
            if url and "video_ext.php" in url:
                url = None

        if not url:
            return None

        try:
            from modules_utils.net.http_client import HttpClient
            session = await HttpClient.get_session()
            async with session.get(url) as response:
                if response.status != 200:
                    return None

                # Превентивная проверка по заголовку Content-Length до чтения данных в память
                content_length = response.headers.get("Content-Length")
                if content_length:
                    try:
                        size = int(content_length)
                        if size > DiscordLimits.MAX_FILE_SIZE:
                            await send_to_any_log("warning", BotStrings.LOG_VK_WALL_VIDEO_EXCEEDS_MB_BYTES_DOWNLOAD_CANCELLED.format(v0=video.get('title', 'Untitled'), size=size), emoji=LogEmojis.WARNING)
                            return None
                    except ValueError as _exc:
                        log_suppressed_exception(_exc, "modules/integrations/vk_wall/content_processor/file_downloader.py:_download_video_file")

                data = await response.read()
                if len(data) > DiscordLimits.MAX_FILE_SIZE:
                    await send_to_any_log("warning", BotStrings.LOG_VK_WALL_VIDEO_EXCEEDS_MB_BYTES_FALLING_BACK.format(v0=video.get('title', 'Untitled'), v1=len(data)), emoji=LogEmojis.WARNING)
                    return None

                title = video.get("title", f"video_{video.get('id', 'unknown')}")
                import re
                filename = re.sub(r'[\\/*?:"<>|]', "", title)
                filename = filename.strip() or f"video_{video.get('id', 'unknown')}"
                if not filename.lower().endswith(".mp4"):
                    filename += ".mp4"

                return discord.File(io.BytesIO(data), filename)
        except Exception as e:
            await send_to_any_log("error", BotStrings.LOG_VK_WALL_ERROR_DOWNLOADING_VIDEO.format(v0=str(e)))
            return None

    @staticmethod
    async def download_file_by_type(att: Dict[str, Any], att_type: str) -> Optional[discord.File]:
        """Унифицированный метод для загрузки файла по типу вложения."""
        if att_type == ContentTypes.AUDIO:
            return await FileDownloader._download_audio_file(att["audio"])
        elif att_type == ContentTypes.DOC:
            return await FileDownloader._download_doc_file(att["doc"])
        elif att_type == ContentTypes.PHOTO:
            return await FileDownloader._download_single_photo_file(att["photo"], {})
        elif att_type == ContentTypes.VIDEO:
            return await FileDownloader._download_video_file(att["video"])
        else:
            await send_to_any_log("warning", BotStrings.LOG_VK_WALL_FILE_DOWNLOAD_TYPE_NOT_SUPPORTED.format(att_type=att_type))
            return None