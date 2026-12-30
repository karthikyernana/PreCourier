"""One small JSON client for provider APIs. Never follows a redirect, because a
redirect could carry credentials to another host."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

MAX_RESPONSE = 5_000_000


class ProviderError(Exception):
    """A provider refused. Carries the status only, never the response body."""

    def __init__(self, status: int) -> None:
        super().__init__("provider answered HTTP %d" % status)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(
        ("%s:%s" % (user, password)).encode()).decode()


def call(method: str, url: str, body: Optional[Dict[str, Any]] = None,
         headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    if not url.startswith("https://"):
        raise ValueError("provider addresses must be https")
    request = urllib.request.Request(
        url, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": "PreCourier", **(headers or {})})
    try:
        with urllib.request.build_opener(_NoRedirect).open(
                request, timeout=8) as response:
            text = response.read(MAX_RESPONSE)
    except urllib.error.HTTPError as exc:
        raise ProviderError(exc.code)
    return json.loads(text) if text else {}
