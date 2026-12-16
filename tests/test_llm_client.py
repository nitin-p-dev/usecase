"""Verification tests for Gemini Interactions API client, health probe, grounded RCA, and diagram fallback."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend import llm_client
from backend.main import app


ROOT = Path(__file__).resolve().parent.parent
DIAG_PATH = ROOT / "docs-and-runbooks" / "diagrams" / "architecture.png"


def _start_stub_server(handler_fn):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8")) if raw else {}
            status_code, body = handler_fn(self.path, dict(self.headers), payload)
            data = json.dumps(body).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_extract_text_variants():
    assert llm_client.extract_text_from_response({"outputs": [{"text": "OK"}]}) == "OK"
    assert llm_client.extract_text_from_response({"output": {"content": [{"text": "Reply text"}]}}) == "Reply text"
    assert (
        llm_client.extract_text_from_response(
            {"candidates": [{"content": {"parts": [{"text": "Candidate text"}]}}]}
        )
        == "Candidate text"
    )
    assert llm_client.extract_text_from_response({"text": "Top level"}) == "Top level"
    assert llm_client.extract_text_from_response({"unknown": 123}) == ""

    # Top-level Interactions API `steps` schema with thought + non-thought entries
    steps_payload = {
        "id": "int_001",
        "status": "completed",
        "usage": {"total_tokens": 42},
        "created": "2026-12-16T00:00:00Z",
        "updated": "2026-12-16T00:00:01Z",
        "service_tier": "standard",
        "object": "interaction",
        "model": "gemini-3.5-flash-lite",
        "steps": [
            {"role": "user", "content": [{"type": "text", "text": "Reply with OK"}]},
            {"type": "thought", "thought": "Internal chain of thought that must not override final text."},
            {
                "type": "model_turn",
                "message": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "More internal thinking"},
                        {"type": "text", "text": "OK"},
                    ],
                },
            },
        ],
    }
    assert llm_client.extract_text_from_response(steps_payload) == "OK"

    # Nested `outputs` / `output` inside `steps` also extracts non-thought final text
    steps_nested_outputs = {
        "steps": [
            {"step_type": "thinking", "content": [{"text": "Let me analyze"}]},
            {"outputs": [{"type": "text", "text": "Final outputs text"}]},
        ]
    }
    assert llm_client.extract_text_from_response(steps_nested_outputs) == "Final outputs text"

    # Thought-only fallback if no non-thought text exists
    assert (
        llm_client.extract_text_from_response({"steps": [{"type": "thought", "text": "Only thought"}]})
        == "Only thought"
    )


def test_default_model_fallback_and_env_override(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert llm_client.DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert llm_client.get_gemini_model() == "gemini-3.5-flash-lite"

    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-test-model")
    assert llm_client.get_gemini_model() == "gemini-custom-test-model"


def test_health_unconfigured_and_failed_probe_truthfulness(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    with TestClient(app) as client:
        r0 = client.get("/api/health")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["llm_configured"] is False
        assert d0["llm_verified"] is False
        assert d0["llm_model"] is None
        assert d0["llm_latency_ms"] is None
        assert d0["llm_error"] is None

    # Stub an invalid-key 401 response
    def _reject_401(path, headers, payload):
        return 401, {"error": {"message": "API key not valid"}}

    server, port = _start_stub_server(_reject_401)
    try:
        monkeypatch.setattr(llm_client, "INTERACTIONS_URL", f"http://127.0.0.1:{port}/v1beta/interactions")
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-local-probe-value")
        monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-override")

        with TestClient(app) as client:
            r1 = client.get("/api/health")
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["llm_configured"] is True
            assert d1["llm_verified"] is False
            assert d1["llm_model"] == "gemini-custom-override"
            assert isinstance(d1["llm_latency_ms"], float)
            assert d1["llm_error"] and "HTTP 401" in d1["llm_error"]

            # Diagram upload fallback must expose REAL llm_error (never claim missing key when key is set)
            img_bytes = DIAG_PATH.read_bytes()
            diag = client.post(
                "/api/ingest/diagram",
                files={"file": ("architecture.png", img_bytes, "image/png")},
            )
            assert diag.status_code == 200
            dj = diag.json()
            assert dj["extraction_mode"] == "fallback"
            assert dj["llm_error"] and "HTTP 401" in dj["llm_error"]
            assert "No vision API key configured" not in dj["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_verified_interactions_api_rca_grounding_and_diagram_400_fallback(monkeypatch):
    valid_graph = json.loads((ROOT / "docs-and-runbooks" / "graph.json").read_text(encoding="utf-8"))
    captured_requests: list[tuple[str, str, dict[str, Any]]] = []

    def _handler(path: str, headers: dict[str, str], payload: dict[str, Any]):
        api_key_hdr = headers.get("x-goog-api-key") or headers.get("X-Goog-Api-Key") or ""
        captured_requests.append((path, api_key_hdr, payload))
        if path.endswith("/interactions"):
            inp = payload.get("input")
            if inp == "Reply with OK":
                return 200, {
                    "id": "int_probe",
                    "status": "completed",
                    "usage": {"total_tokens": 10},
                    "created": "2026-12-16T00:00:00Z",
                    "updated": "2026-12-16T00:00:01Z",
                    "service_tier": "standard",
                    "object": "interaction",
                    "model": payload.get("model"),
                    "steps": [
                        {"type": "thinking", "thought": "Need to reply concisely"},
                        {"type": "message", "content": [{"type": "text", "text": "OK"}]},
                    ],
                }
            if isinstance(inp, list):
                # Force HTTP 400 on Interactions multimodal so client proves generateContent fallback
                return 400, {"error": {"message": "Multimodal input fallback test"}}
            # RCA prompt -> return `steps` schema + one real evidence ID + one hallucinated ID
            return 200, {
                "id": "int_rca",
                "status": "completed",
                "object": "interaction",
                "model": payload.get("model"),
                "steps": [
                    {"type": "thought", "text": "Checking inventory vs gateway logs"},
                    {
                        "type": "model_turn",
                        "outputs": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "summary": "Verified root cause is inventory DB pool exhaustion; gateway cascade ruled out.",
                                        "cited_evidence_ids": ["evt-inv001", "evt-fake999"],
                                    }
                                ),
                            }
                        ],
                    },
                ],
            }
        if ":generateContent" in path:
            return 200, {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": json.dumps({"nodes": valid_graph["nodes"], "edges": valid_graph["edges"]})}]
                        }
                    }
                ]
            }
        return 404, {"error": "unknown route"}

    server, port = _start_stub_server(_handler)
    try:
        monkeypatch.setattr(llm_client, "INTERACTIONS_URL", f"http://127.0.0.1:{port}/v1beta/interactions")
        monkeypatch.setattr(
            llm_client,
            "GENERATE_CONTENT_URL_TEMPLATE",
            f"http://127.0.0.1:{port}/v1beta/models/{{model}}:generateContent",
        )
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-local-probe-value")
        monkeypatch.delenv("GEMINI_MODEL", raising=False)

        with TestClient(app) as client:
            health = client.get("/api/health").json()
            assert health["llm_configured"] is True
            assert health["llm_verified"] is True
            assert health["llm_model"] == "gemini-3.5-flash-lite"
            assert health["llm_error"] is None

            # Verify diagram ingestion falls back from HTTP 400 Interactions -> generateContent -> vision_llm
            img_bytes = DIAG_PATH.read_bytes()
            diag = client.post(
                "/api/ingest/diagram",
                files={"file": ("architecture.png", img_bytes, "image/png")},
            )
            assert diag.status_code == 200
            dj = diag.json()
            assert dj["extraction_mode"] == "vision_llm"
            assert dj["llm_model"] == "gemini-3.5-flash-lite"
            assert isinstance(dj["llm_latency_ms"], float)
            assert dj["llm_error"] is None

            # Seed real incident logs into store and verify RCA grounding + citation filtering
            from backend.main import store

            store.logs.clear()
            store.start_incident("pool_exhaust")
            base_epoch = time.time()

            def _iso(offset_sec: float) -> str:
                return datetime.fromtimestamp(base_epoch + offset_sec, tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%f"
                )[:-3] + "Z"

            try:
                for evt in [
                    {
                        "id": "evt-inv001",
                        "ts": _iso(0.2),
                        "service": "inventory",
                        "level": "CRITICAL",
                        "msg": "Inventory DB connection pool exhausted (0/5 available)",
                        "trace_id": "t1",
                        "route": "/reserve",
                        "status": 503,
                        "latency_ms": 501.0,
                    },
                    {
                        "id": "evt-inv002",
                        "ts": _iso(1.0),
                        "service": "inventory",
                        "level": "CRITICAL",
                        "msg": "Inventory DB connection pool exhausted (0/5 available)",
                        "trace_id": "t2",
                        "route": "/reserve",
                        "status": 503,
                        "latency_ms": 502.0,
                    },
                    {
                        "id": "evt-gw001",
                        "ts": _iso(2.8),
                        "service": "gateway",
                        "level": "ERROR",
                        "msg": "Checkout upstream order failure status=502",
                        "trace_id": "t2",
                        "route": "/checkout",
                        "status": 502,
                        "latency_ms": 950.0,
                    },
                ]:
                    store.append_log(evt, broadcast=False)

                rca = client.post("/api/rca/run")
                assert rca.status_code == 200
                rj = rca.json()
                assert rj["root_cause"]["service"] == "inventory"
                assert rj["llm_used"] is True
                assert rj["llm_model"] == "gemini-3.5-flash-lite"
                assert isinstance(rj["llm_latency_ms"], float)
                assert "evt-inv001" in rj["explanation"]["cited_evidence_ids"]
                assert "evt-fake999" not in rj["explanation"]["cited_evidence_ids"]
                assert all(hdr == "dummy-local-probe-value" for _, hdr, _ in captured_requests)
            finally:
                store.reset_incident_state()
                store.logs.clear()
                store.pending_graph = None
    finally:
        server.shutdown()
        server.server_close()


def test_unrecognized_steps_includes_debug_snippet(monkeypatch):
    def _unrecognized_steps(path, headers, payload):
        return 200, {
            "id": "int_weird",
            "status": "completed",
            "steps": [{"unexpected_shape": {"opaque": 42}}],
            "model": "gemini-3.5-flash-lite",
        }

    server, port = _start_stub_server(_unrecognized_steps)
    try:
        monkeypatch.setattr(llm_client, "INTERACTIONS_URL", f"http://127.0.0.1:{port}/v1beta/interactions")
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-local-probe-value")
        monkeypatch.delenv("GEMINI_MODEL", raising=False)

        with TestClient(app) as client:
            d = client.get("/api/health").json()
            assert d["llm_configured"] is True
            assert d["llm_verified"] is False
            assert d["llm_model"] == "gemini-3.5-flash-lite"
            assert d["llm_error"] is not None
            assert "steps=" in d["llm_error"]
            assert "unexpected_shape" in d["llm_error"]
    finally:
        server.shutdown()
        server.server_close()
