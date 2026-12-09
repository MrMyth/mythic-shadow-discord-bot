# modules/discord_features/moderation/protection/embeds.py
from __future__ import annotations
from typing import List, Optional, Any
import discord
from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
from settings.config import Config
from settings.data_files import Files
from modules.discord_features.moderation.protection.config import ProtectionConfigManager


class ProtectionEmbedBuilder:
    """Генератор информационных Embed сообщений для модуля защиты каналов."""

    @staticmethod
    def _format_channel_line(bot: Any, ch_id: int, is_overridden_exception: bool = False) -> str:
        ch = bot.get_channel(ch_id)
        if ch:
            line = f"• <#{ch_id}> (`{ch_id}`)"
        else:
            line = str(BotStrings.PROTECTION_CHANNEL_NOT_FOUND.format(ch_id=ch_id))
        if is_overridden_exception:
            line += f" {Emojis.WARNING}{BotStrings.PROTECTION_EXCEPTION_OVERRIDE}"
        return line

    @staticmethod
    def _add_chunked_fields(
        target_embed: discord.Embed,
        field_title: str,
        lines: List[str],
        empty_msg: Optional[str] = None
    ):
        if empty_msg is None:
            empty_msg = str(BotStrings.PROTECTION_NO_CHANNELS)
        if not lines:
            target_embed.add_field(name=field_title, value=empty_msg, inline=False)
            return

        chunks = []
        current_chunk = []
        current_len = 0
        for line in lines:
            if current_len + len(line) + 1 > 950:
                chunks.append("\n".join(current_chunk))
                current_chunk = [line]
                current_len = len(line)
            else:
                current_chunk.append(line)
                current_len += len(line) + 1
        if current_chunk:
            chunks.append("\n".join(current_chunk))

        for idx, chunk in enumerate(chunks):
            name = field_title if idx == 0 else str(BotStrings.PROTECTION_FIELD_CONTINUATION.format(field_title=field_title, page=idx + 1))
            target_embed.add_field(name=name, value=chunk, inline=False)

    @classmethod
    def build_protected_text_embeds(
        cls,
        bot: Any,
        config_manager: ProtectionConfigManager,
        guild: Optional[discord.Guild] = None
    ) -> List[discord.Embed]:
        """Формирует список Embed со списком защищенных текстовых каналов, автозащиты и исключений."""
        color = parse_color_to_int(Config.EMBED_COLOR, 0x57F287 if config_manager.enabled else 0xED4245)

        effective_protected = (config_manager.protected_channels | config_manager.auto_protected_channels) - config_manager.unprotected_channels

        status_text = f"{BotStrings.PROTECTION_STATUS_ON} {Emojis.SUCCESS}" if config_manager.enabled else f"{BotStrings.PROTECTION_STATUS_OFF} {Emojis.ERROR}"
        mode_text = (
            f"{BotStrings.PROTECTION_MODE_BLOCK} {Emojis.LOCK}"
            if config_manager.block_sending_instead_of_delete
            else f"{BotStrings.PROTECTION_MODE_DELETE} {Emojis.TRASH}"
        )
        everyone_text = f"{BotStrings.PROTECTION_EVERYONE_ON} {Emojis.SHIELD}" if config_manager.protect_everyone_here_mentions else f"{BotStrings.PROTECTION_EVERYONE_OFF} {Emojis.DISABLED_CIRCLE}"

        desc = str(BotStrings.PROTECTION_TEXT_DESC.format(
            status=status_text,
            mode=mode_text,
            everyone=everyone_text,
            count=len(effective_protected),
        ))

        embed = discord.Embed(
            title=f"{Emojis.SHIELD} {BotStrings.PROTECTION_TEXT_TITLE}",
            description=desc,
            color=color,
            timestamp=discord.utils.utcnow()
        )
        embed.set_footer(text=str(BotStrings.DEFAULT_FOOTER_TEXT))
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.CHANNEL_PROTECTION_LIST_PATH, nested_key=""),
            keep_footer_text=True,
        )

        # 1. Ручная защита
        manual_lines = []
        for ch_id in sorted(config_manager.protected_channels):
            is_overridden = ch_id in config_manager.unprotected_channels
            manual_lines.append(cls._format_channel_line(bot, ch_id, is_overridden_exception=is_overridden))

        manual_title = f"{Emojis.PIN} {BotStrings.PROTECTION_MANUAL_TITLE.format(count=len(config_manager.protected_channels))}"
        cls._add_chunked_fields(embed, manual_title, manual_lines)

        # 2. Автоматическая защита
        auto_lines = []
        for ch_id in sorted(config_manager.auto_protected_channels):
            is_overridden = ch_id in config_manager.unprotected_channels
            auto_lines.append(cls._format_channel_line(bot, ch_id, is_overridden_exception=is_overridden))

        auto_title = f"{Emojis.ROBOT} {BotStrings.PROTECTION_AUTO_TITLE.format(count=len(config_manager.auto_protected_channels))}"
        cls._add_chunked_fields(embed, auto_title, auto_lines)

        # 3. Исключения (unprotected_channels)
        unprotected_lines = [cls._format_channel_line(bot, ch_id) for ch_id in sorted(config_manager.unprotected_channels)]
        unprotected_title = f"{Emojis.NO_ENTRY} {BotStrings.PROTECTION_UNPROTECTED_TITLE.format(count=len(config_manager.unprotected_channels))}"
        cls._add_chunked_fields(
            embed,
            unprotected_title,
            unprotected_lines,
            empty_msg=str(BotStrings.PROTECTION_NO_EXCEPTIONS)
        )

        return [embed]

    @classmethod
    def build_protected_voice_embeds(
        cls,
        bot: Any,
        config_manager: ProtectionConfigManager,
        guild: Optional[discord.Guild] = None
    ) -> List[discord.Embed]:
        """Формирует список Embed со списком защищенных голосовых каналов."""
        color = parse_color_to_int(Config.EMBED_COLOR, 0x5865F2)

        status_voice = (
            f"{BotStrings.PROTECTION_VOICE_ON} {Emojis.SUCCESS}"
            if config_manager.disable_chat_in_voice
            else f"{BotStrings.PROTECTION_VOICE_OFF} {Emojis.ERROR}"
        )
        status_mod = f"{BotStrings.PROTECTION_STATUS_ON} {Emojis.SUCCESS}" if config_manager.enabled else f"{BotStrings.PROTECTION_STATUS_OFF} {Emojis.ERROR}"
        mode_text = (
            f"{BotStrings.PROTECTION_MODE_BLOCK} {Emojis.LOCK}"
            if config_manager.block_sending_instead_of_delete
            else f"{BotStrings.PROTECTION_MODE_DELETE} {Emojis.TRASH}"
        )

        desc = str(BotStrings.PROTECTION_VOICE_DESC.format(
            status_mod=status_mod,
            status_voice=status_voice,
            mode=mode_text,
            count=len(config_manager.voice_channels),
        ))

        embed = discord.Embed(
            title=f"{Emojis.SPEAKER} {BotStrings.PROTECTION_VOICE_TITLE}",
            description=desc,
            color=color,
            timestamp=discord.utils.utcnow()
        )
        embed.set_footer(text=str(BotStrings.DEFAULT_FOOTER_TEXT))
        apply_embed_visuals(
            embed,
            load_embed_visual_config(Files.CHANNEL_PROTECTION_LIST_PATH, nested_key=""),
            keep_footer_text=True,
        )

        voice_lines = []
        sorted_ids = sorted(config_manager.voice_channels)
        for ch_id in sorted_ids:
            ch = bot.get_channel(ch_id)
            if ch:
                cat_name = f" [{ch.category.name}]" if getattr(ch, 'category', None) else ""
                voice_lines.append(f"• 🔊 <#{ch_id}>{cat_name} (`{ch_id}`)")
            else:
                voice_lines.append(f"• {Emojis.SPEAKER} {BotStrings.PROTECTION_CHANNEL_NOT_FOUND.format(ch_id=ch_id).lstrip('• ').lstrip()}")

        voice_list_title = f"{Emojis.RULES} {BotStrings.PROTECTION_VOICE_LIST_TITLE}"
        if not voice_lines:
            embed.add_field(name=voice_list_title, value=str(BotStrings.PROTECTION_VOICE_NONE), inline=False)
            return [embed]

        cls._add_chunked_fields(embed, voice_list_title, voice_lines)
        return [embed]
