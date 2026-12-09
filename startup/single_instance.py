# Защита от запуска второго экземпляра / консольного окна бота.
# Использует только stdlib (Windows Kernel Mutex + Unix fcntl flock + PID tracking).
import errno
import os
import sys
import time
import atexit
import hashlib
from typing import Optional
from modules_utils.core.suppressed_log import log_suppressed_exception

_MUTEX_HANDLE = None
_LOCK_FILE_OBJ = None
_LOCK_FILE_PATH: Optional[str] = None

# ERROR_ALREADY_EXISTS (Windows)
ERROR_ALREADY_EXISTS = 183
_LOCK_BUSY_ERRNOS = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}


def _configure_win_mutex_api(kernel32) -> None:
    """Явно задаём типы WinAPI: без c_void_p 64-битный хэндл обрезается."""
    import ctypes

    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = ctypes.c_uint32
    kernel32.SetLastError.argtypes = [ctypes.c_uint32]
    kernel32.SetLastError.restype = None
    kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel32.ReleaseMutex.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int


def _fail_closed(detail: str) -> None:
    """A lock that cannot be established must never allow startup to continue."""
    try:
        from constants.strings import BotStrings
        message = str(BotStrings.SINGLE_INSTANCE_LOCK_FAILED.format(error=detail))
        prefix = str(BotStrings.LOG_SINGLE_INSTANCE_SINGLE_INSTANCE_LOCK)
    except Exception:
        message = f"SINGLE_INSTANCE_LOCK_FAILED: {detail}"
        prefix = "[SINGLE_INSTANCE_LOCK]"
    print(f"{prefix} {message}", file=sys.stderr)
    raise RuntimeError(message)


def _get_project_hash(project_root: Optional[str] = None) -> str:
    """Генерирует детерминированный хеш пути проекта для изоляции блокировки."""
    if not project_root:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    norm_path = os.path.normcase(os.path.abspath(project_root)).encode("utf-8")
    return hashlib.sha256(norm_path).hexdigest()[:12]


def _try_focus_existing_window(window_title: Optional[str] = None):
    """На Windows пытается найти и вывести на передний план существующее окно."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        titles_to_try = [window_title] if window_title else []
        from constants.strings import BotStrings
        titles_to_try.extend([str(BotStrings.APP_NAME), str(BotStrings.WINDOW_TITLE_VERSION_PREFIX)])

        hwnd = 0
        for title in titles_to_try:
            if not title:
                continue
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                break

        if hwnd:
            SW_RESTORE = 9
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/single_instance.py:_try_focus_existing_window")


def _release_windows_mutex() -> None:
    global _MUTEX_HANDLE
    handle = _MUTEX_HANDLE
    _MUTEX_HANDLE = None
    if not handle:
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        _configure_win_mutex_api(kernel32)
        try:
            kernel32.ReleaseMutex(handle)
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/single_instance.py:_release_windows_mutex")
        try:
            kernel32.CloseHandle(handle)
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/single_instance.py:_release_windows_mutex")
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/single_instance.py:_release_windows_mutex")


def _release_file_lock() -> None:
    global _LOCK_FILE_OBJ, _LOCK_FILE_PATH
    lock_file = _LOCK_FILE_OBJ
    _LOCK_FILE_OBJ = None
    _LOCK_FILE_PATH = None
    if lock_file is None:
        return
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except Exception as _exc:
        log_suppressed_exception(_exc, "startup/single_instance.py:_release_file_lock")
    finally:
        try:
            lock_file.close()
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/single_instance.py:_release_file_lock")
    # Lock files are deliberately persistent. Unlinking after unlocking races
    # with another process that may already hold the same inode; a stale file is
    # harmless because flock/msvcrt, not its existence, owns the lock.


def _lock_file_path(project_root: str, proj_hash: str, lock_namespace: str) -> str:
    try:
        from settings.data_files import Files
        cache_dir = Files.CACHE_FOLDER
        os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, f"{lock_namespace}_instance_{proj_hash}.lock")
    except OSError:
        import tempfile
        return os.path.join(tempfile.gettempdir(), f"mythic_shadow_{lock_namespace}_{proj_hash}.lock")


def _read_existing_pid(lock_file) -> Optional[str]:
    try:
        lock_file.seek(0)
        return lock_file.read().strip() or None
    except OSError as _exc:
        log_suppressed_exception(_exc, "startup/single_instance.py:_read_existing_pid")
        return None


def ensure_single_instance(
    project_root: Optional[str] = None,
    window_title: Optional[str] = None,
    auto_exit: bool = True,
    lock_namespace: str = "bot",
) -> bool:
    """Acquire the process lock, returning False only for a detected duplicate.

    Setup failures raise instead of returning True: start.py intentionally
    ignores the return value, so a false-success would allow two live bots.
    """
    global _MUTEX_HANDLE, _LOCK_FILE_OBJ, _LOCK_FILE_PATH

    if not project_root:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    proj_hash = _get_project_hash(project_root)
    lock_namespace = "".join(
        char if char.isalnum() or char == "_" else "_"
        for char in str(lock_namespace)
    )[:32] or "bot"

    # 1. Windows: named mutex, with msvcrt file locking as a local fallback.
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            _configure_win_mutex_api(kernel32)
            mutex_name = f"Local\\MythicShadow_{lock_namespace}_Instance_{proj_hash}"

            kernel32.SetLastError(0)
            mutex = kernel32.CreateMutexW(None, True, mutex_name)
            last_error = kernel32.GetLastError()

            if not mutex:
                _fail_closed(f"CreateMutexW: {last_error}")
            if last_error == ERROR_ALREADY_EXISTS:
                try:
                    kernel32.CloseHandle(mutex)
                except Exception as _exc:
                    log_suppressed_exception(_exc, "startup/single_instance.py:ensure_single_instance")
                _handle_duplicate_instance(window_title, auto_exit)
                return False

            _MUTEX_HANDLE = mutex
            return True
        except SystemExit:
            raise
        except Exception as _exc:
            # The mutex API can be unavailable in restricted environments; the
            # msvcrt lock below still fails closed if it cannot be acquired.
            log_suppressed_exception(_exc, "startup/single_instance.py:ensure_single_instance")

    elif os.name != "posix":
        _fail_closed(sys.platform)

    # 2. POSIX flock / Windows msvcrt lock file.
    try:
        lock_file_path = _lock_file_path(project_root, proj_hash, lock_namespace)
    except Exception as exc:
        _fail_closed(f"lock path: {type(exc).__name__}")
    _LOCK_FILE_PATH = lock_file_path

    if sys.platform != "win32":
        try:
            import fcntl
        except ImportError:
            _fail_closed("flock")

        try:
            lock_file = open(lock_file_path, "a+", encoding="utf-8")
        except OSError as exc:
            _fail_closed(f"open lock file: {type(exc).__name__}")

        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            existing_pid = _read_existing_pid(lock_file)
            lock_file.close()
            if exc.errno in _LOCK_BUSY_ERRNOS:
                _handle_duplicate_instance(window_title, auto_exit, pid=existing_pid)
                return False
            _fail_closed(f"POSIX flock: {type(exc).__name__}")

        try:
            lock_file.seek(0)
            lock_file.truncate()
            lock_file.write(f"{os.getpid()}\n")
            lock_file.flush()
        except OSError as exc:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()
            _fail_closed(f"initialize POSIX lock: {type(exc).__name__}")

        _LOCK_FILE_OBJ = lock_file
        return True

    try:
        import msvcrt
    except ImportError:
        _fail_closed("msvcrt")

    try:
        lock_file = open(lock_file_path, "a+", encoding="utf-8")
    except OSError as exc:
        _fail_closed(f"open lock file: {type(exc).__name__}")

    try:
        # a+ starts at EOF; locking always starts at the current position.
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        lock_file.close()
        if exc.errno in _LOCK_BUSY_ERRNOS:
            _handle_duplicate_instance(window_title, auto_exit)
            return False
        _fail_closed(f"Windows lock: {type(exc).__name__}")

    try:
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(f"{os.getpid()}\n")
        lock_file.flush()
    except OSError as exc:
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            lock_file.close()
        _fail_closed(f"initialize Windows lock: {type(exc).__name__}")

    _LOCK_FILE_OBJ = lock_file
    return True


def release_lock() -> None:
    """Idempotently release locks before os.execv or process shutdown."""
    _release_windows_mutex()
    _release_file_lock()


def _handle_duplicate_instance(
    window_title: Optional[str] = None,
    auto_exit: bool = True,
    pid: Optional[str] = None
):
    """Выводит уведомление и безопасно завершает процесс дубликата."""
    _try_focus_existing_window(window_title)

    msg_lock = "[SINGLE_INSTANCE_LOCK]"
    msg_already = "SINGLE_INSTANCE_ALREADY_RUNNING"
    msg_exit = "SINGLE_INSTANCE_EXITING"
    try:
        from constants.strings import BotStrings
        msg_lock = str(BotStrings.LOG_SINGLE_INSTANCE_SINGLE_INSTANCE_LOCK)
        msg_already = str(BotStrings.SINGLE_INSTANCE_ALREADY_RUNNING)
        msg_exit = str(BotStrings.SINGLE_INSTANCE_EXITING)
        pid_str = f" (PID: {pid})" if pid else ""
        print("\n" + "=" * 64)
        print(msg_lock)
        print(BotStrings.LOG_SINGLE_INSTANCE_MSG.format(msg_already=msg_already, pid_str=pid_str))
        print(BotStrings.LOG_SINGLE_INSTANCE_MSG_FE6A.format(msg_exit=msg_exit))
        print("=" * 64 + "\n")
    except Exception:
        pid_str = f" (PID: {pid})" if pid else ""
        print("\n" + "=" * 64)
        print(msg_lock)
        print(f" {msg_already}{pid_str}")
        print(f" {msg_exit}")
        print("=" * 64 + "\n")

    if auto_exit:
        try:
            time.sleep(3)
        except Exception as _exc:
            log_suppressed_exception(_exc, "startup/single_instance.py:_handle_duplicate_instance")
        sys.exit(0)


atexit.register(release_lock)
