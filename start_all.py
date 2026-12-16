"""Single-command process launcher for the 5-service CrashLens sandbox (+ optional backend) and traffic generator."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent
LOGS_DIR = ROOT / "logs"
PIDS_FILE = LOGS_DIR / ".pids.json"

SANDBOX_SERVICES: list[tuple[str, str, int]] = [
    ("gateway", "sandbox.gateway:app", 5001),
    ("auth", "sandbox.auth:app", 5002),
    ("order", "sandbox.order:app", 5003),
    ("inventory", "sandbox.inventory:app", 5004),
    ("payment", "sandbox.payment:app", 5005),
]

BACKEND_PORT = int(os.environ.get("PORT", os.environ.get("BACKEND_PORT", "8000")))


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil

        return psutil.pid_exists(pid)
    except ImportError:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _kill_pid(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        import psutil

        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except psutil.TimeoutExpired:
            proc.kill()
        return
    except Exception:
        pass

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.5)
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _find_pids_on_ports(ports: list[int]) -> set[int]:
    pids: set[int] = set()
    port_set = set(ports)
    try:
        import psutil

        for conn in psutil.net_connections(kind="inet"):
            if conn.laddr and conn.laddr.port in port_set and conn.pid:
                pids.add(int(conn.pid))
        return pids
    except Exception:
        pass

    if os.name == "nt":
        try:
            res = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True,
                text=True,
                check=False,
            )
            for line in res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[0] == "TCP":
                    local_addr = parts[1]
                    if ":" in local_addr:
                        try:
                            port = int(local_addr.rsplit(":", 1)[1])
                        except ValueError:
                            continue
                        if port in port_set and parts[3] == "LISTENING":
                            try:
                                pid = int(parts[4])
                                if pid > 4:
                                    pids.add(pid)
                            except ValueError:
                                pass
        except Exception:
            pass
    return pids


def clear_stale_processes(ports: list[int]) -> None:
    """Terminate stale processes recorded in logs/.pids.json or bound to target ports."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    stale_pids: set[int] = set()

    if PIDS_FILE.exists():
        try:
            data = json.loads(PIDS_FILE.read_text(encoding="utf-8"))
            for item in data.get("processes", []):
                pid = int(item.get("pid", 0))
                if pid > 0 and _pid_exists(pid):
                    stale_pids.add(pid)
        except Exception:
            pass
        try:
            PIDS_FILE.unlink()
        except OSError:
            pass

    stale_pids.update(_find_pids_on_ports(ports))
    for pid in sorted(stale_pids):
        print(f"[start_all] Cleaning stale process PID {pid}", flush=True)
        _kill_pid(pid)

    # Wait briefly for sockets to release
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        busy = False
        for port in ports:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.2)
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    busy = True
                    break
        if not busy:
            break
        time.sleep(0.2)


def _write_pids(entries: list[dict[str, Any]]) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_FILE.write_text(json.dumps({"processes": entries}, indent=2) + "\n", encoding="utf-8")


def _wait_for_health(targets: list[tuple[str, int, str, subprocess.Popen]], timeout_sec: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_sec
    pending = {name: (port, path) for name, port, path, _ in targets}
    proc_map = {name: proc for name, _, _, proc in targets}

    with httpx.Client(timeout=1.5) as client:
        while pending and time.monotonic() < deadline:
            for name in list(pending.keys()):
                proc = proc_map[name]
                if proc.poll() is not None:
                    raise RuntimeError(f"Service '{name}' exited prematurely with code {proc.returncode}")
                port, path = pending[name]
                try:
                    resp = client.get(f"http://127.0.0.1:{port}{path}")
                    if resp.status_code == 200:
                        print(f"[start_all] {name:10s} healthy on :{port}{path} -> 200 OK", flush=True)
                        del pending[name]
                except httpx.RequestError:
                    pass
            if pending:
                time.sleep(0.25)

    if pending:
        raise TimeoutError(f"Timed out waiting for health 200 OK on: {pending}")


def _shutdown_processes(processes: list[tuple[str, subprocess.Popen]]) -> None:
    print("\n[start_all] Shutting down all processes...", flush=True)
    for name, proc in reversed(processes):
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    deadline = time.monotonic() + 5.0
    for name, proc in reversed(processes):
        if proc.poll() is None:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                print(f"[start_all] Force killing {name} (PID {proc.pid})", flush=True)
                _kill_pid(proc.pid)

    if PIDS_FILE.exists():
        try:
            PIDS_FILE.unlink()
        except OSError:
            pass
    print("[start_all] Shutdown complete.", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Start CrashLens 5-service sandbox and traffic generator.")
    parser.add_argument("--no-traffic", action="store_true", help="Start services without traffic generator")
    parser.add_argument("--clean-logs", action="store_true", help="Truncate existing logs/*.jsonl on startup")
    args = parser.parse_args()

    def _sigterm_handler(_signum, _frame):
        raise KeyboardInterrupt

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _sigterm_handler)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _sigterm_handler)

    backend_main = ROOT / "backend" / "main.py"
    include_backend = backend_main.exists()
    ports_to_check = [port for _, _, port in SANDBOX_SERVICES]
    if include_backend:
        ports_to_check.append(BACKEND_PORT)

    clear_stale_processes(ports_to_check)

    if args.clean_logs:
        for jsonl in LOGS_DIR.glob("*.jsonl"):
            jsonl.unlink(missing_ok=True)

    processes: list[tuple[str, subprocess.Popen]] = []
    pid_records: list[dict[str, Any]] = []
    health_targets: list[tuple[str, int, str, subprocess.Popen]] = []

    def _spawn(name: str, cmd: list[str], port: int | None = None) -> subprocess.Popen:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, creationflags=creationflags)
        processes.append((name, proc))
        pid_records.append({"name": name, "pid": proc.pid, "port": port})
        return proc

    try:
        for name, module_app, port in SANDBOX_SERVICES:
            cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                module_app,
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ]
            proc = _spawn(name, cmd, port=port)
            health_targets.append((name, port, "/health", proc))

        if include_backend:
            cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "0.0.0.0",
                "--port",
                str(BACKEND_PORT),
                "--log-level",
                "warning",
            ]
            proc = _spawn("backend", cmd, port=BACKEND_PORT)
            health_targets.append(("backend", BACKEND_PORT, "/api/health", proc))

        _write_pids(pid_records)
        _wait_for_health(health_targets, timeout_sec=30.0)

        if not args.no_traffic:
            _spawn("traffic_gen", [sys.executable, "-m", "sandbox.traffic_gen"])
            _write_pids(pid_records)
            print("[start_all] traffic_gen started (POST /checkout@500ms, GET /account@1500ms, GET /catalog@2000ms)", flush=True)

        print("[start_all] All CrashLens sandbox components running. Press Ctrl+C to stop.", flush=True)

        while True:
            for name, proc in processes:
                code = proc.poll()
                if code is not None:
                    raise RuntimeError(f"Child process '{name}' stopped unexpectedly (exit code {code})")
            time.sleep(0.5)

    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"[start_all] Error: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        _shutdown_processes(processes)


if __name__ == "__main__":
    sys.exit(main())
