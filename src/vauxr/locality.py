"""Automatic Local vs Cloud classification for model and speech endpoints.

Pure, zero-network helper used to label speech deployments and LLM provider
profiles based on their configured endpoint URL or hostname.
"""

from __future__ import annotations

import ipaddress
from typing import Literal
from urllib.parse import urlsplit

EndpointLocality = Literal["local", "cloud"]

_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".localhost")


def _extract_host(value: str) -> str:
    """Normalize a URL, host:port, or bare host into a lowercase hostname/IP."""
    raw = value.strip()
    if not raw:
        return ""
    # Handle bare IPv6 literals (e.g. "::1", "::ffff:127.0.0.1", "fe80::1%eth0")
    # before urlsplit, which requires brackets around IPv6 addresses.
    if "://" not in raw and "/" not in raw and not raw.startswith("[") and raw.count(":") >= 2:
        bare = raw.split("%", 1)[0].lower()
        try:
            ipaddress.ip_address(bare)
        except ValueError:
            pass
        else:
            return bare
    candidate = raw if "://" in raw else f"//{raw}"
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return ""
    # Strip IPv6 zone index (e.g., fe80::1%eth0) before IP parsing.
    if "%" in host:
        host = host.split("%", 1)[0]
    return host


def _is_local_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return _is_local_ip(addr.ipv4_mapped)
    if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_unspecified:
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NETWORK:
        return True
    return False


def classify_endpoint_locality(value: str | None) -> EndpointLocality | None:
    """Classify an endpoint URL or hostname as "local" or "cloud".

    Returns None when value is empty or cannot be parsed into a host.
    """
    if not value:
        return None
    host = _extract_host(value)
    if not host:
        return None

    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return "local" if _is_local_ip(addr) else "cloud"

    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return "local"

    # Single-label hostnames (e.g. Docker Compose service names: whisper, kokoro, ollama)
    if "." not in host and ":" not in host:
        return "local"

    return "cloud"
