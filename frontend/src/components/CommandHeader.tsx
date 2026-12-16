"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Cpu,
  Download,
  Eye,
  Play,
  RotateCcw,
  ShieldCheck,
  Timer,
  Zap,
} from "lucide-react";
import type { IncidentState, LlmHealthStatus, OperatorRole, ScenarioId } from "@/lib/types";

interface CommandHeaderProps {
  sseConnected: boolean;
  role: OperatorRole;
  onRoleChange: (role: OperatorRole) => void;
  incidentState: IncidentState | null;
  llmStatus: LlmHealthStatus | null;
  selectedScenario: ScenarioId;
  onScenarioChange: (scenario: ScenarioId) => void;
  autoRca: boolean;
  onAutoRcaChange: (enabled: boolean) => void;
  onInjectFault: (scenario: ScenarioId) => Promise<void>;
  onRunDiagnosis: () => Promise<void>;
  onResetSystem: () => Promise<void>;
  onExportReport: () => Promise<void>;
  busyAction: string | null;
  recoveryStartedAtMs: number | null;
}

const SCENARIO_OPTIONS: { id: ScenarioId; label: string }[] = [
  { id: "pool_exhaust", label: "1. Inventory DB Pool Exhaustion" },
  { id: "bad_config", label: "2. Payment Bad Config Rollout" },
  { id: "auth_latency", label: "3. Auth Latency Cascade" },
  { id: "order_kill", label: "4. Order Service Crash (503)" },
];

export default function CommandHeader({
  sseConnected,
  role,
  onRoleChange,
  incidentState,
  llmStatus,
  selectedScenario,
  onScenarioChange,
  autoRca,
  onAutoRcaChange,
  onInjectFault,
  onRunDiagnosis,
  onResetSystem,
  onExportReport,
  busyAction,
  recoveryStartedAtMs,
}: CommandHeaderProps) {
  const [liveDiagSec, setLiveDiagSec] = useState<number | null>(null);
  const [liveRecSec, setLiveRecSec] = useState<number | null>(null);

  useEffect(() => {
    const diagFinal = incidentState?.diagnosis_time_sec;
    const faultEpoch = incidentState?.fault_injected_epoch;

    if (typeof diagFinal === "number") {
      setLiveDiagSec(diagFinal);
      return;
    }
    if (!faultEpoch) {
      setLiveDiagSec(null);
      return;
    }

    const update = () => {
      const elapsed = Math.max(0, Date.now() / 1000 - faultEpoch);
      setLiveDiagSec(Number(elapsed.toFixed(1)));
    };
    update();
    const id = setInterval(update, 100);
    return () => clearInterval(id);
  }, [incidentState?.diagnosis_time_sec, incidentState?.fault_injected_epoch]);

  useEffect(() => {
    const recFinal = incidentState?.recovery_time_sec;
    if (typeof recFinal === "number") {
      setLiveRecSec(recFinal);
      return;
    }
    if (!recoveryStartedAtMs) {
      setLiveRecSec(null);
      return;
    }
    const update = () => {
      const elapsed = Math.max(0, (Date.now() - recoveryStartedAtMs) / 1000);
      setLiveRecSec(Number(elapsed.toFixed(1)));
    };
    update();
    const id = setInterval(update, 100);
    return () => clearInterval(id);
  }, [incidentState?.recovery_time_sec, recoveryStartedAtMs]);

  const diagLocked = typeof incidentState?.diagnosis_time_sec === "number";
  const recLocked = typeof incidentState?.recovery_time_sec === "number";
  const llmVerified = llmStatus?.llm_verified === true;
  const llmConfigured = llmStatus?.llm_configured === true;
  const llmFailed = llmConfigured && !llmVerified;
  const llmTooltip = llmVerified
    ? `Verified ${llmStatus?.llm_model ?? "Gemini"} (${llmStatus?.llm_latency_ms?.toFixed(0) ?? "?"}ms)`
    : llmFailed
      ? `Gemini verification failed: ${llmStatus?.llm_error || "Probe failed"}`
      : "No Gemini API key configured; running 100% deterministic RCA";

  return (
    <header className="sticky top-0 z-30 border-b border-slate-800/90 bg-[#0b111d]/95 backdrop-blur">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        {/* Brand & Engine Status */}
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-sky-500/30 bg-sky-500/10 text-sky-400">
              <Activity className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-bold tracking-tight text-slate-50 sm:text-base">
                  CrashLens · AI Incident Commander
                </h1>
                <span className="rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.5 text-[11px] font-medium text-slate-300">
                  Team Nexus
                </span>
              </div>
              <div className="mt-0.5 flex items-center gap-2 text-xs">
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold ${
                    sseConnected
                      ? "bg-emerald-500/10 text-emerald-400 ring-1 ring-emerald-500/30"
                      : "bg-amber-500/10 text-amber-300 ring-1 ring-amber-500/30"
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      sseConnected ? "animate-pulse bg-emerald-400" : "bg-amber-400"
                    }`}
                  />
                  {sseConnected ? "LIVE STREAM" : "RECONNECTING"}
                </span>
                <span
                  data-testid="llm-engine-badge"
                  title={llmTooltip}
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ${
                    llmVerified
                      ? "bg-emerald-500/15 text-emerald-300 ring-emerald-500/35"
                      : llmFailed
                        ? "bg-amber-500/15 text-amber-300 ring-amber-500/35"
                        : "bg-indigo-500/10 text-indigo-300 ring-indigo-500/30"
                  }`}
                >
                  <Cpu className="h-3 w-3" />
                  {llmVerified ? "Core + LLM (Verified)" : "Deterministic Core"}
                  {llmFailed && <AlertTriangle className="h-3 w-3 text-amber-400" />}
                </span>
              </div>
            </div>
          </div>
        </div>

        {/* Live Stopwatch Timers + RBAC Role Switcher */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-[#111927] px-2.5 py-1.5">
            <Timer className={`h-4 w-4 ${diagLocked ? "text-emerald-400" : "text-amber-400"}`} />
            <div className="text-xs">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Diagnosis Timer</div>
              <div
                data-testid="diagnosis-timer"
                className={`font-mono text-sm font-bold ${
                  diagLocked
                    ? "text-emerald-400"
                    : liveDiagSec !== null
                      ? "text-amber-300"
                      : "text-slate-400"
                }`}
              >
                {liveDiagSec !== null ? `${liveDiagSec.toFixed(diagLocked ? 2 : 1)}s` : "0.0s"}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-[#111927] px-2.5 py-1.5">
            <ShieldCheck className={`h-4 w-4 ${recLocked ? "text-emerald-400" : "text-slate-400"}`} />
            <div className="text-xs">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Recovery Timer</div>
              <div
                data-testid="recovery-timer"
                className={`font-mono text-sm font-bold ${
                  recLocked
                    ? "text-emerald-400"
                    : liveRecSec !== null
                      ? "text-sky-300"
                      : "text-slate-400"
                }`}
              >
                {liveRecSec !== null ? `${liveRecSec.toFixed(recLocked ? 2 : 1)}s` : "0.0s"}
              </div>
            </div>
          </div>

          {/* 1-Click RBAC Role Switcher */}
          <div
            className="flex items-center rounded-lg border border-slate-800 bg-[#111927] p-0.5 text-xs"
            role="group"
            aria-label="Operator Role Switcher"
          >
            <button
              type="button"
              onClick={() => onRoleChange("approver")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 font-medium transition ${
                role === "approver"
                  ? "bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              On-Call SRE (Approver)
            </button>
            <button
              type="button"
              onClick={() => onRoleChange("observer")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 font-medium transition ${
                role === "observer"
                  ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              <Eye className="h-3.5 w-3.5" />
              Observer (Read-Only)
            </button>
          </div>
        </div>

        {/* Quick Controls */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 rounded-lg border border-slate-800 bg-[#111927] p-1">
            <select
              aria-label="Select fault scenario"
              value={selectedScenario}
              onChange={(e) => onScenarioChange(e.target.value as ScenarioId)}
              className="rounded bg-transparent px-2 py-1 text-xs font-medium text-slate-200 focus:outline-none"
            >
              {SCENARIO_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id} className="bg-[#0f1623] text-slate-100">
                  {opt.label}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => onInjectFault(selectedScenario)}
              className="inline-flex items-center gap-1.5 rounded-md bg-rose-600 px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-rose-500 disabled:opacity-50"
            >
              <AlertTriangle className="h-3.5 w-3.5" />
              {busyAction === "inject" ? "Injecting..." : "Inject Fault"}
            </button>
          </div>

          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-800 bg-[#111927] px-2.5 py-1.5 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={autoRca}
              onChange={(e) => onAutoRcaChange(e.target.checked)}
              className="h-3.5 w-3.5 accent-sky-500"
            />
            Auto-RCA (4s)
          </label>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={onRunDiagnosis}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {busyAction === "rca" ? "Analyzing..." : "Run Diagnosis"}
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={onResetSystem}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-semibold text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            {busyAction === "reset" ? "Resetting..." : "Reset System"}
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={onExportReport}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#111927] px-3 py-1.5 text-xs font-semibold text-slate-200 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
          >
            <Download className="h-3.5 w-3.5" />
            Export Report
          </button>
        </div>
      </div>

      {incidentState?.active_scenario && (
        <div className="flex items-center justify-between border-t border-rose-500/20 bg-rose-500/10 px-4 py-1 text-xs text-rose-200">
          <div className="flex items-center gap-2 font-medium">
            <Zap className="h-3.5 w-3.5 text-rose-400" />
            Active Fault Scenario:{" "}
            <span className="font-mono font-bold text-rose-300">{incidentState.active_scenario}</span>
            {incidentState.incident_id && (
              <span className="font-mono text-rose-300/80">({incidentState.incident_id})</span>
            )}
          </div>
          <span className="font-mono text-[11px] text-rose-300/80">
            Injected: {incidentState.fault_injected_at}
          </span>
        </div>
      )}
    </header>
  );
}
