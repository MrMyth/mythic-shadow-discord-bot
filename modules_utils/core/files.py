# modules_utils/core/files.py
import os
from settings.data_files import Files
from modules_utils.core.suppressed_log import log_suppressed_exception

PROJECT_ROOT = Files.PROJECT_ROOT

def get_config_path(*path_parts: str) -> str:
    """Возвращает абсолютный путь к файлу/папке конфигураций (по умолчанию в data/json или data/json/system_configs)"""
    full_path = os.path.join(Files.JSON_FOLDER, *path_parts)
    if not os.path.exists(full_path) and path_parts and len(path_parts) == 1:
        system_path = os.path.join(Files.SYSTEM_CONFIGS_FOLDER, path_parts[0])
        if os.path.exists(system_path):
            return system_path
    try:
        if path_parts:
            last_part = path_parts[-1]
            if not os.path.splitext(last_part)[1]:
                os.makedirs(full_path, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
        else:
            os.makedirs(full_path, exist_ok=True)
    except Exception as _exc:
        log_suppressed_exception(_exc, "modules_utils/core/files.py:get_config_path")
    return full_path

def get_project_path(*path_parts: str) -> str:
    """Возвращает абсолютный путь к файлу/папке в проекте"""
    return os.path.join(PROJECT_ROOT, *path_parts)
