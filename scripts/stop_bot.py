"""Создаёт stop flag и завершает только процессы этого проекта."""
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts_repeatable")))
from common_paths import ROOT, START_SCRIPT, STOP_FLAG_FILE  # noqa: E402
sys.path.insert(0, ROOT)
from constants.strings import BotStrings  # noqa: E402


def _script_argument(cmdline):
    if len(cmdline) < 2:
        return None
    index = 1
    while index < len(cmdline):
        argument = cmdline[index]
        if argument == "--":
            return cmdline[index + 1] if index + 1 < len(cmdline) else None
        if argument in ("-c", "-m"):
            return None
        if argument in ("-W", "-X", "--check-hash-based-pycs"):
            index += 2
            continue
        if re.match(r"^-[WX].+", argument) or re.match(r"^-[bBdEhiIOPqSsuvVx]+$", argument):
            index += 1
            continue
        if argument.startswith("-"):
            return None
        return argument
    return None


def _process_match(process, current_pid: int):
    """Return True/False for a bot process, or None when a relative path is unverifiable."""
    try:
        if process.pid == current_pid:
            return False
        name = (process.info.get("name") or "").lower()
        if os.name == "nt":
            if not re.fullmatch(r"pythonw?\d*(?:\.\d+)*\.exe", name):
                return False
        elif not re.fullmatch(r"pythonw?\d*(?:\.\d+)*", name):
            return False
        cmdline = process.info.get("cmdline") or []
        script_argument = _script_argument(cmdline)
        if not script_argument:
            return False
        target = os.path.normcase(os.path.realpath(START_SCRIPT))
        if os.path.isabs(script_argument):
            candidate = os.path.normcase(os.path.realpath(script_argument))
            return candidate == target
        if os.path.basename(script_argument).lower() != "start.py":
            return False
        cwd = process.info.get("cwd")
        if not cwd:
            return None
        candidate = os.path.normcase(os.path.realpath(os.path.join(cwd, script_argument)))
        return candidate == target
    except (OSError, ValueError):
        return None


def _stop_with_psutil() -> int:
    import psutil

    current_pid = os.getpid()
    targets = []
    uncertain = 0
    for process in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        match = _process_match(process, current_pid)
        if match is True:
            targets.append(process)
        elif match is None:
            uncertain += 1

    for process in targets:
        try:
            process.terminate()
            try:
                process.wait(timeout=3)
            except psutil.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        except psutil.NoSuchProcess:
            continue
        except psutil.Error as error:
            print(BotStrings.SCRIPT_STOP_PROCESS_ERR.format(e=error))
            return 1

    remaining = 0
    for process in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        match = _process_match(process, current_pid)
        if match is True:
            remaining += 1
        elif match is None:
            uncertain += 1

    if remaining or uncertain:
        detail = f"remaining={remaining}, unverifiable_relative={uncertain}"
        print(BotStrings.SCRIPT_STOP_PROCESS_ERR.format(e=detail))
        return 1
    return 0


def main() -> int:
    try:
        import psutil  # noqa: F401
    except ImportError:
        print(str(BotStrings.SCRIPT_STOP_PSUTIL_REQUIRED))
        return 1

    try:
        with open(STOP_FLAG_FILE, "w", encoding="utf-8") as flag_file:
            flag_file.write("stop")
        print(BotStrings.SCRIPT_STOP_FLAG_CREATED)
    except OSError as error:
        print(BotStrings.SCRIPT_STOP_FLAG_ERR.format(e=error))
        return 1

    try:
        result = _stop_with_psutil()
    except Exception as error:
        print(BotStrings.SCRIPT_STOP_PROCESS_ERR.format(e=error))
        return 1

    if result != 0:
        return 1
    print(BotStrings.SCRIPT_STOP_PROCESSES)
    print(BotStrings.SCRIPT_STOP_NOTE)
    return 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        from common_paths import interactive_pause
        interactive_pause()
    sys.exit(code)
