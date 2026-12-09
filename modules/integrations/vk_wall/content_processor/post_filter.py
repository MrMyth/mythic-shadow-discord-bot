# modules/integrations/vk_wall/content_processor/post_filter.py
import regex
from typing import Dict, Any
from log_system.logger_helper import send_to_any_log
from constants.base import ContentTypes
from constants.strings import BotStrings
from constants.emojis import LogEmojis
from modules.integrations.vk_wall.content_processor.config_resolver import ConfigResolver
from modules_utils.core.async_utils import safe_create_task

class PostFilter:
    """
    Статический класс, содержащий логику фильтрации постов.
    """

    @staticmethod
    def mustbe_condition_passed(post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        """Проверяет условия mustbe с учетом глобального отключения."""
        if group_config.get("disable_mustbe", False):
            return True

        for att_type in [
            ContentTypes.PHOTO,
            ContentTypes.VIDEO,
            ContentTypes.CLIP,
            ContentTypes.DOC,
            ContentTypes.AUDIO,
            ContentTypes.LINK,
            ContentTypes.ARTICLE,
            ContentTypes.POLL,
            ContentTypes.MAP,
            ContentTypes.MARKET
        ]:
            config = ConfigResolver.get_attachment_config(group_config, att_type)
            if not config["mustbe"]:
                continue
            enabled = config["enabled"]
            has_att = any(att["type"] == att_type for att in post.get("attachments", []))
            if enabled and not has_att:
                return False

        text = post.get("text", "").strip()
        text_config = ConfigResolver.get_attachment_config(group_config, "text")
        if text_config.get("mustbe", False) and not text:
            return False

        return True

    @staticmethod
    def skip_if_only_condition_passed(post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        """
        Checks whether post should be skipped based on skip_if_only flag.
        Returns True if post should be skipped.
        """
        if group_config.get("disable_skip_if_only", False):
            return False

        attachment_types = [att["type"] for att in post.get("attachments", [])]
        text = post.get("text", "").strip()
        group_name = group_config.get("name") or str(BotStrings.VK_UNKNOWN_GROUP_NAME)
        post_id = post.get("id", "unknown")

        if text:
            return False

        for att_type in attachment_types:
            config = ConfigResolver.get_attachment_config(group_config, att_type)
            if config.get("skip_if_only", False):
                other_attachments = [t for t in attachment_types if t != att_type]
                all_other_skip = all(
                    ConfigResolver.get_attachment_config(group_config, other_type).get("skip_if_only", False)
                    for other_type in other_attachments
                )
                if not other_attachments or all_other_skip:
                    safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_CONTAINS_ONLY_SKIP.format(post_id=post_id, group_name=group_name, att_type=att_type), emoji=LogEmojis.INFO))
                    return True

        return False

    @staticmethod
    def _to_list(value: Any) -> list:
        """Helper to convert value to list."""
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [str(value)]

    @staticmethod
    def should_skip_post(post: Dict[str, Any], group_config: Dict[str, Any]) -> bool:
        """Checks if post should be skipped or filtered."""
        group_name = group_config.get("name") or str(BotStrings.VK_UNKNOWN_GROUP_NAME)
        post_id = post.get("id", "unknown")

        skip_pinned = group_config.get("skip_pinned", True)
        if skip_pinned and int(post.get("is_pinned", 0)) == 1:
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_PINNED_POST.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
            return True

        skip_ads = group_config.get("skip_ads", True)
        if skip_ads and int(post.get("marked_as_ads", 0)) == 1:
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_AD_POST.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
            return True

        if isinstance(post.get("copy_history"), list) and post.get("copy_history"):
            exclude_reposts = group_config.get("exclude_reposts", False)
            if exclude_reposts:
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_REPOSTS_DISABLED_EXCLUDE.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
                return True
                
            repost_config = ConfigResolver.get_attachment_config(group_config, "repost")
            if not repost_config["enabled"]:
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_REPOSTS_DISABLED_CONFIG.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
                return True

        text = post.get("text", "") or ""
        if not text.strip():
            text = ""
        
        min_text_length = group_config.get("min_text_length", 0)
        if min_text_length > 0 and len(text) < min_text_length:
            safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_TEXT_TOO_SHORT.format(post_id=post_id, group_name=group_name, v0=len(text), min_text_length=min_text_length), emoji=LogEmojis.INFO))
            return True

        text_lower = text.lower()

        blacklist_words = [w.strip().lower() for w in PostFilter._to_list(group_config.get("blacklist_words")) if w.strip()]
        blacklist_regex = PostFilter._to_list(group_config.get("blacklist_regex"))

        has_blacklist_match = False

        if blacklist_words:
            if any(word in text_lower for word in blacklist_words):
                has_blacklist_match = True
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_CONTAINS_PROHIBITED_WORD_BLACKLIST.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))

        if not has_blacklist_match and blacklist_regex:
            for pattern in blacklist_regex:
                try:
                    if pattern and regex.search(str(pattern), text, regex.IGNORECASE):
                        has_blacklist_match = True
                        safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_CONTAINS_PROHIBITED_REGEX.format(post_id=post_id, group_name=group_name, pattern=pattern), emoji=LogEmojis.INFO))
                        break
                except regex.error as e:
                    safe_create_task(send_to_any_log("warning", BotStrings.LOG_VK_WALL_INVALID_REGULAR_EXPRESSION.format(pattern=pattern, e=e), emoji=LogEmojis.WARNING))

        if has_blacklist_match:
            if group_config.get("filter_text_only", False):
                post["text"] = " "
                post["__suppress_post_url__"] = True
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_TEXT_LINK_STRIPPED_ATTACHMENTS.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
                return False
            else:
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_BY_BLACKLIST.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
                return True

        whitelist_words = [w.strip().lower() for w in PostFilter._to_list(group_config.get("whitelist_words")) if w.strip()]
        whitelist_regex = PostFilter._to_list(group_config.get("whitelist_regex"))

        has_whitelist = bool(whitelist_words or whitelist_regex)

        if has_whitelist:
            matched = False
            if whitelist_words:
                if any(word in text_lower for word in whitelist_words):
                    matched = True
            if not matched and whitelist_regex:
                for pattern in whitelist_regex:
                    try:
                        if pattern and regex.search(str(pattern), text, regex.IGNORECASE):
                            matched = True
                            break
                    except regex.error as e:
                        safe_create_task(send_to_any_log("warning", BotStrings.LOG_VK_WALL_INVALID_REGULAR_EXPRESSION_WHITELIST_REGEX.format(pattern=pattern, e=e), emoji=LogEmojis.WARNING))
            if not matched:
                safe_create_task(send_to_any_log("info", BotStrings.LOG_VK_WALL_POST_GROUP_SKIPPED_DID_NOT_MATCH.format(post_id=post_id, group_name=group_name), emoji=LogEmojis.INFO))
                return True

        return False
