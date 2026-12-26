"""Outbound URL checks for server-side requests (webhooks, ticket and import connectors).

STRADA calls URLs that users configure. Without a check, such a URL can read local files
(file://), or reach the machine itself or a cloud metadata service (SSRF). Private company
addresses stay allowed: on-premise Jira, ServiceNow or Teams relays live there.

check_outbound_url() raises UnsafeURL; callers treat it like a delivery failure.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeURL(ValueError):
    """The URL may not be called from the server."""


def _is_blocked(ip: ipaddress._BaseAddress, allow_loopback: bool) -> bool:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True          # 169.254.169.254 (cloud metadata), fe80::, 0.0.0.0 ...
    if ip.is_loopback and not allow_loopback:
        return True
    return False


def check_outbound_url(url: str, *, allow_loopback: bool = False) -> str:
    """Return the URL when it is http(s) and does not point at a forbidden address."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise UnsafeURL("Only http and https URLs can be called")
    host = parsed.hostname
    if not host:
        raise UnsafeURL("The URL has no host")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return url           # unresolvable: the request itself will fail, nothing is reached
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _is_blocked(ip, allow_loopback):
            raise UnsafeURL(f"The address of {host} may not be called from the server")
    return url
