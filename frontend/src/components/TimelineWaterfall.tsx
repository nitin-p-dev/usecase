"use client";

import { Clock } from "lucide-react";
import type { TimelineItem } from "@/lib/types";

interface TimelineWaterfallProps {
  timeline: TimelineItem[];
}

export default function TimelineWaterfall({ timeline }: TimelineWaterfallProps) {
  const maxDelta = Math.max(0.5, ...timeline.map((t) => t.delta_sec));

  return (
    <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-3.5">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Clock className="h-4 w-4 text-sky-400" />
          <h2 className="text-sm font-semibold text-slate-100">Causal Propagation Waterfall</h2>
        </div>
        <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
          First ≠ Loudest Proof
        </span>
      </div>

      {timeline.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-800 bg-[#0b111d] px-3 py-5 text-center text-xs text-slate-400">
          No anomaly propagation sequence recorded. Run Diagnosis during a fault to view T0 onset vs downstream cascade.
        </div>
      ) : (
        <div className="space-y-2.5">
          {timeline.map((item) => {
            const offsetPct = Math.min(80, Math.round((item.delta_sec / maxDelta) * 75));
            const isRoot = item.role === "root_cause";
            const isLoud = item.role === "loud_edge_symptom";

            return (
              <div key={`${item.service}-${item.ts}`} className="rounded-lg border border-slate-800/80 bg-[#0b111d] p-2.5">
                <div className="mb-1.5 flex items-center justify-between text-xs">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-bold text-slate-100">{item.service}</span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                        isRoot
                          ? "bg-rose-500/20 text-rose-300"
                          : isLoud
                            ? "bg-amber-500/20 text-amber-300"
                            : "bg-slate-700/60 text-slate-300"
                      }`}
                    >
                      {isRoot ? "T0 Root Cause" : isLoud ? "Loud Edge Symptom" : "Cascade Symptom"}
                    </span>
                  </div>
                  <div className="flex items-center gap-2 font-mono text-[11px]">
                    <span className={isRoot ? "font-bold text-rose-300" : "text-amber-300"}>
                      T+{item.delta_sec.toFixed(3)}s
                    </span>
                    <span className="text-slate-400">({item.anomaly_count} events)</span>
                  </div>
                </div>

                {/* Waterfall Bar */}
                <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
                  <div
                    style={{ left: `${offsetPct}%`, width: `${Math.max(12, 100 - offsetPct)}%` }}
                    className={`absolute top-0 h-full rounded-full ${
                      isRoot ? "bg-rose-500" : isLoud ? "bg-amber-500" : "bg-sky-500/70"
                    }`}
                  />
                </div>

                <p className="mt-1.5 truncate font-mono text-[11px] text-slate-400" title={item.sample_msg}>
                  {item.sample_msg}
                </p>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
