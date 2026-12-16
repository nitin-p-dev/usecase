"""Shared logging, trace propagation, metrics, and FastAPI boilerplate for sandbox services."""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

SERVICE_PORTS: dict[str, int] = {
    "gateway": 5001,
    "auth": 5002,
    "order": 5003,
    "inventory": 5004,
    "payment": 5005,
}

SERVICE_URLS: dict[str, str] = {
    name: os.environ.get(f"{name.upper()}_URL", f"http://127.0.0.1:{port}")
    for name, port in SERVICE_PORTS.items()
}

VALID_LEVELS = {"INFO", "WARN", "ERROR", "CRITICAL"}
EXCLUDED_METRIC_PATHS = {"/health", "/metrics", "/docs", "/openapi.json", "/redoc"}

trace_id_ctx: ContextVar[str] = ContextVar("trace_id_ctx", default="")


def new_trace_id(prefix: str = "trc") -> str:
    """Generate a short correlation trace ID."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def get_trace_id() -> str:
    """Return active request trace ID or generate a system trace ID."""
    current = trace_id_ctx.get()
    return current if current else new_trace_id(prefix="sys")


def utc_now_iso_ms() -> str:
    """Return current UTC timestamp in ISO-8601 format with millisecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class ServiceLogger:
    """Thread-safe UTF-8 JSON-Lines logger that flushes immediately on every event."""

    def __init__(self, service_name: str, log_dir: Path | None = None) -> None:
        self.service_name = service_name
        self.log_dir = log_dir or LOGS_DIR
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.log_dir / f"{service_name}.jsonl"
        self._lock = threading.Lock()
        self._rate_limits: dict[str, float] = {}

    def log(
        self,
        level: str,
        msg: str,
        route: str = "/",
        status: int = 200,
        latency_ms: float = 0.0,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a single structured JSON-Line record and flush to disk immediately."""
        import json

        normalized_level = "WARN" if level.upper() == "WARNING" else level.upper()
        if normalized_level not in VALID_LEVELS:
            normalized_level = "INFO"

        record = {
            "id": f"evt-{uuid.uuid4().hex[:8]}",
            "ts": utc_now_iso_ms(),
            "service": self.service_name,
            "level": normalized_level,
            "msg": str(msg),
            "trace_id": trace_id or get_trace_id(),
            "route": route,
            "status": int(status),
            "latency_ms": round(float(latency_ms), 2),
        }

        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        return record

    def log_rate_limited(
        self,
        key: str,
        min_interval_sec: float,
        level: str,
        msg: str,
        route: str = "/",
        status: int = 503,
        latency_ms: float = 0.0,
        trace_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Emit a log line only if at least `min_interval_sec` elapsed since last `key` emit."""
        now = time.monotonic()
        with self._lock:
            last_ts = self._rate_limits.get(key)
            if not force and last_ts is not None and (now - last_ts) < min_interval_sec:
                return None
            self._rate_limits[key] = now
        return self.log(
            level=level,
            msg=msg,
            route=route,
            status=status,
            latency_ms=latency_ms,
            trace_id=trace_id,
        )

    def reset_rate_limit(self, key: str) -> None:
        """Clear rate-limit state for a fault key upon recovery."""
        with self._lock:
            self._rate_limits.pop(key, None)


class ServiceMetrics:
    """In-memory rolling and cumulative metrics tracker for /health and /metrics."""

    def __init__(self, window_size: int = 200) -> None:
        self._lock = threading.Lock()
        self.started_at = time.monotonic()
        self.total_requests = 0
        self.error_requests = 0
        self._recent: deque[tuple[bool, float]] = deque(maxlen=window_size)
        self._by_route: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"requests": 0, "errors": 0, "latencies": deque(maxlen=window_size)}
        )

    def record(self, route: str, status: int, latency_ms: float) -> None:
        is_error = int(status) >= 400
        with self._lock:
            self.total_requests += 1
            if is_error:
                self.error_requests += 1
            self._recent.append((is_error, float(latency_ms)))
            bucket = self._by_route[route]
            bucket["requests"] += 1
            if is_error:
                bucket["errors"] += 1
            bucket["latencies"].append(float(latency_ms))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            recent_list = list(self._recent)
            if recent_list:
                error_rate = sum(1 for err, _ in recent_list if err) / len(recent_list)
                latencies = sorted(lat for _, lat in recent_list)
                avg_latency = sum(latencies) / len(latencies)
                p95_idx = min(len(latencies) - 1, int(0.95 * (len(latencies) - 1)))
                p95_latency = latencies[p95_idx]
            else:
                error_rate = 0.0
                avg_latency = 0.0
                p95_latency = 0.0

            routes_summary: dict[str, dict[str, Any]] = {}
            for route, data in self._by_route.items():
                lats = list(data["latencies"])
                routes_summary[route] = {
                    "requests": data["requests"],
                    "errors": data["errors"],
                    "avg_latency_ms": round(sum(lats) / len(lats), 2) if lats else 0.0,
                }

            return {
                "total_requests": self.total_requests,
                "error_requests": self.error_requests,
                "error_rate": round(error_rate, 4),
                "avg_latency_ms": round(avg_latency, 2),
                "p95_latency_ms": round(p95_latency, 2),
                "uptime_seconds": round(time.monotonic() - self.started_at, 2),
                "routes": routes_summary,
            }


async def call_downstream(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    timeout: float = 2.0,
    **kwargs: Any,
) -> httpx.Response:
    """Execute an async HTTP call while propagating X-Trace-Id."""
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("X-Trace-Id", get_trace_id())
    return await client.request(method, url, headers=headers, timeout=timeout, **kwargs)


def create_service_app(
    service_name: str,
    active_faults_fn: Callable[[], list[str]],
    config_version_fn: Callable[[], str] | None = None,
    is_unhealthy_fn: Callable[[], bool] | None = None,
    on_startup: Callable[[FastAPI], Awaitable[None]] | None = None,
    on_shutdown: Callable[[FastAPI], Awaitable[None]] | None = None,
) -> tuple[FastAPI, ServiceLogger, ServiceMetrics]:
    """Build a FastAPI app with trace propagation, JSONL logging, /health, and /metrics."""
    logger = ServiceLogger(service_name)
    metrics = ServiceMetrics()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        limits = httpx.Limits(max_connections=100, max_keepalive_connections=30)
        app_instance.state.http_client = httpx.AsyncClient(limits=limits)
        if on_startup is not None:
            await on_startup(app_instance)
        try:
            yield
        finally:
            if on_shutdown is not None:
                await on_shutdown(app_instance)
            await app_instance.state.http_client.aclose()

    app = FastAPI(title=f"CrashLens Sandbox - {service_name}", lifespan=lifespan)
    app.state.logger = logger
    app.state.metrics = metrics

    @app.middleware("http")
    async def trace_and_metrics_middleware(request: Request, call_next):
        incoming_trace = request.headers.get("X-Trace-Id") or new_trace_id()
        token = trace_id_ctx.set(incoming_trace)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Trace-Id"] = incoming_trace
            return response
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            path = request.url.path
            if path not in EXCLUDED_METRIC_PATHS and not path.startswith("/admin"):
                metrics.record(path, status_code, elapsed_ms)
            trace_id_ctx.reset(token)

    @app.get("/health")
    async def health():
        active_faults = active_faults_fn()
        unhealthy = is_unhealthy_fn() if is_unhealthy_fn is not None else False
        snap = metrics.snapshot()
        if unhealthy:
            status_label = "unhealthy"
            http_status = 503
        elif active_faults or snap["error_rate"] >= 0.5:
            status_label = "degraded"
            http_status = 200
        else:
            status_label = "healthy"
            http_status = 200

        payload = {
            "service": service_name,
            "status": status_label,
            "active_faults": active_faults,
            "config_version": config_version_fn() if config_version_fn else "v1",
            "error_rate": snap["error_rate"],
            "avg_latency_ms": snap["avg_latency_ms"],
        }
        return JSONResponse(status_code=http_status, content=payload)

    @app.get("/metrics")
    async def get_metrics():
        snap = metrics.snapshot()
        return {
            "service": service_name,
            "active_faults": active_faults_fn(),
            "config_version": config_version_fn() if config_version_fn else "v1",
            **snap,
        }

    return app, logger, metrics
