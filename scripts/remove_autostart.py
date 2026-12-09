# scripts/remove_autostart.py
"""Удаляет ярлык автозапуска из папки «Автозагрузка» Windows. Прав администратора не требует."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts_repeatable")))
from common_paths import (  # noqa: E402
    get_autostart_shortcut_path,
    interactive_pause,
)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from constants.strings import BotStrings  # noqa: E402


def main() -> int:
    shortcut_path = get_autostart_shortcut_path()
    try:
        if os.path.lexists(shortcut_path):
            os.remove(shortcut_path)
            print(BotStrings.SCRIPT_AUTOSTART_SHORTCUT_REMOVED)
        else:
            print(BotStrings.SCRIPT_AUTOSTART_SHORTCUT_NOT_FOUND.format(path=shortcut_path))
    except OSError as exc:
        print(
            BotStrings.SCRIPT_AUTOSTART_ERR_REMOVE.format(
                path=shortcut_path,
                error=exc,
            )
        )
        return 1

    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        interactive_pause()
    sys.exit(code)
