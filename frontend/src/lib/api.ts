import type {
  ApproveResponse,
  AuditEntry,
  GraphStateResponse,
  HealthResponse,
  PlanPreview,
  ProbeResult,
  RcaResult,
  RunbookChunk,
  ScenarioId,
  TopologyGraph,
} from "./types";

export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    cache: "no-store",
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errBody = await resp.json();
      detail = errBody.detail || errBody.error || detail;
    } catch {
      const txt = await resp.text().catch(() => "");
      if (txt) detail = txt;
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export function fetchHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/api/health");
}

export function fetchGraph(): Promise<GraphStateResponse> {
  return apiRequest<GraphStateResponse>("/api/graph");
}

export async function ingestDiagram(file: File): Promise<{
  file_name: string;
  extraction_mode: "vision_llm" | "fallback";
  llm_model?: string | null;
  llm_latency_ms?: number | null;
  llm_error?: string | null;
  confirmed: boolean;
  message: string;
  pending_graph: TopologyGraph;
}> {
  const form = new FormData();
  form.append("file", file);
  return apiRequest("/api/ingest/diagram", {
    method: "POST",
    body: form,
  });
}

export function confirmGraph(graph?: TopologyGraph): Promise<{ status: string; graph: TopologyGraph }> {
  return apiRequest("/api/graph/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: graph ? JSON.stringify({ graph }) : undefined,
  });
}

export function fetchRunbooks(): Promise<{ count: number; chunks: RunbookChunk[] }> {
  return apiRequest("/api/runbooks");
}

export async function ingestRunbook(file: File): Promise<{
  status: string;
  file_name: string;
  chunk_count: number;
  chunks: RunbookChunk[];
}> {
  const form = new FormData();
  form.append("file", file);
  return apiRequest("/api/ingest/runbook", {
    method: "POST",
    body: form,
  });
}

export function injectChaos(scenario: ScenarioId): Promise<{
  status: string;
  incident_id: string;
  scenario: string;
  target_service: string;
  fault_injected_at: string;
}> {
  return apiRequest("/api/chaos/inject", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario }),
  });
}

export function resetSystem(): Promise<{
  status: string;
  health_checks: Record<string, number>;
  checkout_status: number;
}> {
  return apiRequest("/api/system/reset", {
    method: "POST",
  });
}

export function runRca(): Promise<RcaResult> {
  return apiRequest<RcaResult>("/api/rca/run", {
    method: "POST",
  });
}

export function fetchPlanPreview(planId: string): Promise<PlanPreview> {
  return apiRequest<PlanPreview>(`/api/remediation/${planId}/preview`);
}

export async function approveRemediation(
  planId: string,
  payload: {
    approval_token: string;
    approved_by: string;
    plan_hash: string;
    preview_ack: boolean;
  }
): Promise<{ httpStatus: number; data: ApproveResponse }> {
  const resp = await fetch(`${API_BASE}/api/remediation/${planId}/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    cache: "no-store",
  });
  const data = (await resp.json()) as ApproveResponse;
  return { httpStatus: resp.status, data };
}

export function probeRoute(route: "/checkout" | "/account" | "/catalog"): Promise<ProbeResult> {
  return apiRequest<ProbeResult>("/api/probe", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ route }),
  });
}

export function fetchAudit(limit = 200): Promise<{ count: number; entries: AuditEntry[] }> {
  return apiRequest(`/api/audit?limit=${limit}`);
}

export async function exportReportMarkdown(): Promise<string> {
  const resp = await fetch(`${API_BASE}/api/report/export?format=md`, { cache: "no-store" });
  if (!resp.ok) throw new Error(`Export failed (HTTP ${resp.status})`);
  return await resp.text();
}

export async function exportReportJson(): Promise<Record<string, unknown>> {
  return apiRequest<Record<string, unknown>>("/api/report/export?format=json");
}

export function getLogsStreamUrl(service = "all"): string {
  return `${API_BASE}/api/logs/stream?service=${encodeURIComponent(service)}`;
}
