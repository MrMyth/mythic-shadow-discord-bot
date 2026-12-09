# modules_utils/net/selenium_helper.py
import os
import re
import shutil
import time
import asyncio
from typing import Dict, Any, List, Optional

from settings.data_files import Files
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.suppressed_log import log_suppressed_exception
from constants.base import BROWSER_USER_AGENT


_DEFAULT_ACCEPT_LANGUAGE = "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"


def _accept_language() -> str:
    """Use the same configured language as HttpClient."""
    from settings.config import Config
    value = getattr(Config, "HTTP_ACCEPT_LANGUAGE", None)
    if not isinstance(value, str) or not value.strip():
        return _DEFAULT_ACCEPT_LANGUAGE
    return value.strip()


class SeleniumHelper:
    """Утилита для настройки Selenium и управления кешем браузера Chromium."""

    @staticmethod
    def _existing_file(*paths: Optional[str]) -> Optional[str]:
        for path in paths:
            if path and os.path.isfile(path):
                return path
        return None

    @classmethod
    def _find_chrome_binary(cls) -> Optional[str]:
        found = cls._existing_file(os.environ.get("CHROME_BIN"), os.environ.get("GOOGLE_CHROME_BIN"))
        if found:
            return found
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
            found = shutil.which(name)
            if found:
                return found
        local_app = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        return cls._existing_file(
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/local/bin/chromium",
            "/usr/local/bin/google-chrome",
            os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe") if local_app else None,
            os.path.join(program_files, "Chromium", "Application", "chrome.exe"),
        )

    @classmethod
    def _find_chromedriver(cls) -> Optional[str]:
        found = cls._existing_file(os.environ.get("CHROMEDRIVER"), os.environ.get("CHROMEDRIVER_PATH"))
        if found:
            return found
        for name in ("chromedriver", "chromium-chromedriver"):
            found = shutil.which(name)
            if found:
                return found
        return cls._existing_file(
            "/usr/bin/chromedriver",
            "/usr/bin/chromium-chromedriver",
            "/usr/local/bin/chromedriver",
        )

    @staticmethod
    def get_chrome_options(profile_name: str = "default_profile") -> Any:
        """
        Возвращает настроенные ChromeOptions для Selenium.
        Переносит пути к профилю и кешу в директорию проекта.
        """
        try:
            from selenium.webdriver.chrome.options import Options
        except ImportError:
            # Возвращаем None или обертку, если selenium не установлен, для предотвращения критической ошибки импорта
            return None

        options = Options()
        
        # Основные флаги оптимизации и лимитирования ресурсов
        options.add_argument("--headless=new")  # Запуск в фоновом режиме (Chrome >= 109)
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-software-rasterizer")
        options.add_argument("--disable-extensions")
        options.add_argument("--mute-audio")
        
        # Определяем директорию для профиля внутри нашего проекта
        user_data_dir = os.path.join(Files.SELENIUM_CACHE_FOLDER, profile_name)
        disk_cache_dir = os.path.join(user_data_dir, "Default", "Cache")
        
        # Указываем Chrome использовать локальную директорию профиля проекта
        options.add_argument(f"--user-data-dir={user_data_dir}")
        options.add_argument(f"--disk-cache-dir={disk_cache_dir}")
        
        # Отключаем лишний мусор и сброс дампов ошибок
        options.add_argument("--disable-logging")
        options.add_argument("--log-level=3")
        options.add_argument("--disable-crash-reporter")
        options.add_argument("--disable-breakpad")

        # Тонкие настройки скрытности (Stealth) и оптимизации трафика
        # 1. Отключаем признак автоматизации (усложняет детекцию со стороны Cloudflare/зашит)
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        # 2. Устанавливаем стандартный User-Agent, чтобы выглядеть как реальный пользователь
        options.add_argument(f"user-agent={BROWSER_USER_AGENT}")
        accept_language = _accept_language()
        primary_language = accept_language.split(",", 1)[0].split(";", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", primary_language):
            primary_language = "ru-RU"
        options.add_argument(f"--lang={primary_language}")

        # 3. Отключаем загрузку картинок для экономии трафика, ускорения загрузки и меньшего расхода RAM
        # Поскольку нам нужен только HTML/JSON контент, картинки нам не требуются!
        chrome_prefs = {
            "profile.managed_default_content_settings.images": 2,
            "profile.default_content_setting_values.notifications": 2,
            "intl.accept_languages": accept_language,
        }
        options.add_experimental_option("prefs", chrome_prefs)
        
        binary_path = SeleniumHelper._find_chrome_binary()
        if binary_path:
            options.binary_location = binary_path

        return options

    @staticmethod
    def looks_blocked(html: Optional[str]) -> bool:
        """Эвристика страницы-блокировки.

        Раньше достаточно было упоминания 'cloudflare' в любом тексте страницы —
        это давало ложные срабатывания на обычных статьях/скриптах. Теперь
        проверяем только комбинации признаков и title/небольшой фрагмент.
        """
        if not html:
            return True
        blob = str(html).lower()
        head = blob[:8192]
        strong_markers = (
            "cf-browser-verification",
            "cf_chl_opt",
            "__cf_chl_prog",
            "just a moment...",
            "attention required! | cloudflare",
            "checking your browser before accessing",
            "enable javascript and cookies to continue",
        )
        if any(marker in head for marker in strong_markers):
            return True
        weak_markers = ("access denied", "captcha", "are you a robot")
        hits = sum(1 for marker in weak_markers if marker in head)
        return hits >= 2

    @staticmethod
    def _fetch_page_http_fallback(url: str) -> Optional[str]:
        """Резервный метод загрузки страницы через HTTP-запрос (urllib), если Selenium недоступен."""
        try:
            import urllib.request
            headers = {
                "User-Agent": BROWSER_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "Accept-Language": _accept_language(),
            }
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.read().decode("utf-8", errors="ignore")
        except Exception as http_err:
            # fetch_page_source вызывается через asyncio.to_thread: safe_create_task
            # в потоке без loop молча закрывает корутину и лог терялся.
            from modules_utils.core.suppressed_log import log_from_thread
            log_from_thread(BotStrings.LOG_SELENIUM_SELENIUMHELPER_HTTP_FALLBACK_ERROR.format(url=url, http_err=http_err))
            return None

    @staticmethod
    def fetch_page_source(url: str, profile_name: str = "default_profile", wait_time: float = 3.0) -> Optional[str]:
        """
        Блокирующий метод: запускает Chrome через Selenium, загружает страницу,
        ждет wait_time секунд для завершения рендеринга скриптов и возвращает page_source.
        При возникновении ошибки взаимодействия с браузером осуществляет резервный запрос по HTTP.
        """
        driver = None
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.service import Service

            options = SeleniumHelper.get_chrome_options(profile_name=profile_name)
            if not options:
                return SeleniumHelper._fetch_page_http_fallback(url)
            
            chromedriver_path = SeleniumHelper._find_chromedriver()

            if chromedriver_path:
                service = Service(chromedriver_path)
                driver = webdriver.Chrome(service=service, options=options)
            else:
                driver = webdriver.Chrome(options=options)

            driver.set_page_load_timeout(20)
            driver.get(url)
            timeout = max(float(wait_time or 0), 1.0)
            try:
                from selenium.webdriver.support.ui import WebDriverWait
                WebDriverWait(driver, timeout).until(
                    lambda d: d.execute_script("return document.readyState") == "complete"
                )
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules_utils/net/selenium_helper.py:fetch_page_source")
            time.sleep(min(1.0, timeout * 0.15))
            source = driver.page_source
            if SeleniumHelper.looks_blocked(source):
                # Selenium дошёл до Cloudflare/антибота — пробуем HTTP-фолбэк.
                from modules_utils.core.suppressed_log import log_from_thread
                log_from_thread(BotStrings.LOG_SELENIUM_SELENIUMHELPER_HTTP_FALLBACK_ERROR.format(
                    url=url, http_err="Selenium page looks blocked"
                ))
                return SeleniumHelper._fetch_page_http_fallback(url)
            return source
        except Exception as e:
            # Выполняется в to_thread-потоке — см. комментарий в _fetch_page_http_fallback.
            from modules_utils.core.suppressed_log import log_from_thread
            log_from_thread(BotStrings.LOG_SELENIUM_SELENIUMHELPER_SELENIUM_HTTP.format(url=url, e=e))
            return SeleniumHelper._fetch_page_http_fallback(url)
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception as _exc:
                    # Метод вызывается в to_thread: log_suppressed_exception там
                    # теряет корутину без event loop.
                    from modules_utils.core.suppressed_log import log_from_thread
                    log_from_thread(f"Selenium driver.quit failed: {_exc}")

    @staticmethod
    def clean_selenium_cache(max_age_days: int = 30, preserve_essential: bool = True) -> Dict[str, Any]:
        """
        Выполняет очистку кеша Selenium.
        
        :param max_age_days: Очищает файлы, к которым не обращались более этого количества дней.
        :param preserve_essential: Если True, оставляет важные файлы сессий (куки, Local Storage),
                                   удаляя только тяжелый балласт (Cache, ShaderCache, Code Cache).
                                   Если False, удаляет весь профиль полностью.
        :return: Словарь со статистикой очистки.
        """
        stats = {
            "deleted_files_count": 0,
            "deleted_bytes": 0,
            "deleted_dirs_count": 0,
            "errors": []
        }
        
        base_dir = Files.SELENIUM_CACHE_FOLDER
        if not os.path.exists(base_dir):
            return stats

        # Список директорий кеша и ресурсов для избирательного удаления (балласт)
        bloated_dir_names = {
            "Cache",
            "Code Cache",
            "GPUCache",
            "ShaderCache",
            "ScriptCache",
            "CacheStorage",
            "BrowserMetrics",
            "Crash Reports",
            "GrShaderCache",
            "Dictionaries",
            "HTTP Cache"
        }

        now = time.time()
        max_age_sec = max_age_days * 86400

        # Способ 1: Очистка только балласта (оставляя важный кэш / сессии)
        if preserve_essential:
            for root, dirs, files in os.walk(base_dir, topdown=False):
                # 1. Сначала ищем и полностью удаляем папки с тяжелым мусором
                for d in list(dirs):
                    if d in bloated_dir_names:
                        dir_path = os.path.join(root, d)
                        try:
                            # Считаем размер перед удалением
                            dir_size = 0
                            for r_sub, _, f_sub in os.walk(dir_path):
                                for file in f_sub:
                                    try:
                                        file_path = os.path.join(r_sub, file)
                                        dir_size += os.path.getsize(file_path)
                                        stats["deleted_files_count"] += 1
                                    except Exception as _exc:
                                        log_suppressed_exception(_exc, "modules_utils/net/selenium_helper.py:clean_selenium_cache")
                            
                            shutil.rmtree(dir_path, ignore_errors=True)
                            stats["deleted_bytes"] += dir_size
                            stats["deleted_dirs_count"] += 1
                            dirs.remove(d) # Убираем из обхода, так как удалили
                        except Exception as e:
                            stats["errors"].append(str(BotStrings.LOG_SELENIUM_DIR_DELETE_ERROR).format(path=dir_path, e=e))

                # 2. Очищаем старые файлы в оставшихся подпапках
                for f in files:
                    # Пропускаем критически важные файлы сессии
                    if f in ("Cookies", "Cookies-journal", "Preferences", "Secure Preferences"):
                        continue
                        
                    file_path = os.path.join(root, f)
                    try:
                        # Если файл старый, удаляем его
                        mtime = os.path.getmtime(file_path)
                        if (now - mtime) > max_age_sec:
                            file_size = os.path.getsize(file_path)
                            os.remove(file_path)
                            stats["deleted_files_count"] += 1
                            stats["deleted_bytes"] += file_size
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/net/selenium_helper.py:clean_selenium_cache")

                # 3. Удаляем пустые директории
                for d in dirs:
                    dir_path = os.path.join(root, d)
                    try:
                        if not os.listdir(dir_path):
                            os.rmdir(dir_path)
                            stats["deleted_dirs_count"] += 1
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules_utils/net/selenium_helper.py:clean_selenium_cache")
        else:
            # Способ 2: Полное удаление папки для стопроцентного сброса
            try:
                for item in os.listdir(base_dir):
                    item_path = os.path.join(base_dir, item)
                    if os.path.isdir(item_path):
                        # Считаем размер перед удалением
                        dir_size = 0
                        for r_sub, _, f_sub in os.walk(item_path):
                            for file in f_sub:
                                try:
                                    dir_size += os.path.getsize(os.path.join(r_sub, file))
                                    stats["deleted_files_count"] += 1
                                except Exception as _exc:
                                    log_suppressed_exception(_exc, "modules_utils/net/selenium_helper.py:clean_selenium_cache")
                        shutil.rmtree(item_path, ignore_errors=True)
                        stats["deleted_bytes"] += dir_size
                        stats["deleted_dirs_count"] += 1
            except Exception as e:
                stats["errors"].append(str(BotStrings.LOG_SELENIUM_TOTAL_CLEAN_ERROR).format(e=e))

        return stats

    @staticmethod
    def kill_zombie_processes():
        """Завершает зависшие Chrome/Chromedriver только этой копии бота."""
        try:
            import psutil
        except ImportError:
            return

        marker = os.path.abspath(Files.SELENIUM_CACHE_FOLDER)
        our_pid = os.getpid()
        browser_tokens = ("chromedriver", "chromium", "google-chrome", "chrome")

        def _is_browser(name: str, cmdline: List[str]) -> bool:
            blob = f"{name} {' '.join(cmdline)}".lower()
            return any(token in blob for token in browser_tokens)

        def _is_our_process(proc) -> bool:
            cmdline = proc.info.get("cmdline") or []
            cmd = " ".join(cmdline)
            if marker and marker in cmd:
                return True
            try:
                parent = proc.parent()
                while parent is not None:
                    if parent.pid == our_pid:
                        return True
                    if parent.pid in (0, 1):
                        break
                    parent = parent.parent()
            except Exception:
                return False
            return False

        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if proc.info.get("pid") == our_pid:
                    continue
                name = proc.info.get("name") or ""
                cmdline = proc.info.get("cmdline") or []
                if not _is_browser(name, cmdline):
                    continue
                if _is_our_process(proc):
                    proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception:
                continue

    @classmethod
    async def run_periodic_cleanup_task(cls):
        """Фоновый цикл проверки и очистки кеша Selenium раз в сутки."""
        await send_to_any_log("info", BotStrings.LOG_SELENIUM_SELENIUM, emoji=LogEmojis.STARTUP)

        while True:
            try:
                # Первоначально спим 12 часов, затем каждые 24 часа проводим очистку
                await asyncio.sleep(43200)
                
                await send_to_any_log(
                    "info", 
                    BotStrings.LOG_SELENIUM_SELENIUM_0A8A, 
                    emoji=LogEmojis.INFO
                )
                
                # Завершаем зависшие процессы
                await asyncio.to_thread(cls.kill_zombie_processes)
                
                # Выполняем очистку кеша в отдельном потоке (удаляем кеш старше 3 дней)
                stats = await asyncio.to_thread(cls.clean_selenium_cache, max_age_days=3, preserve_essential=True)
                
                size_mb = round(stats["deleted_bytes"] / (1024 * 1024), 2)
                success_msg = BotStrings.LOG_SELENIUM_DAILY_CLEANUP_DONE.format(
                    files=stats["deleted_files_count"],
                    dirs=stats["deleted_dirs_count"],
                    size_mb=size_mb,
                )
                await send_to_any_log("success", success_msg, emoji=LogEmojis.SUCCESS)
            except Exception as e:
                await send_to_any_log("error", BotStrings.LOG_SELENIUM_SELENIUM_A0C8.format(e=e), emoji=LogEmojis.ERROR)
                await asyncio.sleep(1800)

