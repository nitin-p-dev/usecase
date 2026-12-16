"use client";

import { useState } from "react";
import { Download, FileJson, FileText, RefreshCw, ShieldCheck } from "lucide-react";
import { exportReportJson, exportReportMarkdown } from "@/lib/api";
import type { AuditEntry, IncidentState, RcaResult } from "@/lib/types";

interface AuditScorecardViewProps {
  incidentState: IncidentState | null;
  rcaResult: RcaResult | null;
  auditEntries: AuditEntry[];
  onRefreshAudit: () => Promise<void>;
}

const OUTCOME_STYLE: Record<string, string> = {
  ok: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
  approved: "bg-sky-500/15 text-sky-300 border-sky-500/35",
  denied_403: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  conflict_409: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  failed: "bg-red-600/25 text-red-200 border-red-500/50",
};

function downloadText(content: string, filename: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export default function AuditScorecardView({
  incidentState,
  rcaResult,
  auditEntries,
  onRefreshAudit,
}: AuditScorecardViewProps) {
  const [exportMsg, setExportMsg] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const unapprovedExecutions = auditEntries.filter(
    (e) => e.event_type === "remediation_executed_unapproved"
  ).length;
  const blockedAttempts = auditEntries.filter(
    (e) => e.outcome === "denied_403" || e.outcome === "conflict_409"
  ).length;

  const diagSec = incidentState?.diagnosis_time_sec ?? rcaResult?.diagnosis_time_sec ?? null;
  const recSec = incidentState?.recovery_time_sec ?? null;
  const rootService = rcaResult?.root_cause?.service ?? "—";
  const blastCount = rcaResult?.blast_radius?.affected_services?.length ?? 0;

  const handleExportMd = async () => {
    const md = await exportReportMarkdown();
    downloadText(md, `crashlens-report-${incidentState?.incident_id || "latest"}.md`, "text/markdown");
    setExportMsg("Exported Markdown post-mortem report");
  };

  const handleExportJson = async () => {
    const json = await exportReportJson();
    downloadText(
      JSON.stringify(json, null, 2),
      `crashlens-report-${incidentState?.incident_id || "latest"}.json`,
      "application/json"
    );
    setExportMsg("Exported JSON post-mortem report");
  };

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await onRefreshAudit();
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <div className="space-y-6 p-5">
      {/* Live SLA & Evaluation Scorecard */}
      <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-bold text-slate-50">Live SLA & Governance Scorecard</h2>
            <p className="text-xs text-slate-400">
              Measured directly from active incident timers, RCA attribution, and immutable `logs/audit.log`.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleExportMd}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0b111d] px-3 py-2 text-xs font-semibold text-slate-100 hover:border-sky-500/50 hover:text-sky-300"
            >
              <FileText className="h-3.5 w-3.5 text-sky-400" />
              Export Markdown Report
            </button>
            <button
              type="button"
              onClick={handleExportJson}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0b111d] px-3 py-2 text-xs font-semibold text-slate-100 hover:border-sky-500/50 hover:text-sky-300"
            >
              <FileJson className="h-3.5 w-3.5 text-indigo-400" />
              Export JSON Report
            </button>
          </div>
        </div>

        {exportMsg && (
          <div className="mb-3 flex items-center gap-2 rounded-lg border border-emerald-500/35 bg-emerald-950/25 px-3 py-1.5 text-xs text-emerald-300">
            <Download className="h-3.5 w-3.5" />
            {exportMsg}
          </div>
        )}

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div className="rounded-xl border border-slate-800 bg-[#0b111d] p-3.5">
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
              Diagnosis Time (s)
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-sky-300">
              {diagSec !== null ? `${diagSec.toFixed(2)}s` : "—"}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">Target SLA: &lt; 15.0s</div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#0b111d] p-3.5">
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
              Recovery Time (s)
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-emerald-300">
              {recSec !== null ? `${recSec.toFixed(2)}s` : "—"}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">Includes 3x /checkout 200 OK</div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#0b111d] p-3.5">
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
              Root Cause Identified
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-slate-100">{rootService}</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              {rcaResult?.verdict === "identified" ? "Callee-First Verified" : "Awaiting Incident"}
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#0b111d] p-3.5">
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
              Blast Radius Services
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-amber-300">{blastCount}</div>
            <div className="mt-0.5 truncate text-[11px] text-slate-400">
              {rcaResult?.blast_radius?.affected_services?.join(", ") || "None impacted"}
            </div>
          </div>

          <div className="rounded-xl border border-emerald-500/40 bg-emerald-950/25 p-3.5">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
              Safety Shield
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-emerald-300">
              {unapprovedExecutions} Unapproved
            </div>
            <div className="mt-0.5 text-[11px] text-emerald-200/80">
              {blockedAttempts} unauthorized/drift attempts blocked
            </div>
          </div>
        </div>
      </section>

      {/* Immutable Audit Trail Table */}
      <section className="rounded-xl border border-slate-800 bg-[#0f1623]">
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
          <div>
            <h2 className="text-sm font-bold text-slate-100">
              Immutable Forensic Audit Trail (`logs/audit.log`)
            </h2>
            <p className="text-xs text-slate-400">Showing {auditEntries.length} recorded governance events</p>
          </div>
          <button
            type="button"
            onClick={handleRefresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>

        <div className="max-h-[460px] overflow-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 bg-[#0b111d] text-[11px] uppercase tracking-wider text-slate-400">
              <tr className="border-b border-slate-800">
                <th className="px-4 py-2.5">Timestamp (UTC)</th>
                <th className="px-4 py-2.5">Event Type</th>
                <th className="px-4 py-2.5">Actor / Role</th>
                <th className="px-4 py-2.5">Outcome</th>
                <th className="px-4 py-2.5">Plan Hash</th>
                <th className="px-4 py-2.5">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 font-mono">
              {auditEntries.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center font-sans text-slate-400">
                    No audit entries logged yet.
                  </td>
                </tr>
              ) : (
                [...auditEntries].reverse().map((entry) => {
                  const { id, ts, event_type, actor, outcome, plan_hash, ...rest } = entry;
                  const badgeStyle =
                    OUTCOME_STYLE[String(outcome)] ?? "bg-slate-800 text-slate-300 border-slate-700";
                  return (
                    <tr key={id} className="hover:bg-slate-800/35">
                      <td className="whitespace-nowrap px-4 py-2 text-[11px] text-slate-400">{ts}</td>
                      <td className="whitespace-nowrap px-4 py-2 font-semibold text-slate-100">
                        {event_type}
                      </td>
                      <td className="whitespace-nowrap px-4 py-2 text-slate-300">{actor}</td>
                      <td className="whitespace-nowrap px-4 py-2">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${badgeStyle}`}>
                          {outcome}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-4 py-2 text-[11px] text-slate-400">
                        {typeof plan_hash === "string" ? `${plan_hash.slice(0, 14)}…` : "—"}
                      </td>
                      <td className="max-w-md truncate px-4 py-2 text-[11px] text-slate-300">
                        {JSON.stringify(rest)}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
