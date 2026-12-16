"use client";

import { useMemo, useState } from "react";
import { ChevronDown, Pause, Play, Search, Terminal, Trash2, X } from "lucide-react";
import type { LogEvent } from "@/lib/types";

interface LogTailProps {
  logs: LogEvent[];
  sseConnected: boolean;
  highlightedLogId: string | null;
  onClearHighlight: () => void;
  paused: boolean;
  onTogglePause: () => void;
  onClearLogs: () => void;
}

const SERVICE_TABS = ["all", "gateway", "auth", "order", "inventory", "payment"];

const LEVEL_BADGE: Record<string, string> = {
  INFO: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  WARN: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  ERROR: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  CRITICAL: "bg-red-600/30 text-red-200 border-red-500/60",
};

function formatShortUtc(ts: string): string {
  const tIdx = ts.indexOf("T");
  if (tIdx === -1) return ts;
  return ts.slice(tIdx + 1, ts.length - 1);
}

export default function LogTail({
  logs,
  sseConnected,
  highlightedLogId,
  onClearHighlight,
  paused,
  onTogglePause,
  onClearLogs,
}: LogTailProps) {
  const [serviceFilter, setServiceFilter] = useState<string>("all");
  const [errorsOnly, setErrorsOnly] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return logs
      .filter((evt) => {
        if (highlightedLogId && evt.id === highlightedLogId) return true;
        if (serviceFilter !== "all" && evt.service !== serviceFilter) return false;
        if (errorsOnly && evt.level !== "ERROR" && evt.level !== "CRITICAL") return false;
        if (q) {
          const hay = `${evt.id} ${evt.trace_id} ${evt.service} ${evt.msg} ${evt.route}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .slice(-200)
      .reverse();
  }, [logs, serviceFilter, errorsOnly, searchQuery, highlightedLogId]);

  return (
    <section className="flex h-[540px] flex-col rounded-xl border border-slate-800 bg-[#0f1623]">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2.5">
        <div className="flex items-center gap-2">
          <Terminal className="h-4 w-4 text-emerald-400" />
          <h2 className="text-sm font-semibold text-slate-100">Live SSE Log Tail</h2>
          <span className="font-mono text-[11px] text-slate-400">({filtered.length})</span>
          <span
            className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
              sseConnected ? "bg-emerald-500/15 text-emerald-300" : "bg-amber-500/15 text-amber-300"
            }`}
          >
            {sseConnected ? "SSE OK" : "RECONNECTING"}
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onTogglePause}
            className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] font-medium transition ${
              paused
                ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                : "border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-700"
            }`}
          >
            {paused ? <Play className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
            {paused ? "Resume" : "Pause"}
          </button>
          <button
            type="button"
            onClick={onClearLogs}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] font-medium text-slate-300 transition hover:bg-slate-700"
          >
            <Trash2 className="h-3 w-3" />
            Clear
          </button>
        </div>
      </div>

      {/* Service Filter Tabs & Search */}
      <div className="space-y-2 border-b border-slate-800 bg-[#0b111d] px-3 py-2">
        <div className="flex flex-nowrap items-center gap-1 overflow-x-auto pb-0.5">
          {SERVICE_TABS.map((svc) => (
            <button
              key={svc}
              type="button"
              onClick={() => setServiceFilter(svc)}
              className={`shrink-0 whitespace-nowrap rounded px-2 py-0.5 font-mono text-[11px] font-medium transition ${
                serviceFilter === svc
                  ? "bg-sky-500/20 text-sky-300 ring-1 ring-sky-500/40"
                  : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
              }`}
            >
              {svc}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search trace_id, log_id, msg..."
              className="w-full rounded-md border border-slate-800 bg-[#0f1623] py-1.5 pl-8 pr-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500/50 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={() => setErrorsOnly((v) => !v)}
            className={`rounded-md border px-2 py-1.5 text-[11px] font-semibold transition ${
              errorsOnly
                ? "border-rose-500/50 bg-rose-500/20 text-rose-300"
                : "border-slate-800 bg-[#0f1623] text-slate-400 hover:text-slate-200"
            }`}
          >
            ERROR/CRIT
          </button>
        </div>

        {highlightedLogId && (
          <div className="flex items-center justify-between rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs text-sky-200">
            <span>
              Highlighted citation: <strong className="font-mono">{highlightedLogId}</strong>
            </span>
            <button type="button" onClick={onClearHighlight} className="text-sky-300 hover:text-white">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Streaming Rows */}
      <div className="flex-1 divide-y divide-slate-800/70 overflow-y-auto font-mono text-[12px]">
        {filtered.length === 0 ? (
          <div className="p-6 text-center font-sans text-xs text-slate-400">
            Waiting for matching log events on `/api/logs/stream`...
          </div>
        ) : (
          filtered.map((evt) => {
            const isHighlighted = highlightedLogId === evt.id;
            const isExpanded = expandedId === evt.id || isHighlighted;
            const badgeStyle = LEVEL_BADGE[evt.level] ?? "bg-slate-700 text-slate-200 border-slate-600";

            return (
              <div
                key={evt.id}
                className={
                  isHighlighted
                    ? "bg-sky-500/15 ring-1 ring-inset ring-sky-400/60"
                    : "hover:bg-slate-800/40"
                }
              >
                <button
                  type="button"
                  onClick={() => setExpandedId(isExpanded ? null : evt.id)}
                  className="flex w-full items-start gap-2 px-2.5 py-2 text-left"
                >
                  <ChevronDown
                    className={`mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500 transition-transform ${
                      isExpanded ? "rotate-180" : ""
                    }`}
                  />
                  <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-bold ${badgeStyle}`}>
                    {evt.level}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="font-bold text-slate-200">
                        {evt.service} <span className="font-normal text-slate-400">{evt.route}</span>
                      </span>
                      <span className="shrink-0 text-slate-400">
                        {formatShortUtc(evt.ts)} · {evt.status} · {evt.latency_ms.toFixed(0)}ms
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-slate-300">{evt.msg}</p>
                  </div>
                </button>

                {isExpanded && (
                  <div className="space-y-1 border-t border-slate-800/80 bg-[#0a0f1a] px-3 py-2 text-[11px] text-slate-300">
                    <div className="break-words text-slate-100">{evt.msg}</div>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-400">
                      <span>id: {evt.id}</span>
                      <span>trace: {evt.trace_id}</span>
                      {evt.template_id && <span>cluster: {evt.template_id}</span>}
                    </div>
                    {evt.template_str && (
                      <div className="text-sky-300/90">Drain3 template: {evt.template_str}</div>
                    )}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
