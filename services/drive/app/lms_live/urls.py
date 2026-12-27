"""Only plain LMS page links may reach the model: no file, web service or token URLs."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

_MOD_PATH = re.compile(r"^/mod/([a-z]{2,20})/view\.php$")
_COURSE_PATH = "/course/view.php"
_ID = re.compile(r"^[0-9]{1,12}$")


def _same_host(url_host: str | None, base_host: str | None) -> bool:
    return bool(url_host) and url_host.lower() == (base_host or "").lower()


def sanitize_url(url: str, base_url: str) -> str:
    """``<base>/mod/<module>/view.php?id=N`` or ``<base>/course/view.php?id=N``, else ''.

    The link is rebuilt from the base URL and the numeric id, so every other query
    parameter (token, userid, sesskey) and any fragment is dropped.
    """
    try:
        parts, base = urlsplit(url or ""), urlsplit(base_url)
        port, base_port = parts.port, base.port
        query = parse_qs(parts.query)
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.username or not _same_host(parts.hostname, base.hostname):
        return ""
    if (port or 443) != (base_port or 443):
        return ""
    ids = query.get("id", [])
    if len(ids) != 1 or not _ID.match(ids[0]):
        return ""
    path = parts.path
    if path != _COURSE_PATH and not _MOD_PATH.match(path):
        return ""
    return f"{base_url.rstrip('/')}{path}?id={ids[0]}"


def page_url(base_url: str, module: str, item_id: int) -> str:
    """Link to a module page (``assign``) or, with module ``course``, a course page."""
    path = _COURSE_PATH if module == "course" else f"/mod/{module}/view.php"
    return sanitize_url(f"{base_url.rstrip('/')}{path}?id={int(item_id)}", base_url)
