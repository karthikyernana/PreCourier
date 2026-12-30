"""Outbound webhooks: signed, logged, retried and replayable.

Events are derived from the audit chain, so nothing in the decision path waits
on a merchant's server and nothing is sent that did not commit. Delivery is at
least once: receivers should ignore an `id` they have already handled.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import socket
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional

from .store.repo import OrderRepo, WebhookRepo
from .tenancy import Tenant
from .webhooks import sign_payload

_EVENTS = {
    "decision.made": "decision.made", "action.attempted": "action.taken",
    "address.patched": "order.repaired", "order.released": "order.released",
    "order.auto_released": "order.released",
    "payment.received": "payment.received", "order.held": "order.held",
}
_BY_STATE = {"cancelled": "order.cancelled", "escalated": "escalation.raised"}


def check_url(url: str) -> str:
    """Refuse URLs that would make this server call into its own network."""
    parts = urllib.parse.urlsplit(url)
    local = os.environ.get("PRECOURIER_ALLOW_LOCAL_WEBHOOKS") == "1"
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise ValueError("webhook url must be https")
    if not parts.hostname:
        raise ValueError("webhook url needs a host")
    if not local:
        try:
            found = socket.getaddrinfo(parts.hostname, parts.port or 443)
        except OSError:
            raise ValueError("webhook host does not resolve")
        if any(not ipaddress.ip_address(a[4][0]).is_global for a in found):
            raise ValueError("webhook host must be a public address")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_post(url: str, body: bytes, headers: Dict[str, str]) -> int:
    check_url(url)
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=5) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def enqueue(tenant: Tenant) -> None:
    repo, orders = WebhookRepo(tenant), OrderRepo(tenant)
    with tenant.db.tx():
        for endpoint in repo.endpoints():
            for row in repo.new_events(endpoint):
                payload = json.loads(row["payload_json"])
                event = _EVENTS.get(row["kind"]) or (
                    _BY_STATE.get(payload.get("to"))
                    if row["kind"] == "order.state_changed" else None)
                if event is None or not row["order_id"]:
                    continue
                if endpoint["url"].startswith("store:") and event in (
                        "decision.made", "action.taken"):
                    continue                 # nothing a store has to change
                data: Dict[str, Any] = {"order_id": row["order_id"]}
                order = orders.find(row["order_id"])
                if order is not None:
                    data["external_id"] = order.external_id
                    data["state"] = order.state.value
                    # The merchant needs the patched address to print the label.
                    if event in ("order.released", "order.repaired"):
                        data["address"] = order.address.as_text()
                body = json.dumps({
                    "id": "%s_%s" % (endpoint["id"], row["seq"]),
                    "event": event, "created_at": row["created_at"],
                    "data": data}, sort_keys=True, separators=(",", ":"))
                repo.queue(endpoint["id"], event, row["order_id"], body,
                           sign_payload(endpoint["secret"], body.encode()))


def deliver(tenant: Tenant, *, lock: Any = None,
            post: Callable[[str, bytes, Dict[str, str]], int] = http_post,
            push: Optional[Callable[[Tenant, str, str], None]] = None) -> int:
    """Queue new events and attempt everything pending. Returns successes.

    The lock is held for database work only, never across the network call.
    """
    guard = lock or contextlib.nullcontext()
    with guard:
        enqueue(tenant)
        pending = WebhookRepo(tenant).pending()
    sent = 0
    pushed = set()
    for item in pending:
        body = item["payload_json"].encode()
        status: Optional[int] = None
        error = ""
        try:
            if item["url"].startswith("store:"):
                if push is None:
                    continue
                target = (item["url"][6:],
                          json.loads(body)["data"]["order_id"])
                # A push writes the current state, so one covers every event.
                if target not in pushed:
                    push(tenant, *target)
                    pushed.add(target)
                status = 200
            else:
                status = post(item["url"], body, {
                    "Content-Type": "application/json",
                    "X-PreCourier-Event": item["event"],
                    "X-PreCourier-Signature":
                        "sha256=" + sign_payload(item["secret"], body)})
        except Exception as exc:                  # noqa: BLE001
            error = "%s: %s" % (type(exc).__name__, exc)
        with guard:
            WebhookRepo(tenant).record(item["id"], status, error)
        sent += int(status is not None and 200 <= status < 300)
    return sent
