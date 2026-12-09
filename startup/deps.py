# Авто-проверка и установка зависимостей до любых импортов проекта.
# Использует stdlib и локальные строки проекта (без внешних зависимостей).
import os
import sys
import subprocess
import importlib.metadata
import re
import codecs
import threading

from log_system.redaction import sanitize_text
from startup.error_handler import sanitize_error

CRITICAL_PACKAGES = ("discord", "aiohttp", "dotenv", "aiosqlite", "psutil", "watchdog")
PIP_HELP_TIMEOUT_SEC = 15
PIP_RUN_TIMEOUT_SEC = 600
PIP_NETWORK_TIMEOUT_SEC = 30
PIP_NETWORK_RETRIES = 2


def _missing_packages() -> list:
    """Возвращает список критичных пакетов, которые не импортируются сейчас."""
    missing = []
    for name in CRITICAL_PACKAGES:
        try:
            __import__(name)
        except Exception as exc:
            detail = sanitize_error(exc) or type(exc).__name__
            missing.append(f"{name} ({detail})")
    return missing


class RequirementsLockError(RuntimeError):
    """The required dependency lock is missing, unreadable or malformed."""


def load_locked_requirements(req_file: str) -> list[tuple[str, str]]:
    """Read a non-empty dependency lock containing only pinned packages."""
    try:
        with open(req_file, "r", encoding="utf-8") as source:
            lines = source.readlines()
    except (OSError, UnicodeError) as exc:
        raise RequirementsLockError(f"Unable to read {req_file}: {type(exc).__name__}") from exc

    entries = []
    for line_number, line in enumerate(lines, 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)", line)
        if not match:
            raise RequirementsLockError(
                f"Invalid pinned requirement in {req_file}:{line_number}"
            )
        entries.append(match.groups())
    if not entries:
        raise RequirementsLockError(f"Dependency lock is empty: {req_file}")
    return entries


def _locked_package_mismatches() -> list[str]:
    """Return pinned distributions whose installed version differs from the lock."""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    req_file = os.path.join(project_root, "requirements.lock")
    entries = load_locked_requirements(req_file)

    mismatches = []
    for name, expected in entries:
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            mismatches.append(f"{name} (not installed, required {expected})")
        else:
            if installed != expected:
                mismatches.append(f"{name} (installed {installed}, required {expected})")
    return mismatches


def _run_python_module(args: list, timeout: int, stream_output: bool = False):
    """Run the current interpreter, optionally streaming sanitized output."""
    command = [sys.executable, "-m", *args]
    if not stream_output:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    collected: list[str] = []
    pending = ""
    reader_error = None
    timed_out = False
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def emit(text: str) -> None:
        nonlocal pending
        pending += text
        while True:
            boundary = re.search(r"[\r\n]", pending)
            if boundary is None:
                return
            segment = pending[:boundary.start()]
            terminator = pending[boundary.start()]
            pending = pending[boundary.start() + 1:]
            safe_segment = sanitize_text(segment)
            collected.append(safe_segment + terminator)
            print(safe_segment, end=terminator, flush=True)

    def read_output() -> None:
        nonlocal reader_error, pending
        try:
            while True:
                chunk = process.stdout.read(4096)
                if not chunk:
                    break
                emit(decoder.decode(chunk))
            emit(decoder.decode(b"", final=True))
            if pending:
                safe_pending = sanitize_text(pending)
                collected.append(safe_pending)
                print(safe_pending, end="", flush=True)
                pending = ""
        except Exception as exc:
            reader_error = exc
            if process.poll() is None:
                process.kill()
        finally:
            reader_done.set()

    def kill_on_timeout() -> None:
        nonlocal timed_out
        if process.poll() is None:
            timed_out = True
            try:
                process.kill()
            except OSError:
                pass

    reader_done = threading.Event()
    watchdog = threading.Timer(timeout, kill_on_timeout)
    watchdog.daemon = True
    reader = threading.Thread(target=read_output, daemon=True)
    watchdog.start()
    reader.start()
    try:
        return_code = process.wait()
        reader.join()
    finally:
        watchdog.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()

    if timed_out:
        raise subprocess.TimeoutExpired(
            command, timeout, output="".join(collected)
        )
    if reader_error is not None:
        raise reader_error
    return subprocess.CompletedProcess(
        command, return_code, stdout="".join(collected), stderr=""
    )


def _pip_available() -> bool:
    try:
        return _run_python_module(["pip", "--version"], PIP_HELP_TIMEOUT_SEC).returncode == 0
    except Exception:
        return False


def _process_error(result) -> str:
    """Return a short sanitized diagnostic from a failed subprocess."""
    output = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
    if not output:
        return f"exit code {getattr(result, 'returncode', 'unknown')}"
    return sanitize_error(output)[-2000:]


def _pip_supports_break_system_packages() -> bool:
    """True, только если установленный pip реально понимает --break-system-packages."""
    try:
        result = _run_python_module(["pip", "install", "--help"], PIP_HELP_TIMEOUT_SEC)
        return "--break-system-packages" in (result.stdout or "")
    except Exception:
        return False


def _is_externally_managed_error(result) -> bool:
    output = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").lower()
    return (
        "externally-managed-environment" in output
        or "externally managed environment" in output
    )


def _pip_install(args: list[str]):
    """Try a normal install first; override PEP 668 only after that exact error."""
    result = _run_python_module(args, PIP_RUN_TIMEOUT_SEC, stream_output=True)
    if (
        result.returncode != 0
        and _is_externally_managed_error(result)
        and _pip_supports_break_system_packages()
    ):
        return _run_python_module(
            [*args, "--break-system-packages"],
            PIP_RUN_TIMEOUT_SEC,
            stream_output=True,
        )
    return result


def check_and_install_deps() -> bool:
    """Проверяет критические зависимости и устанавливает requirements через pip.

    pip восстанавливается только локальным ``ensurepip`` текущего Python.
    Удалённая загрузка и запуск get-pip.py больше не выполняются.
    """
    from constants.strings import BotStrings
    try:
        mismatched = _locked_package_mismatches()
    except RequirementsLockError as exc:
        print(
            BotStrings.DEPS_LOCK_INVALID.format(error=sanitize_error(exc)),
            file=sys.stderr,
        )
        sys.exit(1)
    # Проверять импортами до обновления lock нельзя: pip затем заменит модуль,
    # уже загруженный старый версией в этом процессе.
    missing = [] if mismatched else _missing_packages()
    if not missing and not mismatched:
        return True

    if missing:
        print(BotStrings.DEPS_MISSING)
        print(BotStrings.DEPS_MISSING_PACKAGES_LIST.format(packages=", ".join(missing)))
    if mismatched:
        print(
            BotStrings.DEPS_LOCKED_MISMATCH.format(packages=", ".join(mismatched)),
            file=sys.stderr,
        )

    if not _pip_available():
        print(BotStrings.DEPS_PIP_INSTALLING, file=sys.stderr)
        try:
            result = _run_python_module(["ensurepip", "--upgrade"], PIP_RUN_TIMEOUT_SEC)
            if result.returncode != 0:
                raise RuntimeError(_process_error(result))
        except Exception as exc:
            print(
                BotStrings.DEPS_PIP_FAILED.format(
                    error=sanitize_error(exc) or type(exc).__name__
                ),
                file=sys.stderr,
            )
            print(BotStrings.DEPS_INSTALL_MANUALLY, file=sys.stderr)
            sys.exit(1)
        if not _pip_available():
            print(
                BotStrings.DEPS_PIP_FAILED.format(error=str(BotStrings.DEPS_PIP_STILL_UNAVAILABLE)),
                file=sys.stderr,
            )
            print(BotStrings.DEPS_INSTALL_MANUALLY, file=sys.stderr)
            sys.exit(1)

    print(BotStrings.DEPS_INSTALLING)
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    req_file = os.path.join(project_root, "requirements.lock")
    if os.path.exists(req_file):
        cmd = [
            "pip", "install",
            "--progress-bar", "on",
            "--no-input",
            "--disable-pip-version-check",
            "--timeout", str(PIP_NETWORK_TIMEOUT_SEC),
            "--retries", str(PIP_NETWORK_RETRIES),
            "-r", req_file,
        ]
        try:
            result = _pip_install(cmd)
            if result.returncode != 0:
                print(
                    BotStrings.DEPS_INSTALL_ERROR.format(error=_process_error(result)),
                    file=sys.stderr,
                )
        except Exception as exc:
            print(
                BotStrings.DEPS_INSTALL_ERROR.format(
                    error=sanitize_error(exc) or type(exc).__name__
                ),
                file=sys.stderr,
            )
    else:
        print(BotStrings.DEPS_REQ_MISSING.format(file=req_file), file=sys.stderr)

    # Повторная проверка после установки: pip мог не установить часть пакетов
    # (например, несовместимая версия Python или сетевой сбой).
    still_missing = _missing_packages()
    still_mismatched = _locked_package_mismatches()
    if still_missing:
        print(BotStrings.DEPS_STILL_MISSING.format(packages=", ".join(still_missing)), file=sys.stderr)
    if still_mismatched:
        print(
            BotStrings.DEPS_LOCKED_STILL_MISMATCH.format(
                packages=", ".join(still_mismatched)
            ),
            file=sys.stderr,
        )
    if still_missing or still_mismatched:
        print(BotStrings.DEPS_INSTALL_MANUALLY, file=sys.stderr)
        sys.exit(1)

    print(BotStrings.DEPS_ALL_AVAILABLE)
    return True
