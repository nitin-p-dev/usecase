"""Hard Human-in-the-Loop safety gate and allowlisted remediation executor."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from backend.store import PROJECT_ROOT, SERVICE_PORTS, CrashLensStore, utc_now_iso_ms

APPROVAL_TOKEN = "NEXUS-APPROVE"
PLAN_TTL_SEC = 900.0
PAYMENT_CONFIG_PATH = PROJECT_ROOT / "sandbox" / "payment_config.json"

ALLOWED_ACTIONS: dict[str, dict[str, str]] = {
    "restore_pool": {
        "target_service": "inventory",
        "endpoint": f"http://127.0.0.1:{SERVICE_PORTS['inventory']}/admin/fault/restore_pool",
        "description": "Release held Inventory DB semaphore permits and verify SQLite connectivity",
    },
    "rollback_config": {
        "target_service": "payment",
        "endpoint": f"http://127.0.0.1:{SERVICE_PORTS['payment']}/admin/config/rollback",
        "description": "Roll back Payment configuration to known-good v1 (PAYMENT_TIMEOUT_MS=2000)",
    },
    "clear_auth_fault": {
        "target_service": "auth",
        "endpoint": f"http://127.0.0.1:{SERVICE_PORTS['auth']}/admin/fault/clear",
        "description": "Clear Auth latency/token-expiry faults and restore <20ms verification SLA",
    },
    "restart_order": {
        "target_service": "order",
        "endpoint": f"http://127.0.0.1:{SERVICE_PORTS['order']}/admin/fault/clear",
        "description": "Restore Order service out of 503 unhealthy state and verify /health 200 OK",
    },
}

DEFAULT_ACTION_BY_SERVICE: dict[str, str] = {
    "inventory": "restore_pool",
    "payment": "rollback_config",
    "auth": "clear_auth_fault",
    "order": "restart_order",
}


def _compute_plan_hash(
    plan_id: str,
    action_type: str,
    target_service: str,
    target_endpoint: str,
    current_state: dict[str, Any],
    proposed_state: dict[str, Any],
) -> str:
    canonical = json.dumps(
        {
            "plan_id": plan_id,
            "action_type": action_type,
            "target_service": target_service,
            "target_endpoint": target_endpoint,
            "current_state": current_state,
            "proposed_state": proposed_state,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _inspect_state_and_diff(
    action_type: str, target_service: str, rca_result: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, str, list[str]]:
    live_health = rca_result.get("blast_radius", {}).get("live_health_snapshot", {})
    svc_health = live_health.get(target_service, {})

    if action_type == "rollback_config":
        current_cfg: dict[str, Any] = {"version": "v2", "PAYMENT_TIMEOUT_MS": 0, "gateway_mode": "live"}
        if PAYMENT_CONFIG_PATH.exists():
            try:
                current_cfg = json.loads(PAYMENT_CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        proposed_cfg = {"version": "v1", "PAYMENT_TIMEOUT_MS": 2000, "gateway_mode": "live"}
        diff = {
            "version": {"from": current_cfg.get("version"), "to": "v1"},
            "PAYMENT_TIMEOUT_MS": {"from": current_cfg.get("PAYMENT_TIMEOUT_MS"), "to": 2000},
            "summary": f"PAYMENT_TIMEOUT_MS: {current_cfg.get('PAYMENT_TIMEOUT_MS')} -> 2000 ({current_cfg.get('version')} -> v1)",
        }
        return (
            current_cfg,
            proposed_cfg,
            diff,
            "Restores Payment /charge HTTP 200 OK and unblocks POST /checkout",
            "Re-apply v2 config via POST /admin/fault/bad_config if needed",
            [
                "No shell commands or OS-level restarts executed",
                "No database schema or historical transaction records modified",
                "Auth, Inventory, and Gateway configurations remain untouched",
            ],
        )

    if action_type == "restore_pool":
        current_state = {
            "service": "inventory",
            "status": svc_health.get("status", "degraded"),
            "active_faults": svc_health.get("active_faults", ["pool_exhaust"]),
            "available_permits": 0,
            "pool_size": 5,
        }
        proposed_state = {
            "service": "inventory",
            "status": "healthy",
            "active_faults": [],
            "available_permits": 5,
            "pool_size": 5,
        }
        diff = {
            "available_permits": {"from": 0, "to": 5},
            "active_faults": {"from": current_state["active_faults"], "to": []},
            "summary": "available_permits: 0 -> 5 (release leaked semaphore permits)",
        }
        return (
            current_state,
            proposed_state,
            diff,
            "Restores Inventory DB pool (5/5 permits) and unblocks Order/Gateway /checkout",
            "Pool permits can be re-acquired by workload normally",
            [
                "No SQLite tables dropped or rows deleted in logs/inventory.db",
                "No process kills or OS shell commands executed",
                "Payment and Auth services remain untouched",
            ],
        )

    if action_type == "clear_auth_fault":
        current_state = {
            "service": "auth",
            "status": svc_health.get("status", "degraded"),
            "active_faults": svc_health.get("active_faults", ["latency"]),
        }
        proposed_state = {"service": "auth", "status": "healthy", "active_faults": []}
        diff = {
            "active_faults": {"from": current_state["active_faults"], "to": []},
            "summary": "Clear injected Auth latency/token_expiry fault -> healthy <20ms SLA",
        }
        return (
            current_state,
            proposed_state,
            diff,
            "Restores Auth /verify <20ms SLA and unblocks both /checkout and /account",
            "Fault can be re-injected via /admin/fault/latency if reproducing",
            [
                "No signing keys rotated or user sessions invalidated",
                "No shell execution or service restarts performed",
                "Order, Inventory, and Payment remain untouched",
            ],
        )

    # restart_order
    current_state = {
        "service": "order",
        "status": svc_health.get("status", "unhealthy"),
        "http_health_status": svc_health.get("http_status", 503),
        "active_faults": svc_health.get("active_faults", ["kill"]),
    }
    proposed_state = {
        "service": "order",
        "status": "healthy",
        "http_health_status": 200,
        "active_faults": [],
    }
    diff = {
        "status": {"from": current_state["status"], "to": "healthy"},
        "http_health_status": {"from": current_state["http_health_status"], "to": 200},
        "summary": "Order service state: unhealthy (503) -> healthy (200)",
    }
    return (
        current_state,
        proposed_state,
        diff,
        "Restores Order /create and /health to 200 OK and unblocks POST /checkout",
        "Re-trigger /admin/fault/kill if maintenance mode is required",
        [
            "No in-flight database transactions altered",
            "No arbitrary shell commands executed",
            "Auth, Inventory, and Payment states remain untouched",
        ],
    )


async def create_remediation_plan(store: CrashLensStore, rca_result: dict[str, Any]) -> dict[str, Any] | None:
    """Create a pending, unapproved remediation plan from a diagnosed RCA result."""
    if rca_result.get("verdict") != "identified" or not rca_result.get("root_cause"):
        return None

    rc = rca_result["root_cause"]
    target_service = str(rc.get("service", ""))
    action_type = str(rc.get("action_type") or DEFAULT_ACTION_BY_SERVICE.get(target_service, ""))
    if action_type not in ALLOWED_ACTIONS:
        return None

    spec = ALLOWED_ACTIONS[action_type]
    target_service = spec["target_service"]
    target_endpoint = spec["endpoint"]
    plan_id = f"plan-{uuid.uuid4().hex[:8]}"

    current_state, proposed_state, diff, expected_impact, rollback_plan, will_not_happen = (
        await _inspect_state_and_diff(action_type, target_service, rca_result)
    )
    plan_hash = _compute_plan_hash(
        plan_id=plan_id,
        action_type=action_type,
        target_service=target_service,
        target_endpoint=target_endpoint,
        current_state=current_state,
        proposed_state=proposed_state,
    )
    now_epoch = time.time()
    expires_epoch = now_epoch + PLAN_TTL_SEC
    expires_iso = datetime.fromtimestamp(expires_epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    plan = {
        "plan_id": plan_id,
        "incident_id": rca_result.get("incident_id"),
        "root_cause_service": target_service,
        "action_type": action_type,
        "description": spec["description"],
        "target_service": target_service,
        "target_endpoint": target_endpoint,
        "current_state": current_state,
        "proposed_state": proposed_state,
        "diff": diff,
        "expected_impact": expected_impact,
        "rollback_plan": rollback_plan,
        "what_will_not_happen": will_not_happen,
        "plan_hash": plan_hash,
        "created_at": utc_now_iso_ms(),
        "expires_at": expires_iso,
        "expires_at_epoch": expires_epoch,
        "preview_viewed": False,
        "status": "pending",
        "approved_by": None,
        "approved_at": None,
        "execution_result": None,
        "recovery_verification": None,
    }
    store.save_plan(plan)
    store.append_audit(
        "plan_created",
        {
            "plan_id": plan_id,
            "incident_id": plan["incident_id"],
            "action_type": action_type,
            "target_service": target_service,
            "plan_hash": plan_hash,
        },
    )
    return plan


def get_plan_preview(store: CrashLensStore, plan_id: str) -> dict[str, Any] | None:
    """Return dry-run preview of a remediation plan, mark preview_viewed=True, and audit."""
    plan = store.get_plan(plan_id)
    if plan is None:
        return None
    updated = store.update_plan(plan_id, preview_viewed=True) or plan
    store.append_audit(
        "preview_shown",
        {
            "plan_id": plan_id,
            "action_type": updated["action_type"],
            "target_service": updated["target_service"],
            "plan_hash": updated["plan_hash"],
        },
    )
    return {
        "plan_id": updated["plan_id"],
        "incident_id": updated["incident_id"],
        "target_service": updated["target_service"],
        "action_type": updated["action_type"],
        "description": updated["description"],
        "target_endpoint": updated["target_endpoint"],
        "current_state": updated["current_state"],
        "proposed_state": updated["proposed_state"],
        "diff": updated["diff"],
        "expected_impact": updated["expected_impact"],
        "rollback_plan": updated["rollback_plan"],
        "what_will_not_happen": updated["what_will_not_happen"],
        "plan_hash": updated["plan_hash"],
        "expires_at": updated["expires_at"],
        "preview_viewed": updated["preview_viewed"],
        "status": updated["status"],
    }


async def _execute_allowlisted_action(plan: dict[str, Any]) -> dict[str, Any]:
    """Private executor — ONLY callable by approve_and_execute_plan after all gates pass."""
    action_type = str(plan["action_type"])
    if action_type not in ALLOWED_ACTIONS:
        raise PermissionError(f"Action '{action_type}' is not in allowlist")
    endpoint = ALLOWED_ACTIONS[action_type]["endpoint"]

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(endpoint)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text}
        if resp.status_code >= 400:
            raise RuntimeError(f"Allowlisted endpoint {endpoint} returned HTTP {resp.status_code}: {body}")
        return {"endpoint": endpoint, "http_status": resp.status_code, "response": body}


async def _verify_dual_recovery(timeout_sec: float = 15.0) -> dict[str, Any]:
    """Poll all 5 /health endpoints AND POST gateway:5001/checkout until 3 consecutive 200 OK passes."""
    start = time.monotonic()
    deadline = start + timeout_sec
    consecutive_ok = 0
    attempts: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=3.0) as client:
        while time.monotonic() < deadline:
            health_statuses: dict[str, int] = {}
            for svc, port in SERVICE_PORTS.items():
                try:
                    hr = await client.get(f"http://127.0.0.1:{port}/health")
                    health_statuses[svc] = hr.status_code
                except Exception:
                    health_statuses[svc] = 0

            checkout_status = 0
            try:
                cr = await client.post(
                    f"http://127.0.0.1:{SERVICE_PORTS['gateway']}/checkout",
                    json={"item_id": "sku-ps5-01", "qty": 1, "amount": 499.99},
                )
                checkout_status = cr.status_code
            except Exception:
                checkout_status = 0

            all_health_ok = all(code == 200 for code in health_statuses.values())
            passed_round = all_health_ok and checkout_status == 200
            if passed_round:
                consecutive_ok += 1
            else:
                consecutive_ok = 0

            attempts.append(
                {
                    "attempt": len(attempts) + 1,
                    "health": health_statuses,
                    "checkout_status": checkout_status,
                    "passed": passed_round,
                    "consecutive_ok": consecutive_ok,
                }
            )
            if consecutive_ok >= 3:
                return {
                    "verified": True,
                    "consecutive_passes": consecutive_ok,
                    "recovery_time_sec": round(time.monotonic() - start, 3),
                    "attempts": attempts,
                }
            await asyncio.sleep(0.2)

    return {
        "verified": False,
        "consecutive_passes": consecutive_ok,
        "recovery_time_sec": round(time.monotonic() - start, 3),
        "attempts": attempts,
    }


async def approve_and_execute_plan(
    store: CrashLensStore,
    plan_id: str,
    approval_token: str,
    approved_by: str,
    plan_hash: str,
    preview_ack: bool,
) -> tuple[int, dict[str, Any]]:
    """Enforce hard HITL safety gate, execute allowlisted action, and run dual recovery verification."""
    plan = store.get_plan(plan_id)
    if plan is None:
        return 404, {"error": "plan_not_found", "detail": f"Remediation plan '{plan_id}' does not exist"}

    # 1. Authentication / explicit consent / preview-first gate -> HTTP 403
    if approval_token != APPROVAL_TOKEN:
        store.append_audit(
            "remediation_denied",
            {"plan_id": plan_id, "reason": "invalid_or_missing_approval_token"},
            actor=approved_by or "unknown",
            outcome="denied_403",
        )
        return 403, {
            "error": "forbidden",
            "detail": "Valid approval_token ('NEXUS-APPROVE') is required",
        }

    if not approved_by.strip():
        store.append_audit(
            "remediation_denied",
            {"plan_id": plan_id, "reason": "missing_approved_by"},
            actor="unknown",
            outcome="denied_403",
        )
        return 403, {"error": "forbidden", "detail": "approved_by operator name is required"}

    if not preview_ack:
        store.append_audit(
            "remediation_denied",
            {"plan_id": plan_id, "reason": "preview_ack_false"},
            actor=approved_by,
            outcome="denied_403",
        )
        return 403, {"error": "forbidden", "detail": "preview_ack must be true before execution"}

    if not plan.get("preview_viewed"):
        store.append_audit(
            "remediation_denied",
            {"plan_id": plan_id, "reason": "preview_not_viewed"},
            actor=approved_by,
            outcome="denied_403",
        )
        return 403, {
            "error": "forbidden",
            "detail": "Dry-run preview must be viewed (GET /api/remediation/{plan_id}/preview) before approval",
        }

    # 2. Drift, expiration, and replay gate -> HTTP 409
    if plan.get("status") != "pending":
        store.append_audit(
            "remediation_conflict",
            {"plan_id": plan_id, "reason": f"invalid_plan_status:{plan.get('status')}"},
            actor=approved_by,
            outcome="conflict_409",
        )
        return 409, {
            "error": "conflict",
            "detail": f"Remediation plan is '{plan.get('status')}' and cannot be re-executed",
        }

    if time.time() > float(plan.get("expires_at_epoch", 0.0)):
        store.update_plan(plan_id, status="expired")
        store.append_audit(
            "remediation_conflict",
            {"plan_id": plan_id, "reason": "plan_expired"},
            actor=approved_by,
            outcome="conflict_409",
        )
        return 409, {"error": "conflict", "detail": "Remediation plan expired; re-run RCA"}

    if plan_hash != plan.get("plan_hash"):
        store.append_audit(
            "remediation_conflict",
            {
                "plan_id": plan_id,
                "reason": "plan_hash_mismatch",
                "expected_hash": plan.get("plan_hash"),
                "provided_hash": plan_hash,
            },
            actor=approved_by,
            outcome="conflict_409",
        )
        return 409, {
            "error": "conflict",
            "detail": "plan_hash mismatch (drift detected between preview and approval)",
        }

    # 3. Execute allowlisted remediation
    approved_at = utc_now_iso_ms()
    store.update_plan(plan_id, status="approved", approved_by=approved_by, approved_at=approved_at)
    store.append_audit(
        "remediation_approved",
        {
            "plan_id": plan_id,
            "action_type": plan["action_type"],
            "target_service": plan["target_service"],
            "plan_hash": plan["plan_hash"],
        },
        actor=approved_by,
        outcome="approved",
    )

    try:
        exec_result = await _execute_allowlisted_action(plan)
    except Exception as exc:
        store.update_plan(plan_id, status="failed", execution_result={"error": str(exc)})
        store.append_audit(
            "remediation_failed",
            {"plan_id": plan_id, "error": str(exc)},
            actor=approved_by,
            outcome="failed",
        )
        return 500, {"error": "execution_failed", "detail": str(exc)}

    # 4. Dual Recovery Verification (5x /health + 3 consecutive /checkout 200 OK)
    recovery = await _verify_dual_recovery(timeout_sec=15.0)
    final_status = "executed" if recovery["verified"] else "failed"
    updated_plan = store.update_plan(
        plan_id,
        status=final_status,
        execution_result=exec_result,
        recovery_verification=recovery,
    )

    summary = {
        "plan_id": plan_id,
        "action_type": plan["action_type"],
        "target_service": plan["target_service"],
        "approved_by": approved_by,
        "approved_at": approved_at,
        "execution_result": exec_result,
        "recovery_verification": recovery,
    }
    if recovery["verified"]:
        store.record_recovery(recovery["recovery_time_sec"], summary)

    store.append_audit(
        "recovery_verified" if recovery["verified"] else "recovery_verification_failed",
        {
            "plan_id": plan_id,
            "action_type": plan["action_type"],
            "target_service": plan["target_service"],
            "consecutive_passes": recovery["consecutive_passes"],
            "recovery_time_sec": recovery["recovery_time_sec"],
            "verified": recovery["verified"],
        },
        actor=approved_by,
        outcome="ok" if recovery["verified"] else "failed",
    )

    return (200 if recovery["verified"] else 500), {
        "status": final_status,
        "plan": updated_plan,
        "execution_result": exec_result,
        "recovery_verification": recovery,
        "recovery_time_sec": recovery["recovery_time_sec"],
    }
