# start.py
# Этот файл — тонкий оркестратор; бизнес-логика — в пакете startup/.
#
# Порядок шагов важен:
#   1. Обработчик исключений (только stdlib, должен быть первым)
#   2. Проверка/установка зависимостей (только stdlib)
#   3. Настройка sys.path, консоли, загрузка .env
#   4. Monkey-patches для discord.py (после загрузки .env, до импорта discord-клиента проектом)
#   5. Запуск
import os
import sys

# 0. Настройка sys.path (должно быть до импорта startup)
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# 1. Глобальный обработчик исключений
from startup.error_handler import install_exception_hook
install_exception_hook()

# 2. Защита от запуска второго экземпляра (Single Instance Lock)
from startup.single_instance import ensure_single_instance
ensure_single_instance(project_root)

# 3. Авто-проверка зависимостей
from startup.deps import check_and_install_deps
check_and_install_deps()

from dotenv import load_dotenv  # noqa: E402 — после dep check
env_path = os.path.join(project_root, '.env')
if os.path.exists(env_path):
    load_dotenv(env_path)

# Установка локализованного заголовка окна консоли
from constants.strings import BotStrings
BotStrings.set_console_title()

# 4. Monkey-patches (side-effects при импорте; до импорта discord-клиента проектом)
import startup.patches  # noqa: F401, E402

# 5. Запуск
if __name__ == "__main__":
    from startup.runner import run_forever
    run_forever(project_root)
