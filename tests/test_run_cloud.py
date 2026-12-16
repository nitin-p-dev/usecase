"""Verification test for single-process cloud launcher (run_cloud.py) with PORT=10000."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"

SANDBOX_PORTS = {
    "gateway": 5001,
    "auth": 5002,
    "order": 5003,
    "inventory": 5004,
    "payment": 5005,
}


def test_run_cloud_port_10000_and_scenario_1():
    for jsonl in LOGS_DIR.glob("*.jsonl"):
        jsonl.unlink(missing_ok=True)
    (LOGS_DIR / "audit.log").unlink(missing_ok=True)

    cloud_port = 10000
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PORT"] = str(cloud_port)
    env.pop("GEMINI_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "run_cloud.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=creationflags,
    )

    base_url = f"http://localhost:{cloud_port}"
    try:
        t0 = time.perf_counter()
        deadline = time.monotonic() + 25.0
        with httpx.Client(timeout=15.0) as client:
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise AssertionError(f"run_cloud.py exited prematurely ({proc.returncode}):\n{out}")
                try:
                    bh = client.get(f"{base_url}/api/health")
                    if bh.status_code == 200 and len(bh.json().get("services", {})) == 5:
                        if all(v.get("http_status") == 200 for v in bh.json()["services"].values()):
                            ready = True
                            break
                except httpx.RequestError:
                    pass
                time.sleep(0.2)

            startup_sec = round(time.perf_counter() - t0, 3)
            assert ready, "run_cloud.py failed to start all 6 servers within 25s"

            # Measure single-process RSS memory footprint
            rss_mb = 0.0
            try:
                import psutil

                rss_mb = round(psutil.Process(proc.pid).memory_info().rss / (1024 * 1024), 1)
            except Exception:
                pass
            print(f"\n[PROOF] run_cloud.py (PID {proc.pid}) started 6 servers + traffic_gen in {startup_sec}s (RSS={rss_mb} MB)")

            # 1. Verify all 5 sandbox /health endpoints + :10000/api/health
            for svc, port in SANDBOX_PORTS.items():
                hr = client.get(f"http://127.0.0.1:{port}/health")
                assert hr.status_code == 200, f"{svc} /health failed"
                assert hr.json()["status"] == "healthy"

            ah = client.get(f"{base_url}/api/health", headers={"Origin": "https://crashlens-ui.vercel.app"})
            assert ah.status_code == 200
            assert ah.headers.get("access-control-allow-origin") == "*"

            # 2. Verify SSE /api/logs/stream headers + live events
            sse_events = []
            with client.stream("GET", f"{base_url}/api/logs/stream?service=all", timeout=5.0) as sse:
                assert sse.status_code == 200
                assert "no-cache" in sse.headers.get("cache-control", "")
                assert sse.headers.get("x-accel-buffering") == "no"
                for line in sse.iter_lines():
                    if line.startswith("data: "):
                        sse_events.append(line)
                        if len(sse_events) >= 3:
                            break
            assert len(sse_events) >= 3

            # 3. Verify POST /api/probe healthy
            p_ok = client.post(f"{base_url}/api/probe", json={"route": "/checkout"})
            assert p_ok.status_code == 200 and p_ok.json()["ok"] is True

            # 4. Scenario 1 (pool_exhaust) -> probe -> RCA -> 403 -> preview -> approve -> recovery
            inj = client.post(f"{base_url}/api/chaos/inject", json={"scenario": "pool_exhaust"})
            assert inj.status_code == 200
            time.sleep(4.5)

            p_fail = client.post(f"{base_url}/api/probe", json={"route": "/checkout"})
            p_cat = client.post(f"{base_url}/api/probe", json={"route": "/catalog"})
            assert p_fail.json()["status_code"] == 502 and p_fail.json()["ok"] is False
            assert p_cat.json()["status_code"] == 200 and p_cat.json()["ok"] is True

            rca = client.post(f"{base_url}/api/rca/run").json()
            assert rca["verdict"] == "identified"
            assert rca["root_cause"]["service"] == "inventory"
            assert "gateway" in {r["service"] for r in rca["ruled_out"]}
            plan_id = rca["remediation_plan"]["plan_id"]
            plan_hash = rca["remediation_plan"]["plan_hash"]

            r_403 = client.post(
                f"{base_url}/api/remediation/{plan_id}/approve",
                json={"approval_token": "INVALID", "approved_by": "test", "plan_hash": plan_hash, "preview_ack": True},
            )
            assert r_403.status_code == 403

            prev = client.get(f"{base_url}/api/remediation/{plan_id}/preview").json()
            app_resp = client.post(
                f"{base_url}/api/remediation/{plan_id}/approve",
                json={
                    "approval_token": "NEXUS-APPROVE",
                    "approved_by": "cloud-verifier",
                    "plan_hash": prev["plan_hash"],
                    "preview_ack": True,
                },
                timeout=20.0,
            )
            assert app_resp.status_code == 200
            assert app_resp.json()["recovery_verification"]["verified"] is True
            assert app_resp.json()["recovery_verification"]["consecutive_passes"] == 3

            p_rec = client.post(f"{base_url}/api/probe", json={"route": "/checkout"})
            assert p_rec.status_code == 200 and p_rec.json()["status_code"] == 200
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
        out_txt = ""
        if proc.stdout:
            out_txt = proc.stdout.read()
            proc.stdout.close()
            if out_txt:
                print(out_txt)
        assert "FATAL ERROR" not in out_txt, f"Unexpected FATAL ERROR on shutdown:\n{out_txt}"
        assert proc.returncode == 0, f"Expected clean exit code 0, got {proc.returncode}"

    time.sleep(0.5)
    with httpx.Client(timeout=0.5) as chk:
        for port in (cloud_port, *SANDBOX_PORTS.values()):
            try:
                chk.get(f"http://127.0.0.1:{port}/health")
                raise AssertionError(f"Port {port} remained open after run_cloud.py shutdown!")
            except httpx.RequestError:
                pass
