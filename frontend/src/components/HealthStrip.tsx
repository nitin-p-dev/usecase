"use client";

import type { ServiceHealth } from "@/lib/types";

interface HealthStripProps {
  servicesHealth: Record<string, ServiceHealth>;
}

const ORDERED_SERVICES = ["gateway", "auth", "order", "inventory", "payment"];

export default function HealthStrip({ servicesHealth }: HealthStripProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-3">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
          Live Service Health (2s Poll)
        </h2>
        <span className="font-mono text-[11px] text-slate-400">5 Microservices</span>
      </div>

      <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 xl:grid-cols-1">
        {ORDERED_SERVICES.map((svcName) => {
          const svc = servicesHealth[svcName];
          const httpStatus = svc?.http_status ?? 0;
          const status = svc?.status ?? "unreachable";
          const isUnhealthy = httpStatus >= 500 || status === "unhealthy" || status === "unreachable";
          const isDegraded = !isUnhealthy && (status === "degraded" || (svc?.active_faults?.length ?? 0) > 0);

          return (
            <div
              key={svcName}
              className={`flex items-center justify-between rounded-lg border px-2.5 py-2 text-xs ${
                isUnhealthy
                  ? "border-rose-500/40 bg-rose-950/30"
                  : isDegraded
                    ? "border-amber-500/40 bg-amber-950/25"
                    : "border-slate-800 bg-[#0b111d]"
              }`}
            >
              <div className="flex items-center gap-2">
                <span
                  className={`h-2 w-2 rounded-full ${
                    isUnhealthy ? "bg-rose-500" : isDegraded ? "bg-amber-400" : "bg-emerald-400"
                  }`}
                />
                <span className="font-mono font-semibold text-slate-100">{svcName}</span>
                <span className="font-mono text-[11px] text-slate-400">:{svc?.port ?? "—"}</span>
              </div>

              <div className="flex items-center gap-2.5 font-mono text-[11px]">
                <span
                  className={`font-bold ${
                    isUnhealthy ? "text-rose-300" : isDegraded ? "text-amber-300" : "text-emerald-400"
                  }`}
                >
                  {httpStatus === 0 ? "ERR" : `${httpStatus} OK`}
                </span>
                <span className="text-slate-300">{svc ? `${svc.avg_latency_ms.toFixed(0)}ms` : "—"}</span>
                <span className="text-slate-400">
                  {svc ? `${(svc.error_rate * 100).toFixed(0)}%` : "—"}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
