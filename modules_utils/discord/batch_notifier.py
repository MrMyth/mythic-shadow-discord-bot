# modules_utils/discord/batch_notifier.py
import asyncio
import time
from typing import Dict, Any, Optional
import discord

from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception


def _safe_debounce(raw, default: float = 10.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if val < 0:
        return 0.0
    return val


class BatchNotificationManager:
    """
    Менеджер группировки и отложенных уведомлений (debounce) для Discord:
    Предотвращает спам упоминаниями ролей, когда подряд публикуется несколько
    сообщений (постов VK или карточек Trello).
    Публикует весь контент без пинга роли, а затем отправляет ровно одно
    упоминание роли отдельным сообщением с настраиваемым в JSON текстом.
    """

    def __init__(self):
        # key -> asyncio.Task
        self._tasks: Dict[str, asyncio.Task] = {}
        # key -> float (время последнего добавления)
        self._latest_times: Dict[str, float] = {}
        # key -> int (количество элементов в пачке)
        self._counts: Dict[str, int] = {}
        # key -> dict с контекстом отправки
        self._contexts: Dict[str, Dict[str, Any]] = {}
        # key -> номер поколения воркера (защита от устаревших перезапусков)
        self._generations: Dict[str, int] = {}

    def format_notification_text(
        self,
        template: Optional[str],
        role_id: Optional[Any],
        name: str,
        count: int,
        default_template: str,
        channel_id: Optional[Any] = None
    ) -> str:
        """
        Формирует текст отдельного уведомления с подстановкой:
        {role}, {roles}, {name}, {count}, {channel}.
        Если {role} отсутствует в шаблоне, автоматически добавляет упоминание в начало.
        """
        role_str = f"<@&{role_id}>" if role_id else ""
        raw_text = (template or default_template or "").strip()

        if "{role}" in raw_text or "{roles}" in raw_text:
            formatted = raw_text.replace("{role}", role_str).replace("{roles}", role_str)
        elif role_str:
            if raw_text:
                formatted = f"{role_str} {raw_text}"
            else:
                formatted = role_str
        else:
            formatted = raw_text

        formatted = formatted.replace("{name}", str(name or ""))
        formatted = formatted.replace("{count}", str(count))
        if channel_id:
            formatted = formatted.replace("{channel}", f"<#{channel_id}>")

        # Очистка возможных двойных пробелов
        while "  " in formatted:
            formatted = formatted.replace("  ", " ")

        return formatted.strip()

    async def record_vk_event(
        self,
        group_config: Dict[str, Any],
        discord_bot: Any,
        post_id: Optional[Any] = None
    ) -> None:
        """Регистрирует отправленный пост VK и запускает/продлевает окно debounce."""
        channel_id = str(group_config.get("discord_channel_id", ""))
        group_id = str(group_config.get("platform_id") or group_config.get("name", "vk"))
        key = f"vk:{group_id}:{channel_id}"

        debounce = _safe_debounce(group_config.get("debounce_seconds", 10.0))
        now = time.time()

        if key in self._tasks:
            self._counts[key] = self._counts.get(key, 0) + 1
            self._latest_times[key] = now
            if key in self._contexts:
                self._contexts[key]["last_post_id"] = post_id
            return

        if key not in self._contexts:
            self._counts[key] = 1
            self._contexts[key] = {
                "type": "vk",
                "group_config": group_config,
                "discord_bot": discord_bot,
                "channel_id": channel_id,
                "last_post_id": post_id,
                "name": group_config.get("name", "VK"),
                "role_id": group_config.get("role_id"),
                "debounce": debounce,
            }
        else:
            self._counts[key] = self._counts.get(key, 0) + 1
            self._contexts[key].update({
                "group_config": group_config,
                "discord_bot": discord_bot,
                "last_post_id": post_id,
                "debounce": debounce,
            })
        self._latest_times[key] = now
        self._generations[key] = self._generations.get(key, 0) + 1

        if debounce > 0:
            self._tasks[key] = safe_create_task(
                self._debounce_worker(key, debounce, generation=self._generations[key])
            )
        else:
            # Мгновенная отправка при debounce=0. Пока идёт dispatch, может
            # прийти новое событие; оно останется в той же пачке.
            await self._dispatch_immediate(key, self._generations[key])

    async def record_trello_event(
        self,
        board_config: Dict[str, Any],
        channel: Any,
        count: int = 1,
        last_message: Optional[discord.Message] = None
    ) -> None:
        """Регистрирует отправленные карточки Trello и запускает/продлевает окно debounce."""
        channel_id = str(getattr(channel, "id", board_config.get("channel_id", "")))
        board_name = str(board_config.get("screen_name") or board_config.get("shortlink") or "trello")
        key = f"trello:{board_name}:{channel_id}"

        debounce = _safe_debounce(board_config.get("debounce_seconds", 10.0))
        now = time.time()

        if key in self._tasks:
            self._counts[key] = self._counts.get(key, 0) + max(1, count)
            self._latest_times[key] = now
            if key in self._contexts and last_message:
                self._contexts[key]["last_message"] = last_message
            return

        if key not in self._contexts:
            self._counts[key] = max(1, count)
            self._contexts[key] = {
                "type": "trello",
                "board_config": board_config,
                "channel": channel,
                "channel_id": channel_id,
                "last_message": last_message,
                "name": board_config.get("name", "Trello"),
                "role_id": board_config.get("mention_role_id"),
                "debounce": debounce,
            }
        else:
            self._counts[key] = self._counts.get(key, 0) + max(1, count)
            self._contexts[key].update({
                "board_config": board_config,
                "channel": channel,
                "last_message": last_message or self._contexts[key].get("last_message"),
                "debounce": debounce,
            })
        self._latest_times[key] = now
        self._generations[key] = self._generations.get(key, 0) + 1

        if debounce > 0:
            self._tasks[key] = safe_create_task(
                self._debounce_worker(key, debounce, generation=self._generations[key])
            )
        else:
            # Мгновенная отправка при debounce=0 (см. комментарий в record_vk_event).
            await self._dispatch_immediate(key, self._generations[key])

    def _clear_key(self, key: str) -> None:
        """Полностью сбрасывает состояние пачки (только когда отправка подтверждена)."""
        self._tasks.pop(key, None)
        self._contexts.pop(key, None)
        self._latest_times.pop(key, None)
        self._counts.pop(key, None)
        self._generations.pop(key, None)

    async def _dispatch_immediate(self, key: str, generation: int) -> None:
        """Отправляет пачку без ожидания, сохраняя неудачную отправку для повтора."""
        dispatch_task = asyncio.current_task()
        if dispatch_task is not None:
            # События во время await дополняют текущую пачку, а не запускают
            # конкурирующую отправку с тем же ключом.
            self._tasks[key] = dispatch_task
        try:
            ctx = self._contexts.get(key)
            if ctx:
                if ctx.get("type") == "vk":
                    await self._dispatch_vk_notification(key)
                elif ctx.get("type") == "trello":
                    await self._dispatch_trello_notification(key)
        finally:
            if dispatch_task is not None and self._tasks.get(key) is dispatch_task:
                self._tasks.pop(key, None)

        if self._generations.get(key) != generation:
            return
        if self._counts.get(key, 0) > 0 and self._contexts.get(key):
            # Не теряем pending-счётчик при debounce=0 и не зацикливаем немедленные
            # попытки: следующий воркер делает паузу перед повторной отправкой.
            self._latest_times[key] = time.time()
            self._tasks[key] = safe_create_task(
                self._debounce_worker(key, 1.0, generation=generation)
            )
        else:
            self._clear_key(key)

    async def _debounce_worker(
        self,
        key: str,
        debounce_seconds: float,
        max_wait: float = 60.0,
        generation: Optional[int] = None,
    ) -> None:
        """Ожидает завершения пачки сообщений и отправляет одно сводное уведомление.

        Контекст и номер поколения живут дольше самой задачи: если события пришли
        во время await dispatch (счётчик уже забран и начат с нуля), воркер
        перезапускается с тем же контекстом и отправляет накопленный счётчик.
        """
        start_time = time.time()
        cancelled = False
        stale = False
        try:
            while True:
                if generation is not None and self._generations.get(key) != generation:
                    # Новый вызов record_* уже создал свежий воркер: этот
                    # устарел и не должен перезапускаться в finally.
                    stale = True
                    return
                latest = self._latest_times.get(key, start_time)
                now = time.time()
                remaining = (latest + debounce_seconds) - now
                total_elapsed = now - start_time

                if total_elapsed >= max_wait or remaining <= 0:
                    break

                sleep_chunk = min(remaining, 1.0)
                if sleep_chunk <= 0:
                    break
                await asyncio.sleep(sleep_chunk)

            ctx = self._contexts.get(key)
            if not ctx:
                return
            if generation is not None and self._generations.get(key) != generation:
                stale = True
                return

            event_type = ctx.get("type")
            if event_type == "vk":
                await self._dispatch_vk_notification(key)
            elif event_type == "trello":
                await self._dispatch_trello_notification(key)

        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as e:
            await send_to_any_log(
                "error",
                BotStrings.LOG_BATCH_NOTIFIER_BATCH_NOTIFIER_DEBOUNCE_WORKER.format(key=key, e=e),
                emoji=LogEmojis.ERROR
            )
        finally:
            if cancelled:
                # Keep pending counts and context for a later event/restart of the
                # manager. A cancelled in-flight dispatch restores its own count.
                if self._tasks.get(key) is asyncio.current_task():
                    self._tasks.pop(key, None)
            elif stale:
                # The replacement worker owns this key.
                pass
            elif self._counts.get(key, 0) > 0 and self._contexts.get(key):
                self._latest_times[key] = time.time()
                self._tasks[key] = safe_create_task(
                    self._debounce_worker(key, debounce_seconds, max_wait, generation=generation)
                )
            else:
                self._clear_key(key)

    async def _dispatch_vk_notification(self, key: str) -> None:
        """Отправляет отдельное уведомление для VK Wall."""
        ctx = self._contexts.get(key)
        if not ctx:
            return

        # Забираем счётчик: события, пришедшие во время отправки, инкрементируются
        # с нуля и не смешиваются с уже отправленным числом.
        count = self._counts.pop(key, 1)
        group_config = ctx["group_config"]
        discord_bot = ctx["discord_bot"]
        channel_id = ctx["channel_id"]
        role_id = ctx.get("role_id")
        name = ctx.get("name", "VK")

        template = group_config.get("notification_message") or group_config.get("notification_text")
        default_tpl = str(BotStrings.BATCH_NOTIFY_VK_MULTIPLE if count > 1 else BotStrings.BATCH_NOTIFY_VK_SINGLE)

        formatted_content = self.format_notification_text(
            template=template,
            role_id=role_id,
            name=name,
            count=count,
            default_template=default_tpl,
            channel_id=channel_id
        )

        screen_name = group_config.get("platform_id")
        try:
            result = await discord_bot.send_message_async(
                screen_name=screen_name,
                message_data={"content": formatted_content},
                config=group_config,
                return_message=True,
            )
        except asyncio.CancelledError:
            self._counts[key] = self._counts.get(key, 0) + count
            raise
        except Exception as e:
            self._counts[key] = self._counts.get(key, 0) + count
            await send_to_any_log(
                "error",
                BotStrings.LOG_BATCH_NOTIFIER_BATCH_NOTIFIER_VK.format(name=name, e=e),
                emoji=LogEmojis.ERROR
            )
            return

        # return_message=True даёт объект отправленного сообщения. None/False
        # не подтверждают доставку и не должны очищать pending-счётчик.
        if not result:
            self._counts[key] = self._counts.get(key, 0) + count
            await send_to_any_log(
                "error",
                BotStrings.LOG_BATCH_NOTIFIER_BATCH_NOTIFIER_VK.format(name=name, e="send returned no message"),
                emoji=LogEmojis.ERROR
            )
            return

        ch_repr = f"<#{channel_id}>" if channel_id else str(BotStrings.LOG_CHANNEL_UNSPECIFIED)
        try:
            await send_to_any_log(
                "success",
                BotStrings.LOG_BATCH_NOTIFIER_VK.format(ch_repr=ch_repr, count=count, name=name),
                emoji=LogEmojis.SUCCESS
            )
        except Exception as e:
            log_suppressed_exception(e, "batch_notifier:_dispatch_vk_notification:success_log")

    async def _dispatch_trello_notification(self, key: str) -> None:
        """Отправляет отдельное уведомление для Trello."""
        ctx = self._contexts.get(key)
        if not ctx:
            return

        count = self._counts.pop(key, 1)
        board_config = ctx["board_config"]
        channel = ctx["channel"]
        channel_id = ctx["channel_id"]
        role_id = ctx.get("role_id")
        name = ctx.get("name", "Trello")
        last_msg = ctx.get("last_message")

        template = board_config.get("notification_message") or board_config.get("notification_text")
        default_tpl = str(BotStrings.TRELLO_DEFAULT_NOTIFICATION)

        formatted_content = self.format_notification_text(
            template=template,
            role_id=role_id,
            name=name,
            count=count,
            default_template=default_tpl,
            channel_id=channel_id
        )

        sent_msg = None
        try:
            reply_mode = bool(board_config.get("reply_to_message", False))
            if reply_mode and last_msg and hasattr(last_msg, "reply"):
                try:
                    sent_msg = await last_msg.reply(content=formatted_content, mention_author=True)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    sent_msg = await channel.send(content=formatted_content)
            else:
                sent_msg = await channel.send(content=formatted_content)
        except asyncio.CancelledError:
            self._counts[key] = self._counts.get(key, 0) + count
            raise
        except Exception as e:
            self._counts[key] = self._counts.get(key, 0) + count
            await send_to_any_log(
                "error",
                BotStrings.LOG_BATCH_NOTIFIER_BATCH_NOTIFIER_TRELLO.format(name=name, e=e),
                emoji=LogEmojis.ERROR
            )
            return

        if not sent_msg:
            self._counts[key] = self._counts.get(key, 0) + count
            await send_to_any_log(
                "error",
                BotStrings.LOG_BATCH_NOTIFIER_BATCH_NOTIFIER_TRELLO.format(name=name, e="send returned no message"),
                emoji=LogEmojis.ERROR
            )
            return

        ch_repr = f"<#{channel_id}>" if channel_id else str(BotStrings.LOG_CHANNEL_UNSPECIFIED)
        try:
            await send_to_any_log(
                "success",
                BotStrings.LOG_BATCH_NOTIFIER_TRELLO.format(ch_repr=ch_repr, count=count, name=name),
                emoji=LogEmojis.SUCCESS
            )
        except Exception as e:
            log_suppressed_exception(e, "batch_notifier:_dispatch_trello_notification:success_log")


# Синглтон для использования в модулях
batch_notifier = BatchNotificationManager()
