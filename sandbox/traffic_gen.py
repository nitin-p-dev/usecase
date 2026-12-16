"""Async traffic generator hitting gateway /checkout (500ms), /account (1500ms), /catalog (2000ms)."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import time
from typing import Any

import httpx

DEFAULT_GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://127.0.0.1:5001")


async def _fire_request(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    method: str,
    url: str,
    stats: dict[str, int],
    json_body: dict[str, Any] | None = None,
) -> None:
    async with sem:
        try:
            if json_body is not None:
                resp = await client.request(method, url, json=json_body, timeout=6.0)
            else:
                resp = await client.request(method, url, timeout=6.0)
            if resp.status_code < 400:
                stats["ok"] += 1
            else:
                stats["err"] += 1
        except Exception:
            stats["err"] += 1


async def _route_loop(
    stop_event: asyncio.Event,
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    in_flight: set[asyncio.Task[Any]],
    method: str,
    url: str,
    interval_sec: float,
    stats: dict[str, int],
    json_body: dict[str, Any] | None = None,
) -> None:
    loop = asyncio.get_running_loop()
    next_tick = loop.time()
    while not stop_event.is_set():
        task = asyncio.create_task(_fire_request(client, sem, method, url, stats, json_body))
        in_flight.add(task)
        task.add_done_callback(in_flight.discard)

        next_tick += interval_sec
        delay = next_tick - loop.time()
        if delay < 0:
            next_tick = loop.time()
            delay = 0.0
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


async def run_traffic_generator(
    gateway_url: str = DEFAULT_GATEWAY_URL,
    duration_sec: float | None = None,
    external_stop: asyncio.Event | None = None,
) -> dict[str, dict[str, int]]:
    stop_event = external_stop or asyncio.Event()
    loop = asyncio.get_running_loop()

    if external_stop is None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                # Windows ProactorEventLoop does not support add_signal_handler; handled via signal.signal below.
                pass

    stats: dict[str, dict[str, int]] = {
        "/checkout": {"ok": 0, "err": 0},
        "/account": {"ok": 0, "err": 0},
        "/catalog": {"ok": 0, "err": 0},
    }
    sem = asyncio.Semaphore(32)
    in_flight: set[asyncio.Task[Any]] = set()
    limits = httpx.Limits(max_connections=64, max_keepalive_connections=32)

    async with httpx.AsyncClient(limits=limits) as client:
        # Briefly wait for gateway /health to respond before blasting traffic
        deadline = time.monotonic() + 10.0
        while not stop_event.is_set() and time.monotonic() < deadline:
            try:
                r = await client.get(f"{gateway_url}/health", timeout=1.5)
                if r.status_code == 200:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)

        workers = [
            asyncio.create_task(
                _route_loop(
                    stop_event,
                    client,
                    sem,
                    in_flight,
                    "POST",
                    f"{gateway_url}/checkout",
                    0.5,
                    stats["/checkout"],
                    json_body={"item_id": "sku-ps5-01", "qty": 1, "amount": 499.99},
                )
            ),
            asyncio.create_task(
                _route_loop(
                    stop_event,
                    client,
                    sem,
                    in_flight,
                    "GET",
                    f"{gateway_url}/account",
                    1.5,
                    stats["/account"],
                )
            ),
            asyncio.create_task(
                _route_loop(
                    stop_event,
                    client,
                    sem,
                    in_flight,
                    "GET",
                    f"{gateway_url}/catalog",
                    2.0,
                    stats["/catalog"],
                )
            ),
        ]

        try:
            if duration_sec is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=duration_sec)
                except asyncio.TimeoutError:
                    stop_event.set()
            else:
                await stop_event.wait()
        finally:
            stop_event.set()
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            if in_flight:
                await asyncio.gather(*list(in_flight), return_exceptions=True)

    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="CrashLens Sandbox Traffic Generator")
    parser.add_argument("--gateway-url", default=DEFAULT_GATEWAY_URL, help="Base URL for gateway service")
    parser.add_argument("--duration", type=float, default=None, help="Optional run duration in seconds")
    args = parser.parse_args()

    stop_requested = False

    def _handle_signal(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        stats = asyncio.run(
            run_traffic_generator(gateway_url=args.gateway_url, duration_sec=args.duration)
        )
        print(f"[traffic_gen] stopped cleanly: {stats}", flush=True)
    except KeyboardInterrupt:
        if not stop_requested:
            print("[traffic_gen] interrupted; exiting cleanly.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
