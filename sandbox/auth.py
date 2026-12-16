"""Auth service (:5002) - token verification with latency and expiry fault injection."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import uvicorn
from fastapi import Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.common import SERVICE_PORTS, create_service_app, get_trace_id

_fault_state: dict[str, Any] = {
    "delay_ms": 0,
    "token_expiry": False,
}
_fault_clear_event: asyncio.Event | None = None


def _get_clear_event() -> asyncio.Event:
    global _fault_clear_event
    if _fault_clear_event is None:
        _fault_clear_event = asyncio.Event()
    return _fault_clear_event


def _active_faults() -> list[str]:
    faults: list[str] = []
    if _fault_state["delay_ms"] > 0:
        faults.append(f"latency:{_fault_state['delay_ms']}ms")
    if _fault_state["token_expiry"]:
        faults.append("token_expiry")
    return faults


app, logger, metrics = create_service_app(
    service_name="auth",
    active_faults_fn=_active_faults,
)


class VerifyRequest(BaseModel):
    token: str = "tok_demo_valid"


class LatencyFaultRequest(BaseModel):
    delay_ms: int = 3500


@app.post("/verify")
async def verify(request: Request, payload: VerifyRequest | None = Body(default=None)):
    start = time.perf_counter()
    trace_id = get_trace_id()
    token = payload.token if payload else request.headers.get("Authorization", "Bearer tok_demo_valid").replace("Bearer ", "")

    if _fault_state["token_expiry"]:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.log(
            "ERROR",
            "Auth 401 Unauthorized: token verification rejected (token expired)",
            route="/verify",
            status=401,
            latency_ms=elapsed_ms,
        )
        return JSONResponse(
            status_code=401,
            content={"valid": False, "error": "401 Unauthorized: token expired", "trace_id": trace_id},
        )

    delay_ms = int(_fault_state["delay_ms"])
    aborted_by_clear = False
    if delay_ms > 0:
        clear_ev = _get_clear_event()
        try:
            if delay_ms > 500:
                try:
                    await asyncio.wait_for(clear_ev.wait(), timeout=0.5)
                    aborted_by_clear = True
                except asyncio.TimeoutError:
                    mid_ms = (time.perf_counter() - start) * 1000.0
                    logger.log(
                        "WARN",
                        f"Auth latency breach warning: token verification slow (>{mid_ms:.0f}ms > 500ms SLA)",
                        route="/verify",
                        status=200,
                        latency_ms=mid_ms,
                    )
                    remaining = max(0.0, (delay_ms - 500) / 1000.0)
                    if remaining > 0:
                        try:
                            await asyncio.wait_for(clear_ev.wait(), timeout=remaining)
                            aborted_by_clear = True
                        except asyncio.TimeoutError:
                            pass
            else:
                try:
                    await asyncio.wait_for(clear_ev.wait(), timeout=delay_ms / 1000.0)
                    aborted_by_clear = True
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            logger.log(
                "WARN",
                f"Auth latency breach: token verification slow and cancelled by caller after {elapsed_ms:.1f}ms",
                route="/verify",
                status=499,
                latency_ms=elapsed_ms,
            )
            raise

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    if not aborted_by_clear and (elapsed_ms > 500.0 or delay_ms > 500):
        logger.log(
            "ERROR",
            f"Auth latency breach: token verification slow ({elapsed_ms:.1f}ms > 500ms SLA)",
            route="/verify",
            status=200,
            latency_ms=elapsed_ms,
        )

    if not token or token == "invalid":
        logger.log(
            "ERROR",
            "Auth 401 Unauthorized: invalid token supplied",
            route="/verify",
            status=401,
            latency_ms=elapsed_ms,
        )
        return JSONResponse(status_code=401, content={"valid": False, "error": "invalid_token", "trace_id": trace_id})

    logger.log("INFO", "Token verified successfully", route="/verify", status=200, latency_ms=elapsed_ms)
    return {"valid": True, "user_id": "usr_demo_001", "latency_ms": round(elapsed_ms, 2), "trace_id": trace_id}


@app.post("/admin/fault/latency")
async def inject_latency(payload: LatencyFaultRequest | None = Body(default=None)):
    req = payload or LatencyFaultRequest()
    _get_clear_event().clear()
    _fault_state["delay_ms"] = max(0, int(req.delay_ms))
    logger.log(
        "WARN",
        f"Auth latency breach fault injected: delay_ms={_fault_state['delay_ms']} (token verification slow)",
        route="/admin/fault/latency",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "fault_active", "fault": "latency", "delay_ms": _fault_state["delay_ms"]}


@app.post("/admin/fault/token_expiry")
async def inject_token_expiry():
    _fault_state["token_expiry"] = True
    logger.log(
        "WARN",
        "Auth token_expiry fault injected: all /verify requests will return 401 Unauthorized",
        route="/admin/fault/token_expiry",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "fault_active", "fault": "token_expiry"}


@app.post("/admin/fault/clear")
async def clear_faults():
    _fault_state["delay_ms"] = 0
    _fault_state["token_expiry"] = False
    _get_clear_event().set()
    logger.log(
        "INFO",
        "Auth faults cleared: latency and token_expiry restored to healthy defaults",
        route="/admin/fault/clear",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "healthy", "active_faults": []}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORTS["auth"], log_level="warning")
