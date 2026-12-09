"""Redact configured .log/.txt logs and rotations without printing matched values.

The bot must be stopped; the process lock enforces this before any file is replaced.

Usage: python scripts_repeatable/redact_logs.py [--logs-dir PATH]
"""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid
import warnings


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_LOG_NAME_RE = re.compile(
    r"\.(?:log|txt)(?:\.\d+|\.[0-9]{4}-[0-9]{2}-[0-9]{2}(?:\.\d+)?)?$",
    re.IGNORECASE,
)


def _load_sanitizer():
    # Configuration warnings must not make this script print anything other
    # than counts and paths.  Secret values are never included in warnings.
    previous_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env")
            from settings.config import Config
            from settings.data_files import Files
            from log_system.redaction import redact_text, reset_secret_cache

            reset_secret_cache()
            encoding = Config.LOG_FILE_ENCODING if isinstance(Config.LOG_FILE_ENCODING, str) else "utf-8"
            return encoding, redact_text, Path(Files.LOGS_FOLDER)
    finally:
        logging.disable(previous_disable)


def _same_file_state(before, after) -> bool:
    return (
        before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ino == after.st_ino
    )


def _redact_file(path: Path, encoding: str, redact_text) -> int:
    """Atomically replace one log, refusing to overwrite concurrent appends."""
    if path.is_symlink() or not path.is_file():
        raise OSError("not a regular file")

    for attempt in range(5):
        before = path.stat()
        with open(path, "r", encoding=encoding, errors="surrogateescape", newline="") as source:
            original = source.read()
        redacted, replacements = redact_text(original)
        if redacted == original:
            return 0

        after_read = path.stat()
        if not _same_file_state(before, after_read):
            time.sleep(0.02)
            continue

        temp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.redact.tmp")
        try:
            with open(temp_path, "w", encoding=encoding, errors="surrogateescape", newline="") as target:
                target.write(redacted)
                target.flush()
                os.fsync(target.fileno())
            os.chmod(temp_path, stat.S_IMODE(before.st_mode))
            if not _same_file_state(before, path.stat()):
                time.sleep(0.02)
                continue
            os.replace(temp_path, path)
            return replacements
        except PermissionError:
            if attempt < 4:
                time.sleep(0.05 * (attempt + 1))
            continue
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    raise OSError("file changed or remained locked")


def _redact_logs(logs_dir_override: Path | None) -> int:
    from constants.strings import BotStrings

    try:
        encoding, redact_text, logs_folder = _load_sanitizer()
    except Exception:
        print(str(BotStrings.REDACT_LOGS_CONFIG_FAILED))
        return 1

    logs_dir = (logs_dir_override or logs_folder).resolve()
    try:
        candidates = sorted(
            path for path in logs_dir.iterdir()
            if _LOG_NAME_RE.search(path.name)
        )
    except Exception:
        print(str(BotStrings.REDACT_LOGS_SCAN_FAILED.format(path=logs_dir)))
        return 1

    scanned = 0
    changed = 0
    replacements = 0
    failed = 0
    for path in candidates:
        scanned += 1
        try:
            count = _redact_file(path, encoding, redact_text)
        except Exception:
            failed += 1
            print(str(BotStrings.REDACT_LOGS_FILE_FAILED.format(path=path)))
            continue
        if count:
            changed += 1
            replacements += count
            print(str(BotStrings.REDACT_LOGS_FILE_REDACTED.format(path=path)))

    print(str(BotStrings.REDACT_LOGS_SUMMARY.format(
        scanned=scanned,
        changed=changed,
        replacements=replacements,
        failed=failed,
    )))
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--logs-dir", type=Path)
    args = parser.parse_args()

    from constants.strings import BotStrings
    from startup.single_instance import ensure_single_instance, release_lock

    if not ensure_single_instance(str(ROOT), auto_exit=False):
        print(BotStrings.REDACT_LOGS_BOT_RUNNING)
        return 1
    try:
        return _redact_logs(args.logs_dir)
    finally:
        release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
