"""Where to send the browser back to on the web app after sign-in."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .config import settings

DEFAULT_NEXT_PATH = "/dashboard"
# Google sign-in keeps this path in a cookie, and browsers drop cookies over 4096 bytes.
MAX_NEXT_PATH_LENGTH = 2500


def web_origin(requested: str | None) -> str:
    """Return the requested web origin if it is ours, otherwise ``WEB_BASE_URL``.

    The apex and www hosts both serve the app but do not share cookies, so
    sign-in must return to the host it started on.
    """
    default = settings.web_base_url.rstrip("/")
    parts = urlsplit(default)
    host = parts.netloc
    other_host = host.removeprefix("www.") if host.startswith("www.") else f"www.{host}"
    allowed = {default, f"{parts.scheme}://{other_host}"}
    return requested if requested in allowed else default


def safe_next_path(raw: str | None) -> str:
    """Allow only a path on our own site. Mirrors ``safeInternalPath`` on the web."""
    path = (raw or "").strip()
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "://" in path
        or "\\" in path
        or re.search(r"[\x00-\x20\x7f]", path)
        or len(path) > MAX_NEXT_PATH_LENGTH
    ):
        return DEFAULT_NEXT_PATH
    return path
