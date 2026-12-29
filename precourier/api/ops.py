"""What an operator's monitoring reads."""

from __future__ import annotations

import collections
import hmac
import os
import threading
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse

from ..jobs import problems
from ..store.accounts import OpsRepo
from .deps import state_of

router = APIRouter(tags=["ops"])

BUCKETS_MS = (50, 100, 250, 500, 1000, 5000)


class Meter:
    """Request counts and latency, since the process started."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: Dict[str, int] = collections.Counter()
        self.buckets: Dict[int, int] = collections.Counter()
        self.total_ms = 0

    def record(self, status_code: int, elapsed_ms: int) -> None:
        with self._lock:
            self.requests["%dxx" % (status_code // 100)] += 1
            self.total_ms += elapsed_ms
            for limit in BUCKETS_MS:
                if elapsed_ms <= limit:
                    self.buckets[limit] += 1


@router.get("/metrics", response_class=PlainTextResponse,
            summary="Prometheus metrics; needs PRECOURIER_METRICS_TOKEN")
def metrics(request: Request) -> str:
    token = os.environ.get("PRECOURIER_METRICS_TOKEN", "")
    supplied = request.headers.get("authorization", "")
    if not token:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not enabled")
    if not hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad token")
    app_state = state_of(request)
    meter: Meter = request.app.state.meter
    counts = OpsRepo(app_state.db, app_state.runtime).counts(
        app_state.runtime.clock.plus_hours(-1))
    lines: List[str] = ["# TYPE precourier_requests_total counter"]
    lines += ['precourier_requests_total{status="%s"} %d' % kv
              for kv in sorted(meter.requests.items())]
    total = sum(meter.requests.values())
    lines.append("# TYPE precourier_request_ms histogram")
    lines += ['precourier_request_ms_bucket{le="%d"} %d'
              % (limit, meter.buckets[limit]) for limit in BUCKETS_MS]
    lines += ['precourier_request_ms_bucket{le="+Inf"} %d' % total,
              "precourier_request_ms_sum %d" % meter.total_ms,
              "precourier_request_ms_count %d" % total]

    def gauge(name: str, value: Any) -> None:
        lines.extend(["# TYPE precourier_%s gauge" % name,
                      "precourier_%s %d" % (name, value)])
    gauge("orders_last_hour", counts["orders"])
    gauge("failed_open_last_hour", counts["failed_open"])
    gauge("orders_waiting", counts["waiting"])
    gauge("orders_overdue", counts["overdue"])
    gauge("undeliverable", counts["undeliverable"])
    gauge("open_problems", len(problems(app_state)))
    return "\n".join(lines) + "\n"
