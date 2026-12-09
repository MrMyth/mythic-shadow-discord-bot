# scripts_repeatable/cleanup_pycache.py
"""Рекурсивно удаляет все папки __pycache__ в корне проекта.

Тот же функционал, что и автоматическая чистка при старте бота
(cleanup_pycache в run_forever), но запускается вручную.
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common_paths import ROOT  # noqa: E402
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402


def main() -> int:
    removed = 0
    for root, dirs, _files in os.walk(ROOT):
        # data/ не трогаем: там нет __pycache__, но не будем и заходить зря
        dirs[:] = [d for d in dirs if d not in ("venv", ".venv", "data")]
        if "__pycache__" in dirs:
            pycache_path = os.path.join(root, "__pycache__")
            # ignore_errors=True уже подавляет ошибки — отдельный try/except мёртвый.
            shutil.rmtree(pycache_path, ignore_errors=True)
            removed += 1
    print(BotStrings.SCRIPT_CLEANUP_REMOVED.format(n=removed))
    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        from common_paths import interactive_pause
        interactive_pause()
    sys.exit(code)
