"""Thread-safe in-memory state store, incident timers, remediation plans, and audit log writer."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
DOCS_DIR = PROJECT_ROOT / "docs-and-runbooks"
GRAPH_PATH = DOCS_DIR / "graph.json"
RUNBOOKS_DIR = DOCS_DIR / "runbooks"
AUDIT_LOG_PATH = LOGS_DIR / "audit.log"

SERVICE_PORTS: dict[str, int] = {
    "gateway": 5001,
    "auth": 5002,
    "order": 5003,
    "inventory": 5004,
    "payment": 5005,
}


def utc_now_iso_ms() -> str:
    """Return current UTC ISO-8601 timestamp with millisecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso_to_epoch(ts_str: str) -> float:
    """Parse an ISO-8601 timestamp (e.g. ...Z) into POSIX seconds."""
    if not ts_str:
        return 0.0
    normalized = ts_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return 0.0


class CrashLensStore:
    """Thread-safe shared state for CrashLens backend."""

    def __init__(self, log_capacity: int = 1000) -> None:
        self._lock = threading.RLock()
        self.logs: deque[dict[str, Any]] = deque(maxlen=log_capacity)
        self.confirmed_graph: dict[str, Any] = self._load_default_graph()
        self.pending_graph: dict[str, Any] | None = None
        self.runbook_chunks: list[dict[str, Any]] = []
        self.plans: dict[str, dict[str, Any]] = {}
        self.incident_state: dict[str, Any] = self._fresh_incident_state()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str]] = set()
        LOGS_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _fresh_incident_state() -> dict[str, Any]:
        return {
            "incident_id": None,
            "active_scenario": None,
            "fault_injected_at": None,
            "fault_injected_epoch": None,
            "diagnosed_at": None,
            "diagnosed_epoch": None,
            "diagnosis_time_sec": None,
            "recovery_time_sec": None,
            "recovered_at": None,
            "last_recovered_epoch": None,
            "reset_at_epoch": None,
            "last_rca": None,
            "last_remediation": None,
        }

    @staticmethod
    def _load_default_graph() -> dict[str, Any]:
        if GRAPH_PATH.exists():
            return json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
        return {"schema_version": "1.0", "nodes": [], "edges": [], "endpoint_map": {}}

    # --- Logs & SSE Subscribers ---

    def append_log(self, event: dict[str, Any], broadcast: bool = True) -> None:
        enriched = dict(event)
        if "ts_epoch" not in enriched:
            enriched["ts_epoch"] = parse_iso_to_epoch(str(enriched.get("ts", "")))
        with self._lock:
            self.logs.append(enriched)
            subscribers = list(self._subscribers) if broadcast else []

        if subscribers:
            svc = str(enriched.get("service", ""))
            for loop, queue, svc_filter in subscribers:
                if svc_filter in ("all", "", svc):
                    try:
                        loop.call_soon_threadsafe(self._enqueue_drop_oldest, queue, enriched)
                    except RuntimeError:
                        pass

    @staticmethod
    def _enqueue_drop_oldest(queue: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def get_logs(
        self,
        service: str = "all",
        limit: int = 100,
        since_epoch: float | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self.logs)
        if service and service != "all":
            items = [e for e in items if e.get("service") == service]
        if since_epoch is not None:
            items = [e for e in items if float(e.get("ts_epoch", 0.0)) >= since_epoch]
        if limit > 0:
            return items[-limit:]
        return items

    def register_sse_subscriber(
        self, loop: asyncio.AbstractEventLoop, service: str = "all", maxsize: int = 500
    ) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        sub = (loop, queue, service or "all")
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unregister_sse_subscriber(
        self, sub: tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str]
    ) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    # --- Graph Management ---

    def get_graph_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "confirmed_graph": json.loads(json.dumps(self.confirmed_graph)),
                "pending_graph": json.loads(json.dumps(self.pending_graph)) if self.pending_graph else None,
                "has_pending": self.pending_graph is not None,
            }

    def set_pending_graph(self, graph_data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.pending_graph = json.loads(json.dumps(graph_data))
            return json.loads(json.dumps(self.pending_graph))

    def confirm_graph(self, graph_data: dict[str, Any] | None = None, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            chosen = graph_data if graph_data is not None else self.pending_graph
            if chosen is None:
                chosen = self.confirmed_graph
            self.confirmed_graph = json.loads(json.dumps(chosen))
            self.pending_graph = None
            if persist:
                GRAPH_PATH.parent.mkdir(parents=True, exist_ok=True)
                GRAPH_PATH.write_text(json.dumps(self.confirmed_graph, indent=2) + "\n", encoding="utf-8")
            return json.loads(json.dumps(self.confirmed_graph))

    # --- Runbook Chunks ---

    def upsert_runbook_chunks(self, file_name: str, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with self._lock:
            self.runbook_chunks = [c for c in self.runbook_chunks if c.get("file_name") != file_name]
            self.runbook_chunks.extend(chunks)
            return list(chunks)

    def get_runbooks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(c) for c in self.runbook_chunks]

    # --- Incident Timers ---

    def start_incident(self, scenario: str) -> dict[str, Any]:
        with self._lock:
            now_epoch = time.time()
            now_iso = utc_now_iso_ms()
            self.incident_state.update(
                {
                    "incident_id": f"inc-{uuid.uuid4().hex[:8]}",
                    "active_scenario": scenario,
                    "fault_injected_at": now_iso,
                    "fault_injected_epoch": now_epoch,
                    "diagnosed_at": None,
                    "diagnosed_epoch": None,
                    "diagnosis_time_sec": None,
                    "recovery_time_sec": None,
                    "recovered_at": None,
                    "last_rca": None,
                    "last_remediation": None,
                }
            )
            return dict(self.incident_state)

    def record_diagnosis(self, rca_result: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            now_epoch = time.time()
            now_iso = utc_now_iso_ms()
            injected_epoch = self.incident_state.get("fault_injected_epoch")
            diag_sec = round(max(0.001, now_epoch - float(injected_epoch)), 3) if injected_epoch else 0.0
            self.incident_state["diagnosed_at"] = now_iso
            self.incident_state["diagnosed_epoch"] = now_epoch
            self.incident_state["diagnosis_time_sec"] = diag_sec
            self.incident_state["last_rca"] = rca_result
            return {"diagnosed_at": now_iso, "diagnosis_time_sec": diag_sec}

    def record_recovery(self, recovery_sec: float, remediation_summary: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            now_epoch = time.time()
            now_iso = utc_now_iso_ms()
            self.incident_state["recovery_time_sec"] = round(float(recovery_sec), 3)
            self.incident_state["recovered_at"] = now_iso
            self.incident_state["last_recovered_epoch"] = now_epoch
            self.incident_state["active_scenario"] = None
            self.incident_state["last_remediation"] = remediation_summary
            return dict(self.incident_state)

    def reset_incident_state(self) -> dict[str, Any]:
        with self._lock:
            now_epoch = time.time()
            fresh = self._fresh_incident_state()
            fresh["reset_at_epoch"] = now_epoch
            self.incident_state = fresh
            for plan in self.plans.values():
                if plan.get("status") == "pending":
                    plan["status"] = "expired"
            return dict(self.incident_state)

    def get_incident_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.incident_state)

    # --- Remediation Plans ---

    def save_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.plans[plan["plan_id"]] = plan
            return dict(plan)

    def get_plan(self, plan_id: str) -> dict[str, Any] | None:
        with self._lock:
            plan = self.plans.get(plan_id)
            return dict(plan) if plan else None

    def update_plan(self, plan_id: str, **updates: Any) -> dict[str, Any] | None:
        with self._lock:
            plan = self.plans.get(plan_id)
            if plan is None:
                return None
            plan.update(updates)
            return dict(plan)

    # --- Audit Log (Append-Only JSONL) ---

    def append_audit(
        self,
        event_type: str,
        details: dict[str, Any] | None = None,
        actor: str = "system",
        outcome: str = "ok",
    ) -> dict[str, Any]:
        record = {
            "id": f"aud-{uuid.uuid4().hex[:8]}",
            "ts": utc_now_iso_ms(),
            "event_type": event_type,
            "actor": actor,
            "outcome": outcome,
            **(details or {}),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with AUDIT_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        return record

    def read_audit_log(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            if not AUDIT_LOG_PATH.exists():
                return []
            lines = AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines()
        entries: list[dict[str, Any]] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries[-limit:] if limit > 0 else entries


store = CrashLensStore()
