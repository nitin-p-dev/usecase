"""Payment service (:5005) - config-driven charging with v1/v2 config fault & rollback."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Body
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.common import SERVICE_PORTS, create_service_app, get_trace_id

CONFIG_PATH = Path(__file__).resolve().parent / "payment_config.json"

V1_CONFIG: dict[str, Any] = {
    "version": "v1",
    "PAYMENT_TIMEOUT_MS": 2000,
    "gateway_mode": "live",
}

V2_BAD_CONFIG: dict[str, Any] = {
    "version": "v2",
    "PAYMENT_TIMEOUT_MS": 0,
    "gateway_mode": "live",
}

_cfg_lock = threading.Lock()


def _write_config(cfg: dict[str, Any]) -> None:
    with _cfg_lock:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


def _load_config() -> dict[str, Any]:
    with _cfg_lock:
        if not CONFIG_PATH.exists():
            CONFIG_PATH.write_text(json.dumps(V1_CONFIG, indent=2) + "\n", encoding="utf-8")
            return dict(V1_CONFIG)
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _active_faults() -> list[str]:
    cfg = _load_config()
    if int(cfg.get("PAYMENT_TIMEOUT_MS", 0)) <= 0:
        return ["bad_config"]
    return []


app, logger, metrics = create_service_app(
    service_name="payment",
    active_faults_fn=_active_faults,
    config_version_fn=lambda: str(_load_config().get("version", "v1")),
)


class ChargeRequest(BaseModel):
    amount: float = 499.99
    user_id: str = "usr_demo_001"
    item_id: str = "sku-ps5-01"


@app.post("/charge")
async def charge(payload: ChargeRequest | None = Body(default=None)):
    start = time.perf_counter()
    trace_id = get_trace_id()
    req = payload or ChargeRequest()
    cfg = _load_config()
    timeout_ms = int(cfg.get("PAYMENT_TIMEOUT_MS", 0))
    version = str(cfg.get("version", "unknown"))

    if timeout_ms <= 0:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        msg = f"Payment gateway error: invalid PAYMENT_TIMEOUT_MS={timeout_ms} in config {version}"
        logger.log("ERROR", msg, route="/charge", status=500, latency_ms=elapsed_ms)
        return JSONResponse(
            status_code=500,
            content={"error": "invalid_payment_config", "detail": msg, "config": cfg, "trace_id": trace_id},
        )

    txn_id = f"txn-{uuid.uuid4().hex[:8]}"
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    logger.log(
        "INFO",
        f"Payment {txn_id} charged amount={req.amount} (config {version})",
        route="/charge",
        status=200,
        latency_ms=elapsed_ms,
    )
    return {
        "transaction_id": txn_id,
        "status": "charged",
        "amount": req.amount,
        "config_version": version,
        "trace_id": trace_id,
    }


@app.post("/admin/fault/bad_config")
async def inject_bad_config():
    before = _load_config()
    _write_config(V2_BAD_CONFIG)
    logger.log(
        "WARN",
        "Config rollout event: applied payment config v2 (PAYMENT_TIMEOUT_MS=0)",
        route="/admin/fault/bad_config",
        status=200,
        latency_ms=0.5,
    )
    return {"status": "fault_active", "fault": "bad_config", "before": before, "after": V2_BAD_CONFIG}


def _rollback_impl(route: str) -> dict[str, Any]:
    before = _load_config()
    _write_config(V1_CONFIG)
    diff = {
        key: {"from": before.get(key), "to": V1_CONFIG[key]}
        for key in V1_CONFIG
        if before.get(key) != V1_CONFIG[key]
    }
    logger.log(
        "INFO",
        "Payment config rolled back to v1 (PAYMENT_TIMEOUT_MS=2000)",
        route=route,
        status=200,
        latency_ms=0.5,
    )
    return {
        "status": "healthy",
        "action": "rollback_config",
        "before": before,
        "after": V1_CONFIG,
        "diff": diff,
    }


@app.post("/admin/config/rollback")
async def rollback_config():
    return _rollback_impl("/admin/config/rollback")


@app.post("/admin/fault/clear")
async def clear_faults():
    return _rollback_impl("/admin/fault/clear")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORTS["payment"], log_level="warning")
