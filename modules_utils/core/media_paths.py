from __future__ import annotations

import os
from typing import Optional

from settings.data_files import Files

_MEDIA_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".mp4", ".mov", ".webm", ".mp3", ".ogg", ".wav", ".flac",
}
_DEFAULT_MAX_BYTES = 25 * 1024 * 1024


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath((os.path.normcase(path), os.path.normcase(root))) == os.path.normcase(root)
    except ValueError:
        return False


def resolve_local_media_file(
    path_or_url: Optional[str],
    config_file: Optional[str] = None,
    config_folder: Optional[str] = None,
) -> Optional[str]:
    if not isinstance(path_or_url, str):
        return None
    clean = path_or_url.strip()
    if not clean or clean.startswith(("http://", "https://", "attachment://", "data:")):
        return None

    assets_root = os.path.realpath(Files.ASSETS_FOLDER)
    roots = [assets_root]
    if config_file:
        roots.append(os.path.realpath(os.path.dirname(os.path.abspath(config_file))))
    if config_folder:
        roots.append(os.path.realpath(config_folder))

    candidates = []
    if os.path.isabs(clean):
        candidates.append(clean)
    else:
        candidates.extend(os.path.join(root, clean) for root in roots)
        candidates.append(os.path.join(os.path.realpath(Files.PROJECT_ROOT), clean))

    try:
        from settings.config import Config
        max_bytes = int(getattr(Config, "MEDIA_MAX_DOWNLOAD_BYTES", _DEFAULT_MAX_BYTES))
    except (TypeError, ValueError):
        max_bytes = _DEFAULT_MAX_BYTES
    max_bytes = max(1, max_bytes)

    for candidate in candidates:
        real_path = os.path.realpath(candidate)
        if not any(_inside(real_path, root) for root in roots):
            continue
        if os.path.splitext(real_path)[1].lower() not in _MEDIA_EXTENSIONS:
            continue
        try:
            if os.path.isfile(real_path) and 0 < os.path.getsize(real_path) <= max_bytes:
                return real_path
        except OSError:
            continue
    return None
