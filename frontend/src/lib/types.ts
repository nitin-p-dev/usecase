export type OperatorRole = "approver" | "observer";

export type NavTab = "command" | "traffic" | "vault" | "audit";

export type ScenarioId = "pool_exhaust" | "bad_config" | "auth_latency" | "order_kill";

export interface LogEvent {
  id: string;
  ts: string;
  service: string;
  level: "INFO" | "WARN" | "ERROR" | "CRITICAL" | string;
  msg: string;
  trace_id: string;
  route: string;
  status: number;
  latency_ms: number;
  template_id?: string;
  template_str?: string;
  ts_epoch?: number;
}

export interface ServiceHealth {
  service: string;
  port: number;
  status: "healthy" | "degraded" | "unhealthy" | "unreachable" | string;
  http_status: number;
  active_faults: string[];
  config_version: string;
  error_rate: number;
  avg_latency_ms: number;
  probe_latency_ms: number;
  error?: string;
}

export interface IncidentState {
  incident_id: string | null;
  active_scenario: string | null;
  fault_injected_at: string | null;
  fault_injected_epoch: number | null;
  diagnosed_at: string | null;
  diagnosed_epoch: number | null;
  diagnosis_time_sec: number | null;
  recovery_time_sec: number | null;
  recovered_at: string | null;
  last_recovered_epoch: number | null;
  reset_at_epoch: number | null;
  last_rca: RcaResult | null;
  last_remediation: Record<string, unknown> | null;
}

export interface LlmHealthStatus {
  llm_configured: boolean;
  llm_verified: boolean;
  llm_model: string | null;
  llm_latency_ms: number | null;
  llm_error: string | null;
}

export interface HealthResponse extends LlmHealthStatus {
  backend: {
    service: string;
    port: number;
    status: string;
    ts: string;
  };
  services: Record<string, ServiceHealth>;
  incident_state: IncidentState;
}

export interface GraphNodeData {
  id: string;
  label: string;
  port?: number | null;
  type: "service" | "database" | string;
  log_file?: string;
  health_url?: string | null;
  storage?: string;
}

export interface GraphEdgeData {
  source: string;
  target: string;
  protocol?: string;
  label?: string;
  timeout_ms?: number;
}

export interface EndpointMeta {
  method: string;
  entry_service: string;
  authenticated: boolean;
  dependencies: string[];
  transitive_dependencies: string[];
  description?: string;
}

export interface TopologyGraph {
  schema_version?: string;
  edge_semantics?: string;
  nodes: GraphNodeData[];
  edges: GraphEdgeData[];
  endpoint_map: Record<string, EndpointMeta>;
}

export interface GraphStateResponse {
  confirmed_graph: TopologyGraph;
  pending_graph: TopologyGraph | null;
  has_pending: boolean;
}

export interface RunbookChunk {
  id: string;
  file_name: string;
  page: number;
  section: string;
  service: string;
  regex_signature: string;
  action_type: string;
  text: string;
}

export interface RcaCandidate {
  rank: number;
  service: string;
  score: number;
  score_breakdown: {
    onset: number;
    runbook_match: number;
    rarity: number;
  };
  onset_ts: string;
  onset_epoch: number;
  error_onset_ts: string | null;
  latency_onset_ts: string | null;
  error_count: number;
  log_count: number;
  matched_signatures: string[];
  action_type: string | null;
  runbook_file: string | null;
}

export interface RuledOutItem {
  service: string;
  onset_ts: string;
  onset_epoch: number;
  error_count: number;
  anomaly_count: number;
  reason: string;
  failing_dependency: string;
}

export interface TimelineItem {
  service: string;
  ts: string;
  delta_sec: number;
  role: "root_cause" | "loud_edge_symptom" | "cascade_symptom" | string;
  error_count: number;
  anomaly_count: number;
  sample_msg: string;
}

export interface BlastRadius {
  root_service: string | null;
  affected_services: string[];
  unaffected_services: string[];
  impacted_routes: string[];
  unaffected_routes: string[];
  live_health_snapshot: Record<string, ServiceHealth>;
}

export interface EvidenceCitation {
  log_id: string;
  ts: string;
  service: string;
  level: string;
  msg: string;
  template: string;
  template_id: string;
  trace_id: string;
  route: string;
  status: number;
  latency_ms: number;
}

export interface RunbookRef {
  chunk_id: string;
  file_name: string;
  page: number;
  section: string;
  service: string;
  regex_signature: string;
  action_type: string;
  excerpt: string;
}

export interface RcaExplanation {
  llm_used: boolean;
  provider: string;
  llm_model?: string | null;
  llm_latency_ms?: number | null;
  llm_error?: string | null;
  summary: string;
  cited_evidence_ids: string[];
}

export interface RemediationPlanSummary {
  plan_id: string;
  action_type: string;
  target_service: string;
  status: string;
  plan_hash: string;
  expires_at: string;
}

export interface RcaResult {
  incident_id: string;
  verdict: "identified" | "inconclusive" | string;
  status: string;
  diagnosis_time_sec: number;
  diagnosed_at: string;
  fault_injected_at: string | null;
  root_cause: {
    service: string;
    score: number;
    onset_ts: string;
    error_count: number;
    log_count: number;
    matched_signature: string | null;
    action_type: string | null;
    runbook_file: string | null;
  } | null;
  candidates: RcaCandidate[];
  ruled_out: RuledOutItem[];
  timeline: TimelineItem[];
  blast_radius: BlastRadius;
  evidence: EvidenceCitation[];
  runbook_refs: RunbookRef[];
  not_checked: string[];
  explanation?: RcaExplanation;
  llm_used?: boolean;
  llm_model?: string | null;
  llm_latency_ms?: number | null;
  remediation_plan?: RemediationPlanSummary | null;
  summary?: string;
}

export interface PlanPreview {
  plan_id: string;
  incident_id: string;
  target_service: string;
  action_type: string;
  description: string;
  target_endpoint: string;
  current_state: Record<string, unknown>;
  proposed_state: Record<string, unknown>;
  diff: Record<string, unknown>;
  expected_impact: string;
  rollback_plan: string;
  what_will_not_happen: string[];
  plan_hash: string;
  expires_at: string;
  preview_viewed: boolean;
  status: string;
}

export interface RecoveryAttempt {
  attempt: number;
  health: Record<string, number>;
  checkout_status: number;
  passed: boolean;
  consecutive_ok: number;
}

export interface RecoveryVerification {
  verified: boolean;
  consecutive_passes: number;
  recovery_time_sec: number;
  attempts: RecoveryAttempt[];
}

export interface ApproveResponse {
  status: string;
  plan?: Record<string, unknown>;
  execution_result?: Record<string, unknown>;
  recovery_verification?: RecoveryVerification;
  recovery_time_sec?: number;
  error?: string;
  detail?: string;
}

export interface ProbeResult {
  route: string;
  status_code: number;
  latency_ms: number;
  ok: boolean;
  body_preview: string;
}

export interface AuditEntry {
  id: string;
  ts: string;
  event_type: string;
  actor: string;
  outcome: string;
  [key: string]: unknown;
}
