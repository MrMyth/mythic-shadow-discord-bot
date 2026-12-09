# modules/discord_features/management/channel_notify/cog.py
from __future__ import annotations
import asyncio
from collections import deque
from typing import Optional, List, Dict, Any, Set, Union

import discord
from discord import app_commands
from discord.ext import commands

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis, Emojis
from constants.strings import BotStrings
from modules.discord_features.management.channel_notify.config import ChannelNotifyConfigManager
from modules.discord_features.management.channel_notify.embeds import (
    build_status_embed,
)
from modules.discord_features.management.channel_notify.dispatcher import ChannelNotifyDispatcher
from modules.discord_features.management.channel_notify.handler import ChannelNotifyHandler
from modules.discord_features.management.channel_notify.views import (
    ChannelNotifyControlView,
)
from modules_utils.system.runtime_state import get_runtime_state_store
from modules_utils.core.suppressed_log import log_suppressed_exception


class ChannelNotifyModule(commands.Cog):
    """
    Модуль уведомлений каналов (Пинг новостей / цепочки авто-упоминаний):
    Отслеживает входящие сообщения в настроенных каналах от ботов,
    вебхуков или новостных трансляций (crossposted с других серверов).
    При появлении новости или сообщения бота отправляет в этот же канал
    упоминание указанной роли и заданный текст.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.config_manager = ChannelNotifyConfigManager()
        self.dispatcher = ChannelNotifyDispatcher(self)
        self.handler = ChannelNotifyHandler(self)

        # Защита от рекурсии и повторов отправленных уведомлений
        self._sent_notification_ids: Set[int] = set()
        self._sent_queue: deque = deque(maxlen=5000)
        # Дедуп доставки живёт отдельно для каждой цепочки: успех одной цепочки
        # не должен подавлять повторную попытку другой.
        self._chain_delivered_keys: Set[tuple[str, int]] = set()
        self._chain_delivered_queue: deque = deque(maxlen=5000)
        # Персистентная дедупликация переживает рестарты (TTL ограничивает рост БД).
        self._runtime_state = get_runtime_state_store()
        self._dedup_ttl_seconds = 2 * 24 * 3600

        # Таймстемпы кулдаунов цепочек: chain_id -> float
        self._last_trigger_times: Dict[str, float] = {}
        self._chain_dispatch_locks: Dict[str, asyncio.Lock] = {}

        # Дебаунс для пакетов сообщений (когда бот присылает несколько сообщений подряд):
        # key: f"{chain_id}:{channel_id}"
        self._debounce_tasks: Dict[str, asyncio.Task] = {}
        self._debounce_messages: Dict[str, discord.Message] = {}
        self._debounce_message_ids: Dict[str, List[int]] = {}
        self._debounce_latest_times: Dict[str, float] = {}

        # Статистика
        self.notifications_sent_count: int = 0
        self.is_running: bool = False

    @property
    def config_file(self) -> str:
        return self.config_manager.config_file

    @property
    def config_folder(self) -> str:
        return self.config_manager.config_folder

    @property
    def module_config(self) -> Dict[str, Any]:
        return self.config_manager.module_config

    @module_config.setter
    def module_config(self, value: Dict[str, Any]):
        self.config_manager.module_config = value

    @property
    def chains(self) -> List[Dict[str, Any]]:
        return self.config_manager.chains

    @chains.setter
    def chains(self, value: List[Dict[str, Any]]):
        self.config_manager.chains = value

    @property
    def _channel_chains(self) -> Dict[int, List[Dict[str, Any]]]:
        return self.config_manager._channel_chains

    @_channel_chains.setter
    def _channel_chains(self, value: Dict[int, List[Dict[str, Any]]]):
        self.config_manager._channel_chains = value

    def _load_config(self):
        self.config_manager.load_config()

    async def _load_config_async(self):
        await self.config_manager.load_config_async()

    async def _save_config_async(self):
        await self.config_manager.save_config_async()

    # =========================================================================
    # ЖИЗНЕННЫЙ ЦИКЛ МОДУЛЯ
    # =========================================================================

    async def start(self):
        """Запуск модуля."""
        if self.is_running:
            return
        self.is_running = True
        enabled = self.module_config.get("enabled", True)
        active_chains = sum(1 for c in self.chains if c.get("enabled", True))
        status_txt = str(BotStrings.CN_STATUS_ON_LOG) if enabled else str(BotStrings.CN_STATUS_OFF_LOG)
        await send_to_any_log(
            "info",
            BotStrings.LOG_CHANNEL_NOTIFY_CHANNELNOTIFY.format(status_txt=status_txt, active_chains=active_chains, v0=len(self.chains)),
            emoji=LogEmojis.STARTUP
        )

    async def stop(self):
        """Остановка модуля."""
        if not self.is_running:
            return
        self.is_running = False

        # Отменяем незавершенные дебаунс-задачи
        for task in list(self._debounce_tasks.values()):
            if task and not task.done():
                task.cancel()
        self._debounce_tasks.clear()
        self._debounce_messages.clear()
        self._debounce_message_ids.clear()
        self._debounce_latest_times.clear()

        await send_to_any_log("info", BotStrings.LOG_CHANNEL_NOTIFY_CHANNELNOTIFY_E919, emoji=LogEmojis.SHUTDOWN)

    async def cog_unload(self):
        """Вызывается при выгрузке кога."""
        await self.stop()

    # =========================================================================
    # ОБРАБОТЧИК СООБЩЕНИЙ
    # =========================================================================

    async def _remember_runtime_dedup(self, namespace: str, msg_id: int) -> bool:
        """True если ID новый; при ошибке БД не блокируем обработку."""
        try:
            await self._runtime_state.init_db()
            return await self._runtime_state.mark_seen(namespace, str(int(msg_id)), self._dedup_ttl_seconds)
        except Exception as e:
            from modules_utils.core.suppressed_log import log_suppressed_exception
            log_suppressed_exception(e, "channel_notify/_remember_runtime_dedup")
            return True

    async def _is_runtime_dedup_seen(self, namespace: str, msg_id: int) -> bool:
        try:
            await self._runtime_state.init_db()
            return await self._runtime_state.has_seen(namespace, str(int(msg_id)))
        except Exception:
            return False

    async def should_track_sent_notification(self, msg_id: int) -> bool:
        if msg_id in self._sent_notification_ids:
            return False
        if await self._is_runtime_dedup_seen("channel_notify:sent", msg_id):
            self._mark_sent_notification_local(msg_id)
            return False
        self._mark_sent_notification_local(msg_id)
        return await self._remember_runtime_dedup("channel_notify:sent", msg_id)

    def get_chain_dispatch_lock(self, chain_id: str) -> asyncio.Lock:
        chain_id = str(chain_id)
        lock = self._chain_dispatch_locks.get(chain_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chain_dispatch_locks[chain_id] = lock
        return lock

    @staticmethod
    def _chain_dedup_namespace(chain_id: str) -> str:
        return f"channel_notify:delivered:{chain_id}"

    def _mark_chain_delivered_local(self, chain_id: str, msg_id: int) -> None:
        key = (str(chain_id), int(msg_id))
        if key in self._chain_delivered_keys:
            return
        if len(self._chain_delivered_queue) >= self._chain_delivered_queue.maxlen:
            oldest = self._chain_delivered_queue.popleft()
            self._chain_delivered_keys.discard(oldest)
        self._chain_delivered_queue.append(key)
        self._chain_delivered_keys.add(key)

    async def should_process_chain_message(self, chain_id: str, msg_id: int) -> bool:
        """Проверяет дедуп конкретной цепочки, не помечая сообщение доставленным."""
        key = (str(chain_id), int(msg_id))
        if key in self._chain_delivered_keys:
            return False
        namespace = self._chain_dedup_namespace(str(chain_id))
        if await self._is_runtime_dedup_seen(namespace, msg_id):
            self._mark_chain_delivered_local(str(chain_id), msg_id)
            return False
        return True

    async def mark_chain_message_delivered(self, chain_id: str, msg_id: int) -> None:
        """Фиксирует состояние только после подтверждённой отправки цепочки."""
        chain_id = str(chain_id)
        self._mark_chain_delivered_local(chain_id, msg_id)
        await self._remember_runtime_dedup(self._chain_dedup_namespace(chain_id), msg_id)

    def _mark_sent_notification_local(self, msg_id: int):
        """Локальный кэш отправленных ботом уведомлений (анти-рекурсия в процессе)."""
        if msg_id not in self._sent_notification_ids:
            if len(self._sent_queue) >= self._sent_queue.maxlen:
                oldest = self._sent_queue.popleft()
                self._sent_notification_ids.discard(oldest)
            self._sent_queue.append(msg_id)
            self._sent_notification_ids.add(msg_id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self.handler.handle_message(message)

    # =========================================================================
    # ФОРМИРОВАНИЕ EMBED ДЛЯ СТАТУСА
    # =========================================================================

    def get_status_embed(self, guild: Optional[discord.Guild] = None) -> discord.Embed:
        """Формирует Embed со списком цепочек и текущим состоянием модуля."""
        enabled = self.module_config.get("enabled", True)
        return build_status_embed(enabled, self.chains, self.notifications_sent_count, guild, self.module_config)

    # =========================================================================
    # СЛЭШ-КОМАНДЫ (APP COMMANDS)
    # =========================================================================

    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    class ChannelNotifyGroup(app_commands.Group, name="channel_notify", description=str(BotStrings.HELP_DESC_CN_GROUP)):
        pass

    channel_notify_group = ChannelNotifyGroup()

    @channel_notify_group.command(name="status", description=str(BotStrings.HELP_DESC_CN_STATUS))
    async def status_command(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        embed = self.get_status_embed(interaction.guild)
        view = ChannelNotifyControlView(self)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @channel_notify_group.command(name="toggle", description=str(BotStrings.HELP_DESC_CN_TOGGLE))
    async def toggle_command(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        curr = self.module_config.get("enabled", True)
        self.module_config["enabled"] = not curr
        try:
            await self._save_config_async()
        except Exception as exc:
            self.module_config["enabled"] = curr
            log_suppressed_exception(exc, "channel_notify:toggle_command")
            await interaction.response.send_message(
                f"{Emojis.FAILURE} {BotStrings.CN_CONFIG_SAVE_FAILED}",
                ephemeral=True,
            )
            return

        status_text = str(BotStrings.AP_STATUS_ON) if self.module_config["enabled"] else str(BotStrings.AP_STATUS_OFF)
        await interaction.response.send_message(str(BotStrings.CN_TOGGLE_NOW).format(status=status_text), ephemeral=True)

    @channel_notify_group.command(name="reload", description=str(BotStrings.HELP_DESC_CN_RELOAD))
    async def reload_command(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        await self._load_config_async()
        embed = self.get_status_embed(interaction.guild)
        await interaction.response.send_message(f"{Emojis.SUCCESS} {BotStrings.CN_RELOAD_OK}", embed=embed, ephemeral=True)

    @channel_notify_group.command(name="test", description=str(BotStrings.HELP_DESC_CN_TEST))
    @app_commands.describe(channel=str(BotStrings.CN_PARAM_CHANNEL))
    async def test_command(self, interaction: discord.Interaction, channel: Union[discord.TextChannel, discord.Thread]):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(f"{Emojis.FAILURE} {BotStrings.AP_ERR_NO_PERMS}", ephemeral=True)
            return

        matching_chains = self._channel_chains.get(channel.id, [])
        if not matching_chains:
            await interaction.response.send_message(
                str(BotStrings.CN_TEST_NO_CHAINS).format(channel_id=channel.id),
                ephemeral=True
            )
            return

        chain = matching_chains[0]
        role_ids = chain.get("role_ids", [])
        mentions = []
        for r in role_ids:
            if isinstance(r, int) or (isinstance(r, str) and str(r).isdigit()):
                mentions.append(f"<@&{r}>")
            else:
                mentions.append(str(r))
        roles_str = " ".join(mentions).strip()
        msg_text = (chain.get("message") or "").strip()
        if "{role}" in msg_text or "{roles}" in msg_text:
            test_content = msg_text.replace("{role}", roles_str).replace("{roles}", roles_str)
        elif roles_str:
            test_content = f"{roles_str} {msg_text}" if msg_text else roles_str
        else:
            test_content = msg_text or str(BotStrings.CN_TEST_DEFAULT)

        test_content = test_content.replace("{channel}", f"<#{channel.id}>")
        test_content = test_content.replace("{author}", str(BotStrings.CN_TEST_AUTHOR))
        test_content = test_content.replace("{guild}", interaction.guild.name if interaction.guild else "")
        test_content = test_content.replace("{jump_url}", "https://discord.com")

        try:
            sent = await channel.send(
                content=str(BotStrings.CN_TEST_PREFIX).format(content=test_content),
                allowed_mentions=discord.AllowedMentions(roles=True, users=True, everyone=True)
            )
            self._mark_sent_notification_local(sent.id)
            await interaction.response.send_message(f"{Emojis.SUCCESS} {str(BotStrings.CN_TEST_SENT).format(channel_id=channel.id)}", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"{Emojis.FAILURE} {str(BotStrings.CN_TEST_ERROR).format(error=e)}", ephemeral=True)

    # =========================================================================
    # ПРЕФИКСНЫЕ КОМАНДЫ (FALLBACK)
    # =========================================================================

    @commands.command(name="channel_notify", aliases=["news_ping"])
    @commands.has_permissions(administrator=True)
    async def prefix_status(self, ctx: commands.Context):
        """Показать статус модуля через префиксную команду."""
        embed = self.get_status_embed(ctx.guild)
        view = ChannelNotifyControlView(self)
        await ctx.reply(embed=embed, view=view)


async def setup(bot: commands.Bot):
    cog = ChannelNotifyModule(bot)
    await bot.add_cog(cog)
    # hasattr-фолбэк удалён: bot — чистый commands.Bot, атрибут никогда не существовал.
    if hasattr(bot, "app") and bot.app:
        bot.app.channel_notify_module = cog
