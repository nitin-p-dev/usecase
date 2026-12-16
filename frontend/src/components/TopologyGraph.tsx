"use client";

import "@xyflow/react/dist/style.css";

import { useEffect, useMemo } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { Database, Server } from "lucide-react";
import type { RcaResult, ServiceHealth, TopologyGraph } from "@/lib/types";

interface TopologyGraphProps {
  graph: TopologyGraph;
  servicesHealth: Record<string, ServiceHealth>;
  rcaResult: RcaResult | null;
}

type NodeStatusKind = "root_cause" | "blast_radius" | "healthy" | "unaffected";

interface ServiceNodePayload extends Record<string, unknown> {
  label: string;
  nodeId: string;
  port: number | null;
  nodeType: string;
  statusKind: NodeStatusKind;
  httpStatus: number | null;
  latencyMs: number | null;
  errorRate: number | null;
}

const DEFAULT_POSITIONS: Record<string, { x: number; y: number }> = {
  gateway: { x: 0, y: 130 },
  auth: { x: 230, y: 10 },
  order: { x: 230, y: 225 },
  inventory: { x: 460, y: 145 },
  payment: { x: 460, y: 310 },
  sqlite_db: { x: 690, y: 145 },
};

function computeLayout(graph: TopologyGraph): Record<string, { x: number; y: number }> {
  const allKnown = graph.nodes.every((n) => Boolean(DEFAULT_POSITIONS[n.id]));
  if (allKnown) return DEFAULT_POSITIONS;

  // Deterministic topological column layout for custom uploaded graphs
  const inDegree: Record<string, number> = {};
  const adj: Record<string, string[]> = {};
  for (const n of graph.nodes) {
    inDegree[n.id] = 0;
    adj[n.id] = [];
  }
  for (const e of graph.edges) {
    if (adj[e.source]) adj[e.source].push(e.target);
    if (typeof inDegree[e.target] === "number") inDegree[e.target] += 1;
  }

  const depth: Record<string, number> = {};
  const queue = graph.nodes.filter((n) => (inDegree[n.id] || 0) === 0).map((n) => n.id);
  for (const id of queue) depth[id] = 0;

  while (queue.length > 0) {
    const curr = queue.shift()!;
    for (const nxt of adj[curr] || []) {
      depth[nxt] = Math.max(depth[nxt] ?? 0, (depth[curr] ?? 0) + 1);
      queue.push(nxt);
    }
  }

  const byCol: Record<number, string[]> = {};
  for (const n of graph.nodes) {
    const col = depth[n.id] ?? 0;
    if (!byCol[col]) byCol[col] = [];
    byCol[col].push(n.id);
  }

  const pos: Record<string, { x: number; y: number }> = {};
  for (const [colStr, ids] of Object.entries(byCol)) {
    const col = Number(colStr);
    ids.forEach((id, idx) => {
      pos[id] = { x: 20 + col * 235, y: 25 + idx * 125 };
    });
  }
  return pos;
}

const STYLE_BY_STATUS: Record<NodeStatusKind, { container: string; pill: string; badgeText: string }> = {
  root_cause: {
    container: "border-rose-500 bg-rose-950/70 node-root-pulse",
    pill: "bg-rose-500/20 text-rose-300 border-rose-500/40",
    badgeText: "ROOT CAUSE",
  },
  blast_radius: {
    container: "border-amber-500 bg-amber-950/45 shadow-lg shadow-amber-950/30",
    pill: "bg-amber-500/20 text-amber-300 border-amber-500/40",
    badgeText: "BLAST RADIUS",
  },
  healthy: {
    container: "border-emerald-500/70 bg-[#10231e]",
    pill: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
    badgeText: "HEALTHY",
  },
  unaffected: {
    container: "border-slate-600 bg-[#151e2e]",
    pill: "bg-slate-700/50 text-slate-300 border-slate-600",
    badgeText: "UNAFFECTED",
  },
};

function ServiceFlowNode({ data }: NodeProps<Node<ServiceNodePayload>>) {
  const palette = STYLE_BY_STATUS[data.statusKind];
  const isDb = data.nodeType === "database";

  return (
    <div
      className={`min-w-[185px] rounded-xl border-2 px-3.5 py-3 text-slate-100 transition-all ${palette.container}`}
    >
      <Handle type="target" position={Position.Left} className="!h-2.5 !w-2.5 !border-slate-900 !bg-slate-400" />
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          {isDb ? (
            <Database className="h-4 w-4 text-slate-300" />
          ) : (
            <Server className="h-4 w-4 text-slate-300" />
          )}
          <span className="text-[14px] font-bold tracking-tight text-white">{data.nodeId}</span>
        </div>
        {data.port && <span className="font-mono text-[13px] font-semibold text-slate-300">:{data.port}</span>}
      </div>

      <div className="mt-2 flex items-center justify-between gap-2">
        <span className={`rounded border px-2 py-0.5 text-[11px] font-bold tracking-wide ${palette.pill}`}>
          {palette.badgeText}
        </span>
        {data.httpStatus !== null && (
          <span
            className={`font-mono text-[13px] font-bold ${
              data.httpStatus === 200 ? "text-emerald-300" : "text-rose-300"
            }`}
          >
            {data.httpStatus === 0 ? "DOWN" : data.httpStatus}
          </span>
        )}
      </div>

      {data.latencyMs !== null && (
        <div className="mt-2 flex items-center justify-between border-t border-white/10 pt-1.5 font-mono text-[12px] text-slate-200">
          <span>lat: {data.latencyMs.toFixed(1)}ms</span>
          <span>err: {((data.errorRate ?? 0) * 100).toFixed(0)}%</span>
        </div>
      )}
      <Handle type="source" position={Position.Right} className="!h-2.5 !w-2.5 !border-slate-900 !bg-slate-400" />
    </div>
  );
}

const NODE_TYPES = { serviceNode: ServiceFlowNode };

function AutoFitOnGraphChange({ nodeCount }: { nodeCount: number }) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    if (nodeCount > 0) {
      const id = setTimeout(() => {
        void fitView({ padding: 0.12, duration: 200 });
      }, 60);
      return () => clearTimeout(id);
    }
  }, [fitView, nodeCount]);
  return null;
}

export default function TopologyGraphView({ graph, servicesHealth, rcaResult }: TopologyGraphProps) {
  const positions = useMemo(() => computeLayout(graph), [graph]);

  const rootService = rcaResult?.verdict === "identified" ? rcaResult.root_cause?.service ?? null : null;
  const affectedSet = useMemo(
    () => new Set(rcaResult?.verdict === "identified" ? rcaResult.blast_radius?.affected_services ?? [] : []),
    [rcaResult]
  );

  const flowNodes: Node<ServiceNodePayload>[] = useMemo(() => {
    return graph.nodes.map((node) => {
      const live = servicesHealth[node.id];
      let statusKind: NodeStatusKind = "healthy";

      if (rootService) {
        if (node.id === rootService) {
          statusKind = "root_cause";
        } else if (affectedSet.has(node.id)) {
          statusKind = "blast_radius";
        } else {
          statusKind = "unaffected";
        }
      } else if (live) {
        if (live.http_status >= 500 || live.status === "unhealthy" || live.status === "unreachable") {
          statusKind = "root_cause";
        } else if (live.status === "degraded" || live.active_faults.length > 0) {
          statusKind = "blast_radius";
        } else {
          statusKind = "healthy";
        }
      } else if (node.type === "database") {
        statusKind = "unaffected";
      }

      return {
        id: node.id,
        type: "serviceNode",
        position: positions[node.id] || { x: 40, y: 40 },
        data: {
          label: node.label,
          nodeId: node.id,
          port: node.port ?? null,
          nodeType: node.type,
          statusKind,
          httpStatus: live ? live.http_status : null,
          latencyMs: live ? live.avg_latency_ms : null,
          errorRate: live ? live.error_rate : null,
        },
      };
    });
  }, [graph.nodes, positions, servicesHealth, rootService, affectedSet]);

  const flowEdges: Edge[] = useMemo(() => {
    return graph.edges.map((edge, idx) => {
      const isImpactedEdge =
        Boolean(rootService) &&
        (edge.target === rootService ||
          (affectedSet.has(edge.source) && affectedSet.has(edge.target)));

      const strokeColor = isImpactedEdge ? "#f59e0b" : "#38bdf8";
      return {
        id: `${edge.source}-${edge.target}-${idx}`,
        source: edge.source,
        target: edge.target,
        label: edge.label || edge.protocol || "",
        animated: true,
        style: { stroke: strokeColor, strokeWidth: isImpactedEdge ? 2.5 : 1.75 },
        labelStyle: { fill: "#cbd5e1", fontSize: 11, fontFamily: "var(--font-mono)" },
        labelBgStyle: { fill: "#0f1623", fillOpacity: 0.9 },
        markerEnd: { type: MarkerType.ArrowClosed, color: strokeColor },
      };
    });
  }, [graph.edges, rootService, affectedSet]);

  return (
    <section className="flex flex-col rounded-xl border border-slate-800 bg-[#0f1623]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3.5 py-2.5">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">Live Causal Dependency Graph</h2>
          <p className="text-xs text-slate-400">Edge A → B means A calls B (callee-first pruning)</p>
        </div>
        <div className="flex items-center gap-2 text-[11px]">
          <span className="inline-flex items-center gap-1 text-rose-300">
            <span className="h-2 w-2 rounded-full bg-rose-500" /> Root
          </span>
          <span className="inline-flex items-center gap-1 text-amber-300">
            <span className="h-2 w-2 rounded-full bg-amber-500" /> Blast
          </span>
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <span className="h-2 w-2 rounded-full bg-emerald-500" /> Healthy
          </span>
        </div>
      </div>

      <div className="h-[360px] w-full">
        <ReactFlowProvider>
          <ReactFlow
            nodes={flowNodes}
            edges={flowEdges}
            nodeTypes={NODE_TYPES}
            fitView
            minZoom={0.25}
            maxZoom={1.5}
            fitViewOptions={{ padding: 0.12 }}
            proOptions={{ hideAttribution: true }}
            nodesDraggable={false}
            nodesConnectable={false}
          >
            <AutoFitOnGraphChange nodeCount={flowNodes.length} />
            <Background color="#1e293b" gap={20} size={1} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </ReactFlowProvider>
      </div>
    </section>
  );
}
