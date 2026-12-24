"""Fetch an OAuth Client ID Metadata Document from a client-supplied URL.

The URL comes from whoever wrote the Connect link, so treat it as hostile (SSRF).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from urllib.parse import urlsplit

import httpx

FETCH_TIMEOUT_SECONDS = 5
MAX_DOCUMENT_BYTES = 64 * 1024


class ClientMetadataUnavailable(Exception):
    """The document could not be fetched, so nothing is known about the client."""


def _public_ip(host: str) -> str:
    """Resolve host, refusing it if any address is not on the public internet.

    IPv4 only: IPv6 has several ranges that tunnel to private IPv4 addresses.
    """
    infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ClientMetadataUnavailable
    return str(addresses[0])


async def _get(ip: str, host: str, target: str) -> tuple[int, bytes]:
    """GET from the already checked IP; TLS is still verified against host."""
    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False
    ) as client:
        async with client.stream(
            "GET",
            f"https://{ip}{target}",
            headers={
                "Host": host,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "CloseAndKeep",
            },
            extensions={"sni_hostname": host},
        ) as response:
            body = b""
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > MAX_DOCUMENT_BYTES:
                    break
            return response.status_code, body


def fetch_client_metadata(url: str) -> dict:
    """Return the document, or {} (which matches no client) if its content is unusable."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.port not in {None, 443}
            or "@" in parts.netloc
            or "#" in url
        ):
            raise ClientMetadataUnavailable
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        request = _get(_public_ip(parts.hostname), parts.hostname, target)
        # wait_for caps the whole request; httpx's own timeout restarts on every read.
        # The DNS lookup above is not covered: the system resolver has its own limit.
        status, body = asyncio.run(asyncio.wait_for(request, FETCH_TIMEOUT_SECONDS))
    except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ClientMetadataUnavailable from exc
    if status != 200:
        raise ClientMetadataUnavailable
    if len(body) > MAX_DOCUMENT_BYTES:
        return {}
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return document if isinstance(document, dict) else {}
