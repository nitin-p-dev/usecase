"use client";

import { Activity, AlertTriangle, CheckCircle2, Gauge, Terminal, Zap } from "lucide-react";
import type { ScenarioId, ServiceHealth } from "@/lib/types";

interface CenterIdleStripProps {
  servicesHealth: Record<string, ServiceHealth>;
  logCount: number;
  busyAction: string | null;
  onInjectFault: (scenario: ScenarioId) => Promise<void>;
}

const QUICK_SCENARIOS: { id: ScenarioId; label: string; hint: string }[] = [
  { id: "pool_exhaust", label: "Pool Exhaustion", hint: "Inventory :5004" },
  { id: "bad_config", label: "Bad Config v2", hint: "Payment :5005" },
  { id: "auth_latency", label: "Auth Latency", hint: "Auth :5002" },
  { id: "order_kill", label: "Order Crash 503", hint: "Order :5003" },
];

export default function CenterIdleStrip({
  servicesHealth,
  logCount,
  busyAction,
  onInjectFault,
}: CenterIdleStripProps) {
  const list = Object.values(servicesHealth);
  const totalCount = list.length || 5;
  const healthyCount = list.filter(
    (s) => s.http_status === 200 && s.status === "healthy"
  ).length;
  const gatewayLat = servicesHealth.gateway?.avg_latency_ms;

  return (
    <section
      data-testid="center-idle-strip"
      className="space-y-3 rounded-xl border border-slate-800 bg-[#0f1623] p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-emerald-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Live System Telemetry &amp; Quick-Launch Strip
          </h3>
        </div>
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[11px] font-semibold text-emerald-300 ring-1 ring-emerald-500/35">
          <CheckCircle2 className="h-3 w-3" />
          MONITORING IDLE
        </span>
      </div>

      <div className="grid grid-cols-3 gap-2.5 text-xs">
        <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-2.5">
          <div className="text-[11px] text-slate-400">Healthy Services</div>
          <div className="mt-0.5 font-mono text-base font-bold text-emerald-300">
            {healthyCount}/{totalCount}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-2.5">
          <div className="flex items-center gap-1 text-[11px] text-slate-400">
            <Gauge className="h-3 w-3 text-sky-400" /> Gateway Latency
          </div>
          <div className="mt-0.5 font-mono text-base font-bold text-sky-300">
            {typeof gatewayLat === "number" ? `${gatewayLat.toFixed(1)} ms` : "—"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#0b111d] p-2.5">
          <div className="flex items-center gap-1 text-[11px] text-slate-400">
            <Terminal className="h-3 w-3 text-indigo-400" /> Active Log Events
          </div>
          <div className="mt-0.5 font-mono text-base font-bold text-slate-100">{logCount}</div>
        </div>
      </div>

      <div>
        <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          <Zap className="h-3 w-3 text-rose-400" />
          1-Click Fault Scenario Quick-Launch
        </div>
        <div className="grid grid-cols-2 gap-2">
          {QUICK_SCENARIOS.map((sc) => (
            <button
              key={sc.id}
              type="button"
              disabled={busyAction !== null}
              onClick={() => onInjectFault(sc.id)}
              className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#0b111d] px-3 py-2 text-left text-xs transition hover:border-rose-500/50 hover:bg-rose-950/25 disabled:opacity-50"
            >
              <div>
                <div className="font-semibold text-slate-100">{sc.label}</div>
                <div className="font-mono text-[11px] text-slate-400">{sc.hint}</div>
              </div>
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}
