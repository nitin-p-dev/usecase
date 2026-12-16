"use client";

import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Lock,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";
import type { ApproveResponse, OperatorRole, PlanPreview } from "@/lib/types";

interface ApprovalModalProps {
  preview: PlanPreview | null;
  role: OperatorRole;
  onClose: () => void;
  onApprove: (
    planId: string,
    payload: {
      approval_token: string;
      approved_by: string;
      plan_hash: string;
      preview_ack: boolean;
    }
  ) => Promise<{ httpStatus: number; data: ApproveResponse }>;
}

export default function ApprovalModal({ preview, role, onClose, onApprove }: ApprovalModalProps) {
  const [checked, setChecked] = useState(false);
  const [operatorName, setOperatorName] = useState("On-Call SRE");
  const [approvalToken, setApprovalToken] = useState("NEXUS-APPROVE");
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<{ httpStatus: number; data: ApproveResponse } | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  if (!preview) return null;

  const isObserver = role === "observer";
  const verification = result?.data?.recovery_verification;
  const isSuccess = result?.httpStatus === 200 && verification?.verified;

  const handleSubmit = async () => {
    setErrorMsg(null);
    setSubmitting(true);
    try {
      const res = await onApprove(preview.plan_id, {
        approval_token: approvalToken.trim(),
        approved_by: operatorName.trim(),
        plan_hash: preview.plan_hash,
        preview_ack: checked,
      });
      setResult(res);
      if (res.httpStatus >= 400) {
        setErrorMsg(res.data.detail || res.data.error || `HTTP ${res.httpStatus}`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Approval execution failed");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Remediation Approval Gate"
    >
      <div className="max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-2xl border border-slate-700 bg-[#0f1623] shadow-2xl">
        {/* Modal Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 text-emerald-400" />
            <div>
              <h3 className="text-base font-bold text-slate-50">
                Human-in-the-Loop Remediation Approval
              </h3>
              <p className="font-mono text-xs text-slate-400">
                {preview.plan_id} · Target: {preview.target_service} · Action: {preview.action_type}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-4 p-5 text-xs">
          {/* Governance Banner for Observer */}
          {isObserver && (
            <div className="flex items-center gap-2.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3.5 py-2.5 text-amber-200">
              <Lock className="h-4 w-4 shrink-0 text-amber-400" />
              <span>
                <strong>Governance Lock:</strong> Switch to{" "}
                <strong>On-Call SRE (Approver)</strong> role in the top header to authorize execution.
              </span>
            </div>
          )}

          {/* Side-by-Side State & Config Diff */}
          <div className="rounded-xl border border-slate-800 bg-[#0b111d] p-3.5">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold uppercase tracking-wider text-slate-300">
                Dry-Run State & Config Diff
              </span>
              {typeof preview.diff?.summary === "string" && (
                <span className="rounded bg-sky-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-sky-300">
                  {preview.diff.summary}
                </span>
              )}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-lg border border-rose-500/30 bg-rose-950/25 p-3">
                <div className="mb-1.5 font-mono text-[11px] font-bold text-rose-300">
                  CURRENT STATE (FAULTY)
                </div>
                <pre className="overflow-x-auto font-mono text-[11px] text-rose-100">
                  {JSON.stringify(preview.current_state, null, 2)}
                </pre>
              </div>
              <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/25 p-3">
                <div className="mb-1.5 font-mono text-[11px] font-bold text-emerald-300">
                  PROPOSED STATE (TARGET)
                </div>
                <pre className="overflow-x-auto font-mono text-[11px] text-emerald-100">
                  {JSON.stringify(preview.proposed_state, null, 2)}
                </pre>
              </div>
            </div>
          </div>

          {/* Impact & Rollback */}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-3">
              <div className="mb-1 font-semibold text-slate-200">Expected Impact</div>
              <p className="text-slate-300">{preview.expected_impact}</p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-3">
              <div className="mb-1 font-semibold text-slate-200">Rollback Plan</div>
              <p className="text-slate-300">{preview.rollback_plan}</p>
            </div>
          </div>

          {/* What Will NOT Happen */}
          <div className="rounded-lg border border-emerald-500/25 bg-emerald-950/15 p-3">
            <div className="mb-1.5 font-semibold text-emerald-300">What Will NOT Happen (Safety Guarantees)</div>
            <ul className="space-y-1 text-slate-300">
              {preview.what_will_not_happen.map((item) => (
                <li key={item} className="flex items-center gap-1.5">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  {item}
                </li>
              ))}
            </ul>
          </div>

          {/* Hash Lock */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-[#0b111d] px-3 py-2 font-mono text-[11px] text-slate-400">
            <span>SHA-256 Plan Hash: {preview.plan_hash.slice(0, 24)}…</span>
            <span>Endpoint: {preview.target_endpoint}</span>
          </div>

          {/* Dual Recovery Verification Output */}
          {result && (
            <div
              data-testid="recovery-verification-panel"
              className={`rounded-xl border p-3.5 ${
                isSuccess
                  ? "border-emerald-500/40 bg-emerald-950/30"
                  : "border-rose-500/40 bg-rose-950/30"
              }`}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold text-slate-100">
                  {isSuccess ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  ) : (
                    <XCircle className="h-4 w-4 text-rose-400" />
                  )}
                  {isSuccess
                    ? `Dual Recovery Verified (${verification.consecutive_passes}/3 Consecutive Passes)`
                    : `Execution Rejected / Incomplete (HTTP ${result.httpStatus})`}
                </div>
                {typeof result.data.recovery_time_sec === "number" && (
                  <span className="font-mono font-bold text-emerald-300">
                    {result.data.recovery_time_sec.toFixed(2)}s
                  </span>
                )}
              </div>

              {verification && (
                <div className="mt-2.5 space-y-1 font-mono text-[11px]">
                  {verification.attempts.slice(-4).map((att) => (
                    <div
                      key={att.attempt}
                      className="flex items-center justify-between rounded bg-[#090d16]/80 px-2.5 py-1 text-slate-300"
                    >
                      <span>Attempt #{att.attempt}</span>
                      <span>
                        5/5 Health:{" "}
                        {Object.values(att.health).every((c) => c === 200) ? "200 OK" : "DEGRADED"} ·
                        /checkout: {att.checkout_status}
                      </span>
                      <span className={att.passed ? "font-bold text-emerald-400" : "text-rose-400"}>
                        {att.passed ? `PASS (${att.consecutive_ok}/3)` : "FAIL"}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {errorMsg && <p className="mt-1.5 text-rose-200">{errorMsg}</p>}
            </div>
          )}

          {/* Approval Controls */}
          {!isSuccess && (
            <div className="space-y-3 border-t border-slate-800 pt-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-slate-400">Operator Name</span>
                  <input
                    type="text"
                    value={operatorName}
                    disabled={isObserver || submitting}
                    onChange={(e) => setOperatorName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-[#0b111d] px-3 py-2 text-xs text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-50"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-slate-400">Approval Token</span>
                  <input
                    type="text"
                    value={approvalToken}
                    disabled={isObserver || submitting}
                    onChange={(e) => setApprovalToken(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-[#0b111d] px-3 py-2 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-50"
                  />
                </label>
              </div>

              <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-800 bg-[#0b111d] px-3 py-2.5 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={isObserver || submitting}
                  onChange={(e) => setChecked(e.target.checked)}
                  className="h-4 w-4 accent-emerald-500"
                />
                <span>I have reviewed the diff and authorize this remediation</span>
              </label>

              {errorMsg && !result && (
                <div className="flex items-center gap-2 text-rose-300">
                  <AlertTriangle className="h-4 w-4" />
                  <span>{errorMsg}</span>
                </div>
              )}

              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-700"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={isObserver || !checked || submitting}
                  onClick={handleSubmit}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <ShieldCheck className="h-4 w-4" />
                  {submitting ? "Executing & Verifying..." : "Approve & Execute"}
                </button>
              </div>
            </div>
          )}

          {isSuccess && (
            <div className="flex justify-end pt-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
              >
                Done · Return to Command Center
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
