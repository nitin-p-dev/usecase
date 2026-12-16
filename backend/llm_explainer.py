"""Optional grounded LLM explainer backed by verified Gemini Interactions API."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from backend.llm_client import (
    CALL_TIMEOUT_SEC,
    generate_grounded_rca_summary,
    get_api_key,
    get_llm_status,
)


def _deterministic_summary(
    rca_result: dict[str, Any],
    llm_model: str | None = None,
    llm_latency_ms: float | None = None,
    llm_error: str | None = None,
) -> dict[str, Any]:
    if rca_result.get("verdict") != "identified" or not rca_result.get("root_cause"):
        return {
            "llm_used": False,
            "provider": "deterministic",
            "llm_model": llm_model,
            "llm_latency_ms": llm_latency_ms,
            "llm_error": llm_error,
            "summary": rca_result.get(
                "summary", "System appears healthy; no confirmed root cause identified."
            ),
            "cited_evidence_ids": [],
        }

    rc = rca_result["root_cause"]
    ruled = rca_result.get("ruled_out", [])
    blast = rca_result.get("blast_radius", {})
    evidence = rca_result.get("evidence", [])
    refs = rca_result.get("runbook_refs", [])

    ruled_names = ", ".join(r["service"] for r in ruled) if ruled else "none"
    impacted_routes = ", ".join(blast.get("impacted_routes", [])) or "none"
    rb_note = (
        f" Matched runbook {refs[0]['file_name']} (p.{refs[0]['page']}) recommending action '{rc['action_type']}'."
        if refs
        else ""
    )
    cited_ids = [e["log_id"] for e in evidence[:4] if e.get("log_id")]

    summary = (
        f"Root cause identified in '{rc['service']}' starting at {rc['onset_ts']} "
        f"(score={rc['score']}, signature={rc.get('matched_signature') or 'anomaly_onset'}). "
        f"Downstream callers ({ruled_names}) were ruled out as cascade symptoms. "
        f"Impacted routes: {impacted_routes}.{rb_note}"
    )
    return {
        "llm_used": False,
        "provider": "deterministic",
        "llm_model": llm_model,
        "llm_latency_ms": llm_latency_ms,
        "llm_error": llm_error,
        "summary": summary,
        "cited_evidence_ids": cited_ids,
    }


def _validate_citations(raw_ids: Any, valid_ids: set[str]) -> list[str]:
    if not isinstance(raw_ids, list):
        return []
    return [str(eid) for eid in raw_ids if str(eid) in valid_ids]


async def explain_rca(rca_result: dict[str, Any]) -> dict[str, Any]:
    """Enrich deterministic RCA with verified Gemini summary, validating every citation ID."""
    if rca_result.get("verdict") != "identified":
        return _deterministic_summary(rca_result)

    gemini_key = get_api_key()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    evidence = rca_result.get("evidence", [])
    valid_ids = {str(e.get("log_id", "")) for e in evidence if e.get("log_id")}
    packet = {
        "root_cause": rca_result.get("root_cause"),
        "top_candidates": rca_result.get("candidates", [])[:2],
        "ruled_out": rca_result.get("ruled_out", []),
        "blast_radius": {
            "affected_services": rca_result.get("blast_radius", {}).get("affected_services", []),
            "impacted_routes": rca_result.get("blast_radius", {}).get("impacted_routes", []),
            "unaffected_routes": rca_result.get("blast_radius", {}).get("unaffected_routes", []),
        },
        "evidence": [
            {"log_id": e["log_id"], "service": e["service"], "ts": e["ts"], "msg": e["msg"]}
            for e in evidence
        ],
        "runbook_refs": [
            {
                "file_name": rb.get("file_name"),
                "page": rb.get("page"),
                "regex_signature": rb.get("regex_signature"),
                "action_type": rb.get("action_type"),
            }
            for rb in (rca_result.get("runbook_refs") or [])
        ],
    }

    if gemini_key:
        status = await get_llm_status()
        if not status["llm_verified"]:
            return _deterministic_summary(
                rca_result,
                llm_model=status.get("llm_model"),
                llm_latency_ms=status.get("llm_latency_ms"),
                llm_error=status.get("llm_error"),
            )

        res = await generate_grounded_rca_summary(packet, valid_ids)
        if res.get("ok") and res.get("llm_used"):
            return {
                "llm_used": True,
                "provider": "gemini",
                "llm_model": res.get("llm_model"),
                "llm_latency_ms": res.get("llm_latency_ms"),
                "llm_error": None,
                "summary": str(res["summary"]).strip(),
                "cited_evidence_ids": res.get("cited_evidence_ids") or sorted(valid_ids)[:3],
            }
        return _deterministic_summary(
            rca_result,
            llm_model=res.get("llm_model"),
            llm_latency_ms=res.get("llm_latency_ms"),
            llm_error=res.get("llm_error"),
        )

    if openai_key:
        prompt = (
            "You are an SRE incident explainer. Using ONLY the provided JSON evidence packet, return valid JSON "
            "with keys 'summary' (2-3 crisp sentences) and 'cited_evidence_ids' (subset of evidence log_ids). "
            "Do NOT invent any log_id or service not present in the packet.\n\n"
            f"{json.dumps(packet)}"
        )
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=CALL_TIMEOUT_SEC) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {openai_key}"},
                    json={
                        "model": "gpt-4o-mini",
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if resp.status_code == 200:
                text = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(text)
                cited = _validate_citations(parsed.get("cited_evidence_ids"), valid_ids)
                if parsed.get("summary"):
                    return {
                        "llm_used": True,
                        "provider": "openai",
                        "llm_model": "gpt-4o-mini",
                        "llm_latency_ms": latency_ms,
                        "llm_error": None,
                        "summary": str(parsed["summary"]).strip(),
                        "cited_evidence_ids": cited or sorted(valid_ids)[:3],
                    }
        except Exception:
            pass

    return _deterministic_summary(rca_result)
