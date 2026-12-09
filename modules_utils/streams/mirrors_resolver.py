"""Resolve stream/video mirrors from channel configuration."""
from typing import Any, Dict, List, Optional, Tuple


def _normalize_mirrors(raw: Any) -> List[Tuple[str, str]]:
    result: List[Tuple[str, str]] = []
    seen = set()
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif isinstance(raw, list):
        pairs = [
            (item.get("platform") or item.get("name"), item.get("url") or item.get("link"))
            for item in raw
            if isinstance(item, dict)
        ]
    else:
        pairs = []

    for platform_name, platform_url in pairs:
        if not platform_name or not platform_url:
            continue
        url = str(platform_url).strip()
        if not url.startswith(("http://", "https://")):
            continue
        name = str(platform_name).strip()
        normalized_name = name.lower()
        if not name or normalized_name in seen:
            continue
        seen.add(normalized_name)
        result.append((name, url))
    return result


def resolve_mirrors(
    config: Dict[str, Any],
    is_video: bool = False,
    game: Optional[str] = None,
) -> List[Tuple[str, str]]:
    raw_mirrors = config.get("mirrors")
    if not isinstance(raw_mirrors, dict):
        return []

    section = raw_mirrors.get("video" if is_video else "stream")
    if not isinstance(section, dict):
        return []

    chosen = None
    by_game = section.get("by_game")
    if game and isinstance(by_game, dict):
        normalized_game = str(game).strip().lower()
        for game_key, mirrors_for_game in by_game.items():
            if isinstance(game_key, str) and game_key.strip().lower() == normalized_game:
                chosen = mirrors_for_game
                break

    if chosen is None:
        chosen = section.get("default")
    return _normalize_mirrors(chosen)
