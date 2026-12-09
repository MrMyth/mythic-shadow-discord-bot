# tests/selftest.py
"""Самопроверка проекта (stdlib-only, запускается без бота):

  0. Синтаксис всех .py: файлы с SyntaxError больше не проглатываются сканерами.
  1. Ключи BotStrings: каждый BotStrings.XXX в коде должен быть определён
     в constants/strings.py как _StringKey("XXX") — ловит опечатки до запуска.
     Динамические getattr() и plural-ключи тоже учитываются.
  2. Плейсхолдеры формата: сверяет lang/strings_*.json
     {плейсхолдеры} в строках с kwargs, передаваемыми в .format() по коду;
     дополнительно сверяет ключи и плейсхолдеры между локалями и не глотает
     битые JSON.
  3. Smoke-импорт ключевых модулей (на машине с установленными зависимостями;
     без deps — помечается SKIP, не считается ошибкой).
  4. Функциональный тест SQLiteStore (нужен aiosqlite).

Корень проекта (без жёсткого пути), по приоритету:
  1) аргумент команды:   python tests/selftest.py "<путь к проекту>"
  2) env-переменная:     BOT_ROOT=<путь к проекту>  (setx BOT_ROOT "...")
  3) по умолчанию:       папка, где лежит сам selftest.py

Так можно гонять тесты против живого бота из другой копии проекта.
Запуск: python tests/selftest.py [путь]  → exit 0 (ок) / 1 (найдены проблемы).
"""
import ast
import json
import os
import re
import sys


def _resolve_project_root() -> str:
    """Аргумент команды > env BOT_ROOT > папка, где лежит selftest.py."""
    # 1. Аргумент команды
    if len(sys.argv) > 1:
        candidate = os.path.abspath(sys.argv[1].strip('"'))
        if os.path.isdir(candidate):
            return candidate
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            from constants.strings import BotStrings
            print(BotStrings.SCRIPT_SELFTEST_PATH_NOT_FOUND.format(candidate=candidate))
        except Exception:
            print(f"Указанный путь не найден: {candidate}")
        sys.exit(2)

    # 2. Переменная окружения BOT_ROOT
    env_root = os.environ.get("BOT_ROOT", "").strip('" ')
    if env_root and os.path.isdir(env_root):
        return os.path.abspath(env_root)

    # 3. По умолчанию — расположение скрипта
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


PROJECT_ROOT = _resolve_project_root()

if not os.path.isfile(os.path.join(PROJECT_ROOT, "constants", "strings.py")):
    # constants/strings.py нет — BotStrings импортировать нельзя; печатаем локализованные
    # строки через BotStrings, а на случай отсутствия lang/ — оригинальные тексты.
    try:
        sys.path.insert(0, PROJECT_ROOT)
        from constants.strings import BotStrings
        print(BotStrings.SCRIPT_SELFTEST_NO_ROOT.format(root=PROJECT_ROOT))
        print(BotStrings.SCRIPT_SELFTEST_USAGE)
    except Exception:
        print(f"ОШИБКА: в '{PROJECT_ROOT}' нет constants/strings.py — это корень бота?")
        print("Передай путь явно: python tests/selftest.py \"D:\\путь-к-боту\" (или задай BOT_ROOT).")
    sys.exit(2)

sys.path.insert(0, PROJECT_ROOT)
from constants.strings import BotStrings  # noqa: E402

problems = []
warnings_list = []


def iter_py_files():
    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", "data", "venv", ".venv")]
        for fn in files:
            if fn.endswith(".py"):
                yield os.path.join(root, fn)


# ----------------------------------------------------------------------
# 0. Синтаксис всех .py — раньше файлы с SyntaxError молча пропускались
#    всеми AST-сканерами ниже, и selftest показывал «OK».
# ----------------------------------------------------------------------

def check_python_syntax():
    bad = 0
    for path in iter_py_files():
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            compile(src, path, "exec")
        except (SyntaxError, ValueError) as e:
            bad += 1
            problems.append(f"Синтаксис {os.path.relpath(path, PROJECT_ROOT)}: {e}")
        except Exception as e:
            bad += 1
            problems.append(f"Чтение {os.path.relpath(path, PROJECT_ROOT)}: {e}")
    print(BotStrings.SCRIPT_SELFTEST_SYNTAX_OK.format(bad=bad))


# ----------------------------------------------------------------------
# 1. Ключи BotStrings
# ----------------------------------------------------------------------

def collect_defined_keys():
    """Ключи, объявленные в constants/strings.py как _StringKey("KEY")."""
    path = os.path.join(PROJECT_ROOT, "constants", "strings.py")
    src = open(path, encoding="utf-8").read()
    return set(re.findall(r'_StringKey\("([A-Z0-9_]+)"\)', src))


# Методы класса BotStrings (не строковые ключи) — исключаются из сканера
BOTSTRINGS_METHODS = {
    "_val", "format", "get", "get_version_info", "get_full_version", "set_console_title",
}


def collect_used_keys():
    """Все BotStrings.KEY, используемые в коде (кроме методов класса).

    Учитываются BotStrings.get(), getattr(BotStrings, ...) и plural-ключи.
    """
    used = {}
    for path in iter_py_files():
        try:
            src = open(path, encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        for node in ast.walk(tree):
            # BotStrings.KEY
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == "BotStrings" and node.attr not in BOTSTRINGS_METHODS
                    and not node.attr.startswith("__")):
                used.setdefault(node.attr, []).append((path, False))
            # BotStrings.get("KEY") / cls.get("KEY") внутри constants/strings.py — динамический доступ.
            # С дефолтом (2-й аргумент) отсутствие ключа — не ошибка: get вернёт default.
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("BotStrings", "cls", "self")
                    and (node.func.value.id == "BotStrings" or path.endswith(os.path.join("constants", "strings.py")))
                    and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                has_default = len(node.args) > 1
                used.setdefault(node.args[0].value, []).append((path, has_default))
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr" and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Name) and node.args[0].id == "BotStrings"
                    and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
                used.setdefault(node.args[1].value, []).append((path, False))
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "get_plural_sync" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                for suffix in ("ONE", "FEW", "MANY"):
                    used.setdefault(f"{node.args[0].value}_{suffix}", []).append((path, False))
            # Супервизор (bot_watchdog.py) — stdlib-процесс, использует свой
            # лёгкий хелпер _tr("KEY") вместо BotStrings.KEY, чтобы не тянуть
            # тяжёлые импорты на этапе запуска.
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_tr" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                used.setdefault(node.args[0].value, []).append((path, False))
    return used


def check_botstrings_keys():
    defined = collect_defined_keys()
    used = collect_used_keys()
    for key, entries in sorted(used.items()):
        if key not in defined:
            # Ошибка только для прямых обращений и get() без дефолта
            strict = sorted({p for p, has_def in entries if not has_def})
            if strict:
                problems.append(f"BotStrings.{key} используется, но не определён в constants/strings.py (файлы: {', '.join(strict[:3])})")
    unused = sorted(defined - set(used))
    if unused:
        warnings_list.append(f"Объявлены, но не используются ({len(unused)}): {', '.join(unused[:10])}{'...' if len(unused) > 10 else ''}")
    print(BotStrings.SCRIPT_SELFTEST_STRINGS_COUNT.format(defined=len(defined), used=len(used)))


# ----------------------------------------------------------------------
# 2. Плейсхолдеры .format() против lang-файлов
# ----------------------------------------------------------------------

def _resolve_lang_dir():
    return os.path.join(PROJECT_ROOT, "lang")


def load_lang_strings():
    """Собирает значения строк из канонического каталога lang/.

    Битой JSON больше не проглатывается: ошибка попадает в problems, иначе
    selftest сообщал «проблем нет», проверяя урезанный набор строк.
    """
    lang_dir = _resolve_lang_dir()
    result = {}
    if not os.path.isdir(lang_dir):
        return None, []
    errors = []
    for fn in sorted(os.listdir(lang_dir)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(lang_dir, fn), encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("ожидался JSON-объект")
            for k, v in data.items():
                result.setdefault(k, v)
        except Exception as e:
            errors.append(f"{os.path.relpath(os.path.join(lang_dir, fn), PROJECT_ROOT)}: {e}")
    return result, errors


def check_lang_parity():
    """RU/EN: одинаковые ключи и одинаковые плейсхолдеры."""
    lang_dir = _resolve_lang_dir()
    if not os.path.isdir(lang_dir):
        return
    locales = {}
    for fn in ("strings_ru.json", "strings_en.json"):
        path = os.path.join(lang_dir, fn)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                locales[fn] = data
        except Exception:
            pass  # ошибка уже зафиксирована в load_lang_strings()
    if len(locales) < 2:
        return
    reference_name, reference = next(iter(locales.items()))
    for name, data in list(locales.items())[1:]:
        missing = sorted(set(reference) - set(data))
        extra = sorted(set(data) - set(reference))
        if missing or extra:
            problems.append(
                f"Локаль {name}: отличаются ключи от {reference_name} "
                f"(нет {len(missing)}: {missing[:5]}, лишние {len(extra)}: {extra[:5]})"
            )
        mismatches = []
        for key in set(reference) & set(data):
            v1, v2 = reference[key], data[key]
            if isinstance(v1, str) and isinstance(v2, str):
                if set(PLACEHOLDER_RE.findall(v1)) != set(PLACEHOLDER_RE.findall(v2)):
                    mismatches.append(key)
        if mismatches:
            problems.append(
                f"Локаль {name}: плейсхолдеры не совпадают ({len(mismatches)}): {sorted(mismatches)[:5]}"
            )
    print(BotStrings.SCRIPT_SELFTEST_LOCALES.format(n_files=len(locales), n_keys=len(reference)))


# Поддерживаем {name}, {name!r} и {name:.1f} / {name:>10} — раньше такие
# плейсхолдеры не распознавались и проверка их пропускала.
PLACEHOLDER_RE = re.compile(r"(?<!\{)\{([a-zA-Z_][a-zA-Z0-9_]*)(?:![rsa]?|:[^{}]*)?\}(?!\})")


def _botstrings_key_from_expr(expr):
    """Достаёт BotStrings.KEY из BotStrings.KEY или str(BotStrings.KEY)."""
    if (isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name)
            and expr.value.id == "BotStrings"):
        return expr.attr
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and expr.func.id == "str" and expr.args):
        return _botstrings_key_from_expr(expr.args[0])
    return None


def check_format_placeholders():
    """Каждый BotStrings.KEY.format(**kwargs) должен покрывать плейсхолдеры значения."""
    strings, lang_errors = load_lang_strings()
    for err in lang_errors:
        problems.append(f"Lang JSON: {err}")
    if strings is None:
        print(BotStrings.SCRIPT_SELFTEST_PLACEHOLDERS_SKIP)
        return

    checked = 0
    for path in iter_py_files():
        try:
            src = open(path, encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "format"):
                continue
            key = _botstrings_key_from_expr(node.func.value)
            if not key:
                continue
            value = strings.get(key)
            if not isinstance(value, str):
                continue
            checked += 1
            placeholders = set(PLACEHOLDER_RE.findall(value))
            if not placeholders:
                continue
            # В lang-строках нет {0}/{1}: позиционный аргумент не может
            # заполнить именованный плейсхолдер — такой вызов упадёт в рантайме.
            if node.args:
                problems.append(
                    f"BotStrings.{key}.format(...) использует позиционные аргументы "
                    f"для именованных плейсхолдеров {sorted(placeholders)} "
                    f"(файл {os.path.relpath(path, PROJECT_ROOT)}:{node.lineno})"
                )
                continue
            # **kwargs статически не проверить — содержимое словаря неизвестно.
            if any(kw.arg is None for kw in node.keywords):
                continue
            kwargs = {kw.arg for kw in node.keywords if kw.arg}
            missing = placeholders - kwargs
            if missing:
                problems.append(
                    f"BotStrings.{key}.format(...) не передаёт {sorted(missing)} "
                    f"(файл {os.path.relpath(path, PROJECT_ROOT)}:{node.lineno})"
                )
    # bot_watchdog использует _tr("KEY", **kwargs) вместо BotStrings.KEY.format().
    tr_checked = 0
    for path in iter_py_files():
        try:
            src = open(path, encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_tr" and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                continue
            key = node.args[0].value
            value = strings.get(key)
            if not isinstance(value, str):
                continue
            tr_checked += 1
            placeholders = set(PLACEHOLDER_RE.findall(value))
            if not placeholders:
                continue
            # _tr("KEY", "значение") не заполнит именованный плейсхолдер.
            if len(node.args) > 1:
                problems.append(
                    f"_tr(\"{key}\") использует позиционные аргументы "
                    f"для именованных плейсхолдеров {sorted(placeholders)} "
                    f"(файл {os.path.relpath(path, PROJECT_ROOT)}:{node.lineno})"
                )
                continue
            if any(kw.arg is None for kw in node.keywords):
                continue
            kwargs = {kw.arg for kw in node.keywords if kw.arg}
            missing = placeholders - kwargs
            if missing:
                problems.append(
                    f"_tr(\"{key}\") не передаёт {sorted(missing)} "
                    f"(файл {os.path.relpath(path, PROJECT_ROOT)}:{node.lineno})"
                )
    print(BotStrings.SCRIPT_SELFTEST_PLACEHOLDERS_CHECKED.format(checked=checked, tr_checked=tr_checked))


# ----------------------------------------------------------------------
# 3. Smoke-импорт ключевых модулей
# ----------------------------------------------------------------------

# Внутренние пакеты проекта: ImportError с таким именем — это поломка кода,
# а не «не установлена внешняя зависимость», и её нельзя помечать SKIP.
INTERNAL_PACKAGES = {
    "clients", "constants", "log_system", "modules", "modules_utils",
    "scripts", "settings", "startup",
}

SMOKE_MODULES = [
    "modules_utils.core.async_utils",
    "modules_utils.core.media_paths",
    "modules_utils.core.sqlite_store",
    "modules_utils.discord.notification_dispatcher",
    "modules_utils.discord.webhook_manager",
    "startup.single_instance",
    "modules.gaming.twitch_drops.client",
    "modules.gaming.twitch_drops.database",
    "modules.gaming.game_schedule.database",
    "modules.gaming.secret_vendors.database",
    "modules.gaming.div2_wendors_week.database",
    "modules.integrations.vk_assets.asset_database",
    "modules.integrations.vk_wall.monitor",
]


def check_version_metadata():
    package_path = os.path.join(PROJECT_ROOT, "package.json")
    try:
        with open(package_path, encoding="utf-8") as f:
            package_data = json.load(f)
    except Exception as e:
        problems.append(f"Version metadata: {type(e).__name__}: {e}")
        return

    invalid_fields = [
        key for key in ("version", "date", "changes")
        if not isinstance(package_data.get(key), str)
        or not package_data[key].strip()
    ]
    if invalid_fields:
        problems.append(
            "Version metadata: package.json содержит пустые или некорректные поля "
            f"{invalid_fields}"
        )
        return
    print(
        f"Version metadata: {package_data['version']} "
        f"({package_data['date']}) — OK"
    )


def smoke_imports():
    ok = skipped = 0
    for mod in SMOKE_MODULES:
        try:
            __import__(mod)
            ok += 1
        except ImportError as e:
            missing = (getattr(e, "name", None) or "").split(".")[0]
            if missing in INTERNAL_PACKAGES:
                problems.append(f"Импорт {mod} упал из-за внутреннего модуля '{missing}': {e}")
            else:
                skipped += 1
                warnings_list.append(f"SKIP импорт {mod}: {e}")
        except Exception as e:
            problems.append(f"Импорт {mod} упал: {type(e).__name__}: {e}")
    print(BotStrings.SCRIPT_SELFTEST_SMOKE.format(ok=ok, skipped=skipped, fail=sum(1 for p in problems if 'Импорт' in p)))


# ----------------------------------------------------------------------
# 4. Функциональный тест SQLiteStore (только на машине с aiosqlite)
# ----------------------------------------------------------------------

def check_sqlite_store():
    """init_db + запись/чтение через _connect + сброс соединения при ошибке.
    Ловит рантайм-контракты, которые компиляция не видит (как пропавший
    @asynccontextmanager на _connect)."""
    try:
        import aiosqlite  # noqa
    except ImportError:
        print(BotStrings.SCRIPT_SELFTEST_SQLITE_SKIP)
        return

    import asyncio
    import tempfile

    async def _run() -> None:
        from modules_utils.core.sqlite_store import SQLiteStore

        with tempfile.TemporaryDirectory(prefix="selftest_db_") as tmpdir:
            class _Store(SQLiteStore):
                def __init__(self, path):
                    self.db_path = path

                async def _init_db_internal(self):
                    async with self._connect() as db:
                        await db.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
                        await db.commit()

            store = _Store(os.path.join(tmpdir, "test.db"))
            await store.init_db()

            async with store._connect() as db:
                await db.execute("INSERT INTO t (x) VALUES (1)")
                await db.commit()

            raised = False
            try:
                async with store._connect() as db:
                    await db.execute("INSERT INTO nosuchtable VALUES (1)")
            except Exception:
                raised = True
            assert raised, "ошибка SQL не пробросилась из _connect"

            async with store._connect() as db:
                async with db.execute("SELECT COUNT(*) FROM t") as cur:
                    row = await cur.fetchone()
                    assert row and row[0] == 1, row

            await store._close_db()

    try:
        asyncio.run(_run())
        print(BotStrings.SCRIPT_SELFTEST_SQLITE_OK)
    except Exception as e:
        problems.append(f"SQLiteStore функциональный тест упал: {type(e).__name__}: {e}")
        print(BotStrings.SCRIPT_SELFTEST_SQLITE_ERR.format(e=e))


# ----------------------------------------------------------------------

def main():
    os.chdir(PROJECT_ROOT)
    print(BotStrings.SCRIPT_SELFTEST_HEADER.format(root=PROJECT_ROOT))
    check_python_syntax()
    check_botstrings_keys()
    check_format_placeholders()
    check_lang_parity()
    check_version_metadata()
    smoke_imports()
    check_sqlite_store()

    print()
    for w in warnings_list:
        print(BotStrings.SCRIPT_SELFTEST_WARN.format(w=w))
    if problems:
        print(BotStrings.SCRIPT_SELFTEST_PROBLEMS.format(count=len(problems)))
        for p in problems:
            print(BotStrings.SCRIPT_SELFTEST_PROBLEM.format(p=p))
        return 1
    print(BotStrings.SCRIPT_SELFTEST_OK)
    return 0


if __name__ == "__main__":
    sys.exit(main())
