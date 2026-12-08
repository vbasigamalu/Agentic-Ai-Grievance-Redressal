"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import React, { useEffect, useState } from "react";
import {
  getPublicTrace,
  type PublicTraceOut,
  type PublicTraceSpanOut,
} from "@/lib/api";
import {
  AlertBanner,
  Badge,
  Card,
  Spinner,
  sentimentColor,
  statusColor,
  urgencyColor,
} from "@/components/ui";

function formatDuration(start?: string | null, end?: string | null): string | null {
  if (!start || !end) return null;
  const s = new Date(start).getTime();
  const e = new Date(end).getTime();
  if (Number.isNaN(s) || Number.isNaN(e) || e < s) return null;
  const ms = e - s;
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`;
}

function JsonBlock({ label, data }: { label: string; data: unknown }) {
  if (data === null || data === undefined) return null;
  return (
    <div className="mt-2">
      <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">
        {label}
      </p>
      <pre className="text-xs bg-slate-900 text-slate-100 rounded-lg p-2.5 overflow-x-auto max-h-48">
        {typeof data === "string" ? data : JSON.stringify(data, null, 2)}
      </pre>
    </div>
  );
}

function SpanItem({ span, index }: { span: PublicTraceSpanOut; index: number }) {
  const [expanded, setExpanded] = useState(index === 0);
  const duration = formatDuration(span.start_time, span.end_time);

  return (
    <div className="border border-slate-200 rounded-lg p-3 bg-slate-50/70">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-mono text-slate-400">#{index + 1}</span>
          <span className="font-semibold text-sm text-slate-800">{span.name}</span>
          <Badge color="blue">{span.type}</Badge>
          {span.public === true && <Badge color="green">Public</Badge>}
          {span.public === false && <Badge color="yellow">Private Cloud Trace</Badge>}
          {duration && (
            <span className="text-xs text-slate-500 font-mono">{duration}</span>
          )}
        </div>
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="text-xs text-blue-600 hover:underline font-medium"
        >
          {expanded ? "Hide I/O" : "Show I/O"}
        </button>
      </div>
      {span.start_time && (
        <p className="text-[11px] text-slate-500 mt-1">
          Started: {new Date(span.start_time).toLocaleString()}
        </p>
      )}
      {expanded && (
        <div className="mt-2 border-t border-slate-200 pt-2">
          <JsonBlock label="Input" data={span.input} />
          <JsonBlock label="Output" data={span.output} />
          <JsonBlock label="Metadata" data={span.metadata} />
        </div>
      )}
    </div>
  );
}

export default function PublicTracePage() {
  const params = useParams<{ ref: string }>();
  const refNo = decodeURIComponent(params?.ref ?? "");

  const [trace, setTrace] = useState<PublicTraceOut | null>(null);
  const [loading, setLoading] = useState(Boolean(refNo));
  const [error, setError] = useState<string | null>(
    refNo ? null : "Missing grievance reference number."
  );
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!refNo) return;
    let active = true;
    getPublicTrace(refNo)
      .then((data) => {
        if (active) {
          setTrace(data);
          setError(null);
        }
      })
      .catch((err) => {
        if (active) {
          setError(err instanceof Error ? err.message : "Unable to load trace.");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [refNo]);

  const handleCopyUrl = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Ignore clipboard errors
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="bg-slate-900 text-white border-b border-slate-800">
        <div className="max-w-5xl mx-auto px-4 py-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-lg font-bold tracking-tight">
                Public AI Execution Trace
              </span>
              <span className="text-[11px] font-semibold uppercase tracking-wide bg-emerald-500/20 text-emerald-300 border border-emerald-400/30 px-2 py-0.5 rounded-full">
                No Login / Incognito Ready
              </span>
            </div>
            <p className="text-xs text-slate-300 mt-0.5">
              PII-redacted LangGraph + Langfuse observability record for external review
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCopyUrl}
              className="text-xs bg-blue-600 hover:bg-blue-500 text-white px-3 py-1.5 rounded-lg font-medium transition"
            >
              {copied ? "Copied Trace Link ✓" : "Copy Share Link"}
            </button>
            <Link
              href="/"
              className="text-xs bg-slate-800 hover:bg-slate-700 text-slate-200 px-3 py-1.5 rounded-lg transition"
            >
              Citizen Portal
            </Link>
          </div>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-4 py-6 space-y-5">
        {loading && (
          <Card className="py-12 text-center">
            <Spinner size={8} />
            <p className="text-sm text-slate-500 mt-3">
              Loading public execution trace for <span className="font-mono">{refNo}</span>...
            </p>
          </Card>
        )}

        {error && !loading && (
          <AlertBanner type="error" message={error} />
        )}

        {trace && !loading && (
          <>
            {trace.is_identity_hiding && (
              <AlertBanner
                type="info"
                message="Identity-Hiding Policy Active: Citizen identity, personal contact details, and exact street locality are automatically redacted in this public jury view."
              />
            )}

            {/* Overview Card */}
            <Card>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <p className="text-xs font-mono text-slate-500">
                    {trace.reference_number}
                  </p>
                  <h1 className="text-xl font-bold text-slate-900 mt-0.5">
                    {trace.category_name ?? trace.category_id}
                  </h1>
                  <p className="text-xs text-slate-600 mt-0.5">
                    Department: <strong>{trace.department_name ?? trace.department_id}</strong>{" "}
                    · Assignee: <strong>{trace.assignee}</strong> · Taluka:{" "}
                    <strong>{trace.broad_location_taluka}</strong> · Locality:{" "}
                    <strong>{trace.broad_location_locality}</strong>
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge color={statusColor(trace.status)}>{trace.status}</Badge>
                  <Badge color={urgencyColor(trace.priority_label)}>
                    {trace.priority_label} ({trace.priority_score.toFixed(1)})
                  </Badge>
                  {trace.ai_sentiment && (
                    <Badge color={sentimentColor(trace.ai_sentiment)}>
                      {trace.ai_sentiment}
                    </Badge>
                  )}
                  {trace.is_sensitive && <Badge color="red">Sensitive</Badge>}
                </div>
              </div>

              <div className="grid sm:grid-cols-4 gap-3 mt-3 text-xs">
                <div className="bg-slate-50 rounded-lg p-2.5 border border-slate-100">
                  <p className="text-slate-500">AI Confidence</p>
                  <p className="font-bold text-slate-800 text-sm mt-0.5">
                    {trace.ai_confidence !== null
                      ? `${(trace.ai_confidence * 100).toFixed(0)}%`
                      : "N/A"}
                  </p>
                </div>
                <div className="bg-slate-50 rounded-lg p-2.5 border border-slate-100">
                  <p className="text-slate-500">SLA Target</p>
                  <p className="font-bold text-slate-800 text-sm mt-0.5">
                    {trace.sla_days} days
                  </p>
                </div>
                <div className="bg-slate-50 rounded-lg p-2.5 border border-slate-100">
                  <p className="text-slate-500">Policy Rule</p>
                  <p className="font-semibold text-slate-800 mt-0.5 truncate" title={trace.policy_rule_applied ?? undefined}>
                    {trace.policy_rule_applied ?? "Standard Routing"}
                  </p>
                </div>
                <div className="bg-slate-50 rounded-lg p-2.5 border border-slate-100">
                  <p className="text-slate-500">Language / Impact</p>
                  <p className="font-bold text-slate-800 text-sm mt-0.5">
                    {trace.language.toUpperCase()} · ~{trace.affected_population_estimate} citizens
                  </p>
                </div>
              </div>

              <div className="mt-3 pt-3 border-t border-slate-100">
                <p className="text-xs font-semibold text-slate-500 uppercase tracking-wider">
                  AI Intake Summary
                </p>
                <p className="text-sm text-slate-800 mt-1">
                  {trace.ai_summary || trace.normalized_description}
                </p>
              </div>
            </Card>

            {/* Langfuse Spans Card */}
            <Card>
              <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                <div>
                  <h2 className="text-base font-bold text-slate-900">
                    Langfuse Distributed Trace Spans
                  </h2>
                  <p className="text-xs text-slate-500">
                    Trace ID:{" "}
                    <span className="font-mono text-slate-700">
                      {trace.langfuse_trace_id ?? "local-dry-run"}
                    </span>
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  {trace.langfuse_public === true && (
                    <Badge color="green">Langfuse Public Trace</Badge>
                  )}
                  {trace.langfuse_public === false && (
                    <Badge color="yellow">Proxied Read-Only (Private on Cloud)</Badge>
                  )}
                  {trace.langfuse_trace_url && trace.langfuse_public !== false && (
                    <a
                      href={trace.langfuse_trace_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-xs text-slate-500 hover:text-slate-700 underline font-medium"
                      title="Opens Langfuse Cloud project console (external viewers logged into another Langfuse account may see Project Not Found; this page already renders the full trace without login)"
                    >
                      Owner Langfuse Console ↗
                    </a>
                  )}
                </div>
              </div>

              {trace.langfuse_spans.length > 0 ? (
                <div className="space-y-2.5">
                  {trace.langfuse_spans.map((span, idx) => (
                    <SpanItem key={span.id || `${span.name}-${idx}`} span={span} index={idx} />
                  ))}
                </div>
              ) : (
                <p className="text-xs text-slate-500 bg-slate-50 border border-slate-200 rounded-lg p-3">
                  {trace.langfuse_trace_id?.startsWith("hf-")
                    ? "This grievance was processed in offline/local dry-run mode before live Langfuse Cloud sync was active. Full pipeline audit spans are shown below."
                    : "Live Langfuse spans are temporarily unavailable; full multi-agent audit logs are shown below."}
                </p>
              )}
            </Card>

            {/* Agentic Audit Trail Card */}
            <Card>
              <h2 className="text-base font-bold text-slate-900 mb-3">
                Multi-Agent & Officer Audit Trail ({trace.audit_logs.length})
              </h2>
              <div className="space-y-2.5">
                {trace.audit_logs.map((log, idx) => (
                  <div
                    key={`${log.action}-${idx}`}
                    className="border border-slate-200 rounded-lg p-3 bg-white"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge color={log.actor === "AI_SYSTEM" ? "purple" : "blue"}>
                          {log.actor}
                        </Badge>
                        <span className="font-semibold text-sm text-slate-800">
                          {log.action}
                        </span>
                        <span className="text-xs font-mono text-slate-500">
                          {log.model_or_agent}
                        </span>
                      </div>
                      <span className="text-xs text-slate-400">
                        {new Date(log.timestamp).toLocaleString()}
                      </span>
                    </div>
                    <p className="text-xs text-slate-700 mt-1.5">{log.reasoning}</p>
                    {(log.policy_rule || log.confidence !== null) && (
                      <p className="text-[11px] text-slate-500 mt-1">
                        {log.policy_rule && <span>Policy: {log.policy_rule}</span>}
                        {log.policy_rule && log.confidence !== null && " · "}
                        {log.confidence !== null && (
                          <span>Confidence: {(log.confidence * 100).toFixed(0)}%</span>
                        )}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </Card>

            {/* RAG Evidence & Work Orders */}
            <div className="grid md:grid-cols-2 gap-4">
              <Card>
                <h2 className="text-base font-bold text-slate-900 mb-2">
                  RAG Historical Precedents ({trace.retrieved_evidence.length})
                </h2>
                {trace.retrieved_evidence.length === 0 ? (
                  <p className="text-xs text-slate-500">
                    No historical precedents stored for this ticket.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {trace.retrieved_evidence.map((item, idx) => (
                      <div
                        key={idx}
                        className="text-xs border border-slate-200 rounded-lg p-2.5 bg-slate-50"
                      >
                        <div className="flex justify-between font-semibold text-slate-800">
                          <span>{String(item.grievance_id ?? `Case #${idx + 1}`)}</span>
                          {item.similarity_score != null && (
                            <span className="text-blue-700">
                              {(Number(item.similarity_score) * 100).toFixed(0)}% match
                            </span>
                          )}
                        </div>
                        {item.complaint_text != null && (
                          <p className="text-slate-600 mt-1 line-clamp-2">
                            {String(item.complaint_text)}
                          </p>
                        )}
                        {item.resolution_text != null && (
                          <p className="text-emerald-700 mt-1">
                            Resolution: {String(item.resolution_text)}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </Card>

              <Card>
                <h2 className="text-base font-bold text-slate-900 mb-2">
                  Dispatched Work Orders ({trace.work_orders.length})
                </h2>
                {trace.work_orders.length === 0 ? (
                  <p className="text-xs text-slate-500">
                    No work order records generated.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {trace.work_orders.map((wo) => (
                      <div
                        key={wo.work_order_code}
                        className="text-xs border border-slate-200 rounded-lg p-2.5 bg-slate-50"
                      >
                        <div className="flex justify-between font-semibold text-slate-800">
                          <span className="font-mono">{wo.work_order_code}</span>
                          <Badge color="green">{wo.webhook_status}</Badge>
                        </div>
                        <p className="text-slate-600 mt-1">
                          Dept: {wo.department_id} · Assignee: {wo.assignee}
                        </p>
                        <p className="text-slate-400 mt-0.5">
                          {new Date(wo.created_at).toLocaleString()}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
