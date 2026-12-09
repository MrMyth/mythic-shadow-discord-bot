# modules/discord_features/moderation/role_dependency/rules.py

import json
import os
import glob
from typing import List, Dict, Any
import discord

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.async_utils import safe_create_task
from modules_utils.core.suppressed_log import log_suppressed_exception


class RoleRulesMixin:
    """Миксин для загрузки, парсинга, валидации и компиляции правил зависимостей ролей."""

    def _extract_rules_from_obj(self, obj: Any) -> List[Dict[str, Any]]:
        """Извлекает список валидных правил из произвольного JSON-объекта (словарь или список)."""
        rules = []
        if isinstance(obj, list):
            for r in obj:
                if isinstance(r, dict) and (
                    "trigger_role_id" in r or
                    "exclusive_roles" in r or
                    "mutually_exclusive_roles" in r or
                    "mutually_exclusive" in r or
                    "exclusive_group" in r
                ):
                    rules.append(r)
        elif isinstance(obj, dict):
            if "rules" in obj and isinstance(obj["rules"], list):
                rules.extend(self._extract_rules_from_obj(obj["rules"]))
            elif "dependencies" in obj and isinstance(obj["dependencies"], list):
                rules.extend(self._extract_rules_from_obj(obj["dependencies"]))
            elif (
                "trigger_role_id" in obj or
                "exclusive_roles" in obj or
                "mutually_exclusive_roles" in obj or
                "mutually_exclusive" in obj or
                "exclusive_group" in obj
            ):
                rules.append(obj)
        return rules

    def load_config(self) -> List[Dict[str, Any]]:
        """
        Загружает правила зависимостей ролей из data/json/role_dependencies/*.json.
        Монолитный role_dependencies.json — visual (embed); правила из него только если папка пуста.
        Load ничего не пишет на диск.
        """
        all_rules: List[Dict[str, Any]] = []

        # 1. Проверяем папку с отдельными JSON-правилами
        if os.path.exists(self.config_folder):
            json_files = sorted(glob.glob(os.path.join(self.config_folder, "*.json")))
            for fpath in json_files:
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        extracted = self._extract_rules_from_obj(data)
                        all_rules.extend(extracted)
                except Exception as e:
                    safe_create_task(send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_D253.format(v0=os.path.basename(fpath), e=e), emoji=LogEmojis.ERROR))

        if all_rules:
            return all_rules

        # 2. Фолбэк на монолитный файл role_dependencies.json
        if not os.path.exists(self.config_path):
            return []

        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return self._extract_rules_from_obj(data)
        except Exception as e:
            safe_create_task(send_to_any_log("error", BotStrings.LOG_ROLE_DEP_MSG_C30A.format(e=e), emoji=LogEmojis.ERROR))
            return []

    def compile_dependencies(self):
        """Прекомпилирует правила для сверхбыстрой проверки без регулярных кастов типов и парсинга."""
        compiled = []
        compiled_exclusive = []

        for dep in self.dependencies:
            # 1. Проверяем, является ли правило чистым правилом взаимоисключения
            exclusive_raw = (
                dep.get("exclusive_roles") or 
                dep.get("mutually_exclusive_roles") or 
                dep.get("mutually_exclusive") or 
                dep.get("exclusive_group")
            )
            if exclusive_raw:
                group_ids = self._resolve_trigger_ids(exclusive_raw)
                ordered_ids = self._resolve_trigger_ids_ordered(exclusive_raw)
                req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
                required_role_ids = self._resolve_trigger_ids(req_raw)
                if len(group_ids) >= 2:
                    compiled_exclusive.append({
                        "group_ids": group_ids,
                        "ordered_ids": ordered_ids,
                        "required_role_ids": required_role_ids,
                        "raw_dep": dep
                    })
                continue

            # 2. Проверяем стандартное правило триггеров
            trigger_ids = self._resolve_trigger_ids(dep.get("trigger_role_id"))
            if not trigger_ids:
                continue

            req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
            required_role_ids = self._resolve_trigger_ids(req_raw)

            # Дополнительно: если заданы взаимоисключающие роли через exclusive_with / incompatible_roles
            exc_with_raw = dep.get("exclusive_with") or dep.get("incompatible_roles")
            if exc_with_raw:
                exc_with_ids = self._resolve_trigger_ids(exc_with_raw)
                combined_group = trigger_ids | exc_with_ids
                ordered_combined = (
                    self._resolve_trigger_ids_ordered(dep.get("trigger_role_id")) +
                    self._resolve_trigger_ids_ordered(exc_with_raw)
                )
                req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
                required_role_ids = self._resolve_trigger_ids(req_raw)
                if len(combined_group) >= 2:
                    compiled_exclusive.append({
                        "group_ids": combined_group,
                        "ordered_ids": ordered_combined,
                        "required_role_ids": required_role_ids,
                        "raw_dep": dep
                    })

            def compile_actions(actions_dict: dict) -> dict:
                if not actions_dict:
                    return {}
                
                add_ids = []
                for rid in actions_dict.get("add_roles", []):
                    if rid:
                        try:
                            add_ids.append(int(rid))
                        except (ValueError, TypeError) as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:compile_actions")
                
                remove_ids = []
                for rid in actions_dict.get("remove_roles", []):
                    if rid:
                        try:
                            remove_ids.append(int(rid))
                        except (ValueError, TypeError) as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:compile_actions")
                
                compiled_group = {
                    "add_roles_ids": add_ids,
                    "remove_roles_ids": remove_ids,
                    "remove_all_other_roles": bool(actions_dict.get("remove_all_other_roles", False)),
                    "delay_check": None
                }
                
                delay_cfg = actions_dict.get("delay_check")
                if delay_cfg:
                    missing_id = None
                    missing_raw = delay_cfg.get("missing_role_id")
                    if missing_raw:
                        try:
                            missing_id = int(missing_raw)
                        except (ValueError, TypeError) as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:compile_actions")
                    
                    required_id = None
                    required_raw = delay_cfg.get("required_role_id")
                    if required_raw:
                        try:
                            required_id = int(required_raw)
                        except (ValueError, TypeError) as _exc:
                            log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:compile_actions")
                    
                    delay_actions = compile_actions(delay_cfg)
                    try:
                        wait_seconds = float(delay_cfg.get("wait_seconds", 0))
                    except (TypeError, ValueError):
                        wait_seconds = 0.0
                    if wait_seconds < 0:
                        wait_seconds = 0.0

                    compiled_group["delay_check"] = {
                        "wait_seconds": wait_seconds,
                        "missing_role_id": missing_id,
                        "required_role_id": required_id,
                        "actions": delay_actions
                    }
                
                return compiled_group

            compiled.append({
                "trigger_ids": trigger_ids,
                "required_role_id": next(iter(required_role_ids)) if len(required_role_ids) == 1 else None,
                "required_role_ids": required_role_ids,
                "voice_or_role": bool(dep.get("voice_or_role", False) or dep.get("voice_or_trigger", False)),
                "on_add": compile_actions(dep.get("on_add", {})),
                "on_remove": compile_actions(dep.get("on_remove", {})),
                "on_voice_join": compile_actions(dep.get("on_voice_join", {})),
                "on_voice_leave": compile_actions(dep.get("on_voice_leave", {})),
                "raw_dep": dep
            })
        self.compiled_dependencies = compiled
        self.compiled_exclusive_dependencies = compiled_exclusive

    @staticmethod
    def _resolve_trigger_ids_ordered(trigger_raw) -> List[int]:
        """Возвращает упорядоченный список уникальных ID ролей из конфигурации."""
        if not trigger_raw:
            return []
        
        raw_list = []
        if isinstance(trigger_raw, list):
            raw_list = trigger_raw
        elif isinstance(trigger_raw, str):
            if " or " in trigger_raw.lower():
                raw_list = [p.strip() for p in trigger_raw.lower().split(" or ")]
            else:
                raw_list = [trigger_raw.strip()]
        else:
            raw_list = [trigger_raw]

        res = []
        seen = set()
        for item in raw_list:
            try:
                val = int(str(item).strip())
                if val not in seen:
                    seen.add(val)
                    res.append(val)
            except (ValueError, TypeError) as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:_resolve_trigger_ids_ordered")
        return res

    @staticmethod
    def _resolve_trigger_ids(trigger_raw) -> set:
        """Преобразует trigger_role_id (int, список int или строку с 'or') в множество ID."""
        if not trigger_raw:
            return set()
        
        if isinstance(trigger_raw, list):
            # per-item защита: одна нечисловая строка в правиле раньше валила
            # весь модуль (ValueError никто не ловил)
            result = set()
            for r in trigger_raw:
                if r and str(r).strip().lstrip('-').isdigit():
                    result.add(int(r))
            return result
        
        if isinstance(trigger_raw, str):
            # Поддержка формата "ID1 or ID2 or ID3"
            if " or " in trigger_raw.lower():
                parts = [p.strip() for p in trigger_raw.lower().split(" or ")]
                return {int(p) for p in parts if p.replace('-', '').isdigit()}
            # Поддержка одиночной строки
            if trigger_raw.strip().replace('-', '').isdigit():
                return {int(trigger_raw.strip())}
                
        # Поддержка int или других типов, приводимых к int
        try:
            return {int(trigger_raw)}
        except (ValueError, TypeError):
            return set()

    async def validate_rules_against_guild(self, guild: discord.Guild):
        """Проверяет настройки правил зависимостей ролей на предмет несуществующих ролей на сервере дс."""
        if not guild:
            return
            
        guild_role_ids = {role.id for role in guild.roles}
        warnings = []
        
        for idx, dep in enumerate(self.dependencies, 1):
            comment = dep.get("comment", "")
            rule_name = BotStrings.ROLE_DEP_RULE_NAMED.format(idx=idx, comment=comment[:30]) if comment else BotStrings.ROLE_DEP_RULE_UNNAMED.format(idx=idx)
            
            # 0. Проверяем правило взаимоисключающих ролей
            exclusive_raw = (
                dep.get("exclusive_roles") or 
                dep.get("mutually_exclusive_roles") or 
                dep.get("mutually_exclusive") or 
                dep.get("exclusive_group")
            )
            if exclusive_raw:
                group_ids = self._resolve_trigger_ids(exclusive_raw)
                for tid in group_ids:
                    if tid not in guild_role_ids:
                        warnings.append(BotStrings.ROLE_DEP_WARN_EXCLUSIVE_MISSING.format(rule_name=rule_name, tid=tid))
                req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
                if req_raw:
                    req_ids = self._resolve_trigger_ids(req_raw)
                    for req_id in req_ids:
                        if req_id not in guild_role_ids:
                            warnings.append(BotStrings.ROLE_DEP_WARN_EXCLUSIVE_REQ_MISSING.format(rule_name=rule_name, req_id=req_id))
                continue

            # 1. Проверяем триггеры
            trigger_raw = dep.get("trigger_role_id")
            trigger_ids = self._resolve_trigger_ids(trigger_raw)
            for tid in trigger_ids:
                if tid not in guild_role_ids:
                    warnings.append(BotStrings.ROLE_DEP_WARN_TRIGGER_MISSING.format(rule_name=rule_name, tid=tid))
            
            # 2. Проверяем обязательную роль
            req_raw = dep.get("required_role_id") or dep.get("required_roles") or dep.get("required_role") or dep.get("required_role_ids")
            if req_raw:
                req_ids = self._resolve_trigger_ids(req_raw)
                for req_id in req_ids:
                    if req_id not in guild_role_ids:
                        warnings.append(BotStrings.ROLE_DEP_WARN_REQUIRED_MISSING.format(rule_name=rule_name, req_id=req_id))
                    
            # 3. Проверяем действия
            for act_name, group in [("on_add", dep.get("on_add", {})), 
                                    ("on_remove", dep.get("on_remove", {})), 
                                    ("on_voice_join", dep.get("on_voice_join", {})), 
                                    ("on_voice_leave", dep.get("on_voice_leave", {}))]:
                if not group:
                    continue
                for pid in group.get("add_roles", []):
                    if pid and str(pid).isdigit():
                        if int(pid) not in guild_role_ids:
                            warnings.append(BotStrings.ROLE_DEP_WARN_ADD_MISSING.format(rule_name=rule_name, act_name=act_name, pid=pid))
                for pid in group.get("remove_roles", []):
                    if pid and str(pid).isdigit():
                        if int(pid) not in guild_role_ids:
                            warnings.append(BotStrings.ROLE_DEP_WARN_REMOVE_MISSING.format(rule_name=rule_name, act_name=act_name, pid=pid))
                            
        if warnings:
            warn_msg = BotStrings.LOG_ROLE_DEP_RULE_ISSUES.format(items="\n".join(warnings[:15]))
            if len(warnings) > 15:
                warn_msg += "\n" + BotStrings.LOG_ROLE_DEP_MORE_WARNINGS.format(count=len(warnings) - 15)
            await send_to_any_log("warning", warn_msg, emoji=LogEmojis.WARNING)

    def _get_configs_mtime_signature(self) -> float:
        """Возвращает максимальное время модификации среди папки правил и монолитного файла."""
        max_mtime = 0.0
        if os.path.exists(self.config_folder):
            for f in glob.glob(os.path.join(self.config_folder, "*.json")):
                try:
                    max_mtime = max(max_mtime, os.path.getmtime(f))
                except OSError as _exc:
                    log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:_get_configs_mtime_signature")
        if os.path.exists(self.config_path):
            try:
                max_mtime = max(max_mtime, os.path.getmtime(self.config_path))
            except OSError as _exc:
                log_suppressed_exception(_exc, "modules/discord_features/moderation/role_dependency/rules.py:_get_configs_mtime_signature")
        return max_mtime
