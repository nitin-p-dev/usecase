"""Lightweight single-process launcher for Render/Railway (512MB RAM / 0.1 CPU).

Runs all 5 sandbox FastAPI apps (:5001-:5005), the FastAPI RCA backend (0.0.0.0:$PORT),
and the async traffic generator concurrently inside a single Python process and asyncio loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Generator

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.main import app as backend_app  # noqa: E402
from sandbox.auth import app as auth_app  # noqa: E402
from sandbox.common import LOGS_DIR, SERVICE_PORTS  # noqa: E402
from sandbox.gateway import app as gateway_app  # noqa: E402
from sandbox.inventory import app as inventory_app  # noqa: E402
from sandbox.order import app as order_app  # noqa: E402
from sandbox.payment import app as payment_app  # noqa: E402
from sandbox.traffic_gen import run_traffic_generator  # noqa: E402


class _ManagedServer(uvicorn.Server):
    """Uvicorn server that delegates OS signal handling to the unified run_cloud coordinator."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield

    def install_signal_handlers(self) -> None:
        return


def _build_server(name: str, app: Any, host: str, port: int) -> tuple[str, int, _ManagedServer]:
    config = uvicorn.Config(
        app=app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
    return name, port, _ManagedServer(config)


async def _serve_managed(name: str, host: str, port: int, srv: _ManagedServer) -> None:
    try:
        await srv.serve()
    except SystemExit as exc:
        raise RuntimeError(f"Server '{name}' failed to start on {host}:{port} (exit code {exc.code})") from exc


async def _wait_for_ready(
    servers: list[tuple[str, int, _ManagedServer]],
    tasks: dict[str, asyncio.Task[None]],
    backend_port: int,
    timeout_sec: float = 25.0,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        for name, task in tasks.items():
            if task.done():
                exc = task.exception()
                if exc is not None:
                    raise RuntimeError(f"Server '{name}' crashed during startup: {exc}") from exc
                raise RuntimeError(f"Server '{name}' exited unexpectedly during startup")

        if all(srv.started for _, _, srv in servers):
            break
        await asyncio.sleep(0.05)
    else:
        not_started = [name for name, _, srv in servers if not srv.started]
        raise TimeoutError(f"Timed out waiting for Uvicorn servers to start: {not_started}")

    # Verify HTTP /health and /api/health respond 200 OK
    targets = [(name, port, "/health") for name, port, _ in servers if name != "backend"] + [
        ("backend", backend_port, "/api/health")
    ]
    pending = {name: (port, path) for name, port, path in targets}
    async with httpx.AsyncClient(timeout=1.5) as client:
        while pending and time.monotonic() < deadline:
            for name in list(pending.keys()):
                port, path = pending[name]
                try:
                    resp = await client.get(f"http://127.0.0.1:{port}{path}")
                    if resp.status_code == 200:
                        print(f"[run_cloud] {name:10s} ready on :{port}{path} -> 200 OK", flush=True)
                        del pending[name]
                except Exception:
                    pass
            if pending:
                await asyncio.sleep(0.1)

    if pending:
        raise TimeoutError(f"Timed out waiting for HTTP 200 health on: {pending}")


async def _run_all() -> int:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    backend_port = int(os.environ.get("PORT", os.environ.get("BACKEND_PORT", "8000")))

    server_specs = [
        ("gateway", gateway_app, "127.0.0.1", SERVICE_PORTS["gateway"]),
        ("auth", auth_app, "127.0.0.1", SERVICE_PORTS["auth"]),
        ("order", order_app, "127.0.0.1", SERVICE_PORTS["order"]),
        ("inventory", inventory_app, "127.0.0.1", SERVICE_PORTS["inventory"]),
        ("payment", payment_app, "127.0.0.1", SERVICE_PORTS["payment"]),
        ("backend", backend_app, "0.0.0.0", backend_port),
    ]
    servers = [_build_server(name, app, host, port) for name, app, host, port in server_specs]

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _trigger_shutdown(sig_name: str = "SIGNAL") -> None:
        if not stop_event.is_set():
            print(f"[run_cloud] Received {sig_name}; shutting down all 6 servers + traffic_gen...", flush=True)
            stop_event.set()
            for _, _, srv in servers:
                srv.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _trigger_shutdown, sig.name)
        except NotImplementedError:
            # Windows fallback handled via signal.signal
            pass

    if os.name == "nt":
        def _win_sig(_signum: int, _frame: Any) -> None:
            loop.call_soon_threadsafe(_trigger_shutdown, f"SIG({_signum})")

        signal.signal(signal.SIGINT, _win_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _win_sig)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _win_sig)

    server_tasks: dict[str, asyncio.Task[None]] = {
        name: asyncio.create_task(_serve_managed(name, host, port, srv), name=f"uvicorn-{name}")
        for (name, _, host, port), (_, _, srv) in zip(server_specs, servers)
    }

    traffic_task: asyncio.Task[Any] | None = None
    try:
        print(f"[run_cloud] Starting 6 single-process FastAPI servers (backend 0.0.0.0:{backend_port})...", flush=True)
        await _wait_for_ready(servers, server_tasks, backend_port=backend_port, timeout_sec=25.0)

        traffic_task = asyncio.create_task(
            run_traffic_generator(
                gateway_url=f"http://127.0.0.1:{SERVICE_PORTS['gateway']}",
                external_stop=stop_event,
            ),
            name="traffic_gen",
        )
        print("[run_cloud] traffic_gen loop started. All CrashLens services active.", flush=True)

        # Wait until shutdown signal OR any task fails unexpectedly
        watch_tasks: set[asyncio.Task[Any]] = set(server_tasks.values())
        watch_tasks.add(traffic_task)
        stop_wait_task = asyncio.create_task(stop_event.wait(), name="stop-waiter")
        watch_tasks.add(stop_wait_task)

        done, _ = await asyncio.wait(watch_tasks, return_when=asyncio.FIRST_COMPLETED)
        for finished in done:
            if finished is stop_wait_task:
                continue
            exc = finished.exception()
            if exc is not None:
                raise RuntimeError(f"Task '{finished.get_name()}' crashed: {exc}") from exc
            if not stop_event.is_set():
                raise RuntimeError(f"Task '{finished.get_name()}' exited unexpectedly")

        if not stop_wait_task.done():
            stop_wait_task.cancel()
        return 0
    finally:
        stop_event.set()
        for _, _, srv in servers:
            srv.should_exit = True
        if traffic_task is not None and not traffic_task.done():
            try:
                await asyncio.wait_for(traffic_task, timeout=5.0)
            except asyncio.TimeoutError:
                traffic_task.cancel()
                await asyncio.gather(traffic_task, return_exceptions=True)

        pending_srv = [t for t in server_tasks.values() if not t.done()]
        if pending_srv:
            _, still_pending = await asyncio.wait(pending_srv, timeout=6.0)
            for t in still_pending:
                t.cancel()
            if still_pending:
                await asyncio.gather(*still_pending, return_exceptions=True)
        print("[run_cloud] Clean single-process shutdown complete.", flush=True)


def main() -> int:
    try:
        return asyncio.run(_run_all())
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("[run_cloud] FATAL ERROR during single-process execution:", flush=True)
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()
        return 1


if __name__ == "__main__":
    sys.exit(main())
