# modules/discord_features/moderation/role_dependency/ui.py

from typing import List, Dict, Any, Optional
import discord
from discord.ui import View, Button

from settings.config import Config
from constants.emojis import Emojis
from constants.strings import BotStrings
from modules_utils.core.color_utils import parse_color_to_int
from modules_utils.core.suppressed_log import log_suppressed_exception


def resolve_role_name(r_id: Any, guild: Optional[discord.Guild] = None) -> str:
    """Возвращает читаемое имя роли (@RoleName) или ID, если роль не найдена."""
    if not guild:
        return f"ID:{r_id}"
    try:
        role = guild.get_role(int(r_id))
        return f"@{role.name}" if role else f"ID:{r_id}"
    except Exception:
        return f"ID:{r_id}"


def parse_trigger_ids(trigger_raw: Any) -> set:
    """Универсальный парсер идентификаторов ролей из строки, списка или int.

    Восстановлен (я удалил его как «мёртвый дубль» _resolve_trigger_ids из rules.py,
    но внутри ui.py было 4 живых вызова). per-item защита: нечисловая строка в
    правиле не роняет модуль.
    """
    if not trigger_raw:
        return set()
    if isinstance(trigger_raw, list):
        result = set()
        for r in trigger_raw:
            if r and str(r).strip().lstrip('-').isdigit():
                result.add(int(r))
        return result
    if isinstance(trigger_raw, str):
        if " or " in trigger_raw.lower():
            parts = [p.strip() for p in trigger_raw.lower().split(" or ")]
            return {int(p) for p in parts if p.replace('-', '').isdigit()}
        if trigger_raw.strip().replace('-', '').isdigit():
            return {int(trigger_raw.strip())}
    try:
        return {int(trigger_raw)}
    except (ValueError, TypeError):
        return set()


def format_rule_string(dep: Dict[str, Any], guild: Optional[discord.Guild] = None) -> str:
    """Форматирует конфигурацию одного правила в понятную для пользователя строку."""
    # 1. Проверяем правило взаимоисключения
    exclusive_raw = (
        dep.get("exclusive_roles") or 
        dep.get("mutually_exclusive_roles") or 
        dep.get("mutually_exclusive") or 
        dep.get("exclusive_group")
    )
    if exclusive_raw:
        group_ids = parse_trigger_ids(exclusive_raw)
        roles_str = " ↔ ".join([resolve_role_name(rid, guild) for rid in group_ids]) if group_ids else str(exclusive_raw)
        req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
        req_ids = parse_trigger_ids(req_raw)
        if req_ids:
            req_names = f" {BotStrings.RD_OR} ".join([resolve_role_name(rid, guild) for rid in req_ids])
            return str(BotStrings.RD_EXCLUSIVE_REQ).format(roles=roles_str, req=req_names)
        return str(BotStrings.RD_EXCLUSIVE).format(roles=roles_str)

    trigger_raw = dep.get("trigger_role_id")
    trigger_ids = parse_trigger_ids(trigger_raw)
    triggers_str = f" {BotStrings.RD_OR} ".join([resolve_role_name(tid, guild) for tid in trigger_ids])

    def format_action_group(action_group: Dict[str, Any]) -> str:
        if not action_group:
            return ""

        res_actions = []
        add_roles = action_group.get("add_roles", [])
        remove_roles = action_group.get("remove_roles", [])
        remove_all_others = action_group.get("remove_all_other_roles", False)
        delay_check = action_group.get("delay_check")

        if remove_all_others:
            res_actions.append(str(BotStrings.RD_REMOVE_ALL))

        if add_roles:
            res_actions.append(str(BotStrings.RD_GRANT).format(roles=", ".join([resolve_role_name(rid, guild) for rid in add_roles])))

        if remove_roles and not remove_all_others:
            res_actions.append(str(BotStrings.RD_REVOKE).format(roles=", ".join([resolve_role_name(rid, guild) for rid in remove_roles])))

        if delay_check:
            wait = delay_check.get("wait_seconds", 0)
            delay_actions = format_action_group(delay_check)
            cond = ""
            if delay_check.get("missing_role_id"):
                cond = str(BotStrings.RD_IF_MISSING).format(role=resolve_role_name(delay_check["missing_role_id"], guild))
            elif delay_check.get("required_role_id"):
                cond = str(BotStrings.RD_IF_HAS).format(role=resolve_role_name(delay_check["required_role_id"], guild))

            res_actions.append(str(BotStrings.RD_AFTER).format(wait=wait, cond=cond, actions=delay_actions or str(BotStrings.RD_NOTHING)))

        return ", ".join(res_actions)

    on_add_str = format_action_group(dep.get("on_add", {}))
    on_remove_str = format_action_group(dep.get("on_remove", {}))
    on_voice_join_str = format_action_group(dep.get("on_voice_join", {}))
    on_voice_leave_str = format_action_group(dep.get("on_voice_leave", {}))

    voice_or_role = bool(dep.get("voice_or_role", False) or dep.get("voice_or_trigger", False))

    parts = []
    if on_add_str:
        parts.append(str(BotStrings.RD_ON_ADD).format(actions=on_add_str))
    if on_remove_str:
        parts.append(str(BotStrings.RD_ON_REMOVE).format(actions=on_remove_str))
    if on_voice_join_str:
        prefix = str(BotStrings.RD_VOICE_JOIN_OR) if voice_or_role else str(BotStrings.RD_VOICE_JOIN)
        parts.append(str(BotStrings.RD_STEP).format(prefix=prefix, actions=on_voice_join_str))
    if on_voice_leave_str:
        prefix = str(BotStrings.RD_VOICE_LEAVE_OR) if voice_or_role else str(BotStrings.RD_VOICE_LEAVE)
        parts.append(str(BotStrings.RD_STEP).format(prefix=prefix, actions=on_voice_leave_str))

    required_raw = dep.get("required_role_id")
    required_ids = parse_trigger_ids(required_raw)
    if required_ids:
        req_names = f" {BotStrings.RD_OR} ".join([resolve_role_name(rid, guild) for rid in required_ids])
        required_suffix = str(BotStrings.RD_REQUIRED).format(req=req_names)
    else:
        required_suffix = ""

    if not parts:
        return str(BotStrings.RD_EMPTY).format(triggers=triggers_str, required=required_suffix)

    return str(BotStrings.RD_FULL).format(triggers=triggers_str, required=required_suffix, parts=" | ".join(parts))


class RoleUIMixin:
    """Миксин форматирования правил для интеграции с командами и UI."""

    def format_rule(self, dep: Dict[str, Any], guild: Optional[discord.Guild] = None) -> str:
        """Форматирует правило в человекочитаемый вид."""
        return format_rule_string(dep, guild)


def build_rules_embed(
    rules: List[Dict[str, Any]],
    guild: Optional[discord.Guild],
    bot_user: Optional[discord.User] = None,
    page: int = 1,
    per_page: int = 10,
) -> discord.Embed:
    """Строит аккуратный эмбед со списком правил с поддержкой пагинации."""
    total_rules = len(rules)
    total_pages = max(1, (total_rules + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))

    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    page_rules = rules[start_idx:end_idx]

    embed = discord.Embed(
        title=f"{getattr(Emojis, 'RULES', Emojis.DOC)} {BotStrings.CMD_RULES_TITLE}",
        description=str(BotStrings.CMD_RULES_DESC),
        color=parse_color_to_int(Config.EMBED_COLOR, 0x2ecc71),
        timestamp=discord.utils.utcnow()
    )

    for i, dep in enumerate(page_rules, start=start_idx + 1):
        rule_str = format_rule_string(dep, guild)
        comment = dep.get("comment", "")
        field_val = f"**{rule_str}**"
        if comment:
            field_val += f"\n*{str(BotStrings.CMD_RULES_NOTE).format(comment=comment)}*"
        embed.add_field(name=str(BotStrings.CMD_RULES_FIELD_NAME).format(number=i), value=field_val, inline=False)

    footer_text = str(BotStrings.CMD_RULES_PAGE).format(page=page, total=total_pages, count=total_rules)
    avatar_url = bot_user.display_avatar.url if (bot_user and getattr(bot_user, "display_avatar", None)) else None
    embed.set_footer(text=footer_text, icon_url=avatar_url)
    from modules_utils.discord.discord_utils import apply_embed_visuals, load_embed_visual_config
    from settings.data_files import Files
    apply_embed_visuals(
        embed,
        load_embed_visual_config(Files.ROLE_DEPENDENCY_CONFIG_PATH),
        keep_footer_text=True,
    )
    return embed


class RoleRulesPaginationView(View):
    """Интерактивный UI-компонент пагинации для просмотра правил связанных ролей."""

    def __init__(
        self,
        rules: List[Dict[str, Any]],
        guild: Optional[discord.Guild],
        bot_user: Optional[discord.User] = None,
        per_page: int = 8,
        timeout: float = 120.0
    ):
        super().__init__(timeout=timeout)
        self.rules = rules
        self.guild = guild
        self.bot_user = bot_user
        self.per_page = per_page
        self.current_page = 1
        self.total_pages = max(1, (len(rules) + per_page - 1) // per_page)
        self._update_buttons()

    def _update_buttons(self):
        """Обновляет состояние кнопок перелистывания страниц."""
        self.prev_btn.disabled = (self.current_page <= 1)
        self.next_btn.disabled = (self.current_page >= self.total_pages)
        self.page_indicator.label = f"{self.current_page} / {self.total_pages}"

    @discord.ui.button(label=str(BotStrings.CMD_RULES_BTN_PREV), style=discord.ButtonStyle.secondary, custom_id="role_rules_prev")
    async def prev_btn(self, interaction: discord.Interaction, button: Button):
        if self.current_page > 1:
            self.current_page -= 1
            self._update_buttons()
            embed = build_rules_embed(
                self.rules, self.guild, self.bot_user,
                page=self.current_page, per_page=self.per_page
            )
            await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label=str(BotStrings.CMD_RULES_INDICATOR), style=discord.ButtonStyle.primary, disabled=True, custom_id="role_rules_indicator")
    async def page_indicator(self, interaction: discord.Interaction, button: Button):
        pass

    @discord.ui.button(label=str(BotStrings.CMD_RULES_BTN_NEXT), style=discord.ButtonStyle.secondary, custom_id="role_rules_next")
    async def next_btn(self, interaction: discord.Interaction, button: Button):
        if self.current_page < self.total_pages:
            self.current_page += 1
            self._update_buttons()
            embed = build_rules_embed(
                self.rules, self.guild, self.bot_user,
                page=self.current_page, per_page=self.per_page
            )
            await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self):
        """При таймауте отключаем все кнопки управления."""
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True
        if self.message is None:
            return
        try:
            await self.message.edit(view=self)
        except (discord.NotFound, discord.Forbidden):
            pass
        except Exception as exc:
            log_suppressed_exception(exc, "modules/discord_features/moderation/role_dependency/ui.py:on_timeout")
