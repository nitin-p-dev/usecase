"use client";

import { useState } from "react";
import {
  BookOpen,
  CheckCircle2,
  ChevronDown,
  FileText,
  GitBranch,
  Lock,
  Upload,
} from "lucide-react";
import { confirmGraph, ingestDiagram, ingestRunbook } from "@/lib/api";
import type { GraphStateResponse, RunbookChunk, TopologyGraph } from "@/lib/types";

interface IngestionVaultViewProps {
  graphState: GraphStateResponse;
  runbooks: RunbookChunk[];
  onGraphUpdated: () => Promise<void>;
  onRunbooksUpdated: () => Promise<void>;
}

export default function IngestionVaultView({
  graphState,
  runbooks,
  onGraphUpdated,
  onRunbooksUpdated,
}: IngestionVaultViewProps) {
  const [diagStatus, setDiagStatus] = useState<{
    mode: string;
    fileName: string;
    message: string;
    llmModel?: string | null;
    llmLatencyMs?: number | null;
    llmError?: string | null;
  } | null>(null);
  const [editableJson, setEditableJson] = useState<string>("");
  const [diagError, setDiagError] = useState<string | null>(null);
  const [rbError, setRbError] = useState<string | null>(null);
  const [rbMessage, setRbMessage] = useState<string | null>(null);
  const [uploadingDiag, setUploadingDiag] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [uploadingRb, setUploadingRb] = useState(false);
  const [expandedChunkId, setExpandedChunkId] = useState<string | null>(null);

  const handleDiagramUpload = async (file: File | undefined) => {
    if (!file) return;
    setDiagError(null);
    setUploadingDiag(true);
    try {
      const res = await ingestDiagram(file);
      setDiagStatus({
        mode: res.extraction_mode,
        fileName: res.file_name,
        message: res.message,
        llmModel: res.llm_model ?? null,
        llmLatencyMs: res.llm_latency_ms ?? null,
        llmError: res.llm_error ?? null,
      });
      setEditableJson(JSON.stringify(res.pending_graph, null, 2));
      await onGraphUpdated();
    } catch (err) {
      setDiagError(err instanceof Error ? err.message : "Diagram ingestion failed");
    } finally {
      setUploadingDiag(false);
    }
  };

  const handleConfirmGraph = async () => {
    setDiagError(null);
    setConfirming(true);
    try {
      let parsed: TopologyGraph | undefined;
      if (editableJson.trim()) {
        parsed = JSON.parse(editableJson) as TopologyGraph;
      }
      await confirmGraph(parsed);
      setDiagStatus((prev) =>
        prev ? { ...prev, message: "Topology confirmed & locked into active graph.json" } : null
      );
      await onGraphUpdated();
    } catch (err) {
      setDiagError(err instanceof Error ? err.message : "Invalid graph JSON or confirm failed");
    } finally {
      setConfirming(false);
    }
  };

  const handleRunbookUpload = async (file: File | undefined) => {
    if (!file) return;
    setRbError(null);
    setRbMessage(null);
    setUploadingRb(true);
    try {
      const res = await ingestRunbook(file);
      setRbMessage(`Ingested '${res.file_name}' (${res.chunk_count} chunk(s))`);
      await onRunbooksUpdated();
    } catch (err) {
      setRbError(err instanceof Error ? err.message : "Runbook upload failed");
    } finally {
      setUploadingRb(false);
    }
  };

  const previewGraph = graphState.pending_graph || graphState.confirmed_graph;

  return (
    <div className="grid gap-6 p-5 lg:grid-cols-2">
      {/* Architecture Diagram Ingestion & Graph Confirmation */}
      <section className="space-y-4 rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <GitBranch className="h-5 w-5 text-sky-400" />
            <div>
              <h2 className="text-base font-bold text-slate-50">Architecture Diagram & Graph Editor</h2>
              <p className="text-xs text-slate-400">
                Upload PNG/JPG/PDF diagram → extracts pending topology → requires explicit confirmation before RCA uses it.
              </p>
            </div>
          </div>
          <span
            className={`rounded-full px-2.5 py-0.5 text-[11px] font-bold ${
              graphState.has_pending
                ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
                : "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/35"
            }`}
          >
            {graphState.has_pending ? "PENDING CONFIRMATION" : "CONFIRMED ACTIVE"}
          </span>
        </div>

        {/* Upload Dropzone */}
        <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-700 bg-[#0b111d] px-4 py-5 text-center transition hover:border-sky-500/60">
          <Upload className="h-6 w-6 text-sky-400" />
          <span className="mt-2 text-xs font-semibold text-slate-200">
            {uploadingDiag ? "Extracting topology..." : "Upload Architecture Diagram (PNG / JPG / PDF)"}
          </span>
          <span className="mt-0.5 text-[11px] text-slate-400">
            Calls `POST /api/ingest/diagram` (Vision LLM if key present, deterministic fallback otherwise)
          </span>
          <input
            type="file"
            accept=".png,.jpg,.jpeg,.pdf"
            className="hidden"
            onChange={(e) => handleDiagramUpload(e.target.files?.[0])}
          />
        </label>

        {diagStatus && (
          <div className="rounded-lg border border-sky-500/35 bg-sky-500/10 p-3 text-xs text-sky-100">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">{diagStatus.fileName}</span>
              <div className="flex items-center gap-1.5">
                {diagStatus.llmModel && (
                  <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
                    {diagStatus.llmModel}
                    {diagStatus.llmLatencyMs != null ? ` (${diagStatus.llmLatencyMs}ms)` : ""}
                  </span>
                )}
                <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-amber-300">
                  extraction_mode: {diagStatus.mode}
                </span>
              </div>
            </div>
            <p className="mt-1 text-sky-200/90">{diagStatus.message}</p>
            {diagStatus.llmError && (
              <p className="mt-1 rounded bg-slate-950/60 px-2 py-1 font-mono text-[11px] text-amber-300">
                llm_error: {diagStatus.llmError}
              </p>
            )}
          </div>
        )}

        {diagError && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
            {diagError}
          </div>
        )}

        {/* Extracted / Active Nodes & Edges Preview */}
        <div className="space-y-2 rounded-lg border border-slate-800 bg-[#0b111d] p-3 text-xs">
          <div className="font-semibold text-slate-200">
            {graphState.has_pending ? "Pending Extracted Edges" : "Active Confirmed Edges"} (
            {previewGraph.edges.length})
          </div>
          <div className="flex flex-wrap gap-1.5 font-mono text-[11px]">
            {previewGraph.edges.map((e, idx) => (
              <span
                key={`${e.source}-${e.target}-${idx}`}
                className="rounded border border-slate-700 bg-[#111927] px-2 py-1 text-slate-200"
              >
                {e.source} → {e.target} <span className="text-sky-400">({e.label || e.protocol})</span>
              </span>
            ))}
          </div>
        </div>

        {/* Editable JSON for Human Verification */}
        <div>
          <label className="mb-1 block text-xs font-semibold text-slate-300">
            Human-Editable Topology JSON (optional edit before locking)
          </label>
          <textarea
            rows={8}
            value={editableJson || JSON.stringify(previewGraph, null, 2)}
            onChange={(e) => setEditableJson(e.target.value)}
            className="w-full rounded-lg border border-slate-800 bg-[#090d16] p-3 font-mono text-[11px] text-slate-200 focus:border-sky-500 focus:outline-none"
          />
        </div>

        <button
          type="button"
          disabled={confirming}
          onClick={handleConfirmGraph}
          className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
        >
          <Lock className="h-3.5 w-3.5" />
          {confirming ? "Locking Topology..." : "Confirm & Lock Topology"}
        </button>
      </section>

      {/* Runbook Vault & Uploader */}
      <section className="space-y-4 rounded-xl border border-slate-800 bg-[#0f1623] p-5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <BookOpen className="h-5 w-5 text-indigo-400" />
            <div>
              <h2 className="text-base font-bold text-slate-50">Operational Runbook Vault</h2>
              <p className="text-xs text-slate-400">
                Indexed PDF & Markdown runbooks with regex signatures and allowlisted remediation actions.
              </p>
            </div>
          </div>
          <span className="rounded-full bg-indigo-500/15 px-2.5 py-0.5 font-mono text-xs font-semibold text-indigo-200">
            {runbooks.length} chunks
          </span>
        </div>

        <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-700 bg-[#0b111d] px-4 py-4 text-center transition hover:border-indigo-500/60">
          <Upload className="h-5 w-5 text-indigo-400" />
          <span className="mt-1.5 text-xs font-semibold text-slate-200">
            {uploadingRb ? "Parsing runbook..." : "Upload New Runbook (PDF or Markdown)"}
          </span>
          <span className="mt-0.5 text-[11px] text-slate-400">Calls `POST /api/ingest/runbook`</span>
          <input
            type="file"
            accept=".pdf,.md,.txt"
            className="hidden"
            onChange={(e) => handleRunbookUpload(e.target.files?.[0])}
          />
        </label>

        {rbMessage && (
          <div className="flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-950/30 px-3 py-2 text-xs text-emerald-200">
            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            {rbMessage}
          </div>
        )}

        {rbError && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
            {rbError}
          </div>
        )}

        <div className="max-h-[480px] space-y-2.5 overflow-y-auto pr-1">
          {runbooks.map((chunk) => {
            const expanded = expandedChunkId === chunk.id;
            return (
              <div key={chunk.id} className="rounded-xl border border-slate-800 bg-[#0b111d]">
                <button
                  type="button"
                  onClick={() => setExpandedChunkId(expanded ? null : chunk.id)}
                  className="flex w-full items-start justify-between gap-3 p-3.5 text-left hover:bg-slate-800/40"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <FileText className="h-4 w-4 shrink-0 text-indigo-400" />
                      <span className="font-mono text-xs font-bold text-slate-100">{chunk.file_name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                        p.{chunk.page}
                      </span>
                      <span className="rounded bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-sky-300">
                        {chunk.service}
                      </span>
                      {chunk.action_type && (
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                          {chunk.action_type}
                        </span>
                      )}
                    </div>
                    <div className="truncate font-mono text-[11px] text-amber-300">
                      sig: {chunk.regex_signature || "—"}
                    </div>
                  </div>
                  <ChevronDown
                    className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${
                      expanded ? "rotate-180" : ""
                    }`}
                  />
                </button>

                {expanded && (
                  <div className="border-t border-slate-800 bg-[#090d16] p-3.5 text-xs">
                    <div className="mb-1.5 font-semibold text-slate-200">{chunk.section}</div>
                    <pre className="whitespace-pre-wrap font-sans text-xs leading-relaxed text-slate-300">
                      {chunk.text}
                    </pre>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}
