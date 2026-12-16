"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import ApprovalModal from "@/components/ApprovalModal";
import AuditScorecardView from "@/components/AuditScorecardView";
import CenterIdleStrip from "@/components/CenterIdleStrip";
import CommandHeader from "@/components/CommandHeader";
import HealthStrip from "@/components/HealthStrip";
import IngestionVaultView from "@/components/IngestionVaultView";
import LogTail from "@/components/LogTail";
import NavRail from "@/components/NavRail";
import SuggestedFixCard from "@/components/SuggestedFixCard";
import TimelineWaterfall from "@/components/TimelineWaterfall";
import TopologyGraphView from "@/components/TopologyGraph";
import TrafficChaosView from "@/components/TrafficChaosView";
import VerdictCard from "@/components/VerdictCard";
import {
  approveRemediation,
  exportReportMarkdown,
  fetchAudit,
  fetchGraph,
  fetchHealth,
  fetchPlanPreview,
  fetchRunbooks,
  getLogsStreamUrl,
  injectChaos,
  resetSystem,
  runRca,
} from "@/lib/api";
import type {
  ApproveResponse,
  AuditEntry,
  GraphStateResponse,
  IncidentState,
  LlmHealthStatus,
  LogEvent,
  NavTab,
  OperatorRole,
  PlanPreview,
  RcaResult,
  RunbookChunk,
  ScenarioId,
  ServiceHealth,
} from "@/lib/types";

const EMPTY_GRAPH: GraphStateResponse = {
  confirmed_graph: { nodes: [], edges: [], endpoint_map: {} },
  pending_graph: null,
  has_pending: false,
};

export default function CrashLensWorkspace() {
  const [activeTab, setActiveTab] = useState<NavTab>("command");
  const [role, setRole] = useState<OperatorRole>("approver");
  const [selectedScenario, setSelectedScenario] = useState<ScenarioId>("pool_exhaust");
  const [autoRca, setAutoRca] = useState<boolean>(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);

  const [sseConnected, setSseConnected] = useState<boolean>(false);
  const [logsPaused, setLogsPaused] = useState<boolean>(false);
  const logsPausedRef = useRef<boolean>(false);
  logsPausedRef.current = logsPaused;

  const [logs, setLogs] = useState<LogEvent[]>([]);
  const [highlightedLogId, setHighlightedLogId] = useState<string | null>(null);

  const [servicesHealth, setServicesHealth] = useState<Record<string, ServiceHealth>>({});
  const [incidentState, setIncidentState] = useState<IncidentState | null>(null);
  const [llmStatus, setLlmStatus] = useState<LlmHealthStatus | null>(null);
  const [rcaResult, setRcaResult] = useState<RcaResult | null>(null);
  const [graphState, setGraphState] = useState<GraphStateResponse>(EMPTY_GRAPH);
  const [runbooks, setRunbooks] = useState<RunbookChunk[]>([]);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);

  const [previewPlan, setPreviewPlan] = useState<PlanPreview | null>(null);
  const [recoveryStartedAtMs, setRecoveryStartedAtMs] = useState<number | null>(null);
  const [executedPlanIds, setExecutedPlanIds] = useState<Record<string, boolean>>({});
  const autoRcaTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refreshHealth = useCallback(async () => {
    try {
      const res = await fetchHealth();
      setServicesHealth(res.services);
      setIncidentState(res.incident_state);
      setLlmStatus({
        llm_configured: Boolean(res.llm_configured),
        llm_verified: Boolean(res.llm_verified),
        llm_model: res.llm_model ?? null,
        llm_latency_ms: res.llm_latency_ms ?? null,
        llm_error: res.llm_error ?? null,
      });
      const serverRca = res.incident_state.last_rca;
      if (serverRca) {
        const lastRemPlanId =
          res.incident_state.last_remediation &&
          typeof res.incident_state.last_remediation.plan_id === "string"
            ? res.incident_state.last_remediation.plan_id
            : null;
        setRcaResult((prev) => {
          const plan = serverRca.remediation_plan;
          if (plan && (plan.plan_id === lastRemPlanId || executedPlanIds[plan.plan_id])) {
            return {
              ...serverRca,
              remediation_plan: { ...plan, status: "executed" },
            };
          }
          if (prev?.incident_id === serverRca.incident_id && prev.remediation_plan?.status === "executed" && plan) {
            return {
              ...serverRca,
              remediation_plan: { ...plan, status: "executed" },
            };
          }
          return serverRca;
        });
      }
    } catch {
      // Keep polling gracefully if backend momentarily restarts
    }
  }, [executedPlanIds]);

  const refreshGraph = useCallback(async () => {
    try {
      setGraphState(await fetchGraph());
    } catch {
      // Ignore transient poll errors
    }
  }, []);

  const refreshRunbooks = useCallback(async () => {
    try {
      const data = await fetchRunbooks();
      setRunbooks(data.chunks);
    } catch {
      // Ignore transient poll errors
    }
  }, []);

  const refreshAudit = useCallback(async () => {
    try {
      const data = await fetchAudit(200);
      setAuditEntries(data.entries);
    } catch {
      // Ignore transient poll errors
    }
  }, []);

  // Initial load & 2s health polling
  useEffect(() => {
    void refreshHealth();
    void refreshGraph();
    void refreshRunbooks();
    void refreshAudit();

    const id = setInterval(() => {
      void refreshHealth();
    }, 2000);
    return () => clearInterval(id);
  }, [refreshHealth, refreshGraph, refreshRunbooks, refreshAudit]);

  // Live SSE log stream with duplicate-timer guard, exponential backoff reconnect, and 500-line cap
  useEffect(() => {
    let es: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let retryDelayMs = 1000;
    let closed = false;

    const connect = () => {
      if (closed) return;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      es?.close();
      es = new EventSource(getLogsStreamUrl("all"));
      es.onopen = () => {
        setSseConnected(true);
        retryDelayMs = 1000;
      };
      es.onmessage = (event) => {
        setSseConnected(true);
        retryDelayMs = 1000;
        if (logsPausedRef.current) return;
        try {
          const parsed = JSON.parse(event.data) as LogEvent;
          setLogs((prev) => {
            if (prev.some((p) => p.id === parsed.id)) return prev;
            const next = [...prev, parsed];
            return next.length > 500 ? next.slice(next.length - 500) : next;
          });
        } catch {
          // Ignore non-JSON comments
        }
      };
      es.onerror = () => {
        setSseConnected(false);
        es?.close();
        es = null;
        if (!closed && !reconnectTimer) {
          const waitMs = retryDelayMs;
          retryDelayMs = Math.min(5000, Math.round(retryDelayMs * 1.5));
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connect();
          }, waitMs);
        }
      };
    };

    connect();
    return () => {
      closed = true;
      es?.close();
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, []);

  // Cleanup auto-RCA timer on unmount
  useEffect(() => {
    return () => {
      if (autoRcaTimerRef.current) clearTimeout(autoRcaTimerRef.current);
    };
  }, []);

  const handleRunDiagnosis = useCallback(async () => {
    setBannerError(null);
    setBusyAction("rca");
    try {
      const rca = await runRca();
      setRcaResult(rca);
      await Promise.all([refreshHealth(), refreshAudit()]);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Diagnosis failed");
    } finally {
      setBusyAction(null);
    }
  }, [refreshHealth, refreshAudit]);

  const handleInjectFault = useCallback(
    async (scenario: ScenarioId) => {
      setBannerError(null);
      setBusyAction("inject");
      if (autoRcaTimerRef.current) clearTimeout(autoRcaTimerRef.current);
      setRecoveryStartedAtMs(null);
      setRcaResult(null);
      try {
        await injectChaos(scenario);
        await Promise.all([refreshHealth(), refreshAudit()]);
        if (autoRca) {
          autoRcaTimerRef.current = setTimeout(() => {
            void handleRunDiagnosis();
          }, 4000);
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : "Fault injection failed");
      } finally {
        setBusyAction(null);
      }
    },
    [autoRca, handleRunDiagnosis, refreshHealth, refreshAudit]
  );

  const handleResetSystem = useCallback(async () => {
    setBannerError(null);
    setBusyAction("reset");
    if (autoRcaTimerRef.current) clearTimeout(autoRcaTimerRef.current);
    try {
      await resetSystem();
      setRcaResult(null);
      setPreviewPlan(null);
      setRecoveryStartedAtMs(null);
      setHighlightedLogId(null);
      setExecutedPlanIds({});
      await Promise.all([refreshHealth(), refreshAudit()]);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "System reset failed");
    } finally {
      setBusyAction(null);
    }
  }, [refreshHealth, refreshAudit]);

  const handleExportReport = useCallback(async () => {
    setBannerError(null);
    try {
      const md = await exportReportMarkdown();
      const blob = new Blob([md], { type: "text/markdown" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `crashlens-incident-${incidentState?.incident_id || "report"}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "Report export failed");
    }
  }, [incidentState?.incident_id]);

  const handlePreviewFix = useCallback(
    async (planId: string) => {
      setBannerError(null);
      setBusyAction("preview");
      try {
        const preview = await fetchPlanPreview(planId);
        setPreviewPlan(preview);
        await refreshAudit();
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : "Failed to load remediation preview");
      } finally {
        setBusyAction(null);
      }
    },
    [refreshAudit]
  );

  const handleTestUnauthorized = useCallback(
    async (planId: string) => {
      const { httpStatus, data } = await approveRemediation(planId, {
        approval_token: "INVALID-TEST-TOKEN",
        approved_by: role === "observer" ? "observer-readonly" : "unauthorized-test",
        plan_hash: rcaResult?.remediation_plan?.plan_hash || "",
        preview_ack: true,
      });
      await refreshAudit();
      return {
        httpStatus,
        detail: data.detail || data.error || `HTTP ${httpStatus} rejected`,
      };
    },
    [refreshAudit, role, rcaResult?.remediation_plan?.plan_hash]
  );

  const handleApproveRemediation = useCallback(
    async (
      planId: string,
      payload: {
        approval_token: string;
        approved_by: string;
        plan_hash: string;
        preview_ack: boolean;
      }
    ): Promise<{ httpStatus: number; data: ApproveResponse }> => {
      setRecoveryStartedAtMs(Date.now());
      const res = await approveRemediation(planId, payload);
      await Promise.all([refreshHealth(), refreshAudit()]);
      if (res.httpStatus === 200) {
        setExecutedPlanIds((prev) => ({ ...prev, [planId]: true }));
        setRcaResult((prev) =>
          prev && prev.remediation_plan
            ? {
                ...prev,
                remediation_plan: { ...prev.remediation_plan, status: "executed" },
              }
            : prev
        );
      }
      return res;
    },
    [refreshHealth, refreshAudit]
  );

  return (
    <div className="flex min-h-screen flex-col bg-[#090d16] text-slate-100">
      <CommandHeader
        sseConnected={sseConnected}
        role={role}
        onRoleChange={setRole}
        incidentState={incidentState}
        llmStatus={llmStatus}
        selectedScenario={selectedScenario}
        onScenarioChange={setSelectedScenario}
        autoRca={autoRca}
        onAutoRcaChange={setAutoRca}
        onInjectFault={handleInjectFault}
        onRunDiagnosis={handleRunDiagnosis}
        onResetSystem={handleResetSystem}
        onExportReport={handleExportReport}
        busyAction={busyAction}
        recoveryStartedAtMs={recoveryStartedAtMs}
      />

      {bannerError && (
        <div className="border-b border-rose-500/40 bg-rose-950/60 px-4 py-2 text-xs font-medium text-rose-200">
          Backend Notice: {bannerError}
        </div>
      )}

      <div className="flex flex-1 flex-col lg:flex-row">
        <NavRail
          activeTab={activeTab}
          onSelectTab={setActiveTab}
          hasPendingGraph={graphState.has_pending}
        />

        <main className="min-w-0 flex-1">
          {activeTab === "command" && (
            <div className="grid grid-cols-1 gap-4 p-4 xl:grid-cols-[33fr_39fr_28fr]">
              {/* LEFT COLUMN (33%) */}
              <div className="min-w-0 space-y-4">
                <TopologyGraphView
                  graph={graphState.confirmed_graph}
                  servicesHealth={servicesHealth}
                  rcaResult={rcaResult}
                />
                <TimelineWaterfall timeline={rcaResult?.timeline ?? []} />
              </div>

              {/* CENTER COLUMN (39%) */}
              <div className="min-w-0 space-y-4">
                <VerdictCard
                  rcaResult={rcaResult}
                  onSelectLogId={(id) => setHighlightedLogId(id)}
                />
                <SuggestedFixCard
                  plan={rcaResult?.remediation_plan ?? null}
                  role={role}
                  onPreviewFix={handlePreviewFix}
                  onTestUnauthorized={handleTestUnauthorized}
                  busyAction={busyAction}
                />
                {!incidentState?.active_scenario && (!rcaResult || rcaResult.verdict !== "identified") && (
                  <CenterIdleStrip
                    servicesHealth={servicesHealth}
                    logCount={logs.length}
                    busyAction={busyAction}
                    onInjectFault={handleInjectFault}
                  />
                )}
              </div>

              {/* RIGHT COLUMN (28%) */}
              <div className="min-w-0 space-y-4">
                <HealthStrip servicesHealth={servicesHealth} />
                <LogTail
                  logs={logs}
                  sseConnected={sseConnected}
                  highlightedLogId={highlightedLogId}
                  onClearHighlight={() => setHighlightedLogId(null)}
                  paused={logsPaused}
                  onTogglePause={() => setLogsPaused((v) => !v)}
                  onClearLogs={() => setLogs([])}
                />
              </div>
            </div>
          )}

          {activeTab === "traffic" && (
            <TrafficChaosView
              activeScenario={incidentState?.active_scenario ?? null}
              onInjectFault={handleInjectFault}
              onResetSystem={handleResetSystem}
              onRunDiagnosis={handleRunDiagnosis}
              busyAction={busyAction}
            />
          )}

          {activeTab === "vault" && (
            <IngestionVaultView
              graphState={graphState}
              runbooks={runbooks}
              onGraphUpdated={refreshGraph}
              onRunbooksUpdated={refreshRunbooks}
            />
          )}

          {activeTab === "audit" && (
            <AuditScorecardView
              incidentState={incidentState}
              rcaResult={rcaResult}
              auditEntries={auditEntries}
              onRefreshAudit={refreshAudit}
            />
          )}
        </main>
      </div>

      <ApprovalModal
        preview={previewPlan}
        role={role}
        onClose={() => setPreviewPlan(null)}
        onApprove={handleApproveRemediation}
      />
    </div>
  );
}
