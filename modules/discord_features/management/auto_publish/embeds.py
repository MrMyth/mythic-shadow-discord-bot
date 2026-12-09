# modules/discord_features/management/auto_publish/embeds.py
from __future__ import annotations
from typing import Dict, Any

import discord

from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.discord.discord_utils import apply_embed_visuals


def build_status_embed(module_config: Dict[str, Any], total_published: int) -> discord.Embed:
    """Формирует информативный Embed со статусом и настройками модуля AutoPublish."""
    cfg = module_config
    is_enabled = cfg.get("enabled", True)
    mode = cfg.get("mode", "all_news_channels")
    mode_text = str(BotStrings.AP_EMBED_MODE_ALL) if mode == "all_news_channels" else str(BotStrings.AP_EMBED_MODE_WHITELIST)

    channels = cfg.get("channel_ids", [])
    ignored = cfg.get("ignored_channel_ids", [])
    delay = cfg.get("delay_seconds", 2)
    pub_users = cfg.get("publish_user_messages", True)
    pub_bots = cfg.get("publish_bot_messages", False)
    pub_webhooks = cfg.get("publish_webhook_messages", True)
    prefixes = cfg.get("ignore_command_prefixes", [])
    color_int = parse_color_to_int(cfg.get("embed_color", "88, 101, 242"))

    embed = discord.Embed(
        title=str(BotStrings.AP_EMBED_TITLE),
        description=str(BotStrings.AP_EMBED_DESC),
        color=color_int
    )

    status_badge = str(BotStrings.AP_EMBED_STATUS_ON) if is_enabled else str(BotStrings.AP_EMBED_STATUS_OFF)
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_STATE), value=status_badge, inline=True)
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_MODE), value=mode_text, inline=True)
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_TOTAL), value=str(BotStrings.AP_EMBED_TOTAL_VAL).format(count=total_published), inline=True)

    if channels:
        ch_list_str = "\n".join(f"• <#{cid}> (`{cid}`)" for cid in channels[:15])
        if len(channels) > 15:
            ch_list_str += str(BotStrings.AP_EMBED_MORE).format(count=len(channels) - 15)
    else:
        ch_list_str = str(BotStrings.AP_EMBED_WHITELIST_EMPTY)
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_WHITELIST), value=ch_list_str, inline=False)

    if ignored:
        ign_list_str = "\n".join(f"• <#{cid}> (`{cid}`)" for cid in ignored[:10])
        if len(ignored) > 10:
            ign_list_str += str(BotStrings.AP_EMBED_MORE).format(count=len(ignored) - 10)
        embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_BLACKLIST), value=ign_list_str, inline=False)

    on_txt = str(BotStrings.AP_EMBED_ON)
    off_txt = str(BotStrings.AP_EMBED_OFF)
    authors_rule = str(BotStrings.AP_EMBED_AUTHORS).format(
        users=on_txt if pub_users else off_txt,
        webhooks=on_txt if pub_webhooks else off_txt,
        bots=on_txt if pub_bots else off_txt,
    )
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_AUTHORS), value=authors_rule, inline=True)

    add_react = cfg.get("add_reaction", True)
    react_emoji = cfg.get("reaction_emoji", Emojis.AUTO_PUBLISH_REACTION)
    disc_log = cfg.get("discord_log", True)
    react_txt = str(BotStrings.AP_EMBED_REACT_ON).format(emoji=react_emoji) if add_react else off_txt
    extra_info = str(BotStrings.AP_EMBED_EXTRA).format(
        delay=delay,
        react=react_txt,
        log=on_txt if disc_log else off_txt,
        prefixes=", ".join(prefixes),
    )
    embed.add_field(name=str(BotStrings.AP_EMBED_FIELD_PARAMS), value=extra_info, inline=True)

    embed.set_footer(text=str(BotStrings.AUTOPUB_FOOTER))
    apply_embed_visuals(embed, cfg, keep_footer_text=True)
    return embed
