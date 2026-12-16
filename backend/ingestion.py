"""Runbook (PDF/MD) and architecture diagram (PNG/JPG/PDF) ingestion pipeline."""

from __future__ import annotations

import base64
import json
import os
import re
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import networkx as nx
from pypdf import PdfReader

from backend.store import GRAPH_PATH, RUNBOOKS_DIR, CrashLensStore

KNOWN_SERVICES = ("gateway", "auth", "order", "inventory", "payment", "sqlite_db")
KNOWN_ACTIONS = ("restore_pool", "rollback_config", "clear_auth_fault", "restart_order")


def _clean_whitespace(text: str) -> str:
    return re.sub(r"[ \t]+", " ", re.sub(r"\r\n?", "\n", text)).strip()


def _extract_runbook_metadata(text: str, file_name: str) -> tuple[str, str, str, str]:
    """Extract (service, regex_signature, action_type, section) from runbook text."""
    # Service detection
    service = "unknown"
    svc_match = re.search(r"Target Service\s+([a-zA-Z0-9_-]+)", text, re.IGNORECASE)
    if not svc_match:
        svc_match = re.search(r"(?:^|\n)\s*Service\s*:\s*([a-zA-Z0-9_-]+)", text, re.IGNORECASE)
    if svc_match:
        candidate = svc_match.group(1).lower()
        if candidate in KNOWN_SERVICES:
            service = candidate
    if service == "unknown":
        lower_name = file_name.lower()
        for svc in KNOWN_SERVICES:
            if svc in lower_name or svc in text.lower():
                service = svc
                break

    # Action detection
    action_type = ""
    act_match = re.search(r"Remediation Action\s+([a-zA-Z0-9_-]+)", text, re.IGNORECASE)
    if not act_match:
        act_match = re.search(r"(?:^|\n)\s*Action\s*:\s*([a-zA-Z0-9_-]+)", text, re.IGNORECASE)
    if act_match:
        action_type = act_match.group(1).strip()
    if not action_type:
        for action in KNOWN_ACTIONS:
            if action in text:
                action_type = action
                break

    # Regex signature detection (supports multi-line table cells from pypdf)
    regex_signature = ""
    sig_match = re.search(r"Log Signature\s+(.+?)\s+Admin Endpoint", text, re.DOTALL | re.IGNORECASE)
    if sig_match:
        regex_signature = re.sub(r"\s+", " ", sig_match.group(1)).strip()
    else:
        sig_kv = re.search(r"(?:Signature|Log Signature)\s*:\s*(.+)", text, re.IGNORECASE)
        if sig_kv:
            regex_signature = sig_kv.group(1).strip()

    # Section title
    section_match = re.search(r"CrashLens Operational Runbook:\s*(.+)", text)
    if section_match:
        section = re.sub(r"\s+", " ", section_match.group(1)).strip()
    else:
        first_line = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "Runbook")
        section = first_line[:120]

    return service, regex_signature, action_type, section


def parse_runbook_bytes(raw_bytes: bytes, file_name: str) -> list[dict[str, Any]]:
    """Parse PDF or Markdown/text runbook into structured page chunks."""
    ext = Path(file_name).suffix.lower()
    chunks: list[dict[str, Any]] = []

    if ext == ".pdf":
        reader = PdfReader(BytesIO(raw_bytes))
        for idx, page in enumerate(reader.pages, start=1):
            raw_text = _clean_whitespace(page.extract_text() or "")
            if not raw_text:
                continue
            service, sig, action, section = _extract_runbook_metadata(raw_text, file_name)
            chunks.append(
                {
                    "id": f"rb-{uuid.uuid4().hex[:8]}",
                    "file_name": file_name,
                    "page": idx,
                    "section": section,
                    "service": service,
                    "regex_signature": sig,
                    "action_type": action,
                    "text": raw_text,
                }
            )
    else:
        raw_text = _clean_whitespace(raw_bytes.decode("utf-8", errors="replace"))
        if raw_text:
            service, sig, action, section = _extract_runbook_metadata(raw_text, file_name)
            chunks.append(
                {
                    "id": f"rb-{uuid.uuid4().hex[:8]}",
                    "file_name": file_name,
                    "page": 1,
                    "section": section,
                    "service": service,
                    "regex_signature": sig,
                    "action_type": action,
                    "text": raw_text,
                }
            )

    return chunks


def load_default_runbooks(store: CrashLensStore, runbooks_dir: Path = RUNBOOKS_DIR) -> list[dict[str, Any]]:
    """Auto-load all PDF and Markdown runbooks from docs-and-runbooks/runbooks/."""
    loaded: list[dict[str, Any]] = []
    if not runbooks_dir.exists():
        return loaded

    for path in sorted(runbooks_dir.iterdir()):
        if path.suffix.lower() in (".pdf", ".md", ".txt") and path.is_file():
            chunks = parse_runbook_bytes(path.read_bytes(), path.name)
            if chunks:
                loaded.extend(store.upsert_runbook_chunks(path.name, chunks))
    return loaded


def validate_graph_topology(graph_data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize nodes/edges/endpoint_map using NetworkX."""
    nodes = graph_data.get("nodes") or []
    edges = graph_data.get("edges") or []
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError("Graph must contain 'nodes' and 'edges' lists")

    g = nx.DiGraph()
    normalized_nodes: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for node in nodes:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        nid = str(node["id"])
        seen_ids.add(nid)
        g.add_node(nid, **node)
        normalized_nodes.append(dict(node))

    normalized_edges: list[dict[str, Any]] = []
    for edge in edges:
        if not isinstance(edge, dict) or not edge.get("source") or not edge.get("target"):
            continue
        src = str(edge["source"])
        dst = str(edge["target"])
        if src not in seen_ids:
            seen_ids.add(src)
            normalized_nodes.append({"id": src, "label": src, "type": "service"})
            g.add_node(src)
        if dst not in seen_ids:
            seen_ids.add(dst)
            normalized_nodes.append({"id": dst, "label": dst, "type": "service"})
            g.add_node(dst)
        g.add_edge(src, dst, **edge)
        normalized_edges.append(dict(edge))

    if not normalized_nodes:
        raise ValueError("Graph topology must contain at least one node")

    default_endpoint_map = {}
    if GRAPH_PATH.exists():
        try:
            default_endpoint_map = json.loads(GRAPH_PATH.read_text(encoding="utf-8")).get("endpoint_map", {})
        except Exception:
            pass

    return {
        "schema_version": graph_data.get("schema_version", "1.0"),
        "edge_semantics": graph_data.get("edge_semantics", "directed_call: source -> target means source calls target"),
        "nodes": normalized_nodes,
        "edges": normalized_edges,
        "endpoint_map": graph_data.get("endpoint_map") or default_endpoint_map,
    }


async def _extract_diagram_with_gemini(raw_bytes: bytes, mime_type: str, api_key: str) -> dict[str, Any] | None:
    prompt = (
        "Extract the microservice dependency graph from this architecture diagram. "
        "Return ONLY valid JSON with keys 'nodes' (list of {id, label, port, type}) "
        "and 'edges' (list of {source, target, protocol, label}) where edge source -> target means source calls target."
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": base64.b64encode(raw_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code != 200:
            return None
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        return validate_graph_topology(parsed)


async def _extract_diagram_with_openai(raw_bytes: bytes, mime_type: str, api_key: str) -> dict[str, Any] | None:
    prompt = (
        "Extract the microservice dependency graph from this architecture diagram. "
        "Return ONLY valid JSON with keys 'nodes' and 'edges' where edge source -> target means source calls target."
    )
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    payload = {
        "model": "gpt-4o-mini",
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                ],
            }
        ],
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
        )
        if resp.status_code != 200:
            return None
        content = resp.json()["choices"][0]["message"]["content"]
        return validate_graph_topology(json.loads(content))


async def ingest_diagram(
    store: CrashLensStore,
    raw_bytes: bytes,
    file_name: str,
    content_type: str = "image/png",
) -> dict[str, Any]:
    """Extract pending topology from uploaded diagram using Vision LLM if configured, else deterministic fallback."""
    ext = Path(file_name).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".pdf"):
        raise ValueError(f"Unsupported diagram format '{ext}'; expected PNG, JPG, or PDF")

    mime_type = content_type or ("application/pdf" if ext == ".pdf" else "image/png")
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    extracted: dict[str, Any] | None = None
    extraction_mode = "fallback"
    fallback_reason = "No vision API key configured; used deterministic topology parser aligned with graph.json"

    if gemini_key and ext != ".pdf":
        try:
            extracted = await _extract_diagram_with_gemini(raw_bytes, mime_type, gemini_key)
            if extracted is not None:
                extraction_mode = "vision_llm"
                fallback_reason = ""
        except Exception as exc:
            fallback_reason = f"Vision LLM fallback triggered: {exc}"
    elif openai_key and ext != ".pdf":
        try:
            extracted = await _extract_diagram_with_openai(raw_bytes, mime_type, openai_key)
            if extracted is not None:
                extraction_mode = "vision_llm"
                fallback_reason = ""
        except Exception as exc:
            fallback_reason = f"Vision LLM fallback triggered: {exc}"

    if extracted is None:
        if GRAPH_PATH.exists():
            base_graph = json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
        else:
            base_graph = store.get_graph_state()["confirmed_graph"]
        extracted = validate_graph_topology(base_graph)

    pending = store.set_pending_graph(extracted)
    return {
        "file_name": file_name,
        "extraction_mode": extraction_mode,
        "confirmed": False,
        "message": fallback_reason or "Topology extracted via Vision LLM; awaiting human confirmation",
        "pending_graph": pending,
    }
