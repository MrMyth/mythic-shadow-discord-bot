# settings/config_validator.py
from log_system.logger_helper import send_to_any_log
from settings.config import Config
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.type_utils import resolve_env_reference


def _token_value(raw_token):
    return resolve_env_reference(raw_token)


async def _all_vk_groups_have_local_tokens():
    """
    Проверяет, у всех ли настроенных VK-групп (wall + live) задан локальный vk_token.

    :return: True — у всех групп есть локальный токен (общий VK_TOKEN не нужен);
             False — есть хотя бы одна группа без локального токена;
             None — конфиги групп не удалось загрузить/групп нет, проверить невозможно.
    """
    groups = []
    try:
        if Config.ENABLE_VK_WALL_MONITORING:
            from modules.integrations.vk_wall.group_search import load_groups
            groups.extend(await load_groups())
        if Config.ENABLE_VK_LIVE_MONITORING:
            from modules.integrations.streams.vk_live.live_config import load_live_configs
            groups.extend(await load_live_configs())
    except Exception:
        return None

    if not groups:
        return None

    from log_system.redaction import register_secret_values

    tokens = [_token_value(group.get("vk_token")) for group in groups]
    register_secret_values(token for token in tokens if isinstance(token, str))
    return all(bool(token) for token in tokens)


async def validate_required_tokens():
    """Проверяет обязательные токены и условно-обязательные (зависят от включённых модулей)."""
    errors = []
    warnings = []
    discord_token = _token_value(Config.DISCORD_BOT_TOKEN)
    vk_token = _token_value(Config.VK_TOKEN)
    vk_service_token = _token_value(Config.VK_SERVICE_TOKEN)
    youtube_key = _token_value(Config.YOUTUBE_API_KEY)
    twitch_client_id = _token_value(Config.TWITCH_CLIENT_ID)
    twitch_client_secret = _token_value(Config.TWITCH_CLIENT_SECRET)

    from log_system.redaction import register_secret_values
    register_secret_values(
        value for value in (
            discord_token, vk_token, vk_service_token, youtube_key,
            twitch_client_id, twitch_client_secret,
        ) if isinstance(value, str)
    )

    # --- Безусловно обязательные ---
    if not discord_token:
        errors.append(str(BotStrings.LOG_CONFIG_DISCORD_TOKEN_MISSING))

    has_global_vk_token = bool(vk_token or vk_service_token)
    if not has_global_vk_token and (Config.ENABLE_VK_WALL_MONITORING or Config.ENABLE_VK_LIVE_MONITORING):
        all_groups_have_local_tokens = await _all_vk_groups_have_local_tokens()
        if all_groups_have_local_tokens is False:
            errors.append(str(BotStrings.LOG_CONFIG_VK_TOKEN_MISSING_GROUPS))
        elif all_groups_have_local_tokens is None:
            warnings.append(str(BotStrings.LOG_CONFIG_VK_TOKEN_UNCHECKED))
        else:
            warnings.append(str(BotStrings.LOG_CONFIG_VK_TOKEN_LOCAL_OK))

    # --- Условно обязательные: нужны только если соответствующий модуль включён ---
    if Config.ENABLE_YOUTUBE_MONITORING and not youtube_key:
        await send_to_any_log(
            "info",
            BotStrings.LOG_CONFIG_YOUTUBE_KEY_MISSING,
            emoji=LogEmojis.INFO,
        )

    if Config.ENABLE_TWITCH_LIVE_MONITORING:
        use_scraper_primary = getattr(Config, "TWITCH_USE_SCRAPER_PRIMARY", True)
        if not use_scraper_primary:
            if not twitch_client_id:
                errors.append(str(BotStrings.LOG_CONFIG_TWITCH_CLIENT_ID_MISSING))
            if not twitch_client_secret:
                errors.append(str(BotStrings.LOG_CONFIG_TWITCH_CLIENT_SECRET_MISSING))
        else:
            if not twitch_client_id or not twitch_client_secret:
                if not Config.TWITCH_KEYS_MISSING_NOTICED:
                    Config.TWITCH_KEYS_MISSING_NOTICED = True
                    await send_to_any_log("info", BotStrings.LOG_TWITCH_MISSING_KEYS_NOTICE, emoji=LogEmojis.INFO)

    # --- Предупреждения: заданы, но скрыто пустые ---
    if vk_token and len(vk_token) < 20:
        warnings.append(BotStrings.LOG_CONFIG_VK_TOKEN_SHORT.format(length=len(vk_token)))

    if vk_service_token and len(vk_service_token) < 20:
        warnings.append(BotStrings.LOG_CONFIG_VK_SERVICE_TOKEN_SHORT.format(length=len(vk_service_token)))

    if discord_token and len(discord_token) < 50:
        warnings.append(BotStrings.LOG_CONFIG_DISCORD_TOKEN_SHORT.format(length=len(discord_token)))

    # Выводим предупреждения
    for w in warnings:
        await send_to_any_log("warning", w, emoji=LogEmojis.WARNING)

    # Выводим ошибки и переводим бота в режим ожидания
    if errors:
        for error in errors:
            await send_to_any_log("critical", error, emoji=LogEmojis.CRITICAL, targets=["console", "file"])
        Config.DISABLE_BOT = True
        await send_to_any_log(
            "critical",
            BotStrings.LOG_CONFIG_DISABLE_BOT_TRUE_ENV.format(v0=len(errors)),
            emoji=LogEmojis.CRITICAL,
            targets=["console", "file"]
        )
        return

    # Успех — выводим информацию о токенах
    from modules_utils.core.type_utils import get_vk_token_description
    if vk_token:
        vk_desc = get_vk_token_description(vk_token)
        await send_to_any_log("info", BotStrings.LOG_CONFIG_VK_TOKEN.format(vk_desc=vk_desc), emoji=LogEmojis.CONFIG)
    if vk_service_token:
        vk_desc = get_vk_token_description(vk_service_token)
        await send_to_any_log("info", BotStrings.LOG_CONFIG_VK_SERVICE_TOKEN.format(vk_desc=vk_desc), emoji=LogEmojis.CONFIG)
    await send_to_any_log("success", BotStrings.LOG_CONFIG_MSG, emoji=LogEmojis.SUCCESS)


def _is_channel_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


async def validate_destinations() -> bool:
    """Validate env-only destinations without requiring per-JSON overrides."""
    errors = []
    warnings = []
    user_channel = getattr(Config, "USER_ACTIVITY_LOG_CHANNEL_ID", None)
    game_channel = getattr(Config, "GAME_TRACKER_CHANNEL_ID", None)

    if Config.ENABLE_USER_ACTIVITY_MODULE:
        if user_channel is not None and not _is_channel_id(user_channel):
            errors.append(str(BotStrings.ERR_USER_ACTIVITY_CHANNEL_ID))
        elif not user_channel:
            warnings.append(str(BotStrings.LOG_USER_ACT_USER_ACTIVITY_LOG_CHANNEL_ID))

    if Config.ENABLE_GAME_TRACKER_MODULE:
        selected_channel = game_channel
        if selected_channel is not None and not _is_channel_id(selected_channel):
            errors.append(str(BotStrings.ERR_GAME_TRACKER_CHANNEL_ID))
        elif not selected_channel:
            warnings.append(str(BotStrings.GAME_TRACKER_CHANNEL_NOT_SET))

    for warning in warnings:
        await send_to_any_log("warning", warning, emoji=LogEmojis.WARNING)
    for error in errors:
        await send_to_any_log("critical", error, emoji=LogEmojis.CRITICAL, targets=["console", "file"])
    if errors:
        Config.DISABLE_BOT = True
        return False
    return True


async def validate_paths():
    """Проверяет доступность папки для данных."""
    import os
    from settings.data_files import Files
    try:
        os.makedirs(Files.DATA_PATH, exist_ok=True)
        test_file = os.path.join(Files.DATA_PATH, ".test_write")
        with open(test_file, 'w') as f:
            f.write("test")
        os.remove(test_file)
        await send_to_any_log("success", BotStrings.LOG_CONFIG_MSG_3768.format(Config_DATA_FOLDER=Files.DATA_PATH),
                              emoji=LogEmojis.DATABASE)
    except Exception as e:
        error_msg = BotStrings.LOG_CONFIG_DATA_FOLDER_UNUSABLE.format(folder=Files.DATA_PATH, error=e)
        await send_to_any_log("critical", error_msg, emoji=LogEmojis.CRITICAL)
        raise RuntimeError(error_msg) from e


async def validate_intents():
    """Проверяет осмысленность настроек intents."""
    if not Config.INTENTS_MESSAGE_CONTENT:
        await send_to_any_log(
            "warning",
            BotStrings.LOG_CONFIG_INTENTS_MESSAGE_CONTENT,
            emoji=LogEmojis.WARNING,
        )


async def validate_config():
    """Полная проверка конфигурации перед запуском бота."""
    if Config.DISABLE_BOT:
        return

    await send_to_any_log("info", BotStrings.LOG_CONFIG_MSG_544A, emoji=LogEmojis.CONFIG)

    try:
        await validate_paths()
        await validate_required_tokens()
        # validate_required_tokens() выставляет DISABLE_BOT при критичных
        # ошибках конфигурации — дальше проверять и запускать бот нельзя.
        if Config.DISABLE_BOT:
            return
        if not await validate_destinations():
            return
        await validate_intents()
        await send_to_any_log("success", BotStrings.LOG_CONFIG_MSG_BE86,
                              emoji=LogEmojis.SUCCESS)
    except Exception as e:
        await send_to_any_log("critical", BotStrings.LOG_CONFIG_MSG_07A7.format(e=e),
                              emoji=LogEmojis.CRITICAL)
        raise
