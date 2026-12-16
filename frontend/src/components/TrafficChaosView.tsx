"use client";

import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FlaskConical,
  Play,
  RotateCcw,
  Send,
  XCircle,
} from "lucide-react";
import { probeRoute } from "@/lib/api";
import type { ProbeResult, ScenarioId } from "@/lib/types";

interface TrafficChaosViewProps {
  activeScenario: string | null;
  onInjectFault: (scenario: ScenarioId) => Promise<void>;
  onResetSystem: () => Promise<void>;
  onRunDiagnosis: () => Promise<void>;
  busyAction: string | null;
}

const ROUTES: { route: "/checkout" | "/account" | "/catalog"; method: string; desc: string }[] = [
  {
    route: "/checkout",
    method: "POST",
    desc: "Authenticated flow touching Gateway -> Auth -> Order -> Inventory + Payment -> SQLite DB",
  },
  {
    route: "/account",
    method: "GET",
    desc: "Authenticated route touching Gateway -> Auth only (isolated from Order/Inventory/Payment)",
  },
  {
    route: "/catalog",
    method: "GET",
    desc: "Public unauthenticated route served locally by Gateway (proves partial blast radius)",
  },
];

const SCENARIOS: {
  id: ScenarioId;
  title: string;
  target: string;
  badge: string;
  details: string;
}[] = [
  {
    id: "pool_exhaust",
    title: "1. Inventory DB Pool Exhaustion",
    target: "inventory (:5004)",
    badge: "Proves First ≠ Loudest",
    details:
      "Holds all 5 asyncio.Semaphore permits on logs/inventory.db. Inventory emits quiet rate-limited CRITICAL logs at T0 while Gateway floods 50+ ERRORs.",
  },
  {
    id: "bad_config",
    title: "2. Payment Bad Config Rollout (v2)",
    target: "payment (:5005)",
    badge: "Proves Config Diff Rollback",
    details:
      "Deploys config v2 with PAYMENT_TIMEOUT_MS=0. Payment rejects /charge with 500 while /account and /catalog stay healthy.",
  },
  {
    id: "auth_latency",
    title: "3. Auth Latency Cascade",
    target: "auth (:5002)",
    badge: "Proves Partial Blast Radius",
    details:
      "Injects 3500ms latency on Auth /verify exceeding Gateway 1500ms timeout. Both /checkout and /account fail while public /catalog stays 200 OK.",
  },
  {
    id: "order_kill",
    title: "4. Order Service Crash (503)",
    target: "order (:5003)",
    badge: "Proves 503 Health Isolation",
    details:
      "Forces Order /health and /create to return 503 unhealthy. Gateway cascades on /checkout while /account and /catalog remain 200 OK.",
  },
];

export default function TrafficChaosView({
  activeScenario,
  onInjectFault,
  onResetSystem,
  onRunDiagnosis,
  busyAction,
}: TrafficChaosViewProps) {
  const [probes, setProbes] = useState<Record<string, ProbeResult>>({});
  const [probingRoute, setProbingRoute] = useState<string | null>(null);

  const runOneProbe = async (route: "/checkout" | "/account" | "/catalog") => {
    setProbingRoute(route);
    try {
      const res = await probeRoute(route);
      setProbes((prev) => ({ ...prev, [route]: res }));
    } finally {
      setProbingRoute(null);
    }
  };

  const runAllProbes = async () => {
    setProbingRoute("all");
    try {
      const results = await Promise.all(ROUTES.map((r) => probeRoute(r.route)));
      setProbes((prev) => {
        const next = { ...prev };
        for (const r of results) next[r.route] = r;
        return next;
      });
    } finally {
      setProbingRoute(null);
    }
  };

  return (
    <div className="space-y-6 p-5">
      {/* Live Customer Journey Tester */}
      <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-bold text-slate-50">Live Customer Journey Tester</h2>
            <p className="text-xs text-slate-400">
              Executes live HTTP requests through Gateway (:5001) via backend `POST /api/probe` to verify user-facing
              outages and recovery.
            </p>
          </div>
          <button
            type="button"
            disabled={probingRoute !== null}
            onClick={runAllProbes}
            className="inline-flex items-center gap-2 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {probingRoute === "all" ? "Running All 3..." : "Run All 3 Probes"}
          </button>
        </div>

        <div className="grid gap-4 md:grid-cols-3">
          {ROUTES.map((item) => {
            const res = probes[item.route];
            return (
              <div
                key={item.route}
                className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#0b111d] p-4"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-sm font-bold text-slate-100">
                      <span className="mr-1.5 text-sky-400">{item.method}</span>
                      {item.route}
                    </span>
                    {res && (
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[11px] font-bold ${
                          res.ok
                            ? "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/40"
                            : "bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/40"
                        }`}
                      >
                        {res.ok ? <CheckCircle2 className="h-3 w-3" /> : <XCircle className="h-3 w-3" />}
                        {res.status_code} {res.ok ? "OK" : "FAIL"}
                      </span>
                    )}
                  </div>
                  <p className="mt-1.5 text-xs text-slate-400">{item.desc}</p>
                </div>

                <div className="mt-4 space-y-2.5">
                  {res && (
                    <div className="rounded-lg border border-slate-800 bg-[#090d16] p-2.5 font-mono text-[11px]">
                      <div className="mb-1 flex items-center justify-between text-slate-400">
                        <span>Latency</span>
                        <span className="font-bold text-slate-200">{res.latency_ms.toFixed(1)} ms</span>
                      </div>
                      <p className="max-h-16 overflow-y-auto break-all text-slate-300">{res.body_preview}</p>
                    </div>
                  )}

                  <button
                    type="button"
                    disabled={probingRoute !== null}
                    onClick={() => runOneProbe(item.route)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs font-semibold text-slate-100 transition hover:border-sky-500/50 hover:bg-slate-800 disabled:opacity-50"
                  >
                    <Send className="h-3.5 w-3.5 text-sky-400" />
                    {probingRoute === item.route ? "Sending..." : "Send Live Request"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* 4 Chaos Scenario Triggers */}
      <section className="rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <FlaskConical className="h-5 w-5 text-rose-400" />
            <div>
              <h2 className="text-base font-bold text-slate-50">Chaos Fault Injection Lab</h2>
              <p className="text-xs text-slate-400">
                Triggers real failures in local microservices (`:5001–:5005`) and opens a live incident window.
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={onRunDiagnosis}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              Run Diagnosis
            </button>
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={onResetSystem}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-700 disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Reset System
            </button>
          </div>
        </div>

        <div className="grid gap-4 md:grid-cols-2">
          {SCENARIOS.map((sc) => {
            const isActive = activeScenario === sc.id;
            return (
              <div
                key={sc.id}
                className={`flex flex-col justify-between rounded-xl border p-4 transition ${
                  isActive
                    ? "border-rose-500/60 bg-rose-950/25"
                    : "border-slate-800 bg-[#0b111d]"
                }`}
              >
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-bold text-slate-100">{sc.title}</h3>
                    <span className="rounded-full border border-indigo-500/35 bg-indigo-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-200">
                      {sc.badge}
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-amber-300">Target: {sc.target}</div>
                  <p className="mt-2 text-xs leading-relaxed text-slate-300">{sc.details}</p>
                </div>

                <div className="mt-4 flex items-center justify-between gap-2">
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => onInjectFault(sc.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-rose-500 disabled:opacity-50"
                  >
                    <AlertTriangle className="h-3.5 w-3.5" />
                    {isActive ? "Active Fault (Re-Inject)" : "Inject Fault"}
                  </button>
                  {isActive && (
                    <span className="font-mono text-xs font-semibold text-rose-300">● ACTIVE</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}
