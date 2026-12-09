#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prepare a clean GitHub export WITHOUT relying on `.gitignore`.

Non-destructive: copies the project into a destination directory, excluding
secrets, user `data`, caches, logs, DBs, temporary files, and generated junk.
The source tree is never modified; nothing dangerous is deleted in-place.

Usage:
    python scripts_repeatable/prepare_github.py [DESTINATION] [--force] [--strict]

DESTINATION defaults to `<project_root>/export/<original_folder_name>`.
Refuses to write into source-control internals or overwrite a non-empty
destination unless `--force` is given. A generated `.env.example` (keys only,
no values) is added; no `.gitignore` is created.

Not included in the export:
    .env*, data/, config/, txt_support/, __pycache__, *.pyc, *.db, *.sqlite*,
    *.log, caches, selenium caches, snapshots, saved streams, logs, backups,
    temp artifacts, .migrated, `trash/`, `watchdog_stop.flag`, ...

`config/` is excluded because this project keeps local/user configuration there;
committed templates should be added separately. No secret values are printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Set

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# Exclusions
# ---------------------------------------------------------------------------

EXCLUDE_DIR_NAMES: Set[str] = {
    ".git", ".hg", ".svn", ".tox", ".nox", ".venv", "venv", "env",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache",
    "__pycache__", ".ipynb_checkpoints",
    "data", "config", "txt_support", "trash",
    "logs", "log", "cache", "caches", "tmp", "temp",
    "selenium_cache", "save_stream_preview", "saved_streams", "save_streams",
    "snapshots", "backups", "backup", ".bak",
    "htmlcov", "dist", "build", "node_modules",
}

EXCLUDE_FILE_NAMES: Set[str] = {
    ".env", ".env.local", ".env.dev", ".env.development", ".env.prod", ".env.production",
    ".env.staging", ".env.test",
    ".env.sample", ".env.template",  # we generate a clean `.env.example`
    ".DS_Store", "Thumbs.db",
    "watchdog_stop.flag", "stop_reason.json",
    "empty_env_keys.txt",
}

EXCLUDE_SUFFIXES: Set[str] = {
    ".pyc", ".pyo", ".pyd",
    ".db", ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
    ".log", ".tmp", ".temp", ".bak", ".orig", ".old", ".swp",
    ".migrated", ".migrated_backup",
    ".key", ".pem", ".p12", ".pfx", ".crt", ".cer", ".csr",
}

EXCLUDE_NAME_RE = re.compile(
    r"^\.env(\..*)?$|^.*\.env$|^.*_cache\.json$|^.*_cache\.json\..*$|"
    r"^.*_cache$|^.*\.log\..*$|^.*\.db\..*$|^.*\.sqlite.*$",
    re.I,
)

# ---------------------------------------------------------------------------
# Secret scanning
# ---------------------------------------------------------------------------

SECRET_PATTERNS: List[tuple[str, re.Pattern[str]]] = [
    ("Discord webhook URL", re.compile(r"https?://(?:discord(?:app)?\.com|discord\.com)/api/webhooks/\d+/[A-Za-z0-9._-]+", re.I)),
    ("Discord webhook URL", re.compile(r"https?://[^\s\"']+/api/webhooks/\d+/[A-Za-z0-9._-]+", re.I)),
    ("VK token", re.compile(r"\bvk1\.a\.[A-Za-z0-9_-]{10,}", re.I)),
    ("Discord bot token", re.compile(r"\b[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,38}\b")),
    ("api key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

SKIP_SCAN_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp3", ".mp4", ".mov", ".avi",
    ".zip", ".rar", ".7z", ".gz", ".tar", ".exe", ".dll", ".bin", ".pdf", ".woff", ".woff2",
    ".ttf", ".otf", ".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".migrated",
}

TEXT_SCAN_NAMES = {".env.example", ".env", ".env.local", ".env.production", ".env.prod"}


@dataclass
class ScanReport:
    copied_files: int = 0
    skipped_files: int = 0
    excluded_dirs: int = 0
    secrets_found: List[str] = field(default_factory=list)
    env_keys: List[str] = field(default_factory=list)

    def ok(self) -> bool:
        return not self.secrets_found


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _is_excluded_dir(path: Path, source_root: Path, output_dir: Path) -> bool:
    name = path.name.lower()
    if path == output_dir:
        return True
    try:
        output_dir.relative_to(path)
        # output dir inside source: don't recurse into it, but still walk parents
        if path != source_root and output_dir.is_relative_to(path):
            return name in EXCLUDE_DIR_NAMES or name == output_dir.name or name in ("github_export", "export")
    except Exception:
        pass
    if name in EXCLUDE_DIR_NAMES:
        return True
    if name == output_dir.name and path.parent == source_root:
        return True
    if name in ("github_export", "export"):
        return True
    return False


def _is_excluded_file(path: Path, source_root: Path) -> bool:
    name = path.name
    lower = name.lower()
    if lower in EXCLUDE_FILE_NAMES:
        return True
    if name == ".env.example":  # generated in output, not copied from source
        return True
    if EXCLUDE_NAME_RE.match(lower):
        return True
    suffix = path.suffix.lower()
    if suffix in EXCLUDE_SUFFIXES:
        return True
    if name.lower().endswith(".json.migrated") or ".migrated" in lower:
        return True
    # secrets-ish explicit names
    if any(tok in lower for tok in ("webhook_url", "api_key", "secret_key", "private_key")):
        # source code filenames are ok; only exclude data-like secrets
        if suffix in {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".txt", ".env", ".sample"}:
            return True
    return False


def _iter_copy_files(source_root: Path, output_dir: Path) -> Iterable[Path]:
    source_root = source_root.resolve()
    output_dir = output_dir.resolve()
    for root, dirs, files in os.walk(source_root):
        root_path = Path(root).resolve()
        # prune excluded dirs; never recurse into output dir
        pruned = []
        for d in list(dirs):
            p = (root_path / d).resolve()
            if p == output_dir:
                continue
            if _is_excluded_dir(p, source_root, output_dir):
                pruned.append(d)
        dirs[:] = [d for d in dirs if d not in pruned and not (root_path / d).is_symlink()]
        for fname in files:
            yield root_path / fname


def discover_env_keys(source_root: Path) -> List[str]:
    """Collect env var names only (no values), from `.env` + `txt_support/empty_env_keys` + Config."""
    keys: Set[str] = set()

    def add_key(raw: str) -> None:
        key = raw.strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            keys.add(key)

    env_path = source_root / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            add_key(s.split("=", 1)[0])

    empty_keys = source_root / "txt_support" / "empty_env_keys.txt"
    if empty_keys.is_file():
        for line in empty_keys.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "=" in s:
                add_key(s.split("=", 1)[0])
            else:
                add_key(s)

    config_py = source_root / "settings" / "config.py"
    if config_py.is_file():
        src = config_py.read_text(encoding="utf-8", errors="replace")
        for fn in ("_get_bool", "_get_str", "_get_int", "_get_float", "_get_secret", "_get_int_or_none", "_get_int_list", "_get_str_tuple"):
            for match in re.finditer(re.escape(fn) + r'\("([A-Za-z_][A-Za-z0-9_]*)"', src):
                add_key(match.group(1))
        for match in re.finditer(r'os\.getenv\("([A-Za-z_][A-Za-z0-9_]*)"', src):
            add_key(match.group(1))

    return sorted(keys)


SECRET_ENV_KEY_RE = re.compile(
    r"(?:^|_)(?:TOKEN|TOKENS|SECRET|SECRETS|PASSWORD|PASSWD|PASS|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY|SECRET_KEY|WEBHOOK_URL|WEBHOOK_TOKEN|AUTH_KEY)(?:$|_)",
    re.I,
)
SECRET_ENV_KEY_EXACT = {
    "DISCORD_BOT_TOKEN",
    "VK_TOKEN", "VK_SERVICE_TOKEN", "VK_TOKEN_NITOKINO", "VK_TOKEN_MRMYTH92DS",
    "YOUTUBE_API_KEY", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
    "TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_KEY", "TRELLO_SECRET",
    "GAME_SCHEDULE_WEBHOOK_URL", "WEBHOOK_URL", "WEBHOOK_TOKEN",
}


def is_secret_env_key(key: str) -> bool:
    k = key.strip().upper()
    if k in SECRET_ENV_KEY_EXACT:
        return True
    if SECRET_ENV_KEY_RE.search(k):
        return True
    if "WEBHOOK" in k and ("URL" in k or "TOKEN" in k or "SECRET" in k):
        return True
    if k.endswith("_API_KEY") or k.endswith("_ACCESS_TOKEN") or k.endswith("_REFRESH_TOKEN"):
        return True
    return False


def _sanitize_env_line(line: str) -> str:
    """Blank secret values in one `.env` line, preserve key/comment + safe value + quotes style loosely."""
    if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
        return line
    prefix, value = line.split("=", 1)
    key = prefix.strip()
    key_name = key[len("export "):].strip() if key.startswith("export ") else key
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_name or ""):
        return line
    if not is_secret_env_key(key_name):
        return line
    # preserve original quoting style if present
    v = value.strip()
    if v.startswith('"') and v.endswith('"') and len(v) >= 2:
        replacement = '""'
    elif v.startswith("'") and v.endswith("'") and len(v) >= 2:
        replacement = "''"
    else:
        replacement = ""
    # preserve trailing inline comment? Keep it simple: strip value, keep comment marker if separated
    # We can't safely distinguish `#` inside secret; for secret keys just output blank.
    suffix = prefix + "=" + replacement
    return suffix


def write_env_example(output_dir: Path, keys: List[str], source_root: Path | None = None) -> None:
    """Full copy of original `.env`, safe values kept, secret token values blanked; no `.gitignore`.

    If original `.env` exists: preserve key order, comments, blank lines, safe values; blank
    secret values. Any extra discovered keys are appended. Keys only are emitted for missing `.env`.
    """
    output_lines: List[str] = [
        "# Full local template generated by scripts_repeatable/prepare_github.py.",
        "# Copy to `.env` and fill in secrets/local values. Do not commit `.env`.",
        "# Secret-looking token/password/webhook/API key values are blanked; other values are preserved.",
        "",
    ]

    # `keys` already contains discovered key names; `prepare_github_export` passes them in.
    emitted_keys: Set[str] = set()

    source_candidates = [((source_root or Path(PROJECT_ROOT)) / ".env").resolve()]
    for candidate in source_candidates:
        if not candidate.is_file():
            continue
        for raw_line in candidate.read_text(encoding="utf-8", errors="replace").splitlines():
            output_lines.append(_sanitize_env_line(raw_line))
            if raw_line.strip() and not raw_line.lstrip().startswith("#") and "=" in raw_line:
                key = raw_line.split("=", 1)[0].strip()
                key = key[len("export "):].strip() if key.startswith("export ") else key
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    emitted_keys.add(key)
        break
    else:
        for key in sorted(keys):
            output_lines.append(f"{key}=")
            emitted_keys.add(key)

    if output_lines[-1] != "":
        output_lines.append("")
    output_lines.append("# Additional keys discovered in source (blank templates).")
    for key in keys:
        if key in emitted_keys:
            continue
        output_lines.append(f"{key}=")
        emitted_keys.add(key)

    (output_dir / ".env.example").write_text("\n".join(output_lines) + "\n", encoding="utf-8")


def scan_text_for_secrets(text: str) -> List[str]:
    found: List[str] = []
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            found.append(label)
    return sorted(set(found))


def scan_output(output_dir: Path) -> List[str]:
    """Return `relative_path: finding` lines; never include matched secret values."""
    findings: List[str] = []
    for path in output_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = _rel(path, output_dir)
        if path.name == ".env.example":
            # keys only check
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    key, val = s.split("=", 1)
                    if val.strip() not in ("", '""', "''") and is_secret_env_key(key.strip()):
                        findings.append(f"{rel}: non-empty secret-like value in .env.example key {key.strip()}")
            continue
        if _is_excluded_file(path, output_dir):
            findings.append(f"{rel}: excluded unsafe file present")
            continue
        if path.suffix.lower() in SKIP_SCAN_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for finding in scan_text_for_secrets(text):
            findings.append(f"{rel}: {finding}")
    return findings


def prepare_github_export(
    source_root: str | os.PathLike[str],
    destination: str | os.PathLike[str] | None = None,
    *,
    force: bool = False,
    strict: bool = False,
) -> ScanReport:
    source = Path(source_root).resolve()
    output_dir = Path(destination).resolve() if destination else (source / "export" / source.name).resolve()

    if source == output_dir:
        raise ValueError("destination must not equal source root")
    if (source / ".git").exists() and output_dir == (source / ".git").resolve():
        raise ValueError("destination must not be .git")
    if output_dir.name == ".git":
        raise ValueError("destination must not be .git")

    if output_dir.exists():
        if any(output_dir.iterdir()):
            if not force:
                raise FileExistsError(f"destination is not empty: {output_dir}; use --force")
            shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    report = ScanReport()

    for src_path in _iter_copy_files(source, output_dir):
        try:
            rel = src_path.resolve().relative_to(source)
        except ValueError:
            continue
        if _is_excluded_file(src_path, source):
            report.skipped_files += 1
            continue
        # don't copy symlinks (they could point at excluded secrets / outside the tree)
        if src_path.is_symlink():
            report.skipped_files += 1
            continue
        # don't copy into output itself
        if output_dir in src_path.resolve().parents or src_path.resolve() == output_dir:
            continue

        dest = output_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, dest, follow_symlinks=False)
        report.copied_files += 1

    env_keys = discover_env_keys(source)
    report.env_keys = env_keys
    write_env_example(output_dir, env_keys, source_root=source)

    secrets = scan_output(output_dir)
    report.secrets_found = secrets
    if strict and secrets:
        raise RuntimeError("secret/unsafe scan failed:\n" + "\n".join(secrets[:50]))
    return report


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare clean GitHub export without .gitignore.")
    parser.add_argument("destination", nargs="?", default=None, help="output directory (default: <root>/export/<original_folder_name>)")
    parser.add_argument("--source", default=PROJECT_ROOT, help="project root (default: repository root)")
    parser.add_argument("--force", action="store_true", help="overwrite destination if non-empty")
    parser.add_argument("--strict", action="store_true", help="fail if secret scan finds anything")
    args = parser.parse_args(argv)

    try:
        report = prepare_github_export(args.source, args.destination, force=args.force, strict=args.strict)
    except Exception as exc:
        print(f"prepare_github: ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"prepare_github: copied={report.copied_files} skipped={report.skipped_files} output_ready=1")
    print(f"prepare_github: generated `.env.example` keys={len(report.env_keys)}; no `.gitignore` created; source untouched")
    if report.secrets_found:
        print(f"prepare_github: SCAN FINDINGS={len(report.secrets_found)} (values hidden)", file=sys.stderr)
        for finding in report.secrets_found[:50]:
            print(f"  {finding}", file=sys.stderr)
        return 2 if args.strict else 0
    print("prepare_github: scan clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
