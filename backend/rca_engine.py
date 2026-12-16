"""Deterministic-first, callee-first Root Cause Analysis engine."""

from __future__ import annotations

import re
import time
import uuid
from collections import defaultdict, deque
from typing import Any

import httpx
import networkx as nx

from backend.store import SERVICE_PORTS, CrashLensStore, parse_iso_to_epoch, utc_now_iso_ms

CALLEE_GRACE_SEC = 1.0
LATENCY_ANOMALY_MS = 1500.0
CORE_SERVICES = ("gateway", "auth", "order", "inventory", "payment")

FAULT_CUE_PATTERNS = (
    "latency breach",
    "token verification slow",
    "pool exhausted",
    "semaphore timeout",
    "payment_timeout_ms=0",
    "config v2",
    "order service unhealthy",
    "kill fault",
    "token_expiry",
    "401 unauthorized",
)

NOT_CHECKED_ITEMS = [
    "External DNS / ISP routing",
    "Host kernel TCP socket buffers",
    "Physical disk / NVMe SMART telemetry",
    "Client browser network stack and TLS cache",
]


def _compile_signature(pattern: str) -> re.Pattern[str] | None:
    if not pattern or not pattern.strip():
        return None
    try:
        return re.compile(pattern.strip(), re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(pattern.strip()), re.IGNORECASE)


def _match_runbooks(
    service: str, events: list[dict[str, Any]], runbook_chunks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return runbook chunks whose signature matches any anomaly message on `service`."""
    matches: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for chunk in runbook_chunks:
        sig = str(chunk.get("regex_signature", "")).strip()
        regex = _compile_signature(sig)
        if regex is None:
            continue
        chunk_svc = str(chunk.get("service", "")).lower()
        for evt in events:
            msg = str(evt.get("msg", ""))
            if regex.search(msg):
                # Prefer exact service match if chunk specifies a known service
                if chunk_svc in CORE_SERVICES and chunk_svc != service:
                    continue
                cid = str(chunk.get("id", chunk.get("file_name")))
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    matches.append(chunk)
                break
    return matches


def _is_fault_warn(evt: dict[str, Any], compiled_sigs: list[re.Pattern[str]]) -> bool:
    if str(evt.get("level", "")).upper() != "WARN":
        return False
    msg = str(evt.get("msg", ""))
    lower = msg.lower()
    if any(cue in lower for cue in FAULT_CUE_PATTERNS):
        return True
    return any(rx.search(msg) for rx in compiled_sigs)


def _build_di_graph(graph_data: dict[str, Any]) -> nx.DiGraph:
    g = nx.DiGraph()
    for node in graph_data.get("nodes", []):
        nid = str(node.get("id", ""))
        if nid:
            g.add_node(nid, **node)
    for edge in graph_data.get("edges", []):
        src = str(edge.get("source", ""))
        dst = str(edge.get("target", ""))
        if src and dst:
            g.add_edge(src, dst, **edge)
    return g


async def _fetch_live_health_snapshot() -> dict[str, dict[str, Any]]:
    snapshot: dict[str, dict[str, Any]] = {}
    async with httpx.AsyncClient(timeout=1.0) as client:
        for svc, port in SERVICE_PORTS.items():
            url = f"http://127.0.0.1:{port}/health"
            try:
                resp = await client.get(url)
                data = resp.json()
                data["http_status"] = resp.status_code
                snapshot[svc] = data
            except Exception as exc:
                snapshot[svc] = {
                    "service": svc,
                    "status": "unreachable",
                    "http_status": 0,
                    "error": str(exc),
                }
    return snapshot


def _compute_blast_radius(
    root_service: str,
    graph: nx.DiGraph,
    endpoint_map: dict[str, Any],
    live_health: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    # Reverse BFS along callee -> caller edges
    rev = graph.reverse(copy=True)
    visited: list[str] = []
    seen: set[str] = set()
    q: deque[str] = deque([root_service])
    seen.add(root_service)

    while q:
        curr = q.popleft()
        visited.append(curr)
        for neighbor in sorted(rev.neighbors(curr)):
            if neighbor not in seen:
                seen.add(neighbor)
                q.append(neighbor)

    affected_services = [s for s in visited if s in CORE_SERVICES or s in graph.nodes]
    unaffected_services = [s for s in CORE_SERVICES if s not in affected_services]

    affected_set = set(affected_services)
    impacted_routes: list[str] = []
    unaffected_routes: list[str] = []

    for route, meta in endpoint_map.items():
        entry_svc = str(meta.get("entry_service", "gateway"))
        direct_deps = list(meta.get("dependencies") or [])
        transitive = set(meta.get("transitive_dependencies") or [])
        for dep in direct_deps:
            transitive.add(dep)
            if dep in graph:
                transitive.update(nx.descendants(graph, dep))

        is_impacted = (root_service == entry_svc) or bool(transitive & affected_set)
        if is_impacted:
            impacted_routes.append(route)
        else:
            unaffected_routes.append(route)

    return {
        "root_service": root_service,
        "affected_services": affected_services,
        "unaffected_services": unaffected_services,
        "impacted_routes": impacted_routes,
        "unaffected_routes": unaffected_routes,
        "live_health_snapshot": live_health,
    }


async def run_rca(store: CrashLensStore) -> dict[str, Any]:
    """Execute deterministic callee-first RCA over current logs, confirmed graph, and runbooks."""
    t_start = time.perf_counter()
    inc = store.get_incident_state()
    graph_data = store.get_graph_state()["confirmed_graph"]
    graph = _build_di_graph(graph_data)
    runbook_chunks = store.get_runbooks()

    compiled_sigs = [
        rx for rx in (_compile_signature(str(c.get("regex_signature", ""))) for c in runbook_chunks) if rx is not None
    ]

    now_epoch = time.time()
    floor_epoch = max(float(inc.get("reset_at_epoch") or 0.0), float(inc.get("last_recovered_epoch") or 0.0))
    if inc.get("fault_injected_epoch"):
        window_start_epoch = max(float(inc["fault_injected_epoch"]) - 5.0, floor_epoch)
    else:
        window_start_epoch = max(now_epoch - 90.0, floor_epoch)

    window_events = store.get_logs(service="all", limit=1000, since_epoch=window_start_epoch)

    # Group events by service
    by_service: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for evt in window_events:
        svc = str(evt.get("service", ""))
        if svc:
            by_service[svc].append(evt)

    # Step 1: Onset Detection with Debounce
    service_stats: dict[str, dict[str, Any]] = {}
    total_anomaly_evidence = 0

    for svc, events in by_service.items():
        events_sorted = sorted(events, key=lambda e: float(e.get("ts_epoch") or parse_iso_to_epoch(str(e.get("ts", "")))))
        healthy_events = [
            e
            for e in events_sorted
            if str(e.get("level", "")).upper() == "INFO"
            and int(e.get("status", 200)) < 400
            and float(e.get("latency_ms", 0.0)) <= LATENCY_ANOMALY_MS
        ]
        err_events = [
            e
            for e in events_sorted
            if str(e.get("level", "")).upper() in ("ERROR", "CRITICAL")
            or int(e.get("status", 200)) >= 500
            or int(e.get("status", 200)) == 401
        ]
        warn_fault_events = [e for e in events_sorted if _is_fault_warn(e, compiled_sigs)]
        latency_events = [e for e in events_sorted if float(e.get("latency_ms", 0.0)) > LATENCY_ANOMALY_MS]

        combined_err_signals = sorted(
            {e["id"]: e for e in (err_events + warn_fault_events)}.values(),
            key=lambda e: float(e.get("ts_epoch") or 0.0),
        )

        has_critical_or_sig = any(
            str(e.get("level", "")).upper() == "CRITICAL" or any(rx.search(str(e.get("msg", ""))) for rx in compiled_sigs)
            for e in combined_err_signals
        )

        # Debounce: ignore isolated 1-off noise if healthy baseline exists, unless CRITICAL/runbook signature or >=2
        error_onset_evt = None
        if len(combined_err_signals) >= 2 or (len(combined_err_signals) >= 1 and (has_critical_or_sig or not healthy_events)):
            error_onset_evt = combined_err_signals[0]

        latency_onset_evt = latency_events[0] if latency_events else None

        onset_candidates = [e for e in (error_onset_evt, latency_onset_evt) if e is not None]
        if not onset_candidates:
            continue

        onset_evt = min(onset_candidates, key=lambda e: float(e.get("ts_epoch") or 0.0))
        anomaly_map = {e["id"]: e for e in (combined_err_signals + latency_events)}
        anomalies = sorted(anomaly_map.values(), key=lambda e: float(e.get("ts_epoch") or 0.0))
        total_anomaly_evidence += len(anomalies)

        matched_rbs = _match_runbooks(svc, anomalies, runbook_chunks)
        service_stats[svc] = {
            "service": svc,
            "onset_epoch": float(onset_evt.get("ts_epoch") or 0.0),
            "onset_ts": str(onset_evt.get("ts", "")),
            "error_onset_ts": str(error_onset_evt.get("ts", "")) if error_onset_evt else None,
            "latency_onset_ts": str(latency_onset_evt.get("ts", "")) if latency_onset_evt else None,
            "onset_msg": str(onset_evt.get("msg", "")),
            "error_count": len(err_events),
            "anomaly_count": len(anomalies),
            "anomalies": anomalies,
            "matched_runbooks": matched_rbs,
        }

    live_health = await _fetch_live_health_snapshot()

    # Step 3 Abstention Guardrail
    if not service_stats or total_anomaly_evidence < 2:
        diag_sec = round(time.perf_counter() - t_start, 3)
        return {
            "incident_id": inc.get("incident_id") or f"inc-{uuid.uuid4().hex[:8]}",
            "verdict": "inconclusive",
            "status": "healthy_or_inconclusive",
            "diagnosis_time_sec": diag_sec,
            "diagnosed_at": utc_now_iso_ms(),
            "fault_injected_at": inc.get("fault_injected_at"),
            "root_cause": None,
            "candidates": [],
            "ruled_out": [],
            "timeline": [],
            "blast_radius": {
                "root_service": None,
                "affected_services": [],
                "unaffected_services": list(CORE_SERVICES),
                "impacted_routes": [],
                "unaffected_routes": list(graph_data.get("endpoint_map", {}).keys()),
                "live_health_snapshot": live_health,
            },
            "evidence": [],
            "runbook_refs": [],
            "not_checked": list(NOT_CHECKED_ITEMS),
            "summary": "System appears healthy; insufficient anomaly evidence for root cause attribution.",
        }

    # Step 2: Callee-First Causal Pruning (A -> B means A calls B)
    surviving: list[dict[str, Any]] = []
    ruled_out: list[dict[str, Any]] = []

    for svc, st in service_stats.items():
        svc_onset = st["onset_epoch"]
        failing_callee: dict[str, Any] | None = None

        if svc in graph:
            direct_callees = list(graph.successors(svc))
            transitive_callees = [c for c in nx.descendants(graph, svc) if c not in direct_callees]
            ordered_callees = direct_callees + transitive_callees

            qualifying = []
            for callee in ordered_callees:
                c_stat = service_stats.get(callee)
                if c_stat is not None and c_stat["onset_epoch"] <= svc_onset + CALLEE_GRACE_SEC:
                    is_direct = callee in direct_callees
                    qualifying.append((0 if is_direct else 1, c_stat["onset_epoch"], c_stat))

            if qualifying:
                qualifying.sort(key=lambda item: (item[0], item[1]))
                failing_callee = qualifying[0][2]

        if failing_callee is not None:
            ruled_out.append(
                {
                    "service": svc,
                    "onset_ts": st["onset_ts"],
                    "onset_epoch": st["onset_epoch"],
                    "error_count": st["error_count"],
                    "anomaly_count": st["anomaly_count"],
                    "reason": (
                        f"Downstream symptom reacting to failing dependency "
                        f"{failing_callee['service']} (T0={failing_callee['onset_ts']})"
                    ),
                    "failing_dependency": failing_callee["service"],
                }
            )
        else:
            surviving.append(st)

    # Defensive fallback if a cycle pruned everything (should never occur in DAG)
    if not surviving:
        earliest = min(service_stats.values(), key=lambda s: s["onset_epoch"])
        surviving = [earliest]
        ruled_out = [r for r in ruled_out if r["service"] != earliest["service"]]

    # Step 3: Deterministic Ranking & Scoring (50% onset, 30% runbook match, 20% template/log rarity)
    min_onset = min(s["onset_epoch"] for s in surviving)
    max_onset = max(s["onset_epoch"] for s in surviving)
    span = max(1.0, max_onset - min_onset)
    min_all_anomalies = min(s["anomaly_count"] for s in service_stats.values())

    ranked_candidates: list[dict[str, Any]] = []
    for st in surviving:
        onset_norm = 1.0 if len(surviving) == 1 else max(0.0, 1.0 - (st["onset_epoch"] - min_onset) / span)
        rb_norm = 1.0 if st["matched_runbooks"] else 0.0
        rarity_norm = min(1.0, float(min_all_anomalies) / max(1, st["anomaly_count"]))

        score = round(0.50 * onset_norm + 0.30 * rb_norm + 0.20 * rarity_norm, 4)
        primary_rb = st["matched_runbooks"][0] if st["matched_runbooks"] else None

        ranked_candidates.append(
            {
                "service": st["service"],
                "score": score,
                "score_breakdown": {
                    "onset": round(0.50 * onset_norm, 4),
                    "runbook_match": round(0.30 * rb_norm, 4),
                    "rarity": round(0.20 * rarity_norm, 4),
                },
                "onset_ts": st["onset_ts"],
                "onset_epoch": st["onset_epoch"],
                "error_onset_ts": st["error_onset_ts"],
                "latency_onset_ts": st["latency_onset_ts"],
                "error_count": st["error_count"],
                "log_count": st["anomaly_count"],
                "matched_signatures": [rb.get("regex_signature") for rb in st["matched_runbooks"]],
                "action_type": primary_rb.get("action_type") if primary_rb else None,
                "runbook_file": primary_rb.get("file_name") if primary_rb else None,
            }
        )

    ranked_candidates.sort(key=lambda c: (-c["score"], c["onset_epoch"], c["log_count"], c["service"]))
    for idx, cand in enumerate(ranked_candidates, start=1):
        cand["rank"] = idx

    top = ranked_candidates[0]
    root_svc = top["service"]

    # Causal Propagation Timeline Waterfall
    global_t0 = min(s["onset_epoch"] for s in service_stats.values())
    timeline: list[dict[str, Any]] = []
    for st in sorted(service_stats.values(), key=lambda s: (s["onset_epoch"], s["service"])):
        svc_name = st["service"]
        role = "root_cause" if svc_name == root_svc else ("loud_edge_symptom" if svc_name == "gateway" else "cascade_symptom")
        timeline.append(
            {
                "service": svc_name,
                "ts": st["onset_ts"],
                "delta_sec": round(max(0.0, st["onset_epoch"] - global_t0), 3),
                "role": role,
                "error_count": st["error_count"],
                "anomaly_count": st["anomaly_count"],
                "sample_msg": st["onset_msg"],
            }
        )

    # Step 4: Reverse-BFS Blast Radius
    blast_radius = _compute_blast_radius(
        root_service=root_svc,
        graph=graph,
        endpoint_map=graph_data.get("endpoint_map", {}),
        live_health=live_health,
    )

    # Step 5: Citations (root cause evidence first + sample downstream cascade evidence)
    root_anomalies = service_stats[root_svc]["anomalies"]
    evidence_items: list[dict[str, Any]] = []
    seen_ev_ids: set[str] = set()

    def _add_ev(evt: dict[str, Any]) -> None:
        eid = str(evt.get("id", ""))
        if eid and eid not in seen_ev_ids:
            seen_ev_ids.add(eid)
            evidence_items.append(
                {
                    "log_id": eid,
                    "ts": evt.get("ts"),
                    "service": evt.get("service"),
                    "level": evt.get("level"),
                    "msg": evt.get("msg"),
                    "template": evt.get("template_str", evt.get("msg")),
                    "template_id": evt.get("template_id", ""),
                    "trace_id": evt.get("trace_id"),
                    "route": evt.get("route"),
                    "status": evt.get("status"),
                    "latency_ms": evt.get("latency_ms"),
                }
            )

    for evt in root_anomalies[:5]:
        _add_ev(evt)
    for ro in ruled_out:
        svc_anoms = service_stats[ro["service"]]["anomalies"]
        if svc_anoms:
            _add_ev(svc_anoms[0])

    runbook_refs = []
    for rb in service_stats[root_svc]["matched_runbooks"]:
        runbook_refs.append(
            {
                "chunk_id": rb.get("id"),
                "file_name": rb.get("file_name"),
                "page": rb.get("page"),
                "section": rb.get("section"),
                "service": rb.get("service"),
                "regex_signature": rb.get("regex_signature"),
                "action_type": rb.get("action_type"),
                "excerpt": str(rb.get("text", ""))[:360],
            }
        )

    return {
        "incident_id": inc.get("incident_id") or f"inc-{uuid.uuid4().hex[:8]}",
        "verdict": "identified",
        "status": "diagnosed",
        "diagnosed_at": utc_now_iso_ms(),
        "fault_injected_at": inc.get("fault_injected_at"),
        "root_cause": {
            "service": root_svc,
            "score": top["score"],
            "onset_ts": top["onset_ts"],
            "error_count": top["error_count"],
            "log_count": top["log_count"],
            "matched_signature": top["matched_signatures"][0] if top["matched_signatures"] else None,
            "action_type": top["action_type"],
            "runbook_file": top["runbook_file"],
        },
        "candidates": ranked_candidates,
        "ruled_out": sorted(ruled_out, key=lambda r: r["onset_epoch"]),
        "timeline": timeline,
        "blast_radius": blast_radius,
        "evidence": evidence_items,
        "runbook_refs": runbook_refs,
        "not_checked": list(NOT_CHECKED_ITEMS),
    }
