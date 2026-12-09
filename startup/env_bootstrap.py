"""Load .env before Config is evaluated, including first-run installs."""
from __future__ import annotations

import os
import re
from pathlib import Path

_ENV_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$"
)
_ENV_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "\"": "\"", "'": "'"}


def _expand_variables(value: str) -> str:
    return _ENV_VARIABLE.sub(lambda match: os.environ.get(match.group(1), ""), value)


def _parse_value(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""

    if raw[0] in ("'", '"'):
        quote = raw[0]
        chars: list[str] = []
        escaped = False
        for char in raw[1:]:
            if escaped:
                chars.append(_ESCAPES.get(char, "\\" + char))
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                break
            else:
                chars.append(char)
        if escaped:
            chars.append("\\")
        value = "".join(chars)
        return value if quote == "'" else _expand_variables(value)

    value = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
    return _expand_variables(value)


def _load_fallback(path: Path, override: bool) -> bool:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return False

    loaded = False
    for line in lines:
        match = _ENV_ASSIGNMENT.match(line)
        if not match:
            continue
        name, raw = match.groups()
        if override or name not in os.environ:
            os.environ[name] = _parse_value(raw)
            loaded = True
    return loaded


def load_environment(project_root: str | os.PathLike[str], override: bool = False) -> bool:
    """Load .env without requiring python-dotenv to be installed."""
    path = Path(project_root) / ".env"
    if not path.is_file():
        return False

    try:
        from dotenv import load_dotenv
    except (ImportError, ModuleNotFoundError):
        return _load_fallback(path, override)

    try:
        return bool(load_dotenv(path, override=override))
    except Exception:
        return _load_fallback(path, override)
