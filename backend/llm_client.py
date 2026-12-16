"""Real Gemini Interactions API client with cached startup verification probe and strict zero-fake status."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
import weakref
from typing import Any

import httpx

logger = logging.getLogger("crashlens.llm")

INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GENERATE_CONTENT_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
PROBE_TIMEOUT_SEC = 8.0
CALL_TIMEOUT_SEC = 8.0
DIAGRAM_TIMEOUT_SEC = 14.0

_probe_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_cached_probe_key: tuple[str, str] | None = None
_cached_probe_result: dict[str, Any] | None = None


def _get_probe_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _probe_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _probe_locks[loop] = lock
    return lock


def get_api_key() -> str:
    """Read Gemini API key strictly from environment variables (never hardcoded)."""
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def get_gemini_model() -> str:
    """Read configured Gemini model name from GEMINI_MODEL env var."""
    return (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL


def _unconfigured_status() -> dict[str, Any]:
    return {
        "llm_configured": False,
        "llm_verified": False,
        "llm_model": None,
        "llm_latency_ms": None,
        "llm_error": None,
    }


_THOUGHT_TYPES = {"thought", "thinking", "reasoning", "thought_summary", "thinking_summary"}
_THOUGHT_KEYS = ("thought", "thinking", "reasoning")
_SKIP_ROLES = {"user", "system", "developer"}
_DIRECT_TEXT_KEYS = ("text", "output_text")
_CONTAINER_KEYS = (
    "steps",
    "outputs",
    "output",
    "candidates",
    "contents",
    "content",
    "parts",
    "messages",
    "message",
    "response",
    "result",
)


def _is_thought_dict(node: dict[str, Any]) -> bool:
    if node.get("thought") is True:
        return True
    node_type = str(node.get("type") or node.get("step_type") or node.get("kind") or "").strip().lower()
    if not node_type:
        return False
    if node_type in _THOUGHT_TYPES:
        return True
    return ("thought" in node_type or "thinking" in node_type) and "non" not in node_type


def _collect_text_entries(
    node: Any,
    in_thought: bool,
    non_thought_out: list[str],
    thought_out: list[str],
) -> None:
    """Collect text entries cleanly from Interactions / generateContent structures, separating thought blocks."""
    if node is None:
        return
    if isinstance(node, str):
        val = node.strip()
        if val:
            (thought_out if in_thought else non_thought_out).append(val)
        return
    if isinstance(node, list):
        for item in node:
            _collect_text_entries(item, in_thought, non_thought_out, thought_out)
        return
    if isinstance(node, dict):
        role = str(node.get("role") or node.get("author") or "").strip().lower()
        if role in _SKIP_ROLES:
            return

        is_thought = in_thought or _is_thought_dict(node)
        found_direct = False
        for key in _DIRECT_TEXT_KEYS:
            val = node.get(key)
            if isinstance(val, str) and val.strip():
                (thought_out if is_thought else non_thought_out).append(val.strip())
                found_direct = True
                break

        if not found_direct:
            for key in _CONTAINER_KEYS:
                if key in node:
                    _collect_text_entries(node[key], is_thought, non_thought_out, thought_out)

        for key in _THOUGHT_KEYS:
            if key in node and not isinstance(node[key], bool):
                _collect_text_entries(node[key], True, non_thought_out, thought_out)


def _format_empty_response_error(data: Any) -> str:
    if isinstance(data, dict):
        keys = list(data.keys())
        steps = data.get("steps")
        if steps is not None:
            steps_snippet = json.dumps(steps, ensure_ascii=False, default=str)[:200]
            return f"HTTP 200 with empty/unrecognized output keys={keys} steps={steps_snippet}"
        return f"HTTP 200 with empty/unrecognized output keys={keys}"
    return f"HTTP 200 with empty/unrecognized output type={type(data).__name__}"


def extract_text_from_response(data: Any) -> str:
    """Extract text from Interactions API JSON (`steps`, `outputs`, `output`, `candidates`, `text`)."""
    if not isinstance(data, dict):
        return ""
    non_thought: list[str] = []
    thought: list[str] = []
    _collect_text_entries(data, False, non_thought, thought)

    text = "\n".join(non_thought).strip() if non_thought else "\n".join(thought).strip()
    if not text:
        steps = data.get("steps")
        steps_snippet = (
            json.dumps(steps, ensure_ascii=False, default=str)[:200]
            if steps is not None
            else None
        )
        logger.warning(
            "Gemini Interactions API returned HTTP 200 with no extractable text; top-level keys=%s steps_snippet=%s",
            list(data.keys()),
            steps_snippet,
        )
    return text


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Parse JSON object from model text, tolerating markdown code fences."""
    cleaned = raw_text.strip()
    if not cleaned:
        return None
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            try:
                parsed = json.loads(cleaned[brace_start : brace_end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def _format_http_error(resp: httpx.Response) -> str:
    body_snippet = resp.text.strip().replace("\n", " ")[:240]
    return f"HTTP {resp.status_code}: {body_snippet}" if body_snippet else f"HTTP {resp.status_code}"


async def verify_llm_connection(force: bool = False) -> dict[str, Any]:
    """Run real probe against Gemini Interactions API and cache status for current (api_key, model)."""
    global _cached_probe_key, _cached_probe_result

    api_key = get_api_key()
    model = get_gemini_model()
    if not api_key:
        _cached_probe_key = ("", "")
        _cached_probe_result = _unconfigured_status()
        return dict(_cached_probe_result)

    cache_key = (api_key, model)
    async with _get_probe_lock():
        if not force and _cached_probe_key == cache_key and _cached_probe_result is not None:
            return dict(_cached_probe_result)

        t0 = time.perf_counter()
        result: dict[str, Any] = {
            "llm_configured": True,
            "llm_verified": False,
            "llm_model": model,
            "llm_latency_ms": None,
            "llm_error": None,
        }
        try:
            async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SEC) as client:
                resp = await client.post(
                    INTERACTIONS_URL,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key,
                    },
                    json={
                        "model": model,
                        "input": "Reply with OK",
                    },
                )
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            result["llm_latency_ms"] = latency_ms

            if resp.status_code == 200:
                data = resp.json()
                text = extract_text_from_response(data)
                if text:
                    result["llm_verified"] = True
                    result["llm_error"] = None
                else:
                    result["llm_verified"] = False
                    result["llm_error"] = _format_empty_response_error(data)
            else:
                result["llm_verified"] = False
                result["llm_error"] = _format_http_error(resp)
        except Exception as exc:
            result["llm_latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            result["llm_verified"] = False
            result["llm_error"] = f"{type(exc).__name__}: {str(exc)[:220]}"

        _cached_probe_key = cache_key
        _cached_probe_result = result
        return dict(result)


async def get_llm_status() -> dict[str, Any]:
    """Return cached probe status, re-probing automatically if env key or model changed."""
    api_key = get_api_key()
    model = get_gemini_model()
    if not api_key:
        return _unconfigured_status()

    cache_key = (api_key, model)
    if _cached_probe_key == cache_key and _cached_probe_result is not None:
        return dict(_cached_probe_result)
    return await verify_llm_connection(force=True)


async def generate_grounded_rca_summary(packet: dict[str, Any], valid_evidence_ids: set[str]) -> dict[str, Any]:
    """Call Gemini Interactions API for grounded RCA executive summary when llm_verified is True."""
    status = await get_llm_status()
    if not status["llm_verified"]:
        return {
            "ok": False,
            "llm_used": False,
            "llm_model": status["llm_model"],
            "llm_latency_ms": None,
            "llm_error": status["llm_error"],
        }

    api_key = get_api_key()
    model = get_gemini_model()
    prompt = (
        "You are an SRE Incident Commander summarizing a verified deterministic root-cause analysis. "
        "Using ONLY the verified JSON packet below, return valid JSON with keys: "
        "'summary' (2-3 crisp sentences explaining the root cause, why noisy downstream callers were ruled out, "
        "impacted vs unaffected routes, and the recommended runbook action) and "
        "'cited_evidence_ids' (list of exact log_id strings from the packet). "
        "NEVER invent log IDs, metrics, or override the root_cause service.\n\n"
        f"{json.dumps(packet)}"
    )

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=CALL_TIMEOUT_SEC) as client:
            resp = await client.post(
                INTERACTIONS_URL,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                json={
                    "model": model,
                    "input": prompt,
                },
            )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            return {
                "ok": False,
                "llm_used": False,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "llm_error": _format_http_error(resp),
            }

        data = resp.json()
        raw_text = extract_text_from_response(data)
        if not raw_text:
            return {
                "ok": False,
                "llm_used": False,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "llm_error": _format_empty_response_error(data),
            }

        parsed = extract_json_object(raw_text)
        if parsed and isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
            raw_cites = parsed.get("cited_evidence_ids") or []
            cited = [str(eid) for eid in raw_cites if str(eid) in valid_evidence_ids]
            return {
                "ok": True,
                "llm_used": True,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "summary": parsed["summary"].strip(),
                "cited_evidence_ids": cited or sorted(valid_evidence_ids)[:3],
            }

        # Fallback if model returned plain grounded prose rather than JSON wrapper
        return {
            "ok": True,
            "llm_used": True,
            "llm_model": model,
            "llm_latency_ms": latency_ms,
            "summary": raw_text.strip(),
            "cited_evidence_ids": sorted(valid_evidence_ids)[:3],
        }
    except Exception as exc:
        return {
            "ok": False,
            "llm_used": False,
            "llm_model": model,
            "llm_latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "llm_error": f"{type(exc).__name__}: {str(exc)[:220]}",
        }


async def extract_diagram_with_gemini(raw_bytes: bytes, mime_type: str) -> dict[str, Any]:
    """Extract topology JSON from diagram image via Gemini Interactions API (with 400 fallback to generateContent)."""
    api_key = get_api_key()
    model = get_gemini_model()
    if not api_key:
        return {
            "ok": False,
            "graph": None,
            "llm_model": None,
            "llm_latency_ms": None,
            "llm_error": None,
        }

    b64 = base64.b64encode(raw_bytes).decode("ascii")
    prompt = (
        "Extract the microservice dependency graph from this architecture diagram image. "
        "Return ONLY valid JSON with keys 'nodes' (list of {id, label, port, type}) "
        "and 'edges' (list of {source, target, protocol, label}) where edge source -> target means source calls target."
    )

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=DIAGRAM_TIMEOUT_SEC) as client:
            resp = await client.post(
                INTERACTIONS_URL,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                json={
                    "model": model,
                    "input": [
                        {"type": "text", "text": prompt},
                        {"type": "image", "data": b64, "mime_type": mime_type},
                    ],
                },
            )

            # Cleanly fallback to generateContent if Interactions multimodal returns HTTP 400
            if resp.status_code == 400:
                gen_url = GENERATE_CONTENT_URL_TEMPLATE.format(model=model)
                resp = await client.post(
                    gen_url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key,
                    },
                    json={
                        "contents": [
                            {
                                "parts": [
                                    {"text": prompt},
                                    {"inline_data": {"mime_type": mime_type, "data": b64}},
                                ]
                            }
                        ],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                )

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            return {
                "ok": False,
                "graph": None,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "llm_error": _format_http_error(resp),
            }

        diag_data = resp.json()
        raw_text = extract_text_from_response(diag_data)
        if not raw_text:
            return {
                "ok": False,
                "graph": None,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "llm_error": _format_empty_response_error(diag_data),
            }
        parsed = extract_json_object(raw_text)
        if (
            not parsed
            or not isinstance(parsed.get("nodes"), list)
            or not parsed["nodes"]
            or not isinstance(parsed.get("edges"), list)
        ):
            return {
                "ok": False,
                "graph": None,
                "llm_model": model,
                "llm_latency_ms": latency_ms,
                "llm_error": f"Invalid topology JSON returned by Gemini (snippet={raw_text[:160]})",
            }

        return {
            "ok": True,
            "graph": parsed,
            "llm_model": model,
            "llm_latency_ms": latency_ms,
            "llm_error": None,
        }
    except Exception as exc:
        return {
            "ok": False,
            "graph": None,
            "llm_model": model,
            "llm_latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "llm_error": f"{type(exc).__name__}: {str(exc)[:220]}",
        }
