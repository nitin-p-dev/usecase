"""Live full-stack & headless Chromium verification for Phase 3 Next.js SRE Command Center."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT / "frontend"
LOGS_DIR = ROOT / "logs"

BACKEND_URL = "http://127.0.0.1:8000"


def _pick_free_port(preferred: int = 3005) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
SCREENSHOT_PATH = Path(
    r"C:\Users\itsOG\.gemini\antigravity\brain\8e3377e7-d615-46d9-b671-7c28e9a7c3f1\scratch\command_center_verified.png"
)


def _stop_proc(proc: subprocess.Popen, use_break: bool = False) -> None:
    if proc.poll() is not None:
        return
    if use_break and os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=12)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_full_stack_live_ui_and_probe():
    for jsonl in LOGS_DIR.glob("*.jsonl"):
        jsonl.unlink(missing_ok=True)
    (LOGS_DIR / "audit.log").unlink(missing_ok=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env.pop("GEMINI_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    backend_proc = subprocess.Popen(
        [sys.executable, str(ROOT / "start_all.py"), "--clean-logs"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=creationflags,
    )

    node_bin = shutil.which("node")
    assert node_bin, "Node.js binary not found"
    ui_port = _pick_free_port(3005)
    frontend_url = f"http://localhost:{ui_port}"
    next_proc = subprocess.Popen(
        [node_bin, "node_modules/next/dist/bin/next", "start", "-p", str(ui_port)],
        cwd=str(FRONTEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        # 1. Wait for backend + 5 services + Next.js :3000
        deadline = time.monotonic() + 40.0
        with httpx.Client(timeout=2.5) as client:
            ready = False
            while time.monotonic() < deadline:
                if backend_proc.poll() is not None:
                    out = backend_proc.stdout.read() if backend_proc.stdout else ""
                    raise AssertionError(f"start_all.py exited early:\n{out}")
                if next_proc.poll() is not None:
                    out = next_proc.stdout.read() if next_proc.stdout else ""
                    raise AssertionError(f"next start exited early:\n{out}")
                try:
                    bh = client.get(f"{BACKEND_URL}/api/health")
                    fh = client.get(frontend_url)
                    if bh.status_code == 200 and fh.status_code == 200:
                        svcs = bh.json().get("services", {})
                        if len(svcs) == 5 and all(v.get("http_status") == 200 for v in svcs.values()):
                            ready = True
                            break
                except httpx.RequestError:
                    pass
                time.sleep(0.3)

            assert ready, "Full stack (backend + 5 services + Next.js :3000) did not become ready"

            # Verify healthy POST /api/probe
            p_ok = client.post(f"{BACKEND_URL}/api/probe", json={"route": "/checkout"})
            assert p_ok.status_code == 200
            assert p_ok.json()["ok"] is True

        # 2. Drive real Chromium browser through the full Phase 3 UI
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            expect_403 = False

            def _on_console(msg):
                txt = msg.text
                if "hydration" in txt.lower():
                    console_errors.append(txt)
                elif msg.type == "error":
                    if expect_403 and "403 (Forbidden)" in txt:
                        return
                    console_errors.append(txt)

            page.on("console", _on_console)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(frontend_url, wait_until="networkidle")

            # Verify brand header, LIVE STREAM badge, unverified LLM badge, idle strip, and live SSE logs
            page.get_by_text("CrashLens · AI Incident Commander").wait_for(timeout=10000)
            page.get_by_text("LIVE STREAM", exact=True).wait_for(timeout=10000)
            assert page.get_by_test_id("llm-engine-badge").inner_text().strip() == "Deterministic Core"
            page.get_by_test_id("center-idle-strip").wait_for(timeout=10000)
            page.get_by_text("gateway /checkout").first.wait_for(timeout=15000)

            # Inject default scenario 1 (pool_exhaust) from header
            page.get_by_role("button", name="Inject Fault").click()
            page.get_by_text("Active Fault Scenario:").wait_for(timeout=10000)
            time.sleep(4.5)

            # Switch to Traffic & Chaos Lab -> Run All 3 Probes -> /checkout FAIL, /catalog OK
            page.get_by_role("button", name="Traffic & Chaos Lab").click()
            page.get_by_role("button", name="Run All 3 Probes").click()
            page.get_by_text("502 FAIL").first.wait_for(timeout=10000)
            page.get_by_text("200 OK").first.wait_for(timeout=10000)

            # Return to Command Center -> Run Diagnosis -> Verify inventory #1 & gateway ruled out
            page.get_by_role("button", name="Command Center").click()
            page.get_by_role("button", name="Run Diagnosis").click()
            page.get_by_text("Root Cause: inventory").first.wait_for(timeout=15000)
            page.get_by_text("Ruled Out Hypotheses (2)").wait_for(timeout=10000)

            # Test Unauthorized Execute (403) button
            expect_403 = True
            page.get_by_role("button", name="Test Unauthorized Execute (403)").click()
            page.get_by_test_id("unauth-proof-banner").wait_for(timeout=10000)
            assert "Blocked HTTP 403" in page.get_by_test_id("unauth-proof-banner").inner_text()
            expect_403 = False

            # Preview Fix & Diff -> Check consent -> Approve & Execute -> 3/3 Recovery Verified
            page.get_by_role("button", name="Preview Fix & Diff").click()
            page.get_by_role("dialog", name="Remediation Approval Gate").wait_for(timeout=10000)
            page.get_by_label("I have reviewed the diff and authorize this remediation").check()
            page.get_by_role("button", name="Approve & Execute").click()
            page.get_by_test_id("recovery-verification-panel").wait_for(timeout=20000)
            assert "3/3 Consecutive Passes" in page.get_by_test_id("recovery-verification-panel").inner_text()
            page.get_by_role("button", name="Done · Return to Command Center").click()
            page.get_by_text("Remediation Executed").wait_for(timeout=10000)

            # Scroll to top and capture full-page screenshot of recovered Command Center
            page.evaluate("window.scrollTo(0, 0)")
            time.sleep(0.3)
            SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)

            # Check Topology & Runbooks Vault tab
            page.get_by_role("button", name="Topology & Runbooks").click()
            page.get_by_text("inventory-db-pool.pdf").first.wait_for(timeout=10000)

            # Check Audit & Scorecard tab
            page.get_by_role("button", name="Audit & Scorecard").click()
            page.get_by_text("0 Unapproved").wait_for(timeout=10000)
            page.get_by_text("recovery_verified").first.wait_for(timeout=10000)
            page.get_by_text("remediation_denied").first.wait_for(timeout=10000)

            browser.close()

        # 3. Confirm /checkout probe recovers to 200 OK post-approval
        with httpx.Client(timeout=3.0) as client:
            p_rec = client.post(f"{BACKEND_URL}/api/probe", json={"route": "/checkout"})
            assert p_rec.status_code == 200
            assert p_rec.json()["status_code"] == 200
            assert p_rec.json()["ok"] is True

        assert not console_errors, f"Browser console/hydration errors: {console_errors}"
        assert not page_errors, f"Browser uncaught page errors: {page_errors}"
    finally:
        _stop_proc(next_proc, use_break=False)
        _stop_proc(backend_proc, use_break=True)
        for proc in (next_proc, backend_proc):
            if proc.stdout:
                proc.stdout.close()

    # Verify all test-owned ports closed cleanly
    time.sleep(0.5)
    with httpx.Client(timeout=0.5) as check_client:
        for port in (ui_port, 8000, 5001, 5002, 5003, 5004, 5005):
            try:
                check_client.get(f"http://127.0.0.1:{port}/")
                raise AssertionError(f"Port {port} remained open after test teardown!")
            except httpx.RequestError:
                pass
