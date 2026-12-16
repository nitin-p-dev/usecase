"""Inventory service (:5004) - SQLite-backed service guarded by asyncio.Semaphore(5) pool."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any

import uvicorn
from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.common import LOGS_DIR, SERVICE_PORTS, create_service_app, get_trace_id, utc_now_iso_ms

DB_PATH = LOGS_DIR / "inventory.db"
POOL_SIZE = 5

_pool_semaphore = asyncio.Semaphore(POOL_SIZE)
_pool_admin_lock = asyncio.Lock()
_pool_state: dict[str, Any] = {
    "held_permits": 0,
    "exhausted": False,
}


def _init_db() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=5.0, check_same_thread=False) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                item_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                stock INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        now = utc_now_iso_ms()
        seed_items = [
            ("sku-ps5-01", "PlayStation 5 Console", 1000000, now),
            ("sku-controller-01", "DualSense Wireless Controller", 1000000, now),
            ("sku-headset-01", "Pulse 3D Wireless Headset", 1000000, now),
        ]
        for row in seed_items:
            conn.execute(
                """
                INSERT OR IGNORE INTO inventory (item_id, name, stock, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                row,
            )
        conn.commit()


def _reserve_in_db(item_id: str, qty: int) -> dict[str, Any]:
    with sqlite3.connect(DB_PATH, timeout=5.0, check_same_thread=False) as conn:
        cur = conn.execute("SELECT name, stock FROM inventory WHERE item_id = ?", (item_id,))
        row = cur.fetchone()
        now = utc_now_iso_ms()
        if row is None:
            conn.execute(
                "INSERT INTO inventory (item_id, name, stock, updated_at) VALUES (?, ?, ?, ?)",
                (item_id, item_id, 1000000, now),
            )
            stock = 1000000
        else:
            stock = int(row[1])
            if stock < qty + 100:
                stock = 1000000
                conn.execute(
                    "UPDATE inventory SET stock = ?, updated_at = ? WHERE item_id = ?",
                    (stock, now, item_id),
                )

        new_stock = stock - qty
        conn.execute(
            "UPDATE inventory SET stock = ?, updated_at = ? WHERE item_id = ?",
            (new_stock, now, item_id),
        )
        conn.commit()
        return {"item_id": item_id, "reserved_qty": qty, "remaining_stock": new_stock}


def _verify_db() -> dict[str, Any]:
    with sqlite3.connect(DB_PATH, timeout=5.0, check_same_thread=False) as conn:
        row = conn.execute("SELECT COUNT(*), COALESCE(SUM(stock), 0) FROM inventory").fetchone()
        return {"item_count": int(row[0]), "total_stock": int(row[1])}


async def _startup(_app: FastAPI) -> None:
    await asyncio.to_thread(_init_db)


app, logger, metrics = create_service_app(
    service_name="inventory",
    active_faults_fn=lambda: ["pool_exhaust"] if _pool_state["exhausted"] else [],
    on_startup=_startup,
)


class ReserveRequest(BaseModel):
    item_id: str = "sku-ps5-01"
    qty: int = 1


@app.post("/reserve")
async def reserve(payload: ReserveRequest | None = Body(default=None)):
    start = time.perf_counter()
    trace_id = get_trace_id()
    req = payload or ReserveRequest()
    acquired = False

    try:
        await asyncio.wait_for(_pool_semaphore.acquire(), timeout=0.5)
        acquired = True
    except asyncio.TimeoutError:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.log_rate_limited(
            key="pool_exhaust",
            min_interval_sec=2.0,
            level="CRITICAL",
            msg="Inventory DB semaphore timeout: connection pool exhausted (0/5 available)",
            route="/reserve",
            status=503,
            latency_ms=elapsed_ms,
        )
        return JSONResponse(
            status_code=503,
            content={
                "error": "pool_exhausted",
                "detail": "Inventory DB semaphore timeout: pool exhausted (0/5 available)",
                "trace_id": trace_id,
            },
        )

    try:
        result = await asyncio.to_thread(_reserve_in_db, req.item_id, max(1, int(req.qty)))
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.log(
            "INFO",
            f"Reserved qty={req.qty} of {req.item_id} (remaining={result['remaining_stock']})",
            route="/reserve",
            status=200,
            latency_ms=elapsed_ms,
        )
        return {"status": "reserved", "trace_id": trace_id, **result}
    finally:
        if acquired:
            _pool_semaphore.release()


@app.post("/admin/fault/pool_exhaust")
async def fault_pool_exhaust():
    start = time.perf_counter()
    async with _pool_admin_lock:
        was_active = _pool_state["exhausted"]
        while _pool_state["held_permits"] < POOL_SIZE:
            await asyncio.wait_for(_pool_semaphore.acquire(), timeout=1.5)
            _pool_state["held_permits"] += 1
        _pool_state["exhausted"] = True

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    logger.log_rate_limited(
        key="pool_exhaust",
        min_interval_sec=2.0,
        level="CRITICAL",
        msg="Inventory DB connection pool exhausted (0/5 available)",
        route="/admin/fault/pool_exhaust",
        status=200,
        latency_ms=elapsed_ms,
        force=not was_active,
    )
    return {
        "status": "fault_active",
        "fault": "pool_exhaust",
        "held_permits": _pool_state["held_permits"],
        "available_permits": POOL_SIZE - _pool_state["held_permits"],
    }


async def _restore_pool_impl(route: str) -> dict[str, Any]:
    start = time.perf_counter()
    async with _pool_admin_lock:
        while _pool_state["held_permits"] > 0:
            _pool_semaphore.release()
            _pool_state["held_permits"] -= 1
        _pool_state["exhausted"] = False
        logger.reset_rate_limit("pool_exhaust")

    db_check = await asyncio.to_thread(_verify_db)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    logger.log(
        "INFO",
        f"Inventory DB pool restored (5/5 available); SQLite verification passed (items={db_check['item_count']})",
        route=route,
        status=200,
        latency_ms=elapsed_ms,
    )
    return {
        "status": "healthy",
        "action": "restore_pool",
        "available_permits": POOL_SIZE,
        "db_verified": True,
        **db_check,
    }


@app.post("/admin/fault/restore_pool")
async def restore_pool():
    return await _restore_pool_impl("/admin/fault/restore_pool")


@app.post("/admin/fault/clear")
async def clear_faults():
    return await _restore_pool_impl("/admin/fault/clear")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORTS["inventory"], log_level="warning")
