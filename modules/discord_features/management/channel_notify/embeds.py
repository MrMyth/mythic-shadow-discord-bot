# modules/discord_features/management/channel_notify/embeds.py
from __future__ import annotations
from typing import Optional, List, Dict, Any

import discord
from constants.strings import BotStrings
from modules_utils.discord.discord_utils import apply_embed_visuals


DISCORD_EMBED_FIELD_LIMIT = 25


def format_notification_text(chain: Dict[str, Any], trigger_message: discord.Message) -> str:
    """Формирует итоговый текст уведомления с упоминанием роли и подстановкой переменных."""
    role_ids = chain.get("role_ids", [])
    mentions: List[str] = []
    for r in role_ids:
        if isinstance(r, int) or (isinstance(r, str) and str(r).isdigit()):
            mentions.append(f"<@&{r}>")
        else:
            mentions.append(str(r))

    roles_str = " ".join(mentions).strip()
    raw_template = str(chain.get("message") or "").strip()

    # Подстановка шаблонных переменных
    author_name = trigger_message.author.display_name if trigger_message.author else str(BotStrings.CN_SOURCE_UNKNOWN)
    channel_name = f"<#{trigger_message.channel.id}>" if trigger_message.channel else ""
    guild_name = trigger_message.guild.name if trigger_message.guild else ""
    jump_url = trigger_message.jump_url

    formatted = raw_template
    if "{role}" in formatted or "{roles}" in formatted:
        formatted = formatted.replace("{role}", roles_str).replace("{roles}", roles_str)
    elif roles_str:
        if formatted:
            formatted = f"{roles_str} {formatted}"
        else:
            formatted = roles_str

    formatted = formatted.replace("{author}", author_name)
    formatted = formatted.replace("{channel}", channel_name)
    formatted = formatted.replace("{guild}", guild_name)
    formatted = formatted.replace("{server}", guild_name)
    formatted = formatted.replace("{jump_url}", jump_url)

    return formatted.strip()


def build_status_embed(
    enabled: bool,
    chains: List[Dict[str, Any]],
    notifications_sent_count: int,
    guild: Optional[discord.Guild] = None,
    module_config: Optional[Dict[str, Any]] = None,
) -> discord.Embed:
    """Формирует Embed со списком цепочек и текущим состоянием модуля."""
    status_text = str(BotStrings.CN_EMBED_STATUS_ON) if enabled else str(BotStrings.CN_EMBED_STATUS_OFF)

    embed = discord.Embed(
        title=str(BotStrings.CN_EMBED_TITLE),
        description=str(BotStrings.CN_EMBED_DESC).format(
            status=status_text,
            sent=notifications_sent_count,
            total=len(chains),
        ),
        color=0x5865F2 if enabled else 0xED4245
    )

    if not chains:
        embed.add_field(
            name=str(BotStrings.CN_EMBED_FIELD_CHAINS),
            value=str(BotStrings.CN_EMBED_NO_CHAINS),
            inline=False
        )
    else:
        # Оставляем место для summary и укладываемся в лимит 25 полей Discord,
        # а также приблизительно в общий лимит текста embed (6000 символов).
        max_chain_fields = min(16, DISCORD_EMBED_FIELD_LIMIT - 1)
        value_limit = 700 if len(chains) <= 6 else 220
        for idx, chain in enumerate(chains[:max_chain_fields], 1):
            c_enabled = chain.get("enabled", True)
            c_icon = "🟢" if c_enabled else "🔴"
            c_name = chain.get("name") or str(BotStrings.CN_CHAIN_DEFAULT_NAME).format(idx=idx)

            ch_ids = chain.get("channel_ids", [])
            channels_str = ", ".join(f"<#{cid}>" for cid in ch_ids) if ch_ids else str(BotStrings.CN_CHAIN_NO_CHANNEL)

            r_ids = chain.get("role_ids", [])
            roles_list = []
            for r in r_ids:
                if isinstance(r, int) or (isinstance(r, str) and str(r).isdigit()):
                    roles_list.append(f"<@&{r}>")
                else:
                    roles_list.append(str(r))
            roles_str = ", ".join(roles_list) if roles_list else str(BotStrings.CN_CHAIN_NO_ROLE)

            msg_preview = chain.get("message", "")
            if len(msg_preview) > 80:
                msg_preview = msg_preview[:77] + "..."
            if not msg_preview:
                msg_preview = str(BotStrings.CN_CHAIN_PING_ONLY)

            triggers = []
            if chain.get("trigger_on_bot", True):
                triggers.append(str(BotStrings.CN_TRIGGER_BOTS))
            if chain.get("trigger_on_webhook", True):
                triggers.append(str(BotStrings.CN_TRIGGER_WEBHOOKS))
            if chain.get("trigger_on_news", True):
                triggers.append(str(BotStrings.CN_TRIGGER_NEWS))
            if chain.get("trigger_on_user", False):
                triggers.append(str(BotStrings.CN_TRIGGER_USERS))
            triggers_str = ", ".join(triggers) if triggers else str(BotStrings.CN_TRIGGER_OFF)

            reply_mode = str(BotStrings.CN_REPLY_MODE) if chain.get("reply_to_message", True) else str(BotStrings.CN_CHANNEL_MODE)
            cd = chain.get("cooldown_seconds", 0)
            cd_str = str(BotStrings.CN_COOLDOWN_SEC).format(cd=cd) if cd > 0 else str(BotStrings.CN_COOLDOWN_NONE)
            deb = chain.get("debounce_seconds", 0)
            deb_str = str(BotStrings.CN_DEBOUNCE).format(deb=deb) if deb > 0 else ""

            field_value = str(BotStrings.CN_CHAIN_FIELD).format(
                channels=channels_str[:300],
                roles=roles_str[:250],
                message=msg_preview,
                triggers=triggers_str[:160],
                reply=reply_mode,
                cooldown=cd_str,
                debounce=deb_str,
            )
            if len(field_value) > value_limit:
                field_value = field_value[:value_limit - 3] + "..."

            field_name = f"{c_icon} {idx}. {c_name} (`ID: {chain.get('id')}`)"
            embed.add_field(
                name=field_name[:256],
                value=field_value,
                inline=False,
            )

        remaining = len(chains) - max_chain_fields
        if remaining > 0 and len(embed.fields) < DISCORD_EMBED_FIELD_LIMIT:
            embed.add_field(
                name=str(BotStrings.CN_EMBED_FIELD_CHAINS)[:256],
                value=(f"+ {remaining} " + str(BotStrings.CN_CHAIN_DEFAULT_NAME).format(idx="…"))[:1024],
                inline=False,
            )

    embed.set_footer(text=str(BotStrings.CHANNEL_NOTIFY_FOOTER))
    apply_embed_visuals(embed, module_config, keep_footer_text=True)
    return embed
