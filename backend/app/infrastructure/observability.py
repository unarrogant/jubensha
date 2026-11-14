"""Request-scoped trace ids, latency metrics and logging wiring.

Every HTTP request gets an id (reused from X-Request-Id when the caller sends
one), the id is echoed back on the response, bound to the log context, and the
route's duration lands in a bounded in-process histogram that
``GET /api/admin/metrics`` exposes.
"""

import logging
import math
import time
from collections import deque
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

from starlette.datastructures import MutableHeaders

REQUEST_ID_HEADER = "X-Request-Id"
SAMPLE_WINDOW = 4096

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_http_logger = logging.getLogger("app.http")
_timer_logger = logging.getLogger("app.timing")


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def configure_logging(level: int = logging.INFO) -> None:
    """Attach one id-aware handler to the app loggers.

    Uvicorn only configures its own loggers, so application log lines would
    otherwise be dropped into ``lastResort`` without timestamps.
    """
    root = logging.getLogger("app")
    if root.handlers:
        return

    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] rid=%(request_id)s %(message)s"
        )
    )
    handler.addFilter(RequestIdFilter())
    root.addHandler(handler)
    root.setLevel(level)
    # Propagate so a host process (or pytest's caplog) can add its own handler
    # without this one going silent.
    root.propagate = True


class Histogram:
    """Bounded latency samples with exact quantiles over the retained window."""

    __slots__ = ("count", "errors", "_samples")

    def __init__(self) -> None:
        self.count = 0
        self.errors = 0
        self._samples: deque[float] = deque(maxlen=SAMPLE_WINDOW)

    def observe(self, duration_ms: float, *, is_error: bool) -> None:
        self.count += 1
        if is_error:
            self.errors += 1
        self._samples.append(duration_ms)

    def quantile(self, fraction: float) -> float:
        if not self._samples:
            return 0.0
        # Nearest-rank: the smallest sample whose rank covers the fraction.
        ordered = sorted(self._samples)
        index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
        return ordered[index]

    def snapshot(self) -> dict[str, Any]:
        total = len(self._samples)
        return {
            "count": self.count,
            "errors": self.errors,
            "error_rate": round(self.errors / self.count, 4) if self.count else 0.0,
            "samples": total,
            "avg_ms": round(sum(self._samples) / total, 2) if total else 0.0,
            "p50_ms": round(self.quantile(0.50), 2),
            "p95_ms": round(self.quantile(0.95), 2),
            "p99_ms": round(self.quantile(0.99), 2),
            "max_ms": round(max(self._samples), 2) if total else 0.0,
        }


class MetricsRegistry:
    """In-process counters grouped by metric family and label."""

    def __init__(self) -> None:
        self._families: dict[str, dict[str, Histogram]] = {}
        self._started_at = time.time()

    def observe(
        self,
        family: str,
        label: str,
        duration_ms: float,
        *,
        is_error: bool = False,
    ) -> None:
        self._families.setdefault(family, {}).setdefault(label, Histogram()).observe(
            duration_ms,
            is_error=is_error,
        )

    def increment(self, family: str, label: str) -> None:
        """Count an event that has no duration, such as a rate-limit rejection."""
        self.observe(family, label, 0.0, is_error=True)

    def snapshot(self) -> dict[str, Any]:
        return {
            "uptime_seconds": round(time.time() - self._started_at, 1),
            "families": {
                family: {label: histogram.snapshot() for label, histogram in sorted(labels.items())}
                for family, labels in sorted(self._families.items())
            },
        }

    def reset(self) -> None:
        self._families.clear()
        self._started_at = time.time()


metrics = MetricsRegistry()


def timed(family: str, label: str):
    """Context manager that records the wall time of one internal call."""

    class _Timer:
        def __enter__(self) -> "_Timer":
            self._started = time.perf_counter()
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            duration_ms = (time.perf_counter() - self._started) * 1000
            metrics.observe(family, label, duration_ms, is_error=exc_type is not None)
            if duration_ms >= SLOW_OPERATION_MS:
                _timer_logger.warning(
                    "slow operation family=%s label=%s duration_ms=%.1f",
                    family,
                    label,
                    duration_ms,
                )
            return False

    return _Timer()


SLOW_OPERATION_MS = 250.0


def new_request_id() -> str:
    return uuid4().hex[:12]


class RequestContextMiddleware:
    """Pure ASGI middleware so WebSocket scopes stay untouched."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(
            (key.decode("latin-1").lower(), value.decode("latin-1"))
            for key, value in scope.get("headers", [])
        )
        request_id = incoming.get("x-request-id") or new_request_id()
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = {"code": 500}
        recorded = False

        async def send_with_identity(message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                headers = MutableHeaders(raw=message["headers"])
                headers[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_identity)
        except Exception:
            recorded = True
            self._record(scope, status["code"], started)
            raise
        finally:
            # Log before releasing the id, otherwise the formatter prints rid=-.
            if not recorded and scope["path"] != "/api/metrics":
                self._record(scope, status["code"], started)
            request_id_var.reset(token)

    def _record(self, scope, status_code: int, started: float) -> None:
        duration_ms = (time.perf_counter() - started) * 1000
        method = scope.get("method", "-")
        if scope.get("rate_limited"):
            # The limiter answers before routing, so there is no matched route
            # to group by. One shared label keeps the histogram readable.
            label = f"{method} rate-limited"
        else:
            label = f"{method} {endpoint_label(scope)}"
        metrics.observe("http", label, duration_ms, is_error=status_code >= 500)
        _http_logger.log(
            logging.WARNING if status_code >= 500 else logging.INFO,
            "http %s %s -> %s in %.1f ms",
            method,
            scope.get("path", "-"),
            status_code,
            duration_ms,
        )


def endpoint_label(scope) -> str:
    """Template path for the matched route, so labels stay low cardinality.

    Included routers report their own path without the mount prefix, and raw
    paths carry ids, so the label is rebuilt from the request path with every
    matched path parameter put back into its {placeholder} form.
    """
    if scope.get("endpoint") is None:
        return "unmatched"

    path = scope.get("path", "-")
    for name, value in (scope.get("path_params") or {}).items():
        if value:
            path = path.replace(f"/{value}", f"/{{{name}}}")
    return path
