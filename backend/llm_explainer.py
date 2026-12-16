"""Optional LLM explainer with strict 8-second timeout and citation hallucination validation."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

LLM_TIMEOUT_SEC = 8.0


def _deterministic_summary(rca_result: dict[str, Any]) -> dict[str, Any]:
    if rca_result.get("verdict") != "identified" or not rca_result.get("root_cause"):
        return {
            "llm_used": False,
            "provider": "deterministic",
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
        "summary": summary,
        "cited_evidence_ids": cited_ids,
    }


def _validate_citations(raw_ids: Any, valid_ids: set[str]) -> list[str]:
    if not isinstance(raw_ids, list):
        return []
    return [str(eid) for eid in raw_ids if str(eid) in valid_ids]


async def explain_rca(rca_result: dict[str, Any]) -> dict[str, Any]:
    """Enrich deterministic RCA with optional LLM wording, validating every citation ID."""
    if rca_result.get("verdict") != "identified":
        return _deterministic_summary(rca_result)

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    if not gemini_key and not openai_key:
        return _deterministic_summary(rca_result)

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
        "evidence": [{"log_id": e["log_id"], "service": e["service"], "ts": e["ts"], "msg": e["msg"]} for e in evidence],
        "runbook_snippet": (rca_result.get("runbook_refs") or [{}])[0],
    }

    prompt = (
        "You are an SRE incident explainer. Using ONLY the provided JSON evidence packet, return valid JSON "
        "with keys 'summary' (2-3 crisp sentences) and 'cited_evidence_ids' (subset of evidence log_ids). "
        "Do NOT invent any log_id or service not present in the packet.\n\n"
        f"{json.dumps(packet)}"
    )

    try:
        async with httpx.AsyncClient(timeout=LLM_TIMEOUT_SEC) as client:
            if gemini_key:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"gemini-2.0-flash:generateContent?key={gemini_key}"
                )
                resp = await client.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                )
                if resp.status_code == 200:
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(text)
                    cited = _validate_citations(parsed.get("cited_evidence_ids"), valid_ids)
                    if parsed.get("summary"):
                        return {
                            "llm_used": True,
                            "provider": "gemini",
                            "summary": str(parsed["summary"]).strip(),
                            "cited_evidence_ids": cited or sorted(valid_ids)[:3],
                        }
            elif openai_key:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {openai_key}"},
                    json={
                        "model": "gpt-4o-mini",
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                if resp.status_code == 200:
                    text = resp.json()["choices"][0]["message"]["content"]
                    parsed = json.loads(text)
                    cited = _validate_citations(parsed.get("cited_evidence_ids"), valid_ids)
                    if parsed.get("summary"):
                        return {
                            "llm_used": True,
                            "provider": "openai",
                            "summary": str(parsed["summary"]).strip(),
                            "cited_evidence_ids": cited or sorted(valid_ids)[:3],
                        }
    except Exception:
        pass

    return _deterministic_summary(rca_result)
