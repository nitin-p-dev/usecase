"""Gateway service (:5001) - entry point for /checkout, /account, and /catalog."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import uvicorn
from fastapi import Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.common import SERVICE_PORTS, SERVICE_URLS, call_downstream, create_service_app, get_trace_id

CATALOG_ITEMS = [
    {"item_id": "sku-ps5-01", "name": "PlayStation 5 Console", "price": 499.99, "in_stock": True},
    {"item_id": "sku-controller-01", "name": "DualSense Wireless Controller", "price": 69.99, "in_stock": True},
    {"item_id": "sku-headset-01", "name": "Pulse 3D Wireless Headset", "price": 99.99, "in_stock": True},
]

_active_faults: list[str] = []

app, logger, metrics = create_service_app(
    service_name="gateway",
    active_faults_fn=lambda: list(_active_faults),
)


class CheckoutRequest(BaseModel):
    item_id: str = "sku-ps5-01"
    qty: int = 1
    amount: float = 499.99
    token: str = "tok_demo_valid"


async def _verify_auth(client: httpx.AsyncClient, token: str, route: str) -> tuple[bool, int, dict[str, Any], str]:
    """Verify request token with Auth service, retrying once on transient/timeout failure."""
    auth_url = f"{SERVICE_URLS['auth']}/verify"
    max_attempts = 2
    last_status = 502
    last_detail = "Auth verification failed"

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        try:
            resp = await call_downstream(
                client,
                "POST",
                auth_url,
                timeout=1.5,
                json={"token": token},
                headers={"Authorization": f"Bearer {token}"},
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 200:
                return True, 200, resp.json(), ""

            last_status = resp.status_code
            try:
                body = resp.json()
                last_detail = body.get("detail") or body.get("error") or resp.text
            except Exception:
                last_detail = resp.text or f"HTTP {resp.status_code}"

            if resp.status_code == 401:
                logger.log(
                    "ERROR",
                    f"Auth rejected request on {route}: 401 Unauthorized ({last_detail})",
                    route=route,
                    status=401,
                    latency_ms=elapsed_ms,
                )
                return False, 401, {}, last_detail

            logger.log(
                "ERROR",
                f"Downstream auth-service /verify failed (attempt {attempt}/{max_attempts}): HTTP {resp.status_code} - {last_detail}",
                route=route,
                status=resp.status_code,
                latency_ms=elapsed_ms,
            )
        except httpx.TimeoutException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            last_status = 504
            last_detail = f"Timeout calling auth-service /verify: {exc}"
            logger.log(
                "ERROR",
                f"Timeout calling auth-service /verify (attempt {attempt}/{max_attempts}): {exc}",
                route=route,
                status=504,
                latency_ms=elapsed_ms,
            )
        except httpx.RequestError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            last_status = 502
            last_detail = f"Connection error calling auth-service /verify: {exc}"
            logger.log(
                "ERROR",
                f"Connection error calling auth-service /verify (attempt {attempt}/{max_attempts}): {exc}",
                route=route,
                status=502,
                latency_ms=elapsed_ms,
            )

        if attempt < max_attempts:
            await asyncio.sleep(0.02)

    return False, 502 if last_status >= 500 else last_status, {}, last_detail


@app.post("/checkout")
async def checkout(request: Request, payload: CheckoutRequest | None = Body(default=None)):
    req = payload or CheckoutRequest()
    trace_id = get_trace_id()
    client: httpx.AsyncClient = request.app.state.http_client
    start = time.perf_counter()

    # 1. Authenticate caller via Auth service
    ok, auth_status, auth_data, auth_err = await _verify_auth(client, req.token, "/checkout")
    if not ok:
        total_ms = (time.perf_counter() - start) * 1000.0
        out_status = 401 if auth_status == 401 else 502
        logger.log(
            "ERROR",
            f"Checkout auth barrier failed on POST /checkout (trace_id={trace_id}): {auth_err}",
            route="/checkout",
            status=out_status,
            latency_ms=total_ms,
        )
        logger.log(
            "ERROR",
            f"Aborted order pipeline on POST /checkout due to auth-service failure ({auth_status})",
            route="/checkout",
            status=out_status,
            latency_ms=total_ms,
        )
        logger.log(
            "ERROR",
            f"Gateway returning HTTP {out_status} on POST /checkout: {auth_err}",
            route="/checkout",
            status=out_status,
            latency_ms=total_ms,
        )
        return JSONResponse(
            status_code=out_status,
            content={"error": "checkout_auth_failed", "detail": auth_err, "trace_id": trace_id},
        )

    # 2. Place order via Order service with aggressive retry logging on cascade
    order_url = f"{SERVICE_URLS['order']}/create"
    order_payload = {
        "item_id": req.item_id,
        "qty": req.qty,
        "amount": req.amount,
        "user_id": auth_data.get("user_id", "usr_demo_001"),
    }

    max_attempts = 2
    last_upstream_status = 502
    last_err = "Unknown downstream order error"

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        try:
            resp = await call_downstream(client, "POST", order_url, timeout=2.5, json=order_payload)
            attempt_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 200:
                total_ms = (time.perf_counter() - start) * 1000.0
                order_data = resp.json()
                logger.log(
                    "INFO",
                    f"Checkout succeeded for item={req.item_id} order_id={order_data.get('order_id')}",
                    route="/checkout",
                    status=200,
                    latency_ms=total_ms,
                )
                return {
                    "status": "completed",
                    "trace_id": trace_id,
                    "user_id": auth_data.get("user_id"),
                    "order": order_data,
                }

            last_upstream_status = resp.status_code
            try:
                err_body = resp.json()
                last_err = err_body.get("detail") or err_body.get("error") or resp.text
            except Exception:
                last_err = resp.text or f"HTTP {resp.status_code}"

            logger.log(
                "ERROR",
                f"Downstream order-service /create failed (attempt {attempt}/{max_attempts}): HTTP {resp.status_code} - {last_err}",
                route="/checkout",
                status=resp.status_code,
                latency_ms=attempt_ms,
            )
        except httpx.TimeoutException as exc:
            attempt_ms = (time.perf_counter() - t0) * 1000.0
            last_upstream_status = 504
            last_err = f"Timeout calling order-service /create: {exc}"
            logger.log(
                "ERROR",
                f"Timeout calling order-service /create (attempt {attempt}/{max_attempts}): {exc}",
                route="/checkout",
                status=504,
                latency_ms=attempt_ms,
            )
        except httpx.RequestError as exc:
            attempt_ms = (time.perf_counter() - t0) * 1000.0
            last_upstream_status = 502
            last_err = f"Connection error calling order-service /create: {exc}"
            logger.log(
                "ERROR",
                f"Connection error calling order-service /create (attempt {attempt}/{max_attempts}): {exc}",
                route="/checkout",
                status=502,
                latency_ms=attempt_ms,
            )

        if attempt < max_attempts:
            logger.log(
                "ERROR",
                f"Retrying order-service /create after upstream failure (trace_id={trace_id})",
                route="/checkout",
                status=last_upstream_status,
                latency_ms=(time.perf_counter() - start) * 1000.0,
            )
            await asyncio.sleep(0.02)

    total_ms = (time.perf_counter() - start) * 1000.0
    logger.log(
        "ERROR",
        f"Checkout cascade alert: order-service downstream error rate spike (last_status={last_upstream_status})",
        route="/checkout",
        status=502,
        latency_ms=total_ms,
    )
    logger.log(
        "ERROR",
        f"Gateway 502 Bad Gateway on POST /checkout after {max_attempts} attempts: {last_err}",
        route="/checkout",
        status=502,
        latency_ms=total_ms,
    )
    return JSONResponse(
        status_code=502,
        content={"error": "bad_gateway", "detail": last_err, "trace_id": trace_id},
    )


@app.get("/account")
async def account(request: Request):
    trace_id = get_trace_id()
    client: httpx.AsyncClient = request.app.state.http_client
    start = time.perf_counter()
    token = request.headers.get("Authorization", "Bearer tok_demo_valid").replace("Bearer ", "")

    ok, auth_status, auth_data, auth_err = await _verify_auth(client, token, "/account")
    total_ms = (time.perf_counter() - start) * 1000.0
    if not ok:
        out_status = 401 if auth_status == 401 else 502
        logger.log(
            "ERROR",
            f"Gateway GET /account failed due to auth-service ({out_status}): {auth_err}",
            route="/account",
            status=out_status,
            latency_ms=total_ms,
        )
        return JSONResponse(
            status_code=out_status,
            content={"error": "account_auth_failed", "detail": auth_err, "trace_id": trace_id},
        )

    logger.log("INFO", "Account profile served", route="/account", status=200, latency_ms=total_ms)
    return {
        "user_id": auth_data.get("user_id", "usr_demo_001"),
        "tier": "pro",
        "status": "active",
        "trace_id": trace_id,
    }


@app.get("/catalog")
async def catalog():
    start = time.perf_counter()
    trace_id = get_trace_id()
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    logger.log("INFO", "Public catalog served without downstream calls", route="/catalog", status=200, latency_ms=elapsed_ms)
    return {"items": CATALOG_ITEMS, "count": len(CATALOG_ITEMS), "trace_id": trace_id}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORTS["gateway"], log_level="warning")
