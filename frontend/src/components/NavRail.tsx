"use client";

import { Activity, BookOpen, FlaskConical, ShieldCheck } from "lucide-react";
import type { NavTab } from "@/lib/types";

interface NavRailProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  hasPendingGraph: boolean;
}

const TABS: { id: NavTab; label: string; short: string; icon: typeof Activity }[] = [
  { id: "command", label: "Command Center", short: "Command", icon: Activity },
  { id: "traffic", label: "Traffic & Chaos Lab", short: "Chaos Lab", icon: FlaskConical },
  { id: "vault", label: "Topology & Runbooks", short: "Vault", icon: BookOpen },
  { id: "audit", label: "Audit & Scorecard", short: "Audit", icon: ShieldCheck },
];

export default function NavRail({ activeTab, onSelectTab, hasPendingGraph }: NavRailProps) {
  return (
    <aside className="flex w-full shrink-0 flex-row gap-1 border-b border-slate-800 bg-[#0b111d] p-2 lg:w-52 lg:flex-col lg:border-b-0 lg:border-r lg:p-3">
      <div className="mb-1 hidden px-2 text-[10px] font-bold uppercase tracking-widest text-slate-500 lg:block">
        SRE Views
      </div>
      {TABS.map((tab) => {
        const Icon = tab.icon;
        const active = activeTab === tab.id;
        return (
          <button
            key={tab.id}
            type="button"
            onClick={() => onSelectTab(tab.id)}
            className={`flex items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-xs font-semibold transition ${
              active
                ? "bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/40"
                : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-100"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Icon className={`h-4 w-4 shrink-0 ${active ? "text-sky-400" : "text-slate-400"}`} />
              <span className="hidden sm:inline">{tab.label}</span>
              <span className="sm:hidden">{tab.short}</span>
            </span>
            {tab.id === "vault" && hasPendingGraph && (
              <span className="h-2 w-2 rounded-full bg-amber-400" title="Pending graph confirmation" />
            )}
          </button>
        );
      })}
    </aside>
  );
}
