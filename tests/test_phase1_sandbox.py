"""End-to-end verification tests for Phase 1 CrashLens sandbox and demo artifacts."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import networkx as nx
from PIL import Image
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"
DOCS_DIR = ROOT / "docs-and-runbooks"

SERVICE_PORTS = {
    "gateway": 5001,
    "auth": 5002,
    "order": 5003,
    "inventory": 5004,
    "payment": 5005,
}

REQUIRED_LOG_FIELDS = {"id", "ts", "service", "level", "msg", "trace_id", "route", "status", "latency_ms"}
ISO_MS_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def test_assets_and_graph_integrity():
    graph_path = DOCS_DIR / "graph.json"
    assert graph_path.exists()
    data = json.loads(graph_path.read_text(encoding="utf-8"))

    g = nx.DiGraph()
    for node in data["nodes"]:
        g.add_node(node["id"], **node)
    for edge in data["edges"]:
        g.add_edge(edge["source"], edge["target"], **edge)

    expected_edges = {
        ("gateway", "auth"),
        ("gateway", "order"),
        ("order", "inventory"),
        ("order", "payment"),
        ("inventory", "sqlite_db"),
    }
    assert set(g.edges()) == expected_edges
    assert nx.is_directed_acyclic_graph(g)

    assert data["endpoint_map"]["/checkout"]["dependencies"] == ["auth", "order"]
    assert data["endpoint_map"]["/account"]["dependencies"] == ["auth"]
    assert data["endpoint_map"]["/catalog"]["dependencies"] == []

    arch_png = DOCS_DIR / "diagrams" / "architecture.png"
    assert arch_png.exists()
    with Image.open(arch_png) as img:
        assert img.width >= 1200 and img.height >= 700

    expected_runbooks = {
        "inventory-db-pool.pdf": ("pool exhausted|semaphore timeout", "restore_pool"),
        "payment-config-rollback.pdf": ("PAYMENT_TIMEOUT_MS=0|config v2", "rollback_config"),
        "auth-latency-cascade.pdf": ("Auth latency breach|token verification slow|401", "clear_auth_fault"),
        "order-service-unhealthy.pdf": ("Order service unhealthy|503", "restart_order"),
    }
    for filename, (sig, action) in expected_runbooks.items():
        pdf_path = DOCS_DIR / "runbooks" / filename
        assert pdf_path.exists()
        reader = PdfReader(str(pdf_path))
        assert len(reader.pages) == 1
        text = reader.pages[0].extract_text() or ""
        assert sig in text
        assert action in text


def test_live_sandbox_cascade_and_all_faults():
    # Remove old jsonl logs so timestamps and counts reflect this exact run cleanly
    for p in LOGS_DIR.glob("*.jsonl"):
        p.unlink(missing_ok=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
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
        # Wait for all 5 services + traffic_gen readiness
        deadline = time.monotonic() + 30.0
        with httpx.Client(timeout=2.0) as client:
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise AssertionError(f"start_all.py exited early ({proc.returncode}):\n{out}")
                statuses = {}
                for svc, port in SERVICE_PORTS.items():
                    try:
                        r = client.get(f"http://127.0.0.1:{port}/health")
                        statuses[svc] = r.status_code
                    except httpx.RequestError:
                        statuses[svc] = None
                if all(v == 200 for v in statuses.values()):
                    ready = True
                    break
                time.sleep(0.3)

            assert ready, "Services did not become healthy in 30s"

            # Let healthy traffic run briefly
            time.sleep(2.0)

            # 1. Verify /health schema and 200 OK on all 5 services + /checkout, /account, /catalog
            for svc, port in SERVICE_PORTS.items():
                r = client.get(f"http://127.0.0.1:{port}/health")
                assert r.status_code == 200
                body = r.json()
                assert body["service"] == svc
                assert body["status"] == "healthy"
                assert {"service", "status", "active_faults", "config_version", "error_rate", "avg_latency_ms"} <= set(body.keys())
                m = client.get(f"http://127.0.0.1:{port}/metrics")
                assert m.status_code == 200

            trace_id = "trc-verify-healthy-001"
            r_chk = client.post(
                "http://127.0.0.1:5001/checkout",
                headers={"X-Trace-Id": trace_id},
                json={"item_id": "sku-ps5-01", "qty": 1, "amount": 499.99},
            )
            assert r_chk.status_code == 200
            assert client.get("http://127.0.0.1:5001/account").status_code == 200
            assert client.get("http://127.0.0.1:5001/catalog").status_code == 200

            # Verify trace_id propagated across all 5 services & SQLite DB exists
            assert (LOGS_DIR / "inventory.db").exists()
            with sqlite3.connect(LOGS_DIR / "inventory.db") as conn:
                row = conn.execute("SELECT COUNT(*) FROM inventory").fetchone()
                assert row[0] >= 3

            for svc in SERVICE_PORTS:
                rows = _read_jsonl(LOGS_DIR / f"{svc}.jsonl")
                assert rows, f"No logs written for {svc}"
                for rec in rows:
                    assert REQUIRED_LOG_FIELDS <= set(rec.keys())
                    assert rec["id"].startswith("evt-")
                    assert ISO_MS_UTC_RE.match(rec["ts"]), f"Bad ts format: {rec['ts']}"
                    assert rec["level"] in {"INFO", "WARN", "ERROR", "CRITICAL"}
                assert any(rec["trace_id"] == trace_id for rec in rows), f"{svc} missing propagated trace_id"

            # 2. Inject pool_exhaust for 6 seconds and verify Gateway louder + Inventory earliest T0
            inv_pre = len(_read_jsonl(LOGS_DIR / "inventory.jsonl"))
            gw_pre = len(_read_jsonl(LOGS_DIR / "gateway.jsonl"))

            r_ex = client.post("http://127.0.0.1:5004/admin/fault/pool_exhaust")
            assert r_ex.status_code == 200
            assert r_ex.json()["held_permits"] == 5

            time.sleep(6.0)

            # Catalog must still be 200 OK during downstream crash (partial blast radius)
            assert client.get("http://127.0.0.1:5001/catalog").status_code == 200

            inv_new = _read_jsonl(LOGS_DIR / "inventory.jsonl")[inv_pre:]
            gw_new = _read_jsonl(LOGS_DIR / "gateway.jsonl")[gw_pre:]
            inv_err = [r for r in inv_new if r["level"] in ("ERROR", "CRITICAL")]
            gw_err = [r for r in gw_new if r["level"] in ("ERROR", "CRITICAL")]

            assert 1 <= len(inv_err) <= 6, f"Expected quiet inventory (~3-5), got {len(inv_err)}"
            assert len(gw_err) >= 35, f"Expected loud gateway (50-100+ or >=35), got {len(gw_err)}"
            assert len(gw_err) > len(inv_err) * 5

            inv_t0 = datetime.fromisoformat(inv_err[0]["ts"].replace("Z", "+00:00"))
            gw_t0 = datetime.fromisoformat(gw_err[0]["ts"].replace("Z", "+00:00"))
            assert inv_t0 <= gw_t0, f"Expected Inventory T0 ({inv_t0}) <= Gateway T0 ({gw_t0})"
            print(
                f"\n[PROOF] 6s pool_exhaust -> inventory ERROR/CRITICAL={len(inv_err)} (T0={inv_err[0]['ts']}), "
                f"gateway ERROR/CRITICAL={len(gw_err)} (T0={gw_err[0]['ts']})"
            )

            # 3. Call restore_pool and prove /checkout returns 200 OK again
            r_rest = client.post("http://127.0.0.1:5004/admin/fault/restore_pool")
            assert r_rest.status_code == 200
            assert r_rest.json()["available_permits"] == 5
            assert r_rest.json()["db_verified"] is True

            r_chk_after = client.post("http://127.0.0.1:5001/checkout", timeout=5.0)
            assert r_chk_after.status_code == 200

            # 4. Verify Payment bad_config -> 500/502, rollback -> 200 OK
            assert client.post("http://127.0.0.1:5005/admin/fault/bad_config").status_code == 200
            assert client.post("http://127.0.0.1:5001/checkout", timeout=5.0).status_code == 502
            assert client.get("http://127.0.0.1:5001/catalog").status_code == 200
            rb = client.post("http://127.0.0.1:5005/admin/config/rollback")
            assert rb.status_code == 200
            assert rb.json()["after"]["PAYMENT_TIMEOUT_MS"] == 2000
            assert client.post("http://127.0.0.1:5001/checkout", timeout=5.0).status_code == 200

            # 5. Verify Auth latency + token_expiry + clear
            assert client.post("http://127.0.0.1:5002/admin/fault/latency", json={"delay_ms": 3500}).status_code == 200
            assert client.get("http://127.0.0.1:5001/account", timeout=8.0).status_code == 502
            assert client.get("http://127.0.0.1:5001/catalog").status_code == 200
            assert client.post("http://127.0.0.1:5002/admin/fault/clear").status_code == 200
            assert client.get("http://127.0.0.1:5001/account", timeout=3.0).status_code == 200

            assert client.post("http://127.0.0.1:5002/admin/fault/token_expiry").status_code == 200
            assert client.post("http://127.0.0.1:5001/checkout", timeout=3.0).status_code == 401
            assert client.post("http://127.0.0.1:5002/admin/fault/clear").status_code == 200
            assert client.post("http://127.0.0.1:5001/checkout", timeout=3.0).status_code == 200

            # 6. Verify Order kill -> 503 on /health and /create -> clear -> 200 OK
            assert client.post("http://127.0.0.1:5003/admin/fault/kill").status_code == 200
            assert client.get("http://127.0.0.1:5003/health").status_code == 503
            assert client.post("http://127.0.0.1:5001/checkout", timeout=5.0).status_code == 502
            assert client.post("http://127.0.0.1:5003/admin/fault/clear").status_code == 200
            assert client.get("http://127.0.0.1:5003/health").status_code == 200
            assert client.post("http://127.0.0.1:5001/checkout", timeout=5.0).status_code == 200
    finally:
        import signal

        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()

    # Verify start_all.py cleaned up all sandbox ports on exit
    time.sleep(0.5)
    with httpx.Client(timeout=0.5) as check_client:
        for port in SERVICE_PORTS.values():
            try:
                check_client.get(f"http://127.0.0.1:{port}/health")
                raise AssertionError(f"Port {port} remained open after start_all.py shutdown!")
            except httpx.RequestError:
                pass
