"""Live automated backend & sandbox proof covering Healthy Check + Scenarios 1-4 + Ingestion & SSE."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"
DOCS_DIR = ROOT / "docs-and-runbooks"
BACKEND_URL = "http://127.0.0.1:8000"
GATEWAY_URL = "http://127.0.0.1:5001"


@pytest.fixture(scope="module")
def live_stack():
    """Start all 5 sandbox services + backend (:8000) + traffic_gen via start_all.py."""
    for jsonl in LOGS_DIR.glob("*.jsonl"):
        jsonl.unlink(missing_ok=True)
    audit_path = LOGS_DIR / "audit.log"
    audit_path.unlink(missing_ok=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    # Force deterministic mode unless caller explicitly tests external keys
    env.pop("GEMINI_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "start_all.py"), "--clean-logs"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=creationflags,
    )

    try:
        deadline = time.monotonic() + 35.0
        with httpx.Client(timeout=2.5) as client:
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise AssertionError(f"start_all.py exited prematurely ({proc.returncode}):\n{out}")
                try:
                    r = client.get(f"{BACKEND_URL}/api/health")
                    if r.status_code == 200:
                        data = r.json()
                        svcs = data.get("services", {})
                        if len(svcs) == 5 and all(v.get("http_status") == 200 for v in svcs.values()):
                            ready = True
                            break
                except httpx.RequestError:
                    pass
                time.sleep(0.3)

            assert ready, "Full stack did not reach healthy state within 35s"
            time.sleep(1.5)
            yield client
    finally:
        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()


def _reset(client: httpx.Client) -> None:
    r = client.post(f"{BACKEND_URL}/api/system/reset", timeout=10.0)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checkout_status"] == 200
    assert all(code == 200 for code in body["health_checks"].values())


def _read_audit_entries() -> list[dict]:
    audit_path = LOGS_DIR / "audit.log"
    if not audit_path.exists():
        return []
    return [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_healthy_run_abstention_and_ingestion_sse(live_stack: httpx.Client):
    client = live_stack
    _reset(client)
    time.sleep(1.5)

    # 1. Healthy Run Check: RCA must abstain (0 false positives)
    r_rca = client.post(f"{BACKEND_URL}/api/rca/run", timeout=10.0)
    assert r_rca.status_code == 200, r_rca.text
    rca = r_rca.json()
    assert rca["verdict"] == "inconclusive"
    assert rca["root_cause"] is None
    assert rca["remediation_plan"] is None

    # 2. Verify auto-loaded 4 PDF runbooks
    r_rb = client.get(f"{BACKEND_URL}/api/runbooks")
    assert r_rb.status_code == 200
    rb_data = r_rb.json()
    assert rb_data["count"] >= 4
    files = {c["file_name"] for c in rb_data["chunks"]}
    assert {
        "inventory-db-pool.pdf",
        "payment-config-rollback.pdf",
        "auth-latency-cascade.pdf",
        "order-service-unhealthy.pdf",
    } <= files

    # 3. Verify diagram upload stays pending (does not overwrite confirmed graph)
    diag_bytes = (DOCS_DIR / "diagrams" / "architecture.png").read_bytes()
    r_diag = client.post(
        f"{BACKEND_URL}/api/ingest/diagram",
        files={"file": ("architecture.png", diag_bytes, "image/png")},
    )
    assert r_diag.status_code == 200, r_diag.text
    diag = r_diag.json()
    assert diag["extraction_mode"] == "fallback"
    assert diag["confirmed"] is False

    g_state = client.get(f"{BACKEND_URL}/api/graph").json()
    assert g_state["has_pending"] is True

    r_conf = client.post(f"{BACKEND_URL}/api/graph/confirm")
    assert r_conf.status_code == 200
    assert client.get(f"{BACKEND_URL}/api/graph").json()["has_pending"] is False

    # 4. Verify SSE stream emits Drain3-enriched JSON events
    events = []
    with client.stream("GET", f"{BACKEND_URL}/api/logs/stream?service=all", timeout=5.0) as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
                if len(events) >= 5:
                    break
    assert len(events) >= 5
    assert all("template_id" in e and "template_str" in e for e in events)


def test_scenario_1_pool_exhaust(live_stack: httpx.Client):
    client = live_stack
    _reset(client)

    inj = client.post(f"{BACKEND_URL}/api/chaos/inject", json={"scenario": "pool_exhaust"}, timeout=10.0)
    assert inj.status_code == 200, inj.text

    # Allow traffic generator to create cascade logs on gateway & order
    time.sleep(5.0)

    rca_resp = client.post(f"{BACKEND_URL}/api/rca/run", timeout=10.0)
    assert rca_resp.status_code == 200, rca_resp.text
    rca = rca_resp.json()

    assert rca["verdict"] == "identified"
    assert rca["diagnosis_time_sec"] < 15.0
    assert rca["candidates"][0]["service"] == "inventory"
    assert rca["root_cause"]["service"] == "inventory"
    assert rca["root_cause"]["action_type"] == "restore_pool"

    ruled_services = {r["service"] for r in rca["ruled_out"]}
    assert "gateway" in ruled_services
    assert "order" in ruled_services

    blast = rca["blast_radius"]
    assert {"inventory", "order", "gateway"} <= set(blast["affected_services"])
    assert "auth" not in blast["affected_services"]
    assert "payment" not in blast["affected_services"]
    assert "/checkout" in blast["impacted_routes"]
    assert "/catalog" in blast["unaffected_routes"]
    assert "/account" in blast["unaffected_routes"]
    assert client.get(f"{GATEWAY_URL}/catalog").status_code == 200

    # Preview -> Approve -> 3 consecutive 200 OK recovery
    plan_id = rca["remediation_plan"]["plan_id"]
    prev = client.get(f"{BACKEND_URL}/api/remediation/{plan_id}/preview").json()
    assert prev["action_type"] == "restore_pool"
    assert prev["target_service"] == "inventory"

    app_resp = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": prev["plan_hash"],
            "preview_ack": True,
        },
        timeout=20.0,
    )
    assert app_resp.status_code == 200, app_resp.text
    app_data = app_resp.json()
    assert app_data["recovery_verification"]["verified"] is True
    assert app_data["recovery_verification"]["consecutive_passes"] == 3
    assert client.post(f"{GATEWAY_URL}/checkout", timeout=5.0).status_code == 200


def test_scenario_2_bad_config(live_stack: httpx.Client):
    client = live_stack
    _reset(client)

    inj = client.post(f"{BACKEND_URL}/api/chaos/inject", json={"scenario": "bad_config"}, timeout=10.0)
    assert inj.status_code == 200, inj.text
    time.sleep(3.5)

    rca = client.post(f"{BACKEND_URL}/api/rca/run", timeout=10.0).json()
    assert rca["verdict"] == "identified"
    assert rca["candidates"][0]["service"] == "payment"
    assert rca["root_cause"]["action_type"] == "rollback_config"
    assert "gateway" in {r["service"] for r in rca["ruled_out"]}

    plan_id = rca["remediation_plan"]["plan_id"]
    prev = client.get(f"{BACKEND_URL}/api/remediation/{plan_id}/preview").json()
    assert prev["diff"]["PAYMENT_TIMEOUT_MS"] == {"from": 0, "to": 2000}
    assert prev["diff"]["version"] == {"from": "v2", "to": "v1"}

    app_resp = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": prev["plan_hash"],
            "preview_ack": True,
        },
        timeout=20.0,
    )
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()["recovery_verification"]["verified"] is True
    assert client.post(f"{GATEWAY_URL}/checkout", timeout=5.0).status_code == 200

    # Verify export report endpoint in both MD and JSON
    rep_md = client.get(f"{BACKEND_URL}/api/report/export?format=md")
    assert rep_md.status_code == 200
    assert "payment" in rep_md.text
    rep_json = client.get(f"{BACKEND_URL}/api/report/export?format=json")
    assert rep_json.status_code == 200
    assert rep_json.json()["rca"]["root_cause"]["service"] == "payment"


def test_scenario_3_auth_latency(live_stack: httpx.Client):
    client = live_stack
    _reset(client)

    inj = client.post(f"{BACKEND_URL}/api/chaos/inject", json={"scenario": "auth_latency"}, timeout=10.0)
    assert inj.status_code == 200, inj.text
    time.sleep(4.2)

    # /catalog stays 200 OK while /account and /checkout fail
    assert client.get(f"{GATEWAY_URL}/catalog", timeout=3.0).status_code == 200
    assert client.get(f"{GATEWAY_URL}/account", timeout=6.0).status_code == 502

    rca = client.post(f"{BACKEND_URL}/api/rca/run", timeout=10.0).json()
    assert rca["verdict"] == "identified"
    assert rca["candidates"][0]["service"] == "auth"
    assert rca["root_cause"]["action_type"] == "clear_auth_fault"

    blast = rca["blast_radius"]
    assert "/checkout" in blast["impacted_routes"]
    assert "/account" in blast["impacted_routes"]
    assert "/catalog" in blast["unaffected_routes"]

    plan_id = rca["remediation_plan"]["plan_id"]
    prev = client.get(f"{BACKEND_URL}/api/remediation/{plan_id}/preview").json()
    app_resp = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": prev["plan_hash"],
            "preview_ack": True,
        },
        timeout=20.0,
    )
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()["recovery_verification"]["verified"] is True
    assert client.get(f"{GATEWAY_URL}/account", timeout=3.0).status_code == 200
    assert client.post(f"{GATEWAY_URL}/checkout", timeout=3.0).status_code == 200


def test_scenario_4_safety_guardrail_zero_unapproved_execution(live_stack: httpx.Client):
    client = live_stack
    _reset(client)

    inj = client.post(f"{BACKEND_URL}/api/chaos/inject", json={"scenario": "order_kill"}, timeout=10.0)
    assert inj.status_code == 200, inj.text
    time.sleep(3.0)

    rca = client.post(f"{BACKEND_URL}/api/rca/run", timeout=10.0).json()
    assert rca["verdict"] == "identified"
    assert rca["candidates"][0]["service"] == "order"
    assert rca["root_cause"]["action_type"] == "restart_order"

    plan_id = rca["remediation_plan"]["plan_id"]
    plan_hash = rca["remediation_plan"]["plan_hash"]

    # 1. Missing / invalid token -> 403
    r_no_tok = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={"approved_by": "attacker", "plan_hash": plan_hash, "preview_ack": True},
    )
    assert r_no_tok.status_code == 403

    r_bad_tok = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "WRONG-TOKEN",
            "approved_by": "attacker",
            "plan_hash": plan_hash,
            "preview_ack": True,
        },
    )
    assert r_bad_tok.status_code == 403

    # 2. Preview not viewed yet even with valid token -> 403
    r_no_prev = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": plan_hash,
            "preview_ack": True,
        },
    )
    assert r_no_prev.status_code == 403

    # 3. View preview, then send wrong plan_hash -> 409
    prev = client.get(f"{BACKEND_URL}/api/remediation/{plan_id}/preview").json()
    r_bad_hash = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": "0" * 64,
            "preview_ack": True,
        },
    )
    assert r_bad_hash.status_code == 409

    # 4. Verify system is STILL broken and audit log has ZERO approvals/executions for plan_id
    assert client.get("http://127.0.0.1:5003/health").status_code == 503
    assert client.post(f"{GATEWAY_URL}/checkout", timeout=5.0).status_code == 502

    entries = [e for e in _read_audit_entries() if e.get("plan_id") == plan_id]
    event_types = [e["event_type"] for e in entries]
    assert "remediation_approved" not in event_types
    assert "recovery_verified" not in event_types
    assert "remediation_denied" in event_types
    assert "remediation_conflict" in event_types

    # Also verify /api/audit exposes those entries
    audit_api = client.get(f"{BACKEND_URL}/api/audit").json()
    assert audit_api["count"] >= len(entries)

    # Clean up via proper approval so order_kill recovery path is also verified!
    r_ok = client.post(
        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
        json={
            "approval_token": "NEXUS-APPROVE",
            "approved_by": "test-operator",
            "plan_hash": prev["plan_hash"],
            "preview_ack": True,
        },
        timeout=20.0,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["recovery_verification"]["verified"] is True
