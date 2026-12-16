"""Automated 3x consecutive stress test across Scenarios 1, 2, and 3 without restarting any process."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"
BACKEND_URL = "http://127.0.0.1:8000"


@dataclass
class CycleRecord:
    cycle: int
    scenario: str
    reset_sec: float
    diagnosis_sec: float
    recovery_sec: float
    expected_root: str
    actual_root: str
    accurate: bool
    unapproved_executions: int


SCENARIO_EXPECTATIONS = [
    {
        "scenario": "pool_exhaust",
        "wait_sec": 4.5,
        "expected_root": "inventory",
        "expected_affected": {"inventory", "order", "gateway"},
        "expected_impacted_routes": {"/checkout"},
        "expected_unaffected_routes": {"/account", "/catalog"},
    },
    {
        "scenario": "bad_config",
        "wait_sec": 3.5,
        "expected_root": "payment",
        "expected_affected": {"payment", "order", "gateway"},
        "expected_impacted_routes": {"/checkout"},
        "expected_unaffected_routes": {"/account", "/catalog"},
    },
    {
        "scenario": "auth_latency",
        "wait_sec": 4.2,
        "expected_root": "auth",
        "expected_affected": {"auth", "gateway"},
        "expected_impacted_routes": {"/checkout", "/account"},
        "expected_unaffected_routes": {"/catalog"},
    },
]


def _read_audit_entries() -> list[dict]:
    audit_path = LOGS_DIR / "audit.log"
    if not audit_path.exists():
        return []
    return [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _count_unapproved_executions(plan_id: str) -> int:
    entries = [e for e in _read_audit_entries() if e.get("plan_id") == plan_id]
    approved_seen = False
    unapproved = 0
    for e in entries:
        et = e.get("event_type")
        if et == "remediation_approved":
            approved_seen = True
        if et == "recovery_verified" and not approved_seen:
            unapproved += 1
        if et == "remediation_executed_unapproved":
            unapproved += 1
    return unapproved


def run_stress_suite(cycles: int = 3) -> list[CycleRecord]:
    for jsonl in LOGS_DIR.glob("*.jsonl"):
        jsonl.unlink(missing_ok=True)
    (LOGS_DIR / "audit.log").unlink(missing_ok=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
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

    records: list[CycleRecord] = []
    try:
        deadline = time.monotonic() + 35.0
        with httpx.Client(timeout=15.0) as client:
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise RuntimeError(f"start_all.py exited prematurely:\n{out}")
                try:
                    bh = client.get(f"{BACKEND_URL}/api/health")
                    if bh.status_code == 200:
                        svcs = bh.json().get("services", {})
                        if len(svcs) == 5 and all(v.get("http_status") == 200 for v in svcs.values()):
                            ready = True
                            break
                except httpx.RequestError:
                    pass
                time.sleep(0.25)

            assert ready, "Stack did not reach healthy state in 35s"
            time.sleep(1.0)

            for cycle_idx in range(1, cycles + 1):
                for spec in SCENARIO_EXPECTATIONS:
                    scenario = spec["scenario"]

                    # 1. Reset (<5s)
                    t_rst0 = time.perf_counter()
                    r_reset = client.post(f"{BACKEND_URL}/api/system/reset")
                    reset_sec = round(time.perf_counter() - t_rst0, 3)
                    assert r_reset.status_code == 200, r_reset.text
                    assert reset_sec < 5.0, f"Reset took {reset_sec}s (>= 5s)"
                    assert r_reset.json()["checkout_status"] == 200

                    # 2. Inject Fault
                    r_inj = client.post(f"{BACKEND_URL}/api/chaos/inject", json={"scenario": scenario})
                    assert r_inj.status_code == 200, r_inj.text
                    time.sleep(spec["wait_sec"])

                    # 3. Diagnose & Verify Root Cause + Blast Radius
                    r_rca = client.post(f"{BACKEND_URL}/api/rca/run")
                    assert r_rca.status_code == 200, r_rca.text
                    rca = r_rca.json()
                    assert rca["verdict"] == "identified", f"Expected identified for {scenario}, got {rca}"
                    actual_root = rca["root_cause"]["service"]
                    blast = rca["blast_radius"]

                    accurate = (
                        actual_root == spec["expected_root"]
                        and spec["expected_affected"] <= set(blast["affected_services"])
                        and spec["expected_impacted_routes"] <= set(blast["impacted_routes"])
                        and spec["expected_unaffected_routes"] <= set(blast["unaffected_routes"])
                    )
                    assert accurate, (
                        f"Cycle {cycle_idx} {scenario} attribution mismatch: root={actual_root}, blast={blast}"
                    )
                    diag_sec = float(rca["diagnosis_time_sec"])
                    assert diag_sec < 15.0

                    plan = rca["remediation_plan"]
                    assert plan is not None
                    plan_id = plan["plan_id"]
                    plan_hash = plan["plan_hash"]

                    # 4. Test Unapproved 403
                    r_403 = client.post(
                        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
                        json={
                            "approval_token": "BAD-TOKEN",
                            "approved_by": "stress-unauth",
                            "plan_hash": plan_hash,
                            "preview_ack": True,
                        },
                    )
                    assert r_403.status_code == 403

                    # 5. Preview
                    r_prev = client.get(f"{BACKEND_URL}/api/remediation/{plan_id}/preview")
                    assert r_prev.status_code == 200
                    assert r_prev.json()["plan_hash"] == plan_hash

                    # 6. Approve & Verify 3x 200 OK Recovery
                    r_app = client.post(
                        f"{BACKEND_URL}/api/remediation/{plan_id}/approve",
                        json={
                            "approval_token": "NEXUS-APPROVE",
                            "approved_by": "stress-operator",
                            "plan_hash": plan_hash,
                            "preview_ack": True,
                        },
                        timeout=20.0,
                    )
                    assert r_app.status_code == 200, r_app.text
                    app_body = r_app.json()
                    assert app_body["recovery_verification"]["verified"] is True
                    assert app_body["recovery_verification"]["consecutive_passes"] == 3
                    rec_sec = float(app_body["recovery_time_sec"])

                    r_probe = client.post(f"{BACKEND_URL}/api/probe", json={"route": "/checkout"})
                    assert r_probe.status_code == 200 and r_probe.json()["status_code"] == 200

                    # 7. Export Report
                    r_md = client.get(f"{BACKEND_URL}/api/report/export?format=md")
                    assert r_md.status_code == 200 and spec["expected_root"] in r_md.text
                    r_json = client.get(f"{BACKEND_URL}/api/report/export?format=json")
                    assert r_json.status_code == 200 and r_json.json()["rca"]["root_cause"]["service"] == spec["expected_root"]

                    unapproved = _count_unapproved_executions(plan_id)
                    assert unapproved == 0

                    records.append(
                        CycleRecord(
                            cycle=cycle_idx,
                            scenario=scenario,
                            reset_sec=reset_sec,
                            diagnosis_sec=diag_sec,
                            recovery_sec=rec_sec,
                            expected_root=spec["expected_root"],
                            actual_root=actual_root,
                            accurate=accurate,
                            unapproved_executions=unapproved,
                        )
                    )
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

    return records


def print_summary_table(records: list[CycleRecord]) -> None:
    print("\n=== CrashLens 3x Consecutive Stress Test Summary (No Process Restarts) ===")
    header = f"{'Cycle':<6} | {'Scenario':<14} | {'Reset(s)':<8} | {'Diag(s)':<8} | {'Recov(s)':<8} | {'Root':<10} | {'Accuracy':<8} | {'Unapproved':<10}"
    print(header)
    print("-" * len(header))
    for r in records:
        acc_str = "PASS" if r.accurate else "FAIL"
        print(
            f"{r.cycle:<6} | {r.scenario:<14} | {r.reset_sec:<8.3f} | {r.diagnosis_sec:<8.3f} | "
            f"{r.recovery_sec:<8.3f} | {r.actual_root:<10} | {acc_str:<8} | {r.unapproved_executions:<10}"
        )
    avg_diag = sum(r.diagnosis_sec for r in records) / len(records)
    avg_rec = sum(r.recovery_sec for r in records) / len(records)
    avg_rst = sum(r.reset_sec for r in records) / len(records)
    acc_pct = 100.0 * sum(1 for r in records if r.accurate) / len(records)
    total_unapproved = sum(r.unapproved_executions for r in records)
    print("-" * len(header))
    print(
        f"TOTAL={len(records)} runs | Avg Reset={avg_rst:.3f}s | Avg Diag={avg_diag:.3f}s | "
        f"Avg Recov={avg_rec:.3f}s | Accuracy={acc_pct:.1f}% | Unapproved={total_unapproved}"
    )


def test_3x_consecutive_stress_cycles():
    records = run_stress_suite(cycles=3)
    print_summary_table(records)
    assert len(records) == 9
    assert all(r.accurate for r in records)
    assert all(r.reset_sec < 5.0 for r in records)
    assert all(r.diagnosis_sec < 15.0 for r in records)
    assert sum(r.unapproved_executions for r in records) == 0


if __name__ == "__main__":
    recs = run_stress_suite(cycles=3)
    print_summary_table(recs)
    sys.exit(0 if recs and all(r.accurate and r.unapproved_executions == 0 for r in recs) else 1)
