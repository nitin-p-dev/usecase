"""CrashLens FastAPI Backend (:8000) — Live Observability, Ingestion, RCA, and HITL Remediation API."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from backend.ingestion import (
    ingest_diagram,
    load_default_runbooks,
    parse_runbook_bytes,
    validate_graph_topology,
)
from backend.llm_client import get_llm_status, verify_llm_connection
from backend.llm_explainer import explain_rca
from backend.log_tailer import LogTailer
from backend.rca_engine import run_rca
from backend.remediation import (
    approve_and_execute_plan,
    create_remediation_plan,
    get_plan_preview,
)
from backend.store import SERVICE_PORTS, store, utc_now_iso_ms

CHAOS_SCENARIOS: dict[str, dict[str, Any]] = {
    "pool_exhaust": {
        "service": "inventory",
        "method": "POST",
        "url": f"http://127.0.0.1:{SERVICE_PORTS['inventory']}/admin/fault/pool_exhaust",
        "json": None,
    },
    "bad_config": {
        "service": "payment",
        "method": "POST",
        "url": f"http://127.0.0.1:{SERVICE_PORTS['payment']}/admin/fault/bad_config",
        "json": None,
    },
    "auth_latency": {
        "service": "auth",
        "method": "POST",
        "url": f"http://127.0.0.1:{SERVICE_PORTS['auth']}/admin/fault/latency",
        "json": {"delay_ms": 3500},
    },
    "order_kill": {
        "service": "order",
        "method": "POST",
        "url": f"http://127.0.0.1:{SERVICE_PORTS['order']}/admin/fault/kill",
        "json": None,
    },
}

tailer = LogTailer(store=store)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_default_runbooks(store)
    await verify_llm_connection(force=True)
    tailer.start()
    try:
        yield
    finally:
        await tailer.stop()


app = FastAPI(title="CrashLens (Team Nexus) RCA & Remediation API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChaosInjectRequest(BaseModel):
    scenario: str


class ApprovalRequest(BaseModel):
    approval_token: str = ""
    approved_by: str = ""
    plan_hash: str = ""
    preview_ack: bool = False


class ProbeRequest(BaseModel):
    route: str = "/checkout"


@app.get("/health")
async def root_health():
    return {"service": "backend", "status": "healthy"}


@app.post("/api/probe")
async def probe_gateway_route(payload: ProbeRequest | None = Body(default=None)):
    route = (payload.route if payload else "/checkout").strip()
    if not route.startswith("/"):
        route = "/" + route
    allowed_routes = {
        "/checkout": ("POST", {"item_id": "sku-ps5-01", "qty": 1, "amount": 499.99}),
        "/account": ("GET", None),
        "/catalog": ("GET", None),
    }
    if route not in allowed_routes:
        raise HTTPException(status_code=400, detail=f"Unsupported probe route '{route}'. Expected /checkout, /account, or /catalog")

    method, json_body = allowed_routes[route]
    url = f"http://127.0.0.1:{SERVICE_PORTS['gateway']}{route}"
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            if method == "POST":
                resp = await client.post(url, json=json_body)
            else:
                resp = await client.get(url)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        body_preview = resp.text[:280]
        return {
            "route": route,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "ok": 200 <= resp.status_code < 400,
            "body_preview": body_preview,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "route": route,
            "status_code": 0,
            "latency_ms": latency_ms,
            "ok": False,
            "body_preview": str(exc)[:280],
        }


@app.get("/api/health")
async def api_health():
    services: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=1.5) as client:
        for svc, port in SERVICE_PORTS.items():
            url = f"http://127.0.0.1:{port}/health"
            t0 = time.perf_counter()
            try:
                resp = await client.get(url)
                probe_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                data = resp.json()
                services[svc] = {
                    **data,
                    "port": port,
                    "http_status": resp.status_code,
                    "probe_latency_ms": probe_ms,
                }
            except Exception as exc:
                probe_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                services[svc] = {
                    "service": svc,
                    "port": port,
                    "status": "unreachable",
                    "http_status": 0,
                    "active_faults": [],
                    "config_version": "unknown",
                    "error_rate": 1.0,
                    "avg_latency_ms": probe_ms,
                    "probe_latency_ms": probe_ms,
                    "error": str(exc),
                }

    llm_status = await get_llm_status()
    return {
        "backend": {"service": "backend", "port": 8000, "status": "healthy", "ts": utc_now_iso_ms()},
        "services": services,
        "incident_state": store.get_incident_state(),
        **llm_status,
    }


@app.get("/api/logs/stream")
async def stream_logs(service: str = Query(default="all")):
    loop = asyncio.get_running_loop()
    sub = store.register_sse_subscriber(loop, service=service)
    _, queue, _ = sub

    async def event_generator():
        seen_ids: set[str] = set()
        try:
            initial = store.get_logs(service=service, limit=100)
            for evt in initial:
                eid = str(evt.get("id", ""))
                if eid:
                    seen_ids.add(eid)
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

            while True:
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=10.0)
                    eid = str(evt.get("id", ""))
                    if eid and eid in seen_ids:
                        continue
                    if eid:
                        seen_ids.add(eid)
                        if len(seen_ids) > 2000:
                            seen_ids.clear()
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            store.unregister_sse_subscriber(sub)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/graph")
async def get_graph():
    return store.get_graph_state()


@app.post("/api/ingest/diagram")
async def post_ingest_diagram(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        result = await ingest_diagram(
            store=store,
            raw_bytes=raw,
            file_name=file.filename or "diagram.png",
            content_type=file.content_type or "image/png",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store.append_audit(
        "diagram_ingested",
        {
            "file_name": result["file_name"],
            "extraction_mode": result["extraction_mode"],
            "llm_model": result.get("llm_model"),
            "llm_error": result.get("llm_error"),
            "confirmed": False,
        },
    )
    return result


@app.post("/api/graph/confirm")
async def confirm_graph_endpoint(payload: dict[str, Any] | None = Body(default=None)):
    candidate = None
    if payload:
        candidate = payload.get("graph") if "graph" in payload else payload
        if not candidate:
            candidate = None

    if candidate is not None:
        try:
            validated = validate_graph_topology(candidate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        confirmed = store.confirm_graph(validated, persist=True)
    else:
        confirmed = store.confirm_graph(None, persist=True)

    store.append_audit(
        "graph_confirmed",
        {"node_count": len(confirmed.get("nodes", [])), "edge_count": len(confirmed.get("edges", []))},
    )
    return {"status": "confirmed", "graph": confirmed}


@app.get("/api/runbooks")
async def get_runbooks():
    chunks = store.get_runbooks()
    return {"count": len(chunks), "chunks": chunks}


@app.post("/api/ingest/runbook")
async def post_ingest_runbook(file: UploadFile = File(...)):
    file_name = file.filename or "uploaded_runbook.pdf"
    raw = await file.read()
    chunks = parse_runbook_bytes(raw, file_name)
    if not chunks:
        raise HTTPException(status_code=400, detail=f"No readable text extracted from '{file_name}'")
    stored = store.upsert_runbook_chunks(file_name, chunks)
    store.append_audit(
        "runbook_ingested",
        {"file_name": file_name, "chunk_count": len(stored)},
    )
    return {"status": "ingested", "file_name": file_name, "chunk_count": len(stored), "chunks": stored}


@app.post("/api/chaos/inject")
async def inject_chaos(payload: ChaosInjectRequest):
    scenario = payload.scenario.strip()
    if scenario not in CHAOS_SCENARIOS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown scenario '{scenario}'. Valid options: {sorted(CHAOS_SCENARIOS.keys())}",
        )

    spec = CHAOS_SCENARIOS[scenario]
    inc = store.start_incident(scenario)

    async with httpx.AsyncClient(timeout=5.0) as client:
        if spec["json"] is not None:
            resp = await client.post(spec["url"], json=spec["json"])
        else:
            resp = await client.post(spec["url"])
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"Sandbox fault endpoint returned {resp.status_code}")
        sandbox_resp = resp.json()

    await tailer.poll_once(broadcast=True)
    store.append_audit(
        "chaos_injected",
        {
            "incident_id": inc["incident_id"],
            "scenario": scenario,
            "target_service": spec["service"],
            "fault_injected_at": inc["fault_injected_at"],
        },
    )
    return {
        "status": "injected",
        "incident_id": inc["incident_id"],
        "scenario": scenario,
        "target_service": spec["service"],
        "fault_injected_at": inc["fault_injected_at"],
        "sandbox_response": sandbox_resp,
    }


@app.post("/api/system/reset")
async def reset_system():
    clear_endpoints = [
        ("auth", f"http://127.0.0.1:{SERVICE_PORTS['auth']}/admin/fault/clear"),
        ("order", f"http://127.0.0.1:{SERVICE_PORTS['order']}/admin/fault/clear"),
        ("inventory", f"http://127.0.0.1:{SERVICE_PORTS['inventory']}/admin/fault/clear"),
        ("payment", f"http://127.0.0.1:{SERVICE_PORTS['payment']}/admin/config/rollback"),
    ]
    clear_results: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=5.0) as client:
        responses = await asyncio.gather(
            *(client.post(url) for _, url in clear_endpoints),
            return_exceptions=True,
        )
        for (svc, _), res in zip(clear_endpoints, responses):
            if isinstance(res, Exception):
                clear_results[svc] = {"status_code": 0, "error": str(res)}
            else:
                clear_results[svc] = {"status_code": res.status_code, "body": res.json()}

        # Verify all 5 /health + /checkout return 200 OK
        health_checks: dict[str, int] = {}
        checkout_status = 0
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            health_resps = await asyncio.gather(
                *(client.get(f"http://127.0.0.1:{port}/health") for port in SERVICE_PORTS.values()),
                return_exceptions=True,
            )
            for svc, hr in zip(SERVICE_PORTS.keys(), health_resps):
                health_checks[svc] = 0 if isinstance(hr, Exception) else hr.status_code
            try:
                cr = await client.post(
                    f"http://127.0.0.1:{SERVICE_PORTS['gateway']}/checkout",
                    json={"item_id": "sku-ps5-01", "qty": 1, "amount": 499.99},
                )
                checkout_status = cr.status_code
            except Exception:
                checkout_status = 0
            if all(v == 200 for v in health_checks.values()) and checkout_status == 200:
                break
            await asyncio.sleep(0.15)

    await tailer.reset_state()
    incident_state = store.reset_incident_state()
    store.append_audit(
        "system_reset",
        {"health_checks": health_checks, "checkout_status": checkout_status},
    )
    return {
        "status": "reset_complete",
        "cleared": clear_results,
        "health_checks": health_checks,
        "checkout_status": checkout_status,
        "incident_state": incident_state,
    }


@app.post("/api/rca/run")
async def run_rca_endpoint():
    await tailer.poll_once(broadcast=False)
    rca = await run_rca(store)
    explanation = await explain_rca(rca)
    rca["explanation"] = explanation
    rca["llm_used"] = bool(explanation.get("llm_used", False))
    rca["llm_model"] = explanation.get("llm_model")
    rca["llm_latency_ms"] = explanation.get("llm_latency_ms")

    timing = store.record_diagnosis(rca)
    rca["diagnosed_at"] = timing["diagnosed_at"]
    rca["diagnosis_time_sec"] = timing["diagnosis_time_sec"]

    plan = await create_remediation_plan(store, rca)
    rca["remediation_plan"] = (
        {
            "plan_id": plan["plan_id"],
            "action_type": plan["action_type"],
            "target_service": plan["target_service"],
            "status": plan["status"],
            "plan_hash": plan["plan_hash"],
            "expires_at": plan["expires_at"],
        }
        if plan
        else None
    )
    store.incident_state["last_rca"] = rca

    store.append_audit(
        "rca_completed",
        {
            "incident_id": rca.get("incident_id"),
            "verdict": rca.get("verdict"),
            "root_cause_service": (rca.get("root_cause") or {}).get("service"),
            "diagnosis_time_sec": rca.get("diagnosis_time_sec"),
            "plan_id": plan["plan_id"] if plan else None,
        },
    )
    return rca


@app.get("/api/remediation/{plan_id}/preview")
async def preview_remediation(plan_id: str):
    preview = get_plan_preview(store, plan_id)
    if preview is None:
        raise HTTPException(status_code=404, detail=f"Remediation plan '{plan_id}' not found")
    return preview


@app.post("/api/remediation/{plan_id}/approve")
async def approve_remediation(plan_id: str, payload: ApprovalRequest | None = Body(default=None)):
    req = payload or ApprovalRequest()
    status_code, body = await approve_and_execute_plan(
        store=store,
        plan_id=plan_id,
        approval_token=req.approval_token,
        approved_by=req.approved_by,
        plan_hash=req.plan_hash,
        preview_ack=req.preview_ack,
    )
    return JSONResponse(status_code=status_code, content=body)


@app.get("/api/audit")
async def get_audit(limit: int = Query(default=200, ge=1, le=2000)):
    entries = store.read_audit_log(limit=limit)
    return {"count": len(entries), "entries": entries}


@app.get("/api/report/export")
async def export_report(format: str = Query(default="json")):
    inc = store.get_incident_state()
    last_rca = inc.get("last_rca")
    last_rem = inc.get("last_remediation")
    audit = store.read_audit_log(limit=100)

    report = {
        "generated_at": utc_now_iso_ms(),
        "incident_id": inc.get("incident_id"),
        "active_scenario": inc.get("active_scenario"),
        "timings": {
            "fault_injected_at": inc.get("fault_injected_at"),
            "diagnosed_at": inc.get("diagnosed_at"),
            "diagnosis_time_sec": inc.get("diagnosis_time_sec"),
            "recovered_at": inc.get("recovered_at"),
            "recovery_time_sec": inc.get("recovery_time_sec"),
        },
        "rca": last_rca,
        "remediation": last_rem,
        "audit_trail": audit,
    }

    if format.lower() == "md":
        rc = (last_rca or {}).get("root_cause") or {}
        blast = (last_rca or {}).get("blast_radius") or {}
        timeline = (last_rca or {}).get("timeline") or []
        evidence = (last_rca or {}).get("evidence") or []
        refs = (last_rca or {}).get("runbook_refs") or []

        lines = [
            f"# CrashLens Post-Incident Report ({report['incident_id'] or 'N/A'})",
            "",
            f"- **Generated At:** {report['generated_at']}",
            f"- **Fault Injected At:** {inc.get('fault_injected_at') or 'N/A'}",
            f"- **Diagnosis Time (s):** {inc.get('diagnosis_time_sec')}",
            f"- **Recovery Time (s):** {inc.get('recovery_time_sec')}",
            "",
            "## Root Cause Analysis",
            f"- **Verdict:** {(last_rca or {}).get('verdict', 'N/A')}",
            f"- **Root Cause Service:** {rc.get('service', 'N/A')} (score={rc.get('score', 'N/A')})",
            f"- **Summary:** {((last_rca or {}).get('explanation') or {}).get('summary', 'N/A')}",
            "",
            "## Causal Propagation Timeline",
        ]
        for step in timeline:
            lines.append(
                f"- `T+{step['delta_sec']}s` **{step['service']}** ({step['role']}): {step['sample_msg']}"
            )
        lines.extend(
            [
                "",
                "## Blast Radius",
                f"- **Affected Services:** {', '.join(blast.get('affected_services', [])) or 'none'}",
                f"- **Impacted Routes:** {', '.join(blast.get('impacted_routes', [])) or 'none'}",
                f"- **Unaffected Routes:** {', '.join(blast.get('unaffected_routes', [])) or 'none'}",
                "",
                "## Evidence Citations",
            ]
        )
        for ev in evidence:
            lines.append(f"- `{ev['log_id']}` [{ev['service']}] ({ev['ts']}): {ev['msg']}")
        lines.extend(["", "## Runbook References"])
        for rb in refs:
            lines.append(f"- **{rb['file_name']}** p.{rb['page']} (`{rb['action_type']}`): `{rb['regex_signature']}`")
        lines.extend(["", "## Approval & Recovery Proof"])
        if last_rem:
            lines.append(
                f"- **Plan ID:** `{last_rem.get('plan_id')}` | **Approved By:** {last_rem.get('approved_by')} "
                f"| **Action:** `{last_rem.get('action_type')}` | **Verified:** "
                f"{(last_rem.get('recovery_verification') or {}).get('verified')} "
                f"({(last_rem.get('recovery_verification') or {}).get('consecutive_passes')}/3 passes)"
            )
        else:
            lines.append("- No remediation executed yet.")

        return PlainTextResponse(content="\n".join(lines) + "\n", media_type="text/markdown")

    return report


if __name__ == "__main__":
    port = int(os.environ.get("PORT", os.environ.get("BACKEND_PORT", "8000")))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
