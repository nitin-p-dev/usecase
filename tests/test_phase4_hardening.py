"""Phase 4 hardening tests: dynamic PORT binding, live diagram/PDF uploads, reset speed, and SSE recovery."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs-and-runbooks"
LOGS_DIR = ROOT / "logs"


def test_dynamic_port_ingestion_and_reset_hardening():
    for jsonl in LOGS_DIR.glob("*.jsonl"):
        jsonl.unlink(missing_ok=True)

    custom_port = 8011
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PORT"] = str(custom_port)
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

    base_url = f"http://127.0.0.1:{custom_port}"
    try:
        deadline = time.monotonic() + 35.0
        with httpx.Client(timeout=10.0) as client:
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise AssertionError(f"start_all.py exited early:\n{out}")
                try:
                    r = client.get(f"{base_url}/api/health")
                    if r.status_code == 200 and len(r.json().get("services", {})) == 5:
                        ready = True
                        break
                except httpx.RequestError:
                    pass
                time.sleep(0.25)

            assert ready, f"Backend failed to bind dynamic PORT={custom_port}"

            # 1. Verify live diagram upload with architecture.png + confirm
            arch_bytes = (DOCS_DIR / "diagrams" / "architecture.png").read_bytes()
            r_diag = client.post(
                f"{base_url}/api/ingest/diagram",
                files={"file": ("architecture.png", arch_bytes, "image/png")},
            )
            assert r_diag.status_code == 200, r_diag.text
            assert r_diag.json()["confirmed"] is False
            assert len(r_diag.json()["pending_graph"]["edges"]) == 5

            r_conf = client.post(f"{base_url}/api/graph/confirm")
            assert r_conf.status_code == 200, r_conf.text

            # 2. Verify live runbook upload for all 4 PDFs
            pdf_paths = sorted((DOCS_DIR / "runbooks").glob("*.pdf"))
            assert len(pdf_paths) == 4
            for pdf in pdf_paths:
                r_rb = client.post(
                    f"{base_url}/api/ingest/runbook",
                    files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
                )
                assert r_rb.status_code == 200, r_rb.text
                assert r_rb.json()["chunk_count"] >= 1

            # 3. Verify reset speed (<5s) and SSE stream reconnect
            t0 = time.perf_counter()
            r_rst = client.post(f"{base_url}/api/system/reset")
            elapsed = time.perf_counter() - t0
            assert r_rst.status_code == 200
            assert elapsed < 5.0
            assert r_rst.json()["checkout_status"] == 200

            time.sleep(1.0)
            events_first = []
            with client.stream("GET", f"{base_url}/api/logs/stream?service=all", timeout=5.0) as s1:
                for line in s1.iter_lines():
                    if line.startswith("data: "):
                        events_first.append(line)
                        if len(events_first) >= 3:
                            break
            assert len(events_first) >= 3

            # Immediate reconnect works cleanly
            events_second = []
            with client.stream("GET", f"{base_url}/api/logs/stream?service=all", timeout=5.0) as s2:
                for line in s2.iter_lines():
                    if line.startswith("data: "):
                        events_second.append(line)
                        if len(events_second) >= 3:
                            break
            assert len(events_second) >= 3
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
