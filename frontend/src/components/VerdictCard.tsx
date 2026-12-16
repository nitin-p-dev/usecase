"use client";

import { useState } from "react";
import {
  AlertOctagon,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  FileSearch,
  HelpCircle,
  Layers,
  XCircle,
} from "lucide-react";
import type { RcaResult, RunbookRef } from "@/lib/types";

interface VerdictCardProps {
  rcaResult: RcaResult | null;
  onSelectLogId: (logId: string) => void;
}

export default function VerdictCard({ rcaResult, onSelectLogId }: VerdictCardProps) {
  const [selectedRunbook, setSelectedRunbook] = useState<RunbookRef | null>(null);
  const [showRuledOut, setShowRuledOut] = useState<boolean>(true);
  const [showNotChecked, setShowNotChecked] = useState<boolean>(false);

  if (!rcaResult) {
    return (
      <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="flex items-center gap-2.5">
          <FileSearch className="h-5 w-5 text-sky-400" />
          <h2 className="text-base font-semibold text-slate-100">RCA Diagnosis Verdict</h2>
        </div>
        <p className="mt-2 text-sm text-slate-400">
          System is monitoring live streams. Inject a fault scenario or click{" "}
          <span className="font-semibold text-slate-200">Run Diagnosis</span> to evaluate root cause, blast radius,
          and citations.
        </p>
      </section>
    );
  }

  const isIdentified = rcaResult.verdict === "identified" && Boolean(rcaResult.root_cause);
  const rc = rcaResult.root_cause;
  const score = rc?.score ?? 0;
  const confidence = !isIdentified ? "INCONCLUSIVE" : score >= 0.8 ? "HIGH" : "MEDIUM";
  const blast = rcaResult.blast_radius;

  return (
    <section className="space-y-4 rounded-xl border border-slate-800 bg-[#0f1623] p-4">
      {/* Headline & Confidence Pill */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            {isIdentified ? (
              <AlertOctagon className="h-5 w-5 text-rose-400" />
            ) : (
              <CheckCircle2 className="h-5 w-5 text-emerald-400" />
            )}
            <h2 className="text-base font-bold text-slate-50">
              {isIdentified
                ? `Root Cause: ${rc!.service} (${rc!.matched_signature || "anomaly onset"})`
                : "System Healthy / Inconclusive"}
            </h2>
          </div>
          <p className="text-sm text-slate-300">
            {rcaResult.explanation?.summary ||
              rcaResult.summary ||
              "Insufficient anomaly evidence to assign a fault."}
          </p>
        </div>

        <div className="flex flex-col items-end gap-1">
          <span
            className={`rounded-full px-2.5 py-0.5 text-xs font-bold tracking-wide ${
              confidence === "HIGH"
                ? "bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/40"
                : confidence === "MEDIUM"
                  ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
                  : "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/35"
            }`}
          >
            CONFIDENCE: {confidence} {isIdentified ? `(${(score * 100).toFixed(0)}%)` : ""}
          </span>
          <span className="font-mono text-[11px] text-slate-400">
            Diagnosed in {rcaResult.diagnosis_time_sec.toFixed(3)}s
          </span>
        </div>
      </div>

      {/* Blast Radius Panel */}
      <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-3">
        <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
          <Layers className="h-3.5 w-3.5 text-amber-400" />
          Blast Radius & Route Isolation
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <div className="mb-1 text-[11px] font-medium text-slate-400">Impacted User Routes</div>
            <div className="flex flex-wrap gap-1.5">
              {blast.impacted_routes.length === 0 ? (
                <span className="text-xs text-slate-500">None</span>
              ) : (
                blast.impacted_routes.map((r) => (
                  <span
                    key={r}
                    className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-xs font-semibold text-rose-300"
                  >
                    <XCircle className="h-3 w-3" /> {r} DOWN
                  </span>
                ))
              )}
            </div>
          </div>

          <div>
            <div className="mb-1 text-[11px] font-medium text-slate-400">Unaffected Healthy Routes</div>
            <div className="flex flex-wrap gap-1.5">
              {blast.unaffected_routes.length === 0 ? (
                <span className="text-xs text-slate-500">None</span>
              ) : (
                blast.unaffected_routes.map((r) => (
                  <span
                    key={r}
                    className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-xs font-semibold text-emerald-300"
                  >
                    <CheckCircle2 className="h-3 w-3" /> {r} OK
                  </span>
                ))
              )}
            </div>
          </div>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-2 text-xs">
          <span className="text-slate-400">Affected Services:</span>
          {blast.affected_services.length === 0 ? (
            <span className="text-slate-500">None</span>
          ) : (
            blast.affected_services.map((s) => (
              <span
                key={s}
                className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-amber-300"
              >
                {s}
              </span>
            ))
          )}
        </div>
      </div>

      {/* Clickable Evidence & Runbook Chips */}
      {isIdentified && (
        <div className="space-y-2.5">
          <div>
            <div className="mb-1.5 text-xs font-semibold text-slate-300">
              Evidence Citations (click log_id to highlight in Live Tail)
            </div>
            <div className="flex flex-wrap gap-1.5">
              {rcaResult.evidence.map((ev) => (
                <button
                  key={ev.log_id}
                  type="button"
                  onClick={() => onSelectLogId(ev.log_id)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/35 bg-sky-500/10 px-2 py-1 font-mono text-[11px] text-sky-200 transition hover:border-sky-400 hover:bg-sky-500/20"
                  title={ev.msg}
                >
                  <span className="font-bold">{ev.log_id}</span>
                  <span className="text-sky-400/80">[{ev.service}]</span>
                </button>
              ))}
            </div>
          </div>

          {rcaResult.runbook_refs.length > 0 && (
            <div>
              <div className="mb-1.5 text-xs font-semibold text-slate-300">Matched Runbooks</div>
              <div className="flex flex-wrap gap-1.5">
                {rcaResult.runbook_refs.map((rb) => (
                  <button
                    key={rb.chunk_id}
                    type="button"
                    onClick={() =>
                      setSelectedRunbook(selectedRunbook?.chunk_id === rb.chunk_id ? null : rb)
                    }
                    className="inline-flex items-center gap-1.5 rounded-md border border-indigo-500/35 bg-indigo-500/10 px-2.5 py-1 text-xs font-medium text-indigo-200 transition hover:bg-indigo-500/20"
                  >
                    <BookOpen className="h-3.5 w-3.5 text-indigo-400" />
                    {rb.file_name} · p.{rb.page}
                  </button>
                ))}
              </div>

              {selectedRunbook && (
                <div className="mt-2 rounded-lg border border-indigo-500/30 bg-[#0b111d] p-3 text-xs">
                  <div className="flex items-center justify-between font-semibold text-indigo-200">
                    <span>
                      {selectedRunbook.file_name} (Page {selectedRunbook.page})
                    </span>
                    <span className="font-mono text-[11px] text-emerald-300">
                      Action: {selectedRunbook.action_type}
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-amber-300">
                    Signature: {selectedRunbook.regex_signature}
                  </div>
                  <p className="mt-1.5 whitespace-pre-wrap text-slate-300">{selectedRunbook.excerpt}</p>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Collapsible Ruled Out & Not Checked */}
      <div className="space-y-2 border-t border-slate-800 pt-2.5 text-xs">
        <button
          type="button"
          onClick={() => setShowRuledOut((v) => !v)}
          className="flex w-full items-center justify-between rounded-md bg-[#0b111d] px-3 py-2 text-left font-semibold text-slate-200 hover:bg-slate-800/60"
        >
          <span>Ruled Out Hypotheses ({rcaResult.ruled_out.length})</span>
          <ChevronDown className={`h-4 w-4 transition-transform ${showRuledOut ? "rotate-180" : ""}`} />
        </button>

        {showRuledOut && (
          <div className="space-y-1.5 pl-1">
            {rcaResult.ruled_out.length === 0 ? (
              <p className="px-2 text-slate-500">No downstream cascade hypotheses pruned.</p>
            ) : (
              rcaResult.ruled_out.map((ro) => (
                <div
                  key={ro.service}
                  className="rounded-lg border border-slate-800 bg-[#0b111d] px-3 py-2 text-slate-300"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-bold text-amber-300">{ro.service}</span>
                    <span className="font-mono text-[11px] text-slate-400">
                      {ro.error_count} errors · T0={ro.onset_ts}
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-slate-400">{ro.reason}</p>
                </div>
              ))
            )}
          </div>
        )}

        <button
          type="button"
          onClick={() => setShowNotChecked((v) => !v)}
          className="flex w-full items-center justify-between rounded-md bg-[#0b111d] px-3 py-2 text-left font-semibold text-slate-300 hover:bg-slate-800/60"
        >
          <span className="inline-flex items-center gap-1.5">
            <HelpCircle className="h-3.5 w-3.5 text-slate-400" />
            Not Checked Scope Boundaries ({rcaResult.not_checked.length})
          </span>
          <ChevronDown className={`h-4 w-4 transition-transform ${showNotChecked ? "rotate-180" : ""}`} />
        </button>

        {showNotChecked && (
          <ul className="list-disc space-y-1 pl-6 text-slate-400">
            {rcaResult.not_checked.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
