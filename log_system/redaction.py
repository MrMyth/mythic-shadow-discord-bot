"""Central secret masking for every logging destination.

The module deliberately imports Config lazily.  It can therefore be imported by
logging setup without reintroducing the Config/logger import cycle.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import traceback
from urllib.parse import unquote, urlsplit, parse_qsl


MASK = "***"

_SECRET_NAME_RE = re.compile(
    r"(?:^|_)(?:TOKEN|API_?KEY|PASSWORD|PASSWD|PWD|CLIENT_SECRET|"
    r"WEBHOOK_URL|WEBHOOK|SECRET_KEY|ACCESS_KEY|PRIVATE_KEY)(?:$|_)",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_PATTERN = re.compile(
    r"(?P<key>\b(?:access_token|access_token_vk|token|api_key|apikey|key|secret|"
    r"password|passwd|pwd|client_secret|signature|sig)=)"
    r"(?P<value>[^&#\s\"'<>]+)",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"(?P<prefix>\bBearer\s+)[^\s,\"'<>]+", re.IGNORECASE)
_URL_USERINFO_PATTERN = re.compile(
    r"(?P<scheme>\bhttps?://)(?P<userinfo>[^/\s?#@]+)@",
    re.IGNORECASE,
)
_DISCORD_WEBHOOK_PATTERN = re.compile(
    r"\bhttps?://(?:canary\.|ptb\.)?discord(?:app)?\.com"
    r"/api(?:/v\d+)?/webhooks/\d+/[A-Za-z0-9_-]+",
    re.IGNORECASE,
)
_JSON_SECRET_PATTERN = re.compile(
    r"(?P<prefix>[\"'](?:[A-Za-z0-9]+_)*(?:TOKEN|API_?KEY|PASSWORD|PASSWD|PWD|"
    r"CLIENT_SECRET|WEBHOOK_URL|WEBHOOK|SECRET_KEY|ACCESS_KEY|PRIVATE_KEY)"
    r"(?:_[A-Za-z0-9]+)*[\"']\s*:\s*)"
    r"(?P<quote>[\"'])(?P<value>(?:\\.|(?!(?P=quote))[^\\])*)(?P=quote)",
    re.IGNORECASE,
)
_YOUTUBE_KEY_PATTERN = re.compile(r"\bAIza[A-Za-z0-9_-]{35}\b")

_cached_sources: tuple[str, ...] = ()
_cached_values: tuple[str, ...] = ()
_registered_secrets: set[str] = set()
_registry_lock = threading.Lock()


def _is_secret_name(name: str) -> bool:
    upper = name.upper()
    if upper.startswith(("ENABLE_", "DISABLE_", "LOG_", "WARN_")):
        return False
    if upper.endswith(("_FILE_NAME", "_DATABASE_FILE_NAME", "_CHANNEL_ID", "_ROLE_ID")):
        return False
    return _SECRET_NAME_RE.search(upper) is not None


def _secret_sources() -> tuple[str, ...]:
    sources: list[str] = []
    for name, value in os.environ.items():
        if _is_secret_name(name) and isinstance(value, str) and value:
            sources.append(value)

    try:
        from settings.config import Config

        for name in dir(Config):
            if not _is_secret_name(name):
                continue
            value = getattr(Config, name, None)
            if isinstance(value, str) and value:
                sources.append(value)
    except Exception:
        # During early import Config may not exist yet; environment values and
        # URL/key patterns still provide safe masking.
        pass
    return tuple(sources)


def _add_candidate(candidates: set[str], value: str) -> None:
    if not value:
        return
    cleaned = value.strip().strip("'\"")
    if cleaned and cleaned != MASK:
        candidates.add(cleaned)
    decoded = unquote(cleaned)
    if decoded and decoded != MASK:
        candidates.add(decoded)

    # Config cleans VK access tokens, while older log lines may contain the
    # original access_token= URL.  Cover both representations.
    try:
        parsed = urlsplit(cleaned)
        for key, query_value in parse_qsl(parsed.query, keep_blank_values=True):
            if _is_secret_name(key):
                decoded_value = unquote(query_value)
                if decoded_value and decoded_value != MASK:
                    candidates.add(decoded_value)
    except (TypeError, ValueError):
        pass


def _known_secret_values() -> tuple[str, ...]:
    global _cached_sources, _cached_values
    with _registry_lock:
        sources = _secret_sources() + tuple(sorted(_registered_secrets))
        if sources == _cached_sources:
            return _cached_values

        candidates: set[str] = set()
        for source in sources:
            _add_candidate(candidates, source)
        # Longest first prevents a shorter token from partially masking a longer
        # URL/token and leaving a recognizable suffix behind.
        values = tuple(sorted(candidates, key=len, reverse=True))
        _cached_sources = sources
        _cached_values = values
        return values


def register_secret_values(values) -> int:
    """Register values loaded outside Config/env; short values are ignored."""
    if isinstance(values, str):
        values = (values,)
    added = 0
    with _registry_lock:
        for value in values:
            if not isinstance(value, str):
                continue
            cleaned = value.strip().strip("'\"")
            if len(cleaned) >= 4 and cleaned != MASK and cleaned not in _registered_secrets:
                _registered_secrets.add(cleaned)
                added += 1
    if added:
        reset_secret_cache()
    return added


def reset_secret_cache() -> None:
    """Refresh Config/environment/registered values on the next sanitization."""
    global _cached_sources, _cached_values
    with _registry_lock:
        _cached_sources = ()
        _cached_values = ()


def redact_text(value: object) -> tuple[str, int]:
    """Return sanitized text and the number of substituted occurrences."""
    text = value if isinstance(value, str) else str(value)
    replacements = 0

    for secret in _known_secret_values():
        count = text.count(secret)
        if count:
            text = text.replace(secret, MASK)
            replacements += count

    for pattern, replacement in (
        (_DISCORD_WEBHOOK_PATTERN, MASK),
        (_JSON_SECRET_PATTERN, lambda m: (
            f"{m.group('prefix')}{m.group('quote')}{MASK}{m.group('quote')}"
        )),
        (_YOUTUBE_KEY_PATTERN, MASK),
        (_URL_USERINFO_PATTERN, lambda m: f"{m.group('scheme')}{MASK}@"),
        (_BEARER_PATTERN, lambda m: f"{m.group('prefix')}{MASK}"),
        (_SENSITIVE_QUERY_PATTERN, lambda m: f"{m.group('key')}{MASK}"),
    ):
        text, count = pattern.subn(replacement, text)
        replacements += count
    return text, replacements


def sanitize_text(value: object) -> str:
    """Sanitize a message without logging or exposing the matched value."""
    return redact_text(value)[0]


class SecretRedactionFilter(logging.Filter):
    """Mask record messages, arguments, tracebacks and stack information."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = sanitize_text(rendered)
        record.args = ()

        if record.exc_info:
            try:
                rendered_exc = "".join(traceback.format_exception(*record.exc_info))
            except Exception:
                rendered_exc = str(record.exc_info)
            record.exc_text = sanitize_text(rendered_exc)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)

        if record.stack_info:
            record.stack_info = sanitize_text(record.stack_info)
        return True


__all__ = [
    "MASK",
    "SecretRedactionFilter",
    "redact_text",
    "register_secret_values",
    "reset_secret_cache",
    "sanitize_text",
]
