"use client";

import Image from "next/image";
import Link from "next/link";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  BACKEND_ORIGIN,
  acknowledgeAlert,
  assignGrievance,
  confirmDuplicateGroup,
  getAlerts,
  getAuditLogs,
  getBottlenecks,
  getCategories,
  getDepartments,
  getDuplicateGroups,
  getGrievances,
  getNotifications,
  getWebhookDeliveries,
  scanSla,
  updateStatus,
  type AuthUser,
  type AuditLogOut,
  type BottleneckResponse,
  type Category,
  type Department,
  type DuplicateGroupOut,
  type GrievanceOut,
  type NotificationOut,
  type SlaAlertOut,
  type WebhookDeliveryOut,
} from "@/lib/api";
import { AuthGate } from "@/components/AuthGate";
import { TraceLinks } from "@/components/TraceLinks";
import {
  AlertBanner,
  Badge,
  Card,
  EmptyState,
  SectionHeader,
  Spinner,
  sentimentColor,
  statusColor,
  urgencyColor,
} from "@/components/ui";

type WorkbenchTab =
  | "queue"
  | "duplicates"
  | "alerts"
  | "analytics"
  | "audit";

const STATUS_OPTIONS = [
  "Submitted",
  "Pending Human Review",
  "In Progress",
  "Auto-Resolved",
  "Resolved",
  "Closed",
  "Disputed",
];

function parseEvidence(raw: string | null): Array<{
  grievance_id?: string;
  similarity_score?: number;
  complaint_text?: string;
  resolution_text?: string;
  rationale?: string;
  broad_location_taluka?: string;
}> {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : parsed?.results ?? [];
  } catch {
    return [];
  }
}

export default function OfficerPage() {
  return (
    <AuthGate
      requiredRole="officer"
      portalTitle="Officer & Supervisor Workbench"
      portalSubtitle="Authorized officer email & password required"
    >
      {({ user, logout }) => (
        <OfficerWorkbenchContent user={user} logout={logout} />
      )}
    </AuthGate>
  );
}

function OfficerWorkbenchContent({
  user,
  logout,
}: {
  user: AuthUser;
  logout: () => void;
}) {
  const [tab, setTab] = useState<WorkbenchTab>("queue");
  const [officerActor, setOfficerActor] = useState(
    `HUMAN_OFFICER:${user.email.split("@")[0]}`
  );

  // Data state
  const [grievances, setGrievances] = useState<GrievanceOut[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [departments, setDepartments] = useState<Department[]>([]);
  const [alerts, setAlerts] = useState<SlaAlertOut[]>([]);
  const [duplicateGroups, setDuplicateGroups] = useState<DuplicateGroupOut[]>([]);
  const [bottlenecks, setBottlenecks] = useState<BottleneckResponse | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogOut[]>([]);
  const [notifications, setNotifications] = useState<NotificationOut[]>([]);
  const [webhooks, setWebhooks] = useState<WebhookDeliveryOut[]>([]);

  // Filters
  const [statusFilter, setStatusFilter] = useState("");
  const [talukaFilter, setTalukaFilter] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [sensitiveOnly, setSensitiveOnly] = useState(false);

  // Selected grievance modal/drawer
  const [selected, setSelected] = useState<GrievanceOut | null>(null);
  const [newStatus, setNewStatus] = useState("");
  const [resolutionText, setResolutionText] = useState("");
  const [statusReasoning, setStatusReasoning] = useState("");
  const [assignDept, setAssignDept] = useState("");
  const [assignPerson, setAssignPerson] = useState("");
  const [assignReason, setAssignReason] = useState("");

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [
        gList,
        cats,
        depts,
        alertList,
        dupList,
        bn,
        audits,
        notifs,
        hooks,
      ] = await Promise.all([
        getGrievances({
          status: statusFilter || undefined,
          taluka: talukaFilter || undefined,
          category_id: categoryFilter || undefined,
          limit: 100,
        }),
        getCategories(),
        getDepartments(),
        getAlerts(),
        getDuplicateGroups(),
        getBottlenecks(),
        getAuditLogs(),
        getNotifications(),
        getWebhookDeliveries(),
      ]);
      setGrievances(gList);
      setCategories(cats);
      setDepartments(depts);
      setAlerts(alertList);
      setDuplicateGroups(dupList);
      setBottlenecks(bn);
      setAuditLogs(audits);
      setNotifications(notifs);
      setWebhooks(hooks);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [statusFilter, talukaFilter, categoryFilter]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadAll();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [loadAll]);

  const filteredGrievances = useMemo(() => {
    return sensitiveOnly
      ? grievances.filter((g) => g.is_sensitive)
      : grievances;
  }, [grievances, sensitiveOnly]);

  const categoryMap = useMemo(
    () => Object.fromEntries(categories.map((c) => [c.category_id, c])),
    [categories]
  );

  const talukas = useMemo(
    () =>
      Array.from(new Set(grievances.map((g) => g.broad_location_taluka))).sort(),
    [grievances]
  );

  const unackedAlertCount = alerts.filter((a) => !a.acknowledged).length;
  const pendingDupCount = duplicateGroups.filter(
    (d) => d.confirmation_status !== "Confirmed" && d.confirmation_status !== "Rejected"
  ).length;

  const openDetail = (g: GrievanceOut) => {
    setSelected(g);
    setNewStatus(g.status);
    setResolutionText(g.resolution_text ?? "");
    setStatusReasoning("");
    setAssignDept(g.department_id);
    setAssignPerson(g.assignee);
    setAssignReason("");
  };

  const handleStatusUpdate = async () => {
    if (!selected || !statusReasoning.trim()) {
      setError("Please enter reasoning before updating status.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await updateStatus(selected.reference_number, {
        status: newStatus,
        resolution_text: resolutionText.trim() || undefined,
        actor: officerActor,
        reasoning: statusReasoning.trim(),
      });
      setSelected(updated);
      setBanner(`Updated ${updated.reference_number} → ${updated.status}`);
      await loadAll();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleAssign = async () => {
    if (!selected || !assignPerson.trim() || !assignReason.trim()) {
      setError("Please enter assignee and reasoning.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await assignGrievance(selected.reference_number, {
        department_id: assignDept,
        assignee: assignPerson.trim(),
        actor: officerActor,
        reasoning: assignReason.trim(),
      });
      setSelected(updated);
      setBanner(`Reassigned ${updated.reference_number} → ${updated.department_id}`);
      await loadAll();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleScanSla = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await scanSla();
      setBanner(
        `SLA Scan complete: ${res.scanned_open_count} open checked, ${res.new_alerts_created} new alert(s).`
      );
      await loadAll();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleAckAlert = async (id: number) => {
    setBusy(true);
    setError(null);
    try {
      await acknowledgeAlert(id, officerActor);
      setBanner(`Alert #${id} acknowledged.`);
      await loadAll();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleDupAction = async (
    code: string,
    decision: "Confirmed" | "Rejected"
  ) => {
    setBusy(true);
    setError(null);
    try {
      await confirmDuplicateGroup(code, decision, officerActor);
      setBanner(`Incident ${code} marked ${decision}.`);
      await loadAll();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Top Navbar */}
      <header className="bg-slate-900 text-white shadow">
        <div className="max-w-7xl mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <span className="text-xl">⚖️</span>
            <div>
              <h1 className="font-bold text-base">
                Officer & Supervisor Workbench
              </h1>
              <p className="text-xs text-slate-400">
                Civic Grievance Governance • Human-in-the-Loop Controls
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <span
              className="px-2 py-1 rounded bg-slate-800 border border-slate-700 text-[11px] text-slate-200 max-w-[180px] truncate"
              title={user.email}
            >
              {user.email}
            </span>
            <label className="text-xs text-slate-300 flex items-center gap-1.5">
              Actor:
              <input
                value={officerActor}
                onChange={(e) => setOfficerActor(e.target.value)}
                className="bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-white w-48"
              />
            </label>
            <button
              onClick={loadAll}
              disabled={loading}
              className="px-3 py-1.5 rounded bg-slate-800 hover:bg-slate-700 text-xs font-medium"
            >
              {loading ? "Refreshing…" : "↻ Refresh"}
            </button>
            <button
              type="button"
              onClick={logout}
              className="px-3 py-1.5 rounded bg-slate-800 hover:bg-red-900/60 border border-slate-700 text-xs font-medium"
            >
              Sign out
            </button>
            <Link
              href="/"
              className="px-3 py-1.5 rounded bg-blue-600 hover:bg-blue-500 text-xs font-semibold"
            >
              ← Citizen Portal
            </Link>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="max-w-7xl mx-auto px-4 flex gap-6 border-t border-slate-800 text-sm overflow-x-auto">
          {(
            [
              { id: "queue", label: `Grievance Queue (${filteredGrievances.length})` },
              {
                id: "duplicates",
                label: `Duplicate Clusters (${duplicateGroups.length})`,
                badge: pendingDupCount,
              },
              {
                id: "alerts",
                label: `SLA Alerts (${alerts.length})`,
                badge: unackedAlertCount,
              },
              { id: "analytics", label: "Bottleneck Analytics" },
              { id: "audit", label: `Audit & Webhooks (${auditLogs.length})` },
            ] as const
          ).map((t) => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className={`py-2.5 border-b-2 font-medium whitespace-nowrap flex items-center gap-1.5 transition ${tab === t.id
                ? "border-blue-400 text-white"
                : "border-transparent text-slate-400 hover:text-slate-200"
                }`}
            >
              {t.label}
              {"badge" in t && t.badge > 0 && (
                <span className="px-1.5 py-0.5 text-[10px] rounded-full bg-red-500 text-white font-bold">
                  {t.badge}
                </span>
              )}
            </button>
          ))}
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-4 py-6 space-y-5">
        {error && (
          <AlertBanner type="error" message={error} onClose={() => setError(null)} />
        )}
        {banner && (
          <AlertBanner
            type="success"
            message={banner}
            onClose={() => setBanner(null)}
          />
        )}

        {/* ── TAB 1: GRIEVANCE QUEUE ── */}
        {tab === "queue" && (
          <div className="space-y-4">
            <AlertBanner
              type="info"
              message="Responsible AI Advisory: AI summaries, sentiment, confidence, and priority scores are AI-Generated signals (not verified facts). Confirm against raw citizen text before final officer decisions."
            />
            <Card>
              <div className="flex flex-wrap items-center gap-3">
                <select
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                  className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm"
                >
                  <option value="">All Statuses</option>
                  {STATUS_OPTIONS.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>

                <select
                  value={talukaFilter}
                  onChange={(e) => setTalukaFilter(e.target.value)}
                  className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm"
                >
                  <option value="">All Talukas</option>
                  {talukas.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>

                <select
                  value={categoryFilter}
                  onChange={(e) => setCategoryFilter(e.target.value)}
                  className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm max-w-xs"
                >
                  <option value="">All Categories</option>
                  {categories.map((c) => (
                    <option key={c.category_id} value={c.category_id}>
                      {c.category_id}: {c.category} – {c.subcategory}
                    </option>
                  ))}
                </select>

                <label className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={sensitiveOnly}
                    onChange={(e) => setSensitiveOnly(e.target.checked)}
                    className="rounded"
                  />
                  Sensitive Only
                </label>

                {(statusFilter || talukaFilter || categoryFilter || sensitiveOnly) && (
                  <button
                    onClick={() => {
                      setStatusFilter("");
                      setTalukaFilter("");
                      setCategoryFilter("");
                      setSensitiveOnly(false);
                    }}
                    className="text-xs text-blue-600 hover:underline ml-auto"
                  >
                    Clear filters
                  </button>
                )}
              </div>
            </Card>

            <Card className="p-0 overflow-hidden">
              {loading ? (
                <div className="p-10 text-center">
                  <Spinner size={6} />
                </div>
              ) : filteredGrievances.length === 0 ? (
                <EmptyState message="No live grievances match the current filters." />
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-slate-100 text-slate-600 uppercase">
                      <tr>
                        <th className="px-3 py-2.5">Ref No</th>
                        <th className="px-3 py-2.5">AI Summary</th>
                        <th className="px-3 py-2.5">Category / Dept</th>
                        <th className="px-3 py-2.5">Location</th>
                        <th className="px-3 py-2.5">Citizen</th>
                        <th className="px-3 py-2.5">Priority</th>
                        <th className="px-3 py-2.5">Status</th>
                        <th className="px-3 py-2.5">Policy Gate</th>
                        <th className="px-3 py-2.5">SLA Due</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200">
                      {filteredGrievances.map((g) => {
                        const cat = categoryMap[g.category_id];
                        return (
                          <tr
                            key={g.reference_number}
                            onClick={() => openDetail(g)}
                            className={`cursor-pointer hover:bg-blue-50/60 transition ${g.is_sensitive ? "bg-red-50/60 border-l-4 border-l-red-500" : ""
                              }`}
                          >
                            <td className="px-3 py-2.5 font-mono font-semibold text-blue-700 whitespace-nowrap">
                              {g.reference_number}
                              {g.is_sensitive && (
                                <span className="block mt-0.5">
                                  <Badge color="red">SENSITIVE</Badge>
                                </span>
                              )}
                              {g.attachment_filename && (
                                <span className="block mt-0.5">
                                  <Badge color="purple">📷 Photo</Badge>
                                </span>
                              )}
                            </td>
                            <td className="px-3 py-2.5 max-w-xs">
                              <p className="line-clamp-2 text-slate-800">
                                {g.ai_summary || g.normalized_description}
                              </p>
                              <div className="flex items-center gap-1.5 mt-1">
                                {g.ai_sentiment && (
                                  <Badge color={sentimentColor(g.ai_sentiment)}>
                                    {g.ai_sentiment}
                                  </Badge>
                                )}
                                {g.ai_confidence != null && (
                                  <span className="text-[11px] text-slate-500">
                                    {(g.ai_confidence * 100).toFixed(0)}% conf
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="px-3 py-2.5">
                              <p className="font-medium text-slate-800">
                                {cat ? cat.category : g.category_id}
                              </p>
                              <p className="text-slate-500">
                                {g.department_id} • {g.assignee}
                              </p>
                            </td>
                            <td className="px-3 py-2.5">
                              <p className="font-medium">{g.broad_location_taluka}</p>
                              <p className="text-slate-500">
                                {g.is_identity_hiding
                                  ? "[REDACTED]"
                                  : g.broad_location_locality}
                              </p>
                            </td>
                            <td className="px-3 py-2.5">
                              {g.is_identity_hiding ? (
                                <Badge color="purple">[REDACTED]</Badge>
                              ) : (
                                <span className="text-slate-600">
                                  {g.citizen_name_masked || "Anonymous"}
                                  {g.citizen_contact_masked && (
                                    <span className="block text-[11px] text-slate-400">
                                      {g.citizen_contact_masked}
                                    </span>
                                  )}
                                </span>
                              )}
                            </td>
                            <td className="px-3 py-2.5 whitespace-nowrap">
                              <Badge color={urgencyColor(g.priority_label)}>
                                {g.priority_label} ({g.priority_score})
                              </Badge>
                            </td>
                            <td className="px-3 py-2.5 whitespace-nowrap">
                              <Badge color={statusColor(g.status)}>{g.status}</Badge>
                            </td>
                            <td className="px-3 py-2.5 font-mono text-[11px] text-slate-600">
                              {g.policy_rule_applied || "—"}
                            </td>
                            <td className="px-3 py-2.5 whitespace-nowrap text-slate-600">
                              {new Date(g.due_date).toLocaleDateString()}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>
        )}

        {/* ── TAB 2: DUPLICATE CLUSTERS ── */}
        {tab === "duplicates" && (
          <div className="space-y-4">
            <SectionHeader
              title="Duplicate & Related Incident Clusters"
              subtitle="Complaints keep their own reference numbers and SLAs; officers confirm or reject middle-band or suggested clusters."
            />
            {duplicateGroups.length === 0 ? (
              <Card>
                <EmptyState message="No duplicate incident clusters detected yet." />
              </Card>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {duplicateGroups.map((grp) => (
                  <Card key={grp.incident_code}>
                    <div className="flex items-start justify-between gap-2 mb-2">
                      <div>
                        <p className="font-mono font-bold text-slate-900">
                          {grp.incident_code}
                        </p>
                        <p className="text-xs text-slate-500">
                          {grp.category_id} • {grp.broad_location_locality},{" "}
                          {grp.broad_location_taluka}
                        </p>
                      </div>
                      <Badge
                        color={
                          grp.confirmation_status === "Confirmed"
                            ? "green"
                            : grp.confirmation_status === "Rejected"
                              ? "red"
                              : "yellow"
                        }
                      >
                        {grp.confirmation_status}
                      </Badge>
                    </div>
                    <p className="text-sm text-slate-700 mb-3">{grp.summary}</p>
                    <div className="space-y-1.5 mb-3">
                      {grp.members.map((m) => (
                        <div
                          key={m.reference_number}
                          className="text-xs bg-slate-50 border rounded p-2 flex items-center justify-between gap-2"
                        >
                          <div>
                            <span className="font-mono font-semibold text-blue-700">
                              {m.reference_number}
                            </span>{" "}
                            <Badge color={statusColor(m.status)}>{m.status}</Badge>
                            <p className="text-slate-500 mt-0.5">{m.rationale}</p>
                          </div>
                          <Badge color="blue">
                            {(m.similarity_score * 100).toFixed(0)}%
                          </Badge>
                        </div>
                      ))}
                    </div>
                    <div className="flex gap-2">
                      <button
                        disabled={busy}
                        onClick={() => handleDupAction(grp.incident_code, "Confirmed")}
                        className="flex-1 py-1.5 bg-green-600 text-white rounded-lg text-xs font-semibold hover:bg-green-700 disabled:opacity-50"
                      >
                        ✓ Confirm Cluster
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => handleDupAction(grp.incident_code, "Rejected")}
                        className="flex-1 py-1.5 border border-red-300 text-red-700 rounded-lg text-xs font-semibold hover:bg-red-50 disabled:opacity-50"
                      >
                        ✗ Reject Cluster
                      </button>
                    </div>
                  </Card>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ── TAB 3: SLA ALERTS ── */}
        {tab === "alerts" && (
          <div className="space-y-4">
            <SectionHeader
              title="Proactive SLA & Recurrence Alerts"
              subtitle="AI-Generated advisory risk signals against synthetic historical p75/p90 baselines (not verified breach determinations)."
              action={
                <button
                  onClick={handleScanSla}
                  disabled={busy}
                  className="px-4 py-2 bg-orange-600 text-white rounded-lg text-xs font-semibold hover:bg-orange-700 disabled:opacity-50"
                >
                  {busy ? "Scanning…" : "⚡ Run SLA Scan Now"}
                </button>
              }
            />
            {alerts.length === 0 ? (
              <Card>
                <EmptyState message="No SLA alerts raised yet. Run a scan or submit tickets." />
              </Card>
            ) : (
              <div className="space-y-3">
                {alerts.map((a) => (
                  <Card
                    key={a.id}
                    className={
                      a.acknowledged ? "opacity-70" : "border-l-4 border-l-orange-500"
                    }
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge
                          color={
                            a.alert_type === "BREACHED"
                              ? "red"
                              : a.alert_type === "CHRONIC_RECURRENCE"
                                ? "purple"
                                : "orange"
                          }
                        >
                          {a.alert_type}
                        </Badge>
                        <span className="text-xs font-mono text-slate-600">
                          Grievance ID #{a.grievance_id} • Elapsed:{" "}
                          {a.elapsed_days.toFixed(2)}d / SLA {a.sla_days}d
                        </span>
                      </div>
                      {a.acknowledged ? (
                        <Badge color="green">Acknowledged</Badge>
                      ) : (
                        <button
                          disabled={busy}
                          onClick={() => handleAckAlert(a.id)}
                          className="px-3 py-1 bg-slate-900 text-white rounded text-xs font-semibold hover:bg-slate-700 disabled:opacity-50"
                        >
                          Acknowledge
                        </button>
                      )}
                    </div>
                    <p className="text-sm text-slate-700 mt-2">{a.explanation}</p>
                  </Card>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ── TAB 4: BOTTLENECK ANALYTICS ── */}
        {tab === "analytics" && bottlenecks && (
          <div className="space-y-6">
            <AlertBanner type="info" message={bottlenecks.note} />

            <Card>
              <SectionHeader
                title="Department Bottlenecks (All 20 Departments)"
                subtitle="Ranked by active alerts, historical breach rate, and p90 resolution days."
              />
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-100 text-slate-600 uppercase">
                    <tr>
                      <th className="px-3 py-2">Dept ID</th>
                      <th className="px-3 py-2">Department Name</th>
                      <th className="px-3 py-2">Max p90 (days)</th>
                      <th className="px-3 py-2">Avg Breach Rate</th>
                      <th className="px-3 py-2">Open Live Tickets</th>
                      <th className="px-3 py-2">Active Alerts</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {bottlenecks.department_bottlenecks.map((d) => (
                      <tr key={d.department_id} className="hover:bg-slate-50">
                        <td className="px-3 py-2 font-mono font-semibold">
                          {d.department_id}
                        </td>
                        <td className="px-3 py-2 font-medium text-slate-800">
                          {d.department_name}
                        </td>
                        <td className="px-3 py-2">{d.max_p90_days.toFixed(1)}d</td>
                        <td className="px-3 py-2">
                          <Badge
                            color={
                              d.avg_breach_rate > 0.5
                                ? "red"
                                : d.avg_breach_rate > 0.25
                                  ? "orange"
                                  : "green"
                            }
                          >
                            {(d.avg_breach_rate * 100).toFixed(0)}%
                          </Badge>
                        </td>
                        <td className="px-3 py-2">{d.open_live_tickets}</td>
                        <td className="px-3 py-2">
                          {d.active_alerts > 0 ? (
                            <Badge color="red">{d.active_alerts}</Badge>
                          ) : (
                            "0"
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <Card>
              <SectionHeader
                title="Top 10 High-Risk Categories"
                subtitle="Categories where historical p75/p90 exceeds configured demo SLA."
              />
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-100 text-slate-600 uppercase">
                    <tr>
                      <th className="px-3 py-2">Category</th>
                      <th className="px-3 py-2">Dept</th>
                      <th className="px-3 py-2">Demo SLA</th>
                      <th className="px-3 py-2">p50</th>
                      <th className="px-3 py-2">p75</th>
                      <th className="px-3 py-2">p90</th>
                      <th className="px-3 py-2">Historical Breach Rate</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {bottlenecks.high_risk_categories.map((c) => (
                      <tr key={c.category_id} className="hover:bg-slate-50">
                        <td className="px-3 py-2">
                          <span className="font-mono font-semibold mr-1">
                            {c.category_id}
                          </span>
                          {c.category} – {c.subcategory}
                        </td>
                        <td className="px-3 py-2 font-mono">{c.department_id}</td>
                        <td className="px-3 py-2">{c.configured_sla_days_demo}d</td>
                        <td className="px-3 py-2">{c.p50_days.toFixed(1)}d</td>
                        <td className="px-3 py-2">{c.p75_days.toFixed(1)}d</td>
                        <td className="px-3 py-2 font-semibold text-red-700">
                          {c.p90_days.toFixed(1)}d
                        </td>
                        <td className="px-3 py-2">
                          <Badge color="red">
                            {(c.historical_breach_rate * 100).toFixed(0)}%
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
        )}

        {/* ── TAB 5: AUDIT LOGS & WEBHOOKS ── */}
        {tab === "audit" && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <Card>
              <SectionHeader
                title="Immutable Audit Trail"
                subtitle="AI_SYSTEM vs HUMAN_OFFICER attribution"
              />
              <div className="space-y-2 max-h-[540px] overflow-y-auto pr-1">
                {auditLogs.map((a) => (
                  <div key={a.id} className="text-xs border rounded p-2.5 bg-slate-50">
                    <div className="flex items-center justify-between gap-2 mb-1">
                      <Badge
                        color={a.actor === "AI_SYSTEM" ? "blue" : "green"}
                      >
                        {a.actor}
                      </Badge>
                      <span className="font-mono text-slate-500">
                        {a.affected_record}
                      </span>
                    </div>
                    <p className="font-semibold text-slate-800">{a.action}</p>
                    <p className="text-slate-600 mt-0.5">{a.reasoning}</p>
                    <p className="text-[11px] text-slate-400 mt-1">
                      {a.model_or_agent}
                      {a.policy_rule ? ` • ${a.policy_rule}` : ""} •{" "}
                      {new Date(a.timestamp).toLocaleString()}
                    </p>
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <SectionHeader
                title="Webhook Deliveries & Notifications"
                subtitle="Mock/outbound department dispatches and citizen/supervisor alerts"
              />
              <div className="space-y-2 max-h-[260px] overflow-y-auto pr-1 mb-4">
                {webhooks.map((w) => (
                  <div key={w.id} className="text-xs border rounded p-2 bg-slate-50">
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-semibold text-slate-800">
                        {w.webhook_id}
                      </span>
                      <Badge color="green">{w.status}</Badge>
                    </div>
                    <p className="text-slate-600 mt-0.5">
                      {w.grievance_ref} • {w.work_order_code}
                    </p>
                  </div>
                ))}
                {webhooks.length === 0 && (
                  <p className="text-xs text-slate-400">No webhook deliveries yet.</p>
                )}
              </div>

              <h3 className="text-xs font-semibold text-slate-600 uppercase mb-2">
                Notification Log ({notifications.length})
              </h3>
              <div className="space-y-2 max-h-[240px] overflow-y-auto pr-1">
                {notifications.map((n) => (
                  <div key={n.id} className="text-xs border rounded p-2 bg-slate-50">
                    <div className="flex items-center justify-between">
                      <Badge color="purple">{n.channel}</Badge>
                      <span className="text-slate-500">{n.recipient_masked}</span>
                    </div>
                    <p className="font-medium text-slate-800 mt-1">{n.subject}</p>
                    <p className="text-slate-600">{n.message_body}</p>
                  </div>
                ))}
              </div>
            </Card>
          </div>
        )}
      </main>

      {/* ── GRIEVANCE DETAIL MODAL ── */}
      {selected && (
        <div className="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl shadow-xl max-w-3xl w-full max-h-[90vh] overflow-y-auto p-6 space-y-4">
            <div className="flex items-start justify-between gap-3 border-b pb-3">
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="font-mono font-bold text-lg text-blue-700">
                    {selected.reference_number}
                  </h2>
                  <Badge color={statusColor(selected.status)}>
                    {selected.status}
                  </Badge>
                  {selected.is_sensitive && <Badge color="red">SENSITIVE</Badge>}
                  {selected.is_identity_hiding && (
                    <Badge color="purple">IDENTITY PROTECTED</Badge>
                  )}
                </div>
                <p className="text-xs text-slate-500 mt-1">
                  Submitted {new Date(selected.submission_date).toLocaleString()} •
                  SLA {selected.sla_days}d (Due{" "}
                  {new Date(selected.due_date).toLocaleDateString()})
                </p>
              </div>
              <button
                onClick={() => setSelected(null)}
                className="text-slate-400 hover:text-slate-700 text-xl leading-none"
              >
                ✕
              </button>
            </div>

            {selected.is_sensitive && (
              <AlertBanner
                type="error"
                message="Sensitive Category Guard: AI_SYSTEM auto-closure is blocked (HTTP 403). Human officer review required."
              />
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
              <div>
                <span className="text-slate-500 text-xs">
                  Citizen Raw / Normalized Complaint
                </span>
                <p className="text-slate-800 bg-slate-50 p-2 rounded border mt-0.5">
                  {selected.normalized_description}
                </p>
                {selected.raw_input &&
                  selected.raw_input !== selected.normalized_description && (
                    <p className="text-[11px] text-slate-500 mt-1">
                      Original ({selected.language}): {selected.raw_input}
                    </p>
                  )}
              </div>
              <div>
                <div className="flex items-center gap-1.5">
                  <span className="text-slate-500 text-xs">AI Summary</span>
                  <Badge color="yellow">AI-Generated • Unverified</Badge>
                </div>
                <p className="text-slate-800 bg-blue-50 p-2 rounded border border-blue-100 mt-0.5">
                  {selected.ai_summary || "—"}
                </p>
              </div>
            </div>

            {/* Photo Attachment & Visual Assessment */}
            {selected.attachment_filename && (
              <div className="border rounded-lg p-3 bg-slate-50 grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
                <div>
                  <span className="text-xs font-semibold text-slate-600 block mb-1">
                    📷 Citizen Uploaded Photo (EXIF Stripped)
                  </span>
                  <Image
                    src={`${BACKEND_ORIGIN}/api/attachments/${selected.attachment_filename}`}
                    alt="Complaint evidence"
                    width={480}
                    height={224}
                    unoptimized
                    className="max-h-56 w-full object-contain rounded border bg-white"
                  />
                </div>
                <div className="space-y-2 text-xs">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">
                      AI Visual Assessment
                    </span>
                    <Badge color="yellow">AI-Generated • Unverified</Badge>
                  </div>
                  <p className="text-slate-700 bg-white border rounded p-2">
                    {selected.ai_image_assessment || "Photo attached for officer review."}
                  </p>
                  {selected.image_authenticity_status && (
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge
                          color={
                            selected.image_fraud_risk === "HIGH"
                              ? "red"
                              : selected.image_fraud_risk === "MEDIUM"
                              ? "orange"
                              : selected.image_authenticity_status === "VERIFIED_CAMERA"
                              ? "green"
                              : "yellow"
                          }
                        >
                          {selected.image_authenticity_status === "SUSPECTED_AI_GENERATED"
                            ? "🚨 Suspected AI-Generated Image"
                            : selected.image_authenticity_status === "SUSPICIOUS_REUSED"
                            ? "⚠️ Reused / Duplicate Photo"
                            : selected.image_authenticity_status === "SUSPICIOUS_EDITED"
                            ? "⚠️ Edited / Synthetic Signals"
                            : selected.image_authenticity_status === "VERIFIED_CAMERA"
                            ? "✓ Camera EXIF Verified"
                            : "No Camera EXIF (Unverified)"}
                        </Badge>
                        {selected.image_fraud_risk && (
                          <span className="text-[11px] font-semibold text-slate-600">
                            Fraud Risk: {selected.image_fraud_risk}
                          </span>
                        )}
                      </div>
                      {selected.image_authenticity_notes && (
                        <p className="text-[11px] text-slate-600 bg-white border rounded px-2 py-1">
                          {selected.image_authenticity_notes}
                        </p>
                      )}
                    </div>
                  )}
                  {selected.is_identity_hiding ? (
                    <Badge color="purple">📍 EXIF GPS [REDACTED]</Badge>
                  ) : selected.image_gps_lat != null && selected.image_gps_lng != null ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge color="green">
                        📍 Photo GPS: {selected.image_gps_lat.toFixed(5)},{" "}
                        {selected.image_gps_lng.toFixed(5)}
                      </Badge>
                      <a
                        href={`https://www.openstreetmap.org/?mlat=${selected.image_gps_lat}&mlon=${selected.image_gps_lng}#map=16/${selected.image_gps_lat}/${selected.image_gps_lng}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-blue-600 underline"
                      >
                        Open Map ↗
                      </a>
                    </div>
                  ) : (
                    <Badge color="gray">No EXIF GPS metadata</Badge>
                  )}
                </div>
              </div>
            )}

            {/* Explainability & Policy Gate Breakdown */}
            <div className="bg-slate-50 border rounded-lg p-3 text-xs space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-700">
                  Policy Rule Applied:
                </span>
                <span className="font-mono text-slate-800">
                  {selected.policy_rule_applied || "—"}
                </span>
                {selected.ai_confidence != null && (
                  <Badge color={selected.ai_confidence >= 0.75 ? "green" : "yellow"}>
                    AI Confidence: {(selected.ai_confidence * 100).toFixed(0)}%
                  </Badge>
                )}
              </div>
              <p className="text-slate-600">
                <span className="font-semibold">Holistic Priority (Advisory):</span>{" "}
                {selected.priority_label} ({selected.priority_score}) — weighted by
                category severity, urgency, affected population ({selected.affected_population_estimate}),
                and disputes ({selected.dispute_count}); raw duplicate count excluded.
              </p>
            </div>

            {/* RAG Evidence */}
            {parseEvidence(selected.retrieved_evidence_json).length > 0 && (
              <div className="border-t pt-3">
                <p className="text-xs font-semibold text-slate-600 mb-2">
                  🔍 Retrieved RAG Evidence (Historical Precedents)
                </p>
                <div className="space-y-1.5">
                  {parseEvidence(selected.retrieved_evidence_json)
                    .slice(0, 3)
                    .map((ev, idx) => (
                      <div
                        key={idx}
                        className="text-xs bg-slate-50 border rounded p-2"
                      >
                        <div className="flex items-center gap-2 mb-0.5">
                          <span className="font-mono font-semibold">
                            {ev.grievance_id}
                          </span>
                          {ev.similarity_score != null && (
                            <Badge color="blue">
                              {(ev.similarity_score * 100).toFixed(0)}%
                            </Badge>
                          )}
                          <span className="text-slate-500">
                            {ev.broad_location_taluka}
                          </span>
                        </div>
                        <p className="text-slate-700">{ev.complaint_text}</p>
                        {ev.rationale && (
                          <p className="text-slate-400 italic mt-0.5">
                            {ev.rationale}
                          </p>
                        )}
                      </div>
                    ))}
                </div>
              </div>
            )}

            {/* Status Update Form */}
            <div className="border-t pt-3 grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-2">
                <p className="text-xs font-semibold text-slate-700 uppercase">
                  Update Status (Human Officer)
                </p>
                <select
                  value={newStatus}
                  onChange={(e) => setNewStatus(e.target.value)}
                  className="w-full border rounded-lg px-2.5 py-1.5 text-sm"
                >
                  {STATUS_OPTIONS.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
                <textarea
                  value={resolutionText}
                  onChange={(e) => setResolutionText(e.target.value)}
                  placeholder="Resolution notes (optional)"
                  rows={2}
                  className="w-full border rounded-lg px-2.5 py-1.5 text-xs"
                />
                <input
                  value={statusReasoning}
                  onChange={(e) => setStatusReasoning(e.target.value)}
                  placeholder="Audit reasoning (required)"
                  className="w-full border rounded-lg px-2.5 py-1.5 text-xs"
                />
                <button
                  disabled={busy}
                  onClick={handleStatusUpdate}
                  className="w-full py-2 bg-blue-600 text-white rounded-lg text-xs font-semibold hover:bg-blue-700 disabled:opacity-50"
                >
                  Save Status Update
                </button>
              </div>

              {/* Reassign Form */}
              <div className="space-y-2">
                <p className="text-xs font-semibold text-slate-700 uppercase">
                  Reassign Department / Officer
                </p>
                <select
                  value={assignDept}
                  onChange={(e) => setAssignDept(e.target.value)}
                  className="w-full border rounded-lg px-2.5 py-1.5 text-sm"
                >
                  {departments.map((d) => (
                    <option key={d.department_id} value={d.department_id}>
                      {d.department_id}: {d.department_name}
                    </option>
                  ))}
                </select>
                <input
                  value={assignPerson}
                  onChange={(e) => setAssignPerson(e.target.value)}
                  placeholder="Assignee name/role"
                  className="w-full border rounded-lg px-2.5 py-1.5 text-xs"
                />
                <input
                  value={assignReason}
                  onChange={(e) => setAssignReason(e.target.value)}
                  placeholder="Reassignment reasoning (required)"
                  className="w-full border rounded-lg px-2.5 py-1.5 text-xs"
                />
                <button
                  disabled={busy}
                  onClick={handleAssign}
                  className="w-full py-2 bg-slate-900 text-white rounded-lg text-xs font-semibold hover:bg-slate-700 disabled:opacity-50"
                >
                  Reassign Grievance
                </button>
              </div>
            </div>

            <div className="border-t pt-2">
              <TraceLinks
                referenceNumber={selected.reference_number}
                langfuseTraceUrl={selected.langfuse_trace_url}
                langfuseTraceId={selected.langfuse_trace_id}
                align="right"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
