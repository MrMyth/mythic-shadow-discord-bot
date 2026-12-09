"""SSRF-oriented URL validation shared by HTTP clients.

Only absolute HTTP(S) URLs without userinfo are accepted.  Unless private
networks are explicitly enabled, every literal or resolved address must be a
globally routable unicast address.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    """The URL cannot be requested safely."""


class HostnameResolutionError(UnsafeURLError):
    """The hostname could not be resolved; this is a network failure, not an unsafe URL."""


_CONTROL_OR_WHITESPACE = re.compile(r"[\x00-\x20\x7f]")


def validate_url_syntax(url: str) -> str:
    """Validate scheme, authority and userinfo; return the normalized URL."""
    if not isinstance(url, str) or not url:
        raise UnsafeURLError("URL must be a non-empty string")
    if _CONTROL_OR_WHITESPACE.search(url):
        raise UnsafeURLError("URL contains whitespace or control characters")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise UnsafeURLError("URL has invalid syntax") from exc

    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError("only HTTP(S) URLs are allowed")
    if not hostname:
        raise UnsafeURLError("URL has no hostname")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise UnsafeURLError("URL credentials are not allowed")
    # Backslashes are interpreted inconsistently by URL parsers and can change
    # the effective authority, so reject them instead of guessing.
    if "\\" in parsed.netloc:
        raise UnsafeURLError("URL authority contains a backslash")
    if port is not None and port <= 0:
        raise UnsafeURLError("URL has an invalid port")
    return url


def _validate_address(address: str) -> None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise UnsafeURLError("DNS returned a non-IP address") from exc

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        raise UnsafeURLError("non-public network addresses are not allowed")


def _validate_resolved_addresses(addresses) -> None:
    if not addresses:
        raise HostnameResolutionError("hostname did not resolve")
    # Reject the whole hostname if any answer is unsafe.  Otherwise a resolver
    # or connection retry could silently select the unsafe answer.
    for address in addresses:
        if isinstance(address, dict):
            resolved_host = address.get("host") or address.get("hostname")
        else:
            resolved_host = address[4][0]
        _validate_address(resolved_host)


async def validate_url(url: str, *, allow_private_hosts: bool = False) -> None:
    """Reject unsafe URLs, including hostnames resolving to private networks."""
    validate_url_syntax(url)
    if allow_private_hosts:
        return

    parsed = urlsplit(url)
    hostname = parsed.hostname
    assert hostname is not None
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        _validate_address(hostname)
        return

    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise HostnameResolutionError("hostname resolution failed") from exc
    _validate_resolved_addresses(addresses)


def validate_url_sync(url: str, *, allow_private_hosts: bool = False) -> None:
    """Synchronous counterpart for thread-based clients."""
    validate_url_syntax(url)
    if allow_private_hosts:
        return

    parsed = urlsplit(url)
    hostname = parsed.hostname
    assert hostname is not None
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        _validate_address(hostname)
        return

    try:
        addresses = socket.getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise HostnameResolutionError("hostname resolution failed") from exc
    _validate_resolved_addresses(addresses)


async def ensure_safe_url(url: str, *, allow_private_hosts: bool = False) -> None:
    """Readable alias used at network call sites."""
    await validate_url(url, allow_private_hosts=allow_private_hosts)


__all__ = [
    "HostnameResolutionError",
    "UnsafeURLError",
    "validate_url",
    "validate_url_sync",
    "ensure_safe_url",
]
