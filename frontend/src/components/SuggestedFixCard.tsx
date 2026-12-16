"use client";

import { useState } from "react";
import { Lock, ShieldAlert, ShieldCheck, Wrench } from "lucide-react";
import type { OperatorRole, RemediationPlanSummary } from "@/lib/types";

interface SuggestedFixCardProps {
  plan: RemediationPlanSummary | null;
  role: OperatorRole;
  onPreviewFix: (planId: string) => Promise<void>;
  onTestUnauthorized: (planId: string) => Promise<{ httpStatus: number; detail: string }>;
  busyAction: string | null;
}

export default function SuggestedFixCard({
  plan,
  role,
  onPreviewFix,
  onTestUnauthorized,
  busyAction,
}: SuggestedFixCardProps) {
  const [unauthProof, setUnauthProof] = useState<{ httpStatus: number; detail: string } | null>(null);

  if (!plan) {
    return (
      <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
          <ShieldCheck className="h-4 w-4 text-emerald-400" />
          Safe Remediation Gate
        </div>
        <p className="mt-1.5 text-xs text-slate-400">
          No pending remediation plan. When RCA identifies a root cause, an allowlisted dry-run remediation proposal
          will appear here awaiting explicit human approval.
        </p>
      </section>
    );
  }

  const handleUnauthorizedTest = async () => {
    const res = await onTestUnauthorized(plan.plan_id);
    setUnauthProof(res);
  };

  const isExecuted = plan.status === "executed";

  return (
    <section className="space-y-3 rounded-xl border border-slate-800 bg-[#0f1623] p-4">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Wrench className="h-4 w-4 text-amber-400" />
          <h2 className="text-sm font-bold text-slate-100">Suggested Allowlisted Remediation</h2>
        </div>
        <span
          className={`rounded-full px-2 py-0.5 font-mono text-[11px] font-bold uppercase ${
            isExecuted
              ? "bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40"
              : "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
          }`}
        >
          {plan.status}
        </span>
      </div>

      {/* Zero Auto-Execution Safety Banner */}
      <div className="flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-200">
        <Lock className="h-4 w-4 shrink-0 text-amber-400" />
        <span>Zero Auto-Execution: Explicit Engineer Approval Required (Dry-Run Diff + SHA-256 Plan Lock)</span>
      </div>

      <div className="grid grid-cols-2 gap-2 rounded-lg border border-slate-800 bg-[#0b111d] p-3 text-xs">
        <div>
          <div className="text-[11px] text-slate-400">Target Service</div>
          <div className="font-mono text-sm font-bold text-slate-100">{plan.target_service}</div>
        </div>
        <div>
          <div className="text-[11px] text-slate-400">Allowlisted Action</div>
          <div className="font-mono text-sm font-bold text-sky-300">{plan.action_type}</div>
        </div>
        <div className="col-span-2 border-t border-slate-800 pt-1.5 font-mono text-[11px] text-slate-400">
          Plan ID: {plan.plan_id} · SHA-256: {plan.plan_hash.slice(0, 16)}…
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={busyAction !== null || isExecuted}
          onClick={() => onPreviewFix(plan.plan_id)}
          className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
        >
          <ShieldCheck className="h-4 w-4" />
          {isExecuted ? "Remediation Executed" : "Preview Fix & Diff"}
        </button>

        <button
          type="button"
          disabled={busyAction !== null || isExecuted}
          onClick={handleUnauthorizedTest}
          className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/20 disabled:opacity-50"
        >
          <ShieldAlert className="h-4 w-4 text-rose-400" />
          Test Unauthorized Execute (403)
        </button>
      </div>

      {role === "observer" && !isExecuted && (
        <p className="text-xs text-amber-300">
          Current role is <strong>Observer (Read-Only)</strong>. You can preview diffs, while execution requires{" "}
          <strong>On-Call SRE (Approver)</strong>.
        </p>
      )}

      {unauthProof && (
        <div
          data-testid="unauth-proof-banner"
          className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-2.5 text-xs text-rose-200"
        >
          <div className="font-mono font-bold text-rose-300">
            Blocked HTTP {unauthProof.httpStatus} — Zero Unapproved State Change
          </div>
          <p className="mt-0.5 text-rose-200/90">
            {unauthProof.detail}. Attempt recorded in immutable audit.log.
          </p>
        </div>
      )}
    </section>
  );
}
