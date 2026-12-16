"""Order service (:5003) - orchestrates inventory reservation and payment charging."""

from __future__ import annotations

import time
import uuid

import httpx
import uvicorn
from fastapi import Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.common import SERVICE_PORTS, SERVICE_URLS, call_downstream, create_service_app, get_trace_id

_fault_state = {"killed": False}

app, logger, metrics = create_service_app(
    service_name="order",
    active_faults_fn=lambda: ["kill"] if _fault_state["killed"] else [],
    is_unhealthy_fn=lambda: _fault_state["killed"],
)


class CreateOrderRequest(BaseModel):
    item_id: str = "sku-ps5-01"
    qty: int = 1
    amount: float = 499.99
    user_id: str = "usr_demo_001"


async def _call_dependency(
    client: httpx.AsyncClient,
    dep_name: str,
    url: str,
    payload: dict,
) -> tuple[bool, int, dict, str]:
    t0 = time.perf_counter()
    try:
        resp = await call_downstream(client, "POST", url, timeout=2.0, json=payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 200:
            return True, 200, resp.json(), ""

        try:
            err_json = resp.json()
            detail = err_json.get("detail") or err_json.get("error") or resp.text
        except Exception:
            detail = resp.text or f"HTTP {resp.status_code}"

        logger.log(
            "ERROR",
            f"Downstream {dep_name} error on POST /create: HTTP {resp.status_code} - {detail}",
            route="/create",
            status=resp.status_code,
            latency_ms=elapsed_ms,
        )
        return False, resp.status_code, {}, detail
    except httpx.TimeoutException as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        detail = f"Timeout calling {dep_name}: {exc}"
        logger.log(
            "ERROR",
            f"Downstream {dep_name} timeout on POST /create (>2.0s): {exc}",
            route="/create",
            status=504,
            latency_ms=elapsed_ms,
        )
        return False, 504, {}, detail
    except httpx.RequestError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        detail = f"Connection error calling {dep_name}: {exc}"
        logger.log(
            "ERROR",
            f"Downstream {dep_name} connection failure on POST /create: {exc}",
            route="/create",
            status=502,
            latency_ms=elapsed_ms,
        )
        return False, 502, {}, detail


@app.post("/create")
async def create_order(request: Request, payload: CreateOrderRequest | None = Body(default=None)):
    start = time.perf_counter()
    trace_id = get_trace_id()
    req = payload or CreateOrderRequest()

    if _fault_state["killed"]:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.log(
            "ERROR",
            "Order service unhealthy (503): service disabled via kill fault",
            route="/create",
            status=503,
            latency_ms=elapsed_ms,
        )
        return JSONResponse(
            status_code=503,
            content={"error": "order_service_unhealthy", "detail": "Order service unhealthy (503)", "trace_id": trace_id},
        )

    client: httpx.AsyncClient = request.app.state.http_client

    # 1. Reserve inventory
    inv_ok, inv_status, inv_data, inv_err = await _call_dependency(
        client,
        "inventory-service",
        f"{SERVICE_URLS['inventory']}/reserve",
        {"item_id": req.item_id, "qty": req.qty},
    )
    if not inv_ok:
        total_ms = (time.perf_counter() - start) * 1000.0
        out_status = 503 if inv_status == 503 else 502
        return JSONResponse(
            status_code=out_status,
            content={"error": "inventory_reservation_failed", "detail": inv_err, "trace_id": trace_id},
        )

    # 2. Charge payment
    pay_ok, pay_status, pay_data, pay_err = await _call_dependency(
        client,
        "payment-service",
        f"{SERVICE_URLS['payment']}/charge",
        {"amount": req.amount, "user_id": req.user_id, "item_id": req.item_id},
    )
    if not pay_ok:
        total_ms = (time.perf_counter() - start) * 1000.0
        out_status = 502 if pay_status >= 500 else pay_status
        return JSONResponse(
            status_code=out_status,
            content={"error": "payment_charge_failed", "detail": pay_err, "trace_id": trace_id},
        )

    order_id = f"ord-{uuid.uuid4().hex[:8]}"
    total_ms = (time.perf_counter() - start) * 1000.0
    logger.log(
        "INFO",
        f"Order {order_id} confirmed for item={req.item_id} qty={req.qty}",
        route="/create",
        status=200,
        latency_ms=total_ms,
    )
    return {
        "order_id": order_id,
        "status": "confirmed",
        "trace_id": trace_id,
        "inventory": inv_data,
        "payment": pay_data,
    }


@app.post("/admin/fault/kill")
async def fault_kill():
    _fault_state["killed"] = True
    logger.log(
        "CRITICAL",
        "Order service unhealthy (503): kill fault activated",
        route="/admin/fault/kill",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "fault_active", "fault": "kill", "http_health_status": 503}


@app.post("/admin/fault/clear")
async def fault_clear():
    _fault_state["killed"] = False
    logger.log(
        "INFO",
        "Order service recovered: kill fault cleared",
        route="/admin/fault/clear",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "healthy", "active_faults": []}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORTS["order"], log_level="warning")
