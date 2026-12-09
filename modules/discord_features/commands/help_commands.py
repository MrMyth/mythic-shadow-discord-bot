# modules/discord_features/commands/help_commands.py
import discord
from discord.ext import commands
from discord import app_commands

from constants.emojis import Emojis
from constants.strings import BotStrings


def get_help_categories():
    perm_admin = str(BotStrings.PERM_ADMIN)
    perm_owner = str(BotStrings.PERM_OWNER)
    return {
        "all": {
            "label": str(BotStrings.HELP_ALL_CAT_LABEL),
            "description": str(BotStrings.HELP_ALL_CAT_DESC),
            "emoji": "📋"
        },
        "info": {
            "label": str(BotStrings.HELP_INFO_CAT_LABEL),
            "description": str(BotStrings.HELP_INFO_CAT_DESC),
            "emoji": "📊",
            "commands": [
                {"name": "/status", "aliases": ["!status"], "desc": str(BotStrings.HELP_DESC_STATUS)},
                {"name": "/sources", "aliases": ["!sources"], "desc": str(BotStrings.HELP_DESC_SOURCES)},
                {"name": "/boosts", "aliases": ["!boosts"], "desc": str(BotStrings.HELP_DESC_BOOSTS)},
                {"name": "/vk_groups_info", "aliases": ["!vk_groups_info"], "desc": str(BotStrings.HELP_DESC_VK_GROUPS_INFO)},
                {"name": "/help", "aliases": ["!help", "?help"], "desc": str(BotStrings.HELP_DESC_HELP)}
            ]
        },
        "game": {
            "label": str(BotStrings.HELP_GAME_CAT_LABEL),
            "description": str(BotStrings.HELP_GAME_CAT_DESC),
            "emoji": "🎮",
            "commands": [
                {"name": "/vendors", "aliases": ["!vendors"], "desc": str(BotStrings.HELP_DESC_VENDORS)},
                {"name": "/vendors_send", "aliases": ["!vendors_send"], "desc": str(BotStrings.HELP_DESC_VENDORS_SEND), "perm": perm_admin},
                {"name": "/vendors_config", "aliases": ["!vendors_config"], "desc": str(BotStrings.HELP_DESC_VENDORS_CONFIG), "perm": perm_admin},
                {"name": "/schedule_preview", "aliases": ["!schedule_preview"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_PREVIEW), "perm": perm_admin},
                {"name": "/schedule_send_week", "aliases": ["!schedule_send_week"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_SEND_WEEK), "perm": perm_admin},
                {"name": "/schedule_send", "aliases": ["!schedule_send"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_SEND), "perm": perm_admin},
                {"name": "/schedule_set_legendary", "aliases": ["!schedule_set_legendary"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_SET_LEGENDARY), "perm": perm_admin},
                {"name": "/schedule_config", "aliases": ["!schedule_config"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_CONFIG), "perm": perm_admin},
                {"name": "/schedule_set_event_role", "aliases": ["!schedule_set_event_role"], "desc": str(BotStrings.HELP_DESC_SCHEDULE_SET_EVENT_ROLE), "perm": perm_admin}
            ]
        },
        "roles": {
            "label": str(BotStrings.HELP_ROLES_CAT_LABEL),
            "description": str(BotStrings.HELP_ROLES_CAT_DESC),
            "emoji": "🚨",
            "commands": [
                {"name": "/rules", "aliases": ["!rules"], "desc": str(BotStrings.HELP_DESC_RULES)},
                {"name": "/activity", "aliases": ["!activity"], "desc": str(BotStrings.HELP_DESC_ACTIVITY)},
                {"name": "/activity_rules", "aliases": ["!activity_rules"], "desc": str(BotStrings.HELP_DESC_ACTIVITY_RULES)},
                {"name": "/sync_activity", "aliases": ["!sync_activity"], "desc": str(BotStrings.HELP_DESC_SYNC_ACTIVITY), "perm": perm_admin},
                {"name": "/reload_roles", "aliases": ["!reload_roles"], "desc": str(BotStrings.HELP_DESC_RELOAD_ROLES), "perm": perm_owner}
            ]
        },
        "voice": {
            "label": str(BotStrings.HELP_VOICE_CAT_LABEL),
            "description": str(BotStrings.HELP_VOICE_CAT_DESC),
            "emoji": "🔊",
            "commands": [
                {"name": "/voice-region", "aliases": ["!voice-region"], "desc": str(BotStrings.HELP_DESC_VOICE_REGION), "perm": perm_admin},
                {"name": "/voice-list", "aliases": ["!voice-list"], "desc": str(BotStrings.HELP_DESC_VOICE_LIST), "perm": perm_admin}
            ]
        },
        "twitch_drops": {
            "label": str(BotStrings.HELP_TWITCH_DROPS_CAT_LABEL),
            "description": str(BotStrings.HELP_TWITCH_DROPS_CAT_DESC),
            "emoji": "🎁",
            "commands": [
                {"name": "/twitch_drops check", "aliases": [], "desc": str(BotStrings.HELP_DESC_TD_CHECK), "perm": perm_admin},
                {"name": "/twitch_drops status", "aliases": [], "desc": str(BotStrings.HELP_DESC_TD_STATUS)},
                {"name": "/twitch_drops config", "aliases": [], "desc": str(BotStrings.HELP_DESC_TD_CONFIG), "perm": perm_admin},
                {"name": "/twitch_drops test", "aliases": [], "desc": str(BotStrings.HELP_DESC_TD_TEST), "perm": perm_admin}
            ]
        },
        "auto_publish": {
            "label": str(BotStrings.HELP_AUTO_PUBLISH_CAT_LABEL),
            "description": str(BotStrings.HELP_AUTO_PUBLISH_CAT_DESC),
            "emoji": "📢",
            "commands": [
                {"name": "/auto_publish status", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_STATUS), "perm": perm_admin},
                {"name": "/auto_publish toggle", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_TOGGLE), "perm": perm_admin},
                {"name": "/auto_publish add_channel", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_ADD_CHANNEL), "perm": perm_admin},
                {"name": "/auto_publish remove_channel", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_REMOVE_CHANNEL), "perm": perm_admin},
                {"name": "/auto_publish ignore_channel", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_IGNORE_CHANNEL), "perm": perm_admin},
                {"name": "/auto_publish unignore_channel", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_UNIGNORE_CHANNEL), "perm": perm_admin},
                {"name": "/auto_publish mode", "aliases": [], "desc": str(BotStrings.HELP_DESC_AP_MODE), "perm": perm_admin}
            ]
        },
        "notify": {
            "label": str(BotStrings.HELP_NOTIFY_CAT_LABEL),
            "description": str(BotStrings.HELP_NOTIFY_CAT_DESC),
            "emoji": "🔔",
            "commands": [
                {"name": "/channel_notify status", "aliases": ["!channel_notify", "!news_ping"], "desc": str(BotStrings.HELP_DESC_CN_STATUS), "perm": perm_admin},
                {"name": "/channel_notify toggle", "aliases": [], "desc": str(BotStrings.HELP_DESC_CN_TOGGLE), "perm": perm_admin},
                {"name": "/channel_notify reload", "aliases": [], "desc": str(BotStrings.HELP_DESC_CN_RELOAD), "perm": perm_admin},
                {"name": "/channel_notify test", "aliases": [], "desc": str(BotStrings.HELP_DESC_CN_TEST), "perm": perm_admin}
            ]
        },
        "protection": {
            "label": str(BotStrings.HELP_PROTECTION_CAT_LABEL),
            "description": str(BotStrings.HELP_PROTECTION_CAT_DESC),
            "emoji": "🚨",
            "commands": [
                {"name": "/protected_text", "aliases": ["!protected_text", "!protected_channels"], "desc": str(BotStrings.HELP_DESC_PROTECTED_TEXT)},
                {"name": "/protected_voice", "aliases": ["!protected_voice", "!protected_voice_channels"], "desc": str(BotStrings.HELP_DESC_PROTECTED_VOICE)}
            ]
        },
        "admin": {
            "label": str(BotStrings.HELP_ADMIN_CAT_LABEL),
            "description": str(BotStrings.HELP_ADMIN_CAT_DESC),
            "emoji": "🔧",
            "commands": [
                {"name": "/reload", "aliases": ["!reload"], "desc": str(BotStrings.HELP_DESC_RELOAD), "perm": perm_admin},
                {"name": "/check_groups", "aliases": ["!check_groups"], "desc": str(BotStrings.HELP_DESC_CHECK_GROUPS), "perm": perm_admin},
                {"name": "/sync", "aliases": ["!sync"], "desc": str(BotStrings.HELP_DESC_SYNC), "perm": perm_owner},
                {"name": "/set_status", "aliases": ["!set_status"], "desc": str(BotStrings.HELP_DESC_SET_STATUS), "perm": perm_owner},
                {"name": "/set_activity", "aliases": ["!set_activity"], "desc": str(BotStrings.HELP_DESC_SET_ACTIVITY), "perm": perm_owner},
                {"name": "/set_stream", "aliases": ["!set_stream"], "desc": str(BotStrings.HELP_DESC_SET_STREAM), "perm": perm_owner},
                {"name": "/restart", "aliases": ["!restart"], "desc": str(BotStrings.HELP_DESC_RESTART), "perm": perm_owner},
                {"name": "/shutdown", "aliases": ["!shutdown"], "desc": str(BotStrings.HELP_DESC_SHUTDOWN), "perm": perm_owner},
                {"name": "/clear_assets", "aliases": ["!clear_assets", "!maintenance_reset"], "desc": str(BotStrings.HELP_DESC_CLEAR_ASSETS), "perm": perm_owner}
            ]
        }
    }


HELP_CATEGORIES = get_help_categories()


def build_help_embed(selected_category: str = "all", bot_user: discord.User = None) -> discord.Embed:
    """Формирует Embed со справкой по командам бота."""
    # HELP_CATEGORIES собран один раз: get_help_categories чистый (только чтение ниже)
    categories = HELP_CATEGORIES
    title_text = str(BotStrings.HELP_EMBED_TITLE)
    desc_text = str(BotStrings.HELP_EMBED_DESC)

    embed = discord.Embed(
        title=f"{Emojis.INFO if hasattr(Emojis, 'INFO') else 'ℹ️'} {title_text}",
        description=desc_text,
        color=0x2b2d31
    )

    if bot_user and getattr(bot_user, "display_avatar", None):
        embed.set_thumbnail(url=bot_user.display_avatar.url)

    if selected_category == "all" or selected_category not in categories:
        total_cmds = sum(len(cat.get("commands", [])) for cat in categories.values() if "commands" in cat)
        total_cats = sum(1 for k in categories.keys() if k != "all")
        overview_name = str(BotStrings.HELP_OVERVIEW_NAME)
        overview_val_tmpl = str(BotStrings.HELP_OVERVIEW_VALUE)
        embed.add_field(
            name=overview_name,
            value=overview_val_tmpl.format(total_cmds=total_cmds, total_cats=total_cats),
            inline=False
        )

        for cat_key, cat_data in categories.items():
            if cat_key == "all" or "commands" not in cat_data:
                continue
            cmds_count = len(cat_data["commands"])
            embed.add_field(
                name=f"{cat_data['label']} ({cmds_count})",
                value=cat_data["description"],
                inline=True
            )
    else:
        cat_data = categories[selected_category]
        lbl = str(cat_data['label'])
        emj = str(cat_data.get('emoji', ''))
        if emj and not lbl.startswith(emj):
            embed.title = f"{emj} {lbl}"
        else:
            embed.title = lbl
        embed.description = f"*{cat_data['description']}*\n\n"

        cmds = cat_data.get("commands", [])
        prefix_lbl = str(BotStrings.HELP_PREFIX_LABEL)
        perm_lbl = str(BotStrings.HELP_PERM_LABEL)
        for cmd in cmds:
            name = cmd["name"]
            aliases = prefix_lbl.format(aliases=", ".join(cmd['aliases'])) if cmd.get("aliases") else ""
            perm = perm_lbl.format(perm=cmd['perm']) if cmd.get("perm") else ""
            value = f"{cmd['desc']}{perm}{aliases}"
            embed.add_field(
                name=f"`{name}`",
                value=value,
                inline=False
            )

    footer_text = str(BotStrings.HELP_FOOTER_TEXT)
    embed.set_footer(text=footer_text)
    from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
    from settings.data_files import Files
    apply_embed_visuals(
        embed,
        load_embed_visual_config(Files.STATUS_CONFIG_PATH),
        keep_footer_text=True,
    )
    return embed


class HelpSelectView(discord.ui.View):
    def __init__(self, bot_user: discord.User = None):
        super().__init__(timeout=180)
        self.bot_user = bot_user

        options = []
        for cat_key, cat_data in get_help_categories().items():
            options.append(
                discord.SelectOption(
                    label=cat_data["label"],
                    value=cat_key,
                    description=cat_data["description"][:100],
                    emoji=cat_data.get("emoji")
                )
            )

        select = discord.ui.Select(
            placeholder=str(BotStrings.HELP_SELECT_PLACEHOLDER),
            min_values=1,
            max_values=1,
            options=options
        )
        select.callback = self.select_callback
        self.add_item(select)

    async def select_callback(self, interaction: discord.Interaction):
        selected_key = interaction.data["values"][0]
        embed = build_help_embed(selected_key, self.bot_user or interaction.client.user)
        await interaction.response.edit_message(embed=embed, view=self)


class HelpCommandsMixin:
    """Миксин команд справки и документации бота."""

    @commands.command(name="help", aliases=["справка", "помощь", "commands", "команды"])
    async def help_prefix(self, ctx, category: str = None):
        """Показывает справку по командам бота (префиксная версия)."""
        cat_key = "all"
        if category:
            cat_lower = category.lower().strip()
            for k, v in HELP_CATEGORIES.items():
                if cat_lower in k or cat_lower in v["label"].lower():
                    cat_key = k
                    break

        embed = build_help_embed(cat_key, self.bot.user)
        view = HelpSelectView(self.bot.user)
        await ctx.send(embed=embed, view=view)

    @app_commands.command(name="help", description=str(BotStrings.HELP_CMD_DESC))
    @app_commands.describe(category=str(BotStrings.HELP_CMD_CATEGORY_DESC))
    @app_commands.choices(category=[
        app_commands.Choice(name=str(BotStrings.HELP_ALL_CAT_LABEL), value="all"),
        app_commands.Choice(name=str(BotStrings.HELP_INFO_CAT_LABEL), value="info"),
        app_commands.Choice(name=str(BotStrings.HELP_GAME_CAT_LABEL), value="game"),
        app_commands.Choice(name=str(BotStrings.HELP_TWITCH_DROPS_CAT_LABEL), value="twitch_drops"),
        app_commands.Choice(name=str(BotStrings.HELP_AUTO_PUBLISH_CAT_LABEL), value="auto_publish"),
        app_commands.Choice(name=str(BotStrings.HELP_NOTIFY_CAT_LABEL), value="notify"),
        app_commands.Choice(name=str(BotStrings.HELP_ROLES_CAT_LABEL), value="roles"),
        app_commands.Choice(name=str(BotStrings.HELP_VOICE_CAT_LABEL), value="voice"),
        app_commands.Choice(name=str(BotStrings.HELP_PROTECTION_CAT_LABEL), value="protection"),
        app_commands.Choice(name=str(BotStrings.HELP_ADMIN_CAT_LABEL), value="admin"),
    ])
    async def help_slash(self, interaction: discord.Interaction, category: str = "all"):
        """Показывает справку по командам бота (слэш-версия)."""
        embed = build_help_embed(category, self.bot.user)
        view = HelpSelectView(self.bot.user)
        await interaction.response.send_message(embed=embed, view=view)
