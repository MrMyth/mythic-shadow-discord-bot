# scripts_repeatable/install.py
# Dependency installer for Mythic Shadow Bot

import subprocess
import sys
import os
import time
import threading

scripts_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(scripts_dir)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from startup.deps import (  # единая константа таймаута pip и проверка lock
    PIP_RUN_TIMEOUT_SEC,
    RequirementsLockError,
    load_locked_requirements,
)
from constants.strings import BotStrings
from log_system.redaction import sanitize_text
from settings.data_files import Files

PIP_HELP_TIMEOUT_SEC = 15


def _pip_available() -> bool:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "--version"],
            capture_output=True, text=True, timeout=PIP_HELP_TIMEOUT_SEC,
            encoding="utf-8", errors="replace",
        )
        return result.returncode == 0
    except Exception:
        return False


def _pip_supports_break_system_packages() -> bool:
    """True, только если установленный pip реально понимает --break-system-packages."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--help"],
            capture_output=True, text=True, timeout=PIP_HELP_TIMEOUT_SEC,
            encoding="utf-8", errors="replace",
        )
        return "--break-system-packages" in (result.stdout or "")
    except Exception:
        return False


def run_command(command, description, captured_output: list[str] | None = None):
    """Выполняет команду из списка аргументов (без shell) и потоково печатает вывод.

    Список аргументов обязателен: путь проекта содержит пробел ("Discord bots"),
    а строковая команда без кавычек разбивалась бы неправильно.
    """
    if not isinstance(command, (list, tuple)):
        raise TypeError(str(BotStrings.INSTALL_COMMAND_INVALID.format(
            type_name=type(command).__name__
        )))
    print(BotStrings.INSTALL_WAIT.format(description=description))
    try:
        process = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace'
        )

        # readline() блокируется намертво, если pip завис: отдельный таймер
        # убивает процесс, чтобы установщик не висел бесконечно.
        timed_out = False

        def _kill_on_timeout():
            nonlocal timed_out
            if process.poll() is None:
                timed_out = True
                try:
                    process.kill()
                except OSError:
                    pass

        watchdog = threading.Timer(PIP_RUN_TIMEOUT_SEC, _kill_on_timeout)
        watchdog.daemon = True
        watchdog.start()
        try:
            while True:
                line = process.stdout.readline()
                if not line and process.poll() is not None:
                    break
                if line:
                    stripped = sanitize_text(line).strip()
                    if captured_output is not None:
                        captured_output.append(stripped)
                    if "Requirement already satisfied" in stripped:
                        continue
                    print(BotStrings.LOG_INSTALL_MSG.format(stripped=stripped))
        finally:
            watchdog.cancel()

        return_code = process.poll()
        if timed_out:
            print(BotStrings.INSTALL_PIP_TIMEOUT.format(seconds=PIP_RUN_TIMEOUT_SEC, description=description))
            return False
        if return_code == 0:
            print(BotStrings.INSTALL_OK.format(description=description))
            return True
        else:
            print(BotStrings.INSTALL_FAIL.format(code=return_code, description=description))
            return False
    except Exception as e:
        print(BotStrings.INSTALL_CRITICAL.format(
            command=sanitize_text(command), error=sanitize_text(e)
        ))
        return False

def _pip_install(
    command,
    description,
    supports_break: bool,
    break_description,
) -> bool:
    output: list[str] = []
    if run_command(command, description, captured_output=output):
        return True
    managed_error = any(
        "externally-managed-environment" in line.lower()
        or "externally managed environment" in line.lower()
        for line in output
    )
    if managed_error and supports_break:
        return run_command(
            [*command, "--break-system-packages"],
            break_description,
        )
    return False


def main():
    os.chdir(project_root)

    os.system('cls' if os.name == 'nt' else 'clear')

    print("=" * 60)
    print(BotStrings.INSTALL_TITLE)
    print("=" * 60)

    print(BotStrings.LOG_INSTALL_PYTHON_VERSION.format(v0=sys.version.split()[0]))
    if sys.version_info < (3, 10):
        print(BotStrings.INSTALL_PYTHON_REQUIRED)
        input(BotStrings.INSTALL_PRESS_ENTER)
        sys.exit(1)

    req_file = os.path.join(project_root, "requirements.lock")
    try:
        load_locked_requirements(req_file)
    except RequirementsLockError as exc:
        print(BotStrings.DEPS_LOCK_INVALID.format(error=exc))
        input(BotStrings.INSTALL_PRESS_ENTER)
        sys.exit(1)

    pip_ok = _pip_available()

    if not pip_ok:
        print(BotStrings.INSTALL_PIP_NOT_FOUND)
        try:
            if not run_command(
                [sys.executable, "-m", "ensurepip", "--upgrade"],
                BotStrings.INSTALL_PIP_ENSUREPIP,
            ):
                raise RuntimeError(str(BotStrings.DEPS_PIP_STILL_UNAVAILABLE))
        except Exception as e:
            print(BotStrings.INSTALL_PIP_FAILED.format(error=e))
            input(BotStrings.INSTALL_PRESS_ENTER)
            sys.exit(1)
        if not _pip_available():
            print(BotStrings.INSTALL_PIP_FAILED.format(error=BotStrings.DEPS_PIP_STILL_UNAVAILABLE))
            input(BotStrings.INSTALL_PRESS_ENTER)
            sys.exit(1)

    cmd_upgrade = [sys.executable, "-m", "pip", "install", "-q", "--upgrade", "pip"]
    _pip_install(
        cmd_upgrade,
        BotStrings.INSTALL_PIP_UPGRADE,
        _pip_supports_break_system_packages(),
        BotStrings.INSTALL_PIP_UPGRADE_BREAK,
    )

    print(BotStrings.INSTALL_CHECK_DIRS)
    folders_to_create = [
        Files.DATA_PATH,
        Files.GLOBAL_CONFIGS_FOLDER,
        Files.DB_FOLDER,
        Files.JSON_FOLDER,
        Files.SYSTEM_CONFIGS_FOLDER,
        Files.CACHE_FOLDER,
        Files.ROLE_DEPENDENCIES_FOLDER,
        Files.CHANNEL_NOTIFY_FOLDER,
        Files.LOGS_FOLDER,
    ]
    for folder in folders_to_create:
        folder_path = os.path.join(project_root, folder)
        if not os.path.exists(folder_path):
            os.makedirs(folder_path, exist_ok=True)
            print(BotStrings.INSTALL_DIR_CREATED.format(folder=folder))
        else:
            print(BotStrings.INSTALL_DIR_EXISTS.format(folder=folder))

    env_file = os.path.join(project_root, ".env")
    env_example = os.path.join(project_root, ".env.example")
    if not os.path.exists(env_file):
        print(BotStrings.INSTALL_ENV_MISSING)
        if os.path.exists(env_example):
            try:
                import shutil
                shutil.copyfile(env_example, env_file)
                print(BotStrings.INSTALL_ENV_CREATED)
            except Exception as e:
                print(BotStrings.INSTALL_ENV_COPY_ERROR.format(error=e))
        else:
            print(BotStrings.INSTALL_ENV_EXAMPLE_MISSING)

    cmd_req = [sys.executable, "-m", "pip", "install", "-r", req_file]
    if not _pip_install(
        cmd_req,
        BotStrings.INSTALL_REQ,
        _pip_supports_break_system_packages(),
        BotStrings.INSTALL_REQ_BREAK,
    ):
        input(BotStrings.INSTALL_PRESS_ENTER)
        sys.exit(1)

    print("\n" + "=" * 60)
    print(BotStrings.INSTALL_DONE)
    print(BotStrings.INSTALL_DONE_HINT)
    print("=" * 60)

    try:
        choice = input(BotStrings.INSTALL_START_PROMPT).strip().lower()
        if choice in ['y', 'yes']:
            print(BotStrings.INSTALL_STARTING)
            # Единая схема запуска (как ярлык и автозапуск): супервизор + бот
            # в одном консольном окне, а не голый start.py без присмотра.
            start_script = os.path.join(scripts_dir, "start_bot.py")
            if os.path.exists(start_script):
                if os.name == 'nt':
                    subprocess.Popen([sys.executable, start_script], creationflags=subprocess.CREATE_NEW_CONSOLE)
                else:
                    subprocess.Popen([sys.executable, start_script])
                time.sleep(1)
            else:
                print(BotStrings.INSTALL_START_NOT_FOUND.format(file=start_script))
                input(BotStrings.INSTALL_PRESS_ENTER)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(BotStrings.INSTALL_START_FAILED.format(error=e))
        input(BotStrings.INSTALL_PRESS_ENTER)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(BotStrings.INSTALL_CANCELLED)
        sys.exit(0)
    except Exception as e:
        print(BotStrings.INSTALL_FATAL.format(error=e))
        input(BotStrings.INSTALL_PRESS_ENTER)
        sys.exit(1)
