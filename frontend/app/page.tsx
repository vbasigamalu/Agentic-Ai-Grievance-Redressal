"use client";

import Image from "next/image";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  BACKEND_ORIGIN,
  intakeTurn,
  analyzeImage,
  agentProcess,
  getGrievance,
  getMyGrievances,
  confirmResolution,
  disputeResolution,
  transcribeAudio,
  speakSummary,
  type AuthUser,
  type IntakeDraftOut,
  type AgentProcessOut,
  type GrievanceOut,
} from "@/lib/api";
import { AuthGate } from "@/components/AuthGate";
import { TraceLinks } from "@/components/TraceLinks";
import {
  Badge,
  statusColor,
  urgencyColor,
  sentimentColor,
  Card,
  Spinner,
  AlertBanner,
  PolicyDecisionCard,
} from "@/components/ui";

// ── Language labels ───────────────────────────────────────────────────
interface BrowserSpeechRecognitionAlternative {
  transcript: string;
}

interface BrowserSpeechRecognitionResult {
  isFinal: boolean;
  0: BrowserSpeechRecognitionAlternative;
}

interface BrowserSpeechRecognitionEvent {
  resultIndex: number;
  results: ArrayLike<BrowserSpeechRecognitionResult>;
}

interface BrowserSpeechRecognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: BrowserSpeechRecognitionEvent) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort?: () => void;
}

type BrowserSpeechRecognitionConstructor = new () => BrowserSpeechRecognition;

function getSpeechRecognitionCtor(): BrowserSpeechRecognitionConstructor | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    SpeechRecognition?: BrowserSpeechRecognitionConstructor;
    webkitSpeechRecognition?: BrowserSpeechRecognitionConstructor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

const LANG_OPTIONS = [
  { code: "en", label: "English", speechLang: "en-IN" },
  { code: "hi", label: "हिन्दी", speechLang: "hi-IN" },
  { code: "mr", label: "मराठी", speechLang: "mr-IN" },
] as const;

type LangCode = "en" | "hi" | "mr";

const UI_LABELS: Record<LangCode, Record<string, string>> = {
  en: {
    title: "Citizen Grievance Portal",
    subtitle: "Tell us your problem in your own words",
    placeholder: "Type your complaint here…",
    send: "Send",
    record: "🎙 Record",
    stop: "⏹ Stop",
    submit: "Confirm & Submit",
    edit: "Edit",
    trackPlaceholder: "Enter ticket reference number (e.g. GRV-LIVE-00001)",
    track: "Track",
    confirm_resolution: "✓ Mark Resolved",
    dispute_resolution: "✗ Dispute",
    ai_label: "AI_SYSTEM",
    new_complaint: "File New Complaint",
    tracker_tab: "Track Existing",
    chat_tab: "New Complaint",
  },
  hi: {
    title: "नांदेड शिकायत पोर्टल",
    subtitle: "अपनी समस्या अपने शब्दों में बताएं",
    placeholder: "अपनी शिकायत यहाँ लिखें…",
    send: "भेजें",
    record: "🎙 रिकॉर्ड",
    stop: "⏹ रोकें",
    submit: "पुष्टि करें और जमा करें",
    edit: "संपादित करें",
    trackPlaceholder: "टिकट नंबर दर्ज करें",
    track: "ट्रैक करें",
    confirm_resolution: "✓ समाधान स्वीकार करें",
    dispute_resolution: "✗ विवाद करें",
    ai_label: "AI_SYSTEM",
    new_complaint: "नई शिकायत दर्ज करें",
    tracker_tab: "शिकायत ट्रैक करें",
    chat_tab: "नई शिकायत",
  },
  mr: {
    title: "नांदेड तक्रार पोर्टल",
    subtitle: "आपली तक्रार आपल्या शब्दांत सांगा",
    placeholder: "येथे आपली तक्रार टाइप करा…",
    send: "पाठवा",
    record: "🎙 रेकॉर्ड",
    stop: "⏹ थांबवा",
    submit: "पुष्टी करा आणि सबमिट करा",
    edit: "संपादित करा",
    trackPlaceholder: "तिकीट क्रमांक प्रविष्ट करा",
    track: "ट्रॅक करा",
    confirm_resolution: "✓ निराकरण स्वीकारा",
    dispute_resolution: "✗ विवाद करा",
    ai_label: "AI_SYSTEM",
    new_complaint: "नवीन तक्रार",
    tracker_tab: "तक्रार ट्रॅक करा",
    chat_tab: "नवीन तक्रार",
  },
};

// ── Chat message type ─────────────────────────────────────────────────
interface ChatMessage {
  role: "citizen" | "ai";
  content: string;
  imageUrl?: string;
  exifBadge?: string;
  timestamp: Date;
}

// ── Ticket Created Screen ─────────────────────────────────────────────
function TicketCreatedScreen({
  result,
  labels,
  onSpeakSummary,
  speaking,
  onStopSpeaking,
  onNew,
}: {
  result: AgentProcessOut;
  labels: Record<string, string>;
  onSpeakSummary: (text: string, language: string) => void;
  speaking: boolean;
  onStopSpeaking: () => void;
  onNew: () => void;
}) {
  const g = result.grievance;
  const evidence = result.retrieved_evidence?.results ?? [];

  return (
    <div className="space-y-4 animate-fade-in">
      {/* Success banner */}
      <div className="bg-green-50 border border-green-200 rounded-xl p-5 text-center">
        <div className="text-3xl mb-2">✅</div>
        <p className="text-green-800 font-bold text-xl">{g.reference_number}</p>
        <p className="text-green-700 text-sm mt-1">
          Complaint registered successfully
        </p>
        <TraceLinks
          referenceNumber={g.reference_number}
          langfuseTraceUrl={result.trace?.trace_url}
          langfuseTraceId={result.trace?.trace_id}
          align="center"
        />
      </div>

      {g.is_identity_hiding ? (
        <AlertBanner
          type="info"
          message={`Privacy Protection Active: Your name, contact details, and exact street locality are hidden from department & officer views (${g.reference_number}). If you provided an email, your private confirmation mail was sent directly using "Dear Citizen," with your identity redacted.`}
        />
      ) : g.citizen_contact_masked && g.citizen_contact_masked.includes("@") ? (
        <AlertBanner
          type="success"
          message={`Official confirmation email dispatched to ${g.citizen_contact_masked}. (Check spam/promotions if not seen in your inbox.)`}
        />
      ) : null}

      {/* Grievance detail */}
      <Card>
        <div className="grid grid-cols-2 gap-3 text-sm">
          <div>
            <span className="text-slate-500">Status</span>
            <div className="mt-0.5">
              <Badge color={statusColor(g.status)}>{g.status}</Badge>
            </div>
          </div>
          <div>
            <span className="text-slate-500">Urgency</span>
            <div className="mt-0.5">
              <Badge color={urgencyColor(g.urgency)}>{g.urgency}</Badge>
            </div>
          </div>
          <div>
            <span className="text-slate-500">Category</span>
            <p className="font-medium">{g.category_id}</p>
          </div>
          <div>
            <span className="text-slate-500">SLA Due</span>
            <p className="font-medium">
              {new Date(g.due_date).toLocaleDateString()}
            </p>
          </div>
          <div className="col-span-2">
            <span className="text-slate-500">Location</span>
            <p className="font-medium">
              {g.broad_location_locality}, {g.broad_location_taluka}
            </p>
          </div>
          {g.ai_summary && (
            <div className="col-span-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-500 flex items-center gap-1">
                  AI Summary{" "}
                  <Badge color="blue">{labels.ai_label}</Badge>
                </span>
                <button
                  type="button"
                  onClick={() =>
                    speaking
                      ? onStopSpeaking()
                      : onSpeakSummary(g.ai_summary!, g.language)
                  }
                  className="px-2 py-0.5 rounded bg-blue-50 text-blue-700 hover:bg-blue-100 text-xs font-medium transition"
                >
                  {speaking ? "⏹ Stop Voice" : "🔊 Read Summary"}
                </button>
              </div>
              <p className="mt-1 text-slate-700 italic">{g.ai_summary}</p>
            </div>
          )}
          {g.attachment_filename && (
            <div className="col-span-2 border-t pt-2 mt-1 space-y-1.5">
              <span className="text-slate-500 text-xs flex items-center gap-1.5">
                📷 Attached Photo (EXIF stripped for safety)
                {g.image_gps_lat != null && g.image_gps_lng != null && !g.is_identity_hiding && (
                  <Badge color="green">
                    📍 EXIF GPS: {g.image_gps_lat.toFixed(5)}, {g.image_gps_lng.toFixed(5)}
                  </Badge>
                )}
              </span>
              <Image
                src={`${BACKEND_ORIGIN}/api/attachments/${g.attachment_filename}`}
                alt="Complaint attachment"
                width={480}
                height={192}
                unoptimized
                className="w-auto max-h-48 rounded-lg border object-cover"
              />
            </div>
          )}
        </div>
      </Card>

      {/* Policy decision */}
      {result.policy_decision && (
        <PolicyDecisionCard
          action={result.policy_decision.action}
          reason={result.policy_decision.reason}
          confidence={result.policy_decision.confidence ?? 0}
        />
      )}

      {/* Work order */}
      {result.work_order_code && (
        <div className="text-xs text-slate-500 text-center">
          Work Order: <span className="font-mono">{result.work_order_code}</span> •
          Webhook: <span className="font-mono">{result.mock_webhook_id}</span>
        </div>
      )}

      {/* RAG evidence */}
      {evidence.length > 0 && (
        <Card>
          <p className="text-sm font-semibold text-slate-700 mb-2">
            🔍 Similar Past Cases (AI_SYSTEM retrieved)
          </p>
          <div className="space-y-2">
            {evidence.slice(0, 3).map((e, i) => (
              <div key={i} className="text-xs border rounded p-2 bg-slate-50">
                <div className="flex items-center gap-2 mb-1">
                  <Badge color="gray">
                    {(e.similarity_score * 100).toFixed(0)}% match
                  </Badge>
                  <Badge color={statusColor(e.status)}>{e.status}</Badge>
                  <span className="text-slate-500">{e.broad_location_taluka}</span>
                </div>
                <p className="text-slate-600 line-clamp-2">{e.complaint_text}</p>
                {e.resolution_text && (
                  <p className="text-green-700 mt-1">
                    ✓ {e.resolution_text}
                  </p>
                )}
                <p className="text-slate-400 mt-0.5 italic">{e.rationale}</p>
              </div>
            ))}
          </div>
        </Card>
      )}

      <button
        onClick={onNew}
        className="w-full py-3 bg-blue-600 text-white rounded-xl font-semibold hover:bg-blue-700 transition"
      >
        {labels.new_complaint}
      </button>
    </div>
  );
}

// ── Draft Confirmation Card ───────────────────────────────────────────
function DraftConfirmCard({
  draft,
  labels,
  citizenName,
  citizenContact,
  onCitizenNameChange,
  onCitizenContactChange,
  onSpeakSummary,
  speaking,
  onStopSpeaking,
  onConfirm,
  onEdit,
  submitting,
}: {
  draft: IntakeDraftOut;
  labels: Record<string, string>;
  citizenName: string;
  citizenContact: string;
  onCitizenNameChange: (v: string) => void;
  onCitizenContactChange: (v: string) => void;
  onSpeakSummary: (text: string, language: string) => void;
  speaking: boolean;
  onStopSpeaking: () => void;
  onConfirm: () => void;
  onEdit: () => void;
  submitting: boolean;
}) {
  return (
    <div className="bg-blue-50 border border-blue-200 rounded-xl p-4 space-y-3 animate-fade-in">
      <div className="flex flex-wrap items-center gap-2 mb-1">
        <span className="text-sm font-semibold text-blue-800">
          AI Draft — Please Confirm
        </span>
        <Badge color="blue">{labels.ai_label}</Badge>
        <Badge color={draft.confidence > 0.7 ? "green" : "yellow"}>
          {(draft.confidence * 100).toFixed(0)}% confident
        </Badge>
        {draft.ai_summary && (
          <button
            type="button"
            onClick={() =>
              speaking
                ? onStopSpeaking()
                : onSpeakSummary(draft.ai_summary, draft.language)
            }
            className="ml-auto px-2 py-0.5 rounded bg-white border border-blue-200 text-blue-700 hover:bg-blue-100 text-xs font-medium transition"
          >
            {speaking ? "⏹ Stop Voice" : "🔊 Read Summary"}
          </button>
        )}
      </div>
      <div className="grid grid-cols-2 gap-2 text-sm">
        <div>
          <span className="text-slate-500">Category</span>
          <p className="font-medium">{draft.category}</p>
          <p className="text-xs text-slate-400">{draft.subcategory}</p>
        </div>
        <div>
          <span className="text-slate-500">Urgency</span>
          <p className="font-medium">
            <Badge color={urgencyColor(draft.urgency)}>{draft.urgency}</Badge>
          </p>
        </div>
        <div>
          <span className="text-slate-500">Taluka</span>
          <p className="font-medium">{draft.broad_location_taluka ?? "—"}</p>
        </div>
        <div>
          <span className="text-slate-500">Locality</span>
          <p className="font-medium">{draft.broad_location_locality ?? "—"}</p>
        </div>
        <div className="col-span-2">
          <span className="text-slate-500">Sentiment</span>{" "}
          <Badge color={sentimentColor(draft.sentiment)}>{draft.sentiment}</Badge>
        </div>
        {draft.affected_population_estimate > 1 && (
          <div className="col-span-2">
            <span className="text-slate-500">Affected People (est.)</span>
            <p className="font-medium">{draft.affected_population_estimate}</p>
          </div>
        )}
      </div>
      <div className="bg-white rounded p-2 text-sm text-slate-700 border">
        {draft.normalized_description || draft.ai_summary}
      </div>
      {draft.attachment_filename && (
        <div className="bg-white rounded p-2 border space-y-1.5">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <Badge color="purple">📷 Photo Attached</Badge>
            {draft.exif_gps_found && draft.image_gps_lat != null && draft.image_gps_lng != null ? (
              <Badge color="green">
                📍 EXIF GPS: {draft.image_gps_lat.toFixed(5)}, {draft.image_gps_lng.toFixed(5)}
              </Badge>
            ) : (
              <Badge color="gray">No EXIF GPS in photo</Badge>
            )}
          </div>
          <Image
            src={`${BACKEND_ORIGIN}/api/attachments/${draft.attachment_filename}`}
            alt="Uploaded complaint"
            width={400}
            height={160}
            unoptimized
            className="w-auto max-h-40 rounded border object-cover"
          />
        </div>
      )}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <input
          type="text"
          value={citizenName}
          onChange={(e) => onCitizenNameChange(e.target.value)}
          placeholder="Your name (optional)"
          className="border border-slate-300 bg-white rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:ring-2 focus:ring-blue-400"
        />
        <input
          type="text"
          value={citizenContact}
          onChange={(e) => onCitizenContactChange(e.target.value)}
          placeholder="Email or phone for updates (optional)"
          className="border border-slate-300 bg-white rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:ring-2 focus:ring-blue-400"
        />
      </div>
      <div className="flex gap-2">
        <button
          onClick={onConfirm}
          disabled={submitting}
          className="flex-1 py-2.5 bg-green-600 text-white rounded-lg font-semibold hover:bg-green-700 disabled:opacity-60 transition flex items-center justify-center gap-2"
        >
          {submitting ? <Spinner size={4} /> : labels.submit}
        </button>
        <button
          onClick={onEdit}
          disabled={submitting}
          className="px-4 py-2.5 border border-slate-300 rounded-lg text-slate-700 hover:bg-slate-50 transition"
        >
          {labels.edit}
        </button>
      </div>
    </div>
  );
}

// ── Status Tracker ────────────────────────────────────────────────────
function StatusTracker({ labels }: { labels: Record<string, string> }) {
  const [refNo, setRefNo] = useState("");
  const [grievance, setGrievance] = useState<GrievanceOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);

  const track = async () => {
    if (!refNo.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const g = await getGrievance(refNo.trim());
      setGrievance(g);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const handleConfirm = async () => {
    if (!grievance) return;
    setLoading(true);
    try {
      const g = await confirmResolution(grievance.reference_number);
      setGrievance(g);
      setActionMsg("Resolution confirmed. Thank you!");
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const handleDispute = async () => {
    const reason = window.prompt("Please describe why you are disputing:");
    if (!reason || !grievance) return;
    setLoading(true);
    try {
      const g = await disputeResolution(grievance.reference_number, reason);
      setGrievance(g);
      setActionMsg("Dispute recorded. Officer will review.");
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  const evidence = grievance?.retrieved_evidence_json
    ? (() => {
      try {
        return JSON.parse(grievance.retrieved_evidence_json)?.results ?? [];
      } catch {
        return [];
      }
    })()
    : [];

  return (
    <div className="space-y-4">
      <div className="flex gap-2">
        <input
          className="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400"
          placeholder={labels.trackPlaceholder}
          value={refNo}
          onChange={(e) => setRefNo(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && track()}
        />
        <button
          onClick={track}
          disabled={loading}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg text-sm font-semibold hover:bg-blue-700 disabled:opacity-60 transition"
        >
          {loading ? <Spinner size={4} /> : labels.track}
        </button>
      </div>

      {error && (
        <AlertBanner type="error" message={error} onClose={() => setError(null)} />
      )}
      {actionMsg && (
        <AlertBanner
          type="success"
          message={actionMsg}
          onClose={() => setActionMsg(null)}
        />
      )}

      {grievance && (
        <Card>
          <div className="flex items-center justify-between mb-3">
            <p className="font-mono font-bold text-blue-700">
              {grievance.reference_number}
            </p>
            <Badge color={statusColor(grievance.status)}>{grievance.status}</Badge>
          </div>

          {grievance.is_sensitive && (
            <div className="text-xs bg-red-50 border border-red-200 text-red-700 rounded p-2 mb-3">
              🔒 This case involves a sensitive category. Additional privacy protections apply.
            </div>
          )}

          <div className="grid grid-cols-2 gap-2 text-sm mb-3">
            <div>
              <span className="text-slate-500">Category</span>
              <p className="font-medium">{grievance.category_id}</p>
            </div>
            <div>
              <span className="text-slate-500">Urgency</span>
              <Badge color={urgencyColor(grievance.urgency)}>
                {grievance.urgency}
              </Badge>
            </div>
            <div>
              <span className="text-slate-500">Location</span>
              <p className="font-medium">
                {grievance.broad_location_locality},{" "}
                {grievance.broad_location_taluka}
              </p>
            </div>
            <div>
              <span className="text-slate-500">SLA Due</span>
              <p className="font-medium">
                {new Date(grievance.due_date).toLocaleDateString()}
              </p>
            </div>
            <div>
              <span className="text-slate-500">Assigned To</span>
              <p className="font-medium">{grievance.assignee}</p>
            </div>
            <div>
              <span className="text-slate-500">Priority</span>
              <Badge
                color={
                  grievance.priority_label === "CRITICAL"
                    ? "red"
                    : grievance.priority_label === "HIGH"
                      ? "orange"
                      : "gray"
                }
              >
                {grievance.priority_label}
              </Badge>
            </div>
          </div>

          {grievance.ai_summary && (
            <div className="bg-slate-50 rounded p-2 text-sm text-slate-700 mb-3">
              <span className="text-xs text-slate-400 flex items-center gap-1 mb-1">
                AI Summary <Badge color="blue">AI_SYSTEM</Badge>
              </span>
              {grievance.ai_summary}
            </div>
          )}

          {grievance.resolution_text && (
            <div className="bg-green-50 border border-green-200 rounded p-2 text-sm text-green-800 mb-3">
              <span className="font-semibold">Resolution: </span>
              {grievance.resolution_text}
            </div>
          )}

          {grievance.dispute_count > 0 && (
            <div className="text-xs text-orange-700 bg-orange-50 border border-orange-200 rounded p-2 mb-3">
              ⚠ {grievance.dispute_count} dispute(s) raised
              {grievance.dispute_reason && `: ${grievance.dispute_reason}`}
            </div>
          )}

          {/* RAG evidence preview */}
          {evidence.length > 0 && (
            <div className="border-t pt-3 mt-3">
              <p className="text-xs font-semibold text-slate-500 mb-2">
                Similar resolved cases found by AI:
              </p>
              {evidence.slice(0, 2).map(
                (e: { similarity_score: number; complaint_text: string; resolution_text: string }, i: number) => (
                  <div
                    key={i}
                    className="text-xs text-slate-500 bg-slate-50 rounded p-2 mb-1"
                  >
                    <Badge color="gray">
                      {(e.similarity_score * 100).toFixed(0)}% match
                    </Badge>{" "}
                    {e.complaint_text?.slice(0, 80)}…
                  </div>
                )
              )}
            </div>
          )}

          {/* Action buttons */}
          {(grievance.status === "Resolved" ||
            grievance.status === "Auto-Resolved") && (
              <div className="flex gap-2 mt-3">
                <button
                  onClick={handleConfirm}
                  disabled={loading}
                  className="flex-1 py-2 bg-green-600 text-white rounded-lg text-sm font-semibold hover:bg-green-700 disabled:opacity-60 transition"
                >
                  {labels.confirm_resolution}
                </button>
                <button
                  onClick={handleDispute}
                  disabled={loading}
                  className="flex-1 py-2 border border-red-300 text-red-700 rounded-lg text-sm font-semibold hover:bg-red-50 disabled:opacity-60 transition"
                >
                  {labels.dispute_resolution}
                </button>
              </div>
            )}

          <TraceLinks
            referenceNumber={grievance.reference_number}
            langfuseTraceUrl={grievance.langfuse_trace_url}
            langfuseTraceId={grievance.langfuse_trace_id}
          />
        </Card>
      )}
    </div>
  );
}

// ── Main Page ─────────────────────────────────────────────────────────
export default function CitizenPage() {
  return (
    <AuthGate
      requiredRole="citizen"
      portalTitle="Citizen Grievance Portal"
      portalSubtitle="Sign in or create an account with your email & password"
    >
      {({ user, logout }) => (
        <CitizenPortalContent user={user} logout={logout} />
      )}
    </AuthGate>
  );
}

function CitizenPortalContent({
  user,
  logout,
}: {
  user: AuthUser;
  logout: () => void;
}) {
  const [lang, setLang] = useState<LangCode>("en");
  const labels = UI_LABELS[lang];
  const [activeTab, setActiveTab] = useState<"chat" | "mine" | "track">("chat");
  const [myGrievances, setMyGrievances] = useState<GrievanceOut[]>([]);
  const [loadingMine, setLoadingMine] = useState(false);

  // Chat state
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState<IntakeDraftOut | null>(null);
  const [priorTurnDraft, setPriorTurnDraft] = useState<IntakeDraftOut | null>(null);
  const [citizenName, setCitizenName] = useState(user.name || "");
  const [citizenContact, setCitizenContact] = useState(user.email || "");
  const [submitting, setSubmitting] = useState(false);
  const [ticketResult, setTicketResult] = useState<AgentProcessOut | null>(null);

  // Voice recording, TTS summary playback & image upload
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [autoSpeak, setAutoSpeak] = useState(true);
  const [speaking, setSpeaking] = useState(false);
  const [imageDraftContext, setImageDraftContext] = useState<IntakeDraftOut | null>(null);
  const mediaRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const speechRecRef = useRef<BrowserSpeechRecognition | null>(null);
  const speechTranscriptRef = useRef<string>("");
  const speechOnlyModeRef = useRef<boolean>(false);
  const audioPlayerRef = useRef<HTMLAudioElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);

  const stopSpeaking = useCallback(() => {
    if (audioPlayerRef.current) {
      audioPlayerRef.current.pause();
      audioPlayerRef.current.currentTime = 0;
      audioPlayerRef.current = null;
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    setSpeaking(false);
  }, []);

  const speakWithWebSpeechFallback = useCallback(
    (cleanSummary: string, langCode: string) => {
      if (typeof window === "undefined" || !("speechSynthesis" in window)) {
        setSpeaking(false);
        return;
      }
      const utter = new SpeechSynthesisUtterance(cleanSummary);
      const hasDevanagari = /[\u0900-\u097F]/.test(cleanSummary);
      const speechLang =
        (langCode === "mr" || langCode === "hi") && !hasDevanagari
          ? "en-IN"
          : langCode === "mr"
          ? "mr-IN"
          : langCode === "hi"
          ? "hi-IN"
          : "en-IN";
      utter.lang = speechLang;
      utter.onend = () => setSpeaking(false);
      utter.onerror = () => setSpeaking(false);
      window.speechSynthesis.speak(utter);
    },
    []
  );

  const playAiSummary = useCallback(
    async (rawSummary: string, langCode: string) => {
      const cleanSummary = rawSummary.replace(/^\[AI-Generated[^\]]*\]\s*/i, "").trim();
      if (!cleanSummary) return;

      stopSpeaking();
      setSpeaking(true);

      try {
        const blob = await speakSummary(cleanSummary, langCode);
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        audioPlayerRef.current = audio;
        audio.onended = () => {
          URL.revokeObjectURL(url);
          audioPlayerRef.current = null;
          setSpeaking(false);
        };
        audio.onerror = () => {
          URL.revokeObjectURL(url);
          audioPlayerRef.current = null;
          speakWithWebSpeechFallback(cleanSummary, langCode);
        };
        await audio.play();
      } catch {
        speakWithWebSpeechFallback(cleanSummary, langCode);
      }
    },
    [speakWithWebSpeechFallback, stopSpeaking]
  );

  const chatEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, draft]);

  const addMessage = (
    role: ChatMessage["role"],
    content: string,
    extra?: { imageUrl?: string; exifBadge?: string }
  ) => {
    setMessages((prev) => [
      ...prev,
      { role, content, ...extra, timestamp: new Date() },
    ]);
  };

  const sendMessage = useCallback(
    async (text: string, priorDraft?: IntakeDraftOut) => {
      if (!text.trim()) return;
      setError(null);
      addMessage("citizen", text);
      setInput("");
      setDraft(null);
      setLoading(true);

      const basePrior = priorDraft ?? priorTurnDraft ?? imageDraftContext ?? undefined;
      try {
        const result = await intakeTurn({
          message: text,
          language_hint: lang,
          prior_draft: basePrior
            ? (basePrior as unknown as Record<string, unknown>)
            : undefined,
        });

        const mergedResult: IntakeDraftOut = imageDraftContext
          ? {
            ...result,
            attachment_filename: imageDraftContext.attachment_filename,
            attachment_url: imageDraftContext.attachment_url,
            ai_image_assessment: imageDraftContext.ai_image_assessment,
            image_gps_lat: imageDraftContext.image_gps_lat,
            image_gps_lng: imageDraftContext.image_gps_lng,
            image_authenticity_status: imageDraftContext.image_authenticity_status,
            image_fraud_risk: imageDraftContext.image_fraud_risk,
            image_authenticity_notes: imageDraftContext.image_authenticity_notes,
            exif_gps_found: imageDraftContext.exif_gps_found,
            location_source: imageDraftContext.location_source,
          }
          : result;

        setPriorTurnDraft(mergedResult);
        addMessage("ai", mergedResult.follow_up_question ?? mergedResult.ai_summary);

        if (mergedResult.ready_for_confirmation) {
          setDraft(mergedResult);
          if (autoSpeak && mergedResult.ai_summary) {
            void playAiSummary(mergedResult.ai_summary, mergedResult.language);
          }
        }
      } catch (e) {
        setError(String(e));
      } finally {
        setLoading(false);
      }
    },
    [lang, priorTurnDraft, imageDraftContext, autoSpeak, playAiSummary]
  );

  const handleImageSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    setError(null);
    setDraft(null);
    const caption = input.trim();
    setInput("");
    const previewUrl = URL.createObjectURL(file);
    addMessage(
      "citizen",
      caption ? `📷 Photo uploaded: ${caption}` : "📷 Uploaded complaint photo",
      { imageUrl: previewUrl }
    );
    setLoading(true);

    try {
      const res = await analyzeImage(file, caption || undefined, lang);
      const exifBadge = res.exif_gps_found && res.latitude != null && res.longitude != null
        ? `📍 EXIF GPS: ${res.latitude.toFixed(5)}, ${res.longitude.toFixed(5)}${res.broad_location_taluka ? ` (${res.broad_location_taluka})` : ""}`
        : "No EXIF GPS metadata found in image";
      const authWarn =
        res.image_fraud_risk === "HIGH" || res.image_fraud_risk === "MEDIUM"
          ? ` · ⚠️ Authenticity Check (${res.image_authenticity_status ?? "SUSPICIOUS"}): held for officer verification`
          : "";

      const syntheticDraft: IntakeDraftOut = {
        language: res.language,
        raw_input: caption
          ? `${res.normalized_description} (Photo: ${res.attachment_filename})`
          : `${res.normalized_description} (Image-only upload: ${res.attachment_filename})`,
        normalized_description: res.normalized_description,
        category_id: res.category_id,
        category: res.category,
        subcategory: res.subcategory,
        confidence: res.confidence,
        broad_location_taluka: res.broad_location_taluka,
        broad_location_locality: res.broad_location_locality,
        urgency: res.urgency,
        sentiment: res.sentiment,
        affected_population_estimate: res.affected_population_estimate,
        ai_summary: res.ai_summary,
        missing_details: res.missing_details,
        follow_up_question: res.follow_up_question,
        ready_for_confirmation: res.ready_for_confirmation,
        llm_provider_used: res.vision_provider_used,
        llm_model_used: res.vision_model_used,
        llm_fallback_note: res.vision_fallback_note,
        attachment_filename: res.attachment_filename,
        attachment_url: res.attachment_url,
        ai_image_assessment: res.ai_image_assessment,
        image_gps_lat: res.latitude,
        image_gps_lng: res.longitude,
        image_authenticity_status: res.image_authenticity_status,
        image_fraud_risk: res.image_fraud_risk,
        image_authenticity_notes: res.image_authenticity_notes,
        exif_gps_found: res.exif_gps_found,
        location_source: res.location_source,
      };

      setImageDraftContext(syntheticDraft);
      setPriorTurnDraft(syntheticDraft);
      addMessage("ai", res.follow_up_question ?? res.ai_image_assessment, {
        exifBadge: `${exifBadge}${authWarn}`,
      });
      if (res.ready_for_confirmation) {
        setDraft(syntheticDraft);
        if (autoSpeak && res.ai_summary) {
          void playAiSummary(res.ai_summary, res.language);
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Image analysis failed.");
    } finally {
      setLoading(false);
    }
  };

  const handleConfirmSubmit = async () => {
    if (!draft) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await agentProcess({
        raw_input: draft.raw_input,
        language: draft.language,
        category_id: draft.category_id,
        normalized_description: draft.normalized_description,
        confidence: draft.confidence,
        broad_location_taluka: draft.broad_location_taluka ?? undefined,
        broad_location_locality: draft.broad_location_locality ?? undefined,
        citizen_name: citizenName.trim() || undefined,
        citizen_contact: citizenContact.trim() || undefined,
        urgency: draft.urgency,
        affected_population_estimate: draft.affected_population_estimate,
        ai_summary: draft.ai_summary,
        ai_sentiment: draft.sentiment,
        attachment_filename: draft.attachment_filename ?? undefined,
        ai_image_assessment: draft.ai_image_assessment ?? undefined,
        image_gps_lat: draft.image_gps_lat ?? undefined,
        image_gps_lng: draft.image_gps_lng ?? undefined,
        image_authenticity_status: draft.image_authenticity_status ?? undefined,
        image_fraud_risk: draft.image_fraud_risk ?? undefined,
        image_authenticity_notes: draft.image_authenticity_notes ?? undefined,
        citizen_confirmed: true,
      });
      setTicketResult(result);
      setDraft(null);
      setPriorTurnDraft(null);
      setImageDraftContext(null);
      if (autoSpeak && result.grievance.ai_summary) {
        void playAiSummary(
          result.grievance.ai_summary,
          result.grievance.language
        );
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setSubmitting(false);
    }
  };

  const applyTranscriptText = (text: string, detectedLang?: string) => {
    const clean = text.trim();
    if (!clean) return false;
    setInput((prev) => (prev ? `${prev} ${clean}` : clean));
    if ((detectedLang === "mr" || detectedLang === "hi") && lang === "en") {
      setLang(detectedLang);
    }
    return true;
  };

  const stopSpeechRecognition = () => {
    const rec = speechRecRef.current;
    if (!rec) return;
    try {
      rec.stop();
    } catch {
      // Ignore if already stopped
    }
  };

  const startWebSpeechShadow = (standalone: boolean) => {
    const SpeechRecCtor = getSpeechRecognitionCtor();
    if (!SpeechRecCtor) return false;

    try {
      speechRecRef.current?.abort?.();
    } catch {
      // Ignore abort errors
    }
    speechTranscriptRef.current = "";
    speechOnlyModeRef.current = standalone;

    try {
      const rec = new SpeechRecCtor();
      const speechLang =
        LANG_OPTIONS.find((l) => l.code === lang)?.speechLang ?? "en-IN";
      rec.lang = speechLang;
      rec.continuous = true;
      rec.interimResults = true;

      let committed = "";
      rec.onresult = (event) => {
        let interim = "";
        for (let i = event.resultIndex; i < event.results.length; i += 1) {
          const res = event.results[i];
          const chunk = res[0]?.transcript ?? "";
          if (res.isFinal) {
            committed = `${committed} ${chunk}`.trim();
          } else {
            interim = `${interim} ${chunk}`.trim();
          }
        }
        speechTranscriptRef.current = `${committed} ${interim}`.trim();
      };

      rec.onerror = (ev) => {
        if (standalone && ev?.error && ev.error !== "aborted" && ev.error !== "no-speech") {
          setError(`Browser Speech Recognition fallback failed (${ev.error}).`);
        }
      };

      rec.onend = () => {
        if (speechOnlyModeRef.current) {
          speechOnlyModeRef.current = false;
          setRecording(false);
          if (timerRef.current) {
            clearInterval(timerRef.current);
            timerRef.current = null;
          }
          const applied = applyTranscriptText(speechTranscriptRef.current);
          if (!applied) {
            setError("No speech detected. Please speak clearly near the microphone.");
          }
        }
      };

      rec.start();
      speechRecRef.current = rec;
      return true;
    } catch {
      return false;
    }
  };

  const startRecording = async () => {
    setError(null);

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      if (startWebSpeechShadow(true)) {
        setRecordingSeconds(0);
        timerRef.current = setInterval(() => {
          setRecordingSeconds((s) => s + 1);
        }, 1000);
        setRecording(true);
        return;
      }
      setError("Voice recording is not supported in this browser.");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const preferredTypes = [
        "audio/webm;codecs=opus",
        "audio/webm",
        "audio/mp4",
        "audio/ogg;codecs=opus",
      ];
      const mimeType =
        typeof MediaRecorder.isTypeSupported === "function"
          ? preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) ?? ""
          : "";
      const rec = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      // Run Chrome/Edge Web Speech API quietly in parallel as automatic STT fallback
      startWebSpeechShadow(false);

      chunksRef.current = [];
      rec.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) {
          chunksRef.current.push(e.data);
        }
      };
      rec.onstop = async () => {
        if (timerRef.current) {
          clearInterval(timerRef.current);
          timerRef.current = null;
        }
        stream.getTracks().forEach((t) => t.stop());
        stopSpeechRecognition();

        const fallbackText = speechTranscriptRef.current.trim();
        const blobType = rec.mimeType || mimeType || "audio/webm";
        const blob = new Blob(chunksRef.current, { type: blobType });
        if (blob.size < 100) {
          if (!applyTranscriptText(fallbackText)) {
            setError(
              "Recording was too short or empty. Please speak for 1-2 seconds before clicking Stop."
            );
          }
          return;
        }

        setTranscribing(true);
        try {
          const result = await transcribeAudio(blob, lang);
          if (!applyTranscriptText(result.text, result.language)) {
            if (!applyTranscriptText(fallbackText)) {
              setError(
                "No speech detected in recording. Speak clearly near the mic, or set GROQ_API_KEY + WHISPER_MODE=groq for faster/more accurate Marathi & Hindi STT."
              );
            }
          }
        } catch (err) {
          if (!applyTranscriptText(fallbackText)) {
            setError(
              err instanceof Error
                ? err.message
                : "Voice transcription failed. Please type instead."
            );
          }
        } finally {
          speechTranscriptRef.current = "";
          setTranscribing(false);
        }
      };

      setRecordingSeconds(0);
      timerRef.current = setInterval(() => {
        setRecordingSeconds((s) => s + 1);
      }, 1000);
      rec.start(250);
      mediaRef.current = rec;
      setRecording(true);
    } catch {
      if (startWebSpeechShadow(true)) {
        setRecordingSeconds(0);
        timerRef.current = setInterval(() => {
          setRecordingSeconds((s) => s + 1);
        }, 1000);
        setRecording(true);
        return;
      }
      setError("Microphone access denied.");
    }
  };

  const stopRecording = () => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    stopSpeechRecognition();
    if (!speechOnlyModeRef.current) {
      mediaRef.current?.stop();
    }
    setRecording(false);
  };

  const handleNew = () => {
    stopSpeaking();
    setTicketResult(null);
    setMessages([]);
    setDraft(null);
    setPriorTurnDraft(null);
    setImageDraftContext(null);
    setError(null);
  };

  return (
    <div className="min-h-screen bg-gradient-to-br from-blue-50 to-slate-100">
      {/* Header */}
      <header className="bg-white border-b border-slate-200 shadow-sm">
        <div className="max-w-2xl mx-auto px-4 py-3 flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-slate-900">{labels.title}</h1>
            <p className="text-xs text-slate-500">{labels.subtitle}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="px-2 py-1 rounded bg-slate-100 text-slate-700 text-[11px] font-medium max-w-[165px] truncate"
              title={user.email}
            >
              {user.email}
            </span>
            <button
              type="button"
              onClick={logout}
              className="px-2 py-1 rounded text-xs font-medium bg-slate-100 text-slate-600 hover:bg-slate-200 transition"
            >
              Sign out
            </button>
            {/* Auto-Speak AI Summary toggle */}
            <button
              type="button"
              onClick={() => {
                if (speaking) stopSpeaking();
                setAutoSpeak((v) => !v);
              }}
              className={`px-2 py-1 rounded text-xs font-medium transition ${autoSpeak
                ? "bg-emerald-100 text-emerald-800 hover:bg-emerald-200"
                : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                }`}
              title="Automatically speak the AI summary aloud"
            >
              {speaking ? "🔊 Speaking…" : autoSpeak ? "🔊 Voice Summary: ON" : "🔇 Voice Summary: OFF"}
            </button>
            {/* Language selector */}
            <div className="flex gap-1">
              {LANG_OPTIONS.map((l) => (
                <button
                  key={l.code}
                  onClick={() => setLang(l.code)}
                  className={`px-2 py-1 rounded text-xs font-medium transition ${lang === l.code
                    ? "bg-blue-600 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                    }`}
                >
                  {l.label}
                </button>
              ))}
            </div>
            <a
              href="/officer"
              className="px-2.5 py-1 rounded text-xs font-semibold bg-slate-900 text-white hover:bg-slate-700 transition"
            >
              Officer UI →
            </a>
          </div>
        </div>

        {/* Tabs */}
        <div className="max-w-2xl mx-auto px-4 flex gap-4 border-t border-slate-100">
          {(["chat", "mine", "track"] as const).map((tab) => (
            <button
              key={tab}
              onClick={() => {
                setActiveTab(tab);
                if (tab === "mine") {
                  setLoadingMine(true);
                  void getMyGrievances()
                    .then((rows) => setMyGrievances(rows))
                    .catch((e) => setError(String(e)))
                    .finally(() => setLoadingMine(false));
                }
              }}
              className={`py-2 text-sm font-medium border-b-2 transition ${activeTab === tab
                ? "border-blue-500 text-blue-600"
                : "border-transparent text-slate-500 hover:text-slate-700"
                }`}
            >
              {tab === "chat"
                ? labels.chat_tab
                : tab === "mine"
                  ? "My Complaints"
                  : labels.tracker_tab}
            </button>
          ))}
        </div>
      </header>

      <main className="max-w-2xl mx-auto px-4 py-6">
        {activeTab === "track" ? (
          <StatusTracker labels={labels} />
        ) : activeTab === "mine" ? (
          <Card>
            <div className="flex items-center justify-between mb-3">
              <h2 className="font-semibold text-slate-900">
                My Filed Complaints
              </h2>
              <button
                type="button"
                onClick={() => {
                  setLoadingMine(true);
                  void getMyGrievances()
                    .then((rows) => setMyGrievances(rows))
                    .catch((e) => setError(String(e)))
                    .finally(() => setLoadingMine(false));
                }}
                className="text-xs text-blue-600 hover:underline"
              >
                ↻ Refresh
              </button>
            </div>
            {loadingMine ? (
              <div className="py-6 text-center text-sm text-slate-500">
                <Spinner size={4} /> Loading your complaints…
              </div>
            ) : myGrievances.length === 0 ? (
              <p className="text-sm text-slate-500 py-4 text-center">
                No complaints submitted from this account yet.
              </p>
            ) : (
              <div className="space-y-2.5">
                {myGrievances.map((g) => (
                  <div
                    key={g.reference_number}
                    className="border border-slate-200 rounded-lg p-3 text-sm space-y-1 bg-slate-50/50"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-blue-700">
                        {g.reference_number}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Badge color={statusColor(g.status)}>{g.status}</Badge>
                        <Badge color={urgencyColor(g.urgency)}>
                          {g.urgency}
                        </Badge>
                      </div>
                    </div>
                    <p className="text-xs text-slate-700">
                      {g.ai_summary || g.normalized_description}
                    </p>
                    <p className="text-[11px] text-slate-500">
                      {g.category_id} • {g.broad_location_taluka} •{" "}
                      {new Date(g.submission_date).toLocaleDateString()}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </Card>
        ) : ticketResult ? (
          <TicketCreatedScreen
            result={ticketResult}
            labels={labels}
            onSpeakSummary={playAiSummary}
            speaking={speaking}
            onStopSpeaking={stopSpeaking}
            onNew={handleNew}
          />
        ) : (
          <div className="flex flex-col h-[calc(100vh-180px)]">
            {/* Chat thread */}
            <div className="flex-1 overflow-y-auto space-y-3 pb-4">
              {messages.length === 0 && (
                <div className="text-center text-slate-400 text-sm mt-8">
                  <div className="text-4xl mb-2">🏛️</div>
                  <p>Start by describing your complaint below.</p>
                  <p className="text-xs mt-1">
                    You can speak in Marathi, Hindi, or English.
                  </p>
                </div>
              )}

              {messages.map((msg, i) => (
                <div
                  key={i}
                  className={`flex ${msg.role === "citizen" ? "justify-end" : "justify-start"
                    } animate-fade-in`}
                >
                  <div
                    className={`max-w-[80%] rounded-2xl px-4 py-2.5 text-sm shadow-sm ${msg.role === "citizen"
                      ? "bg-blue-600 text-white rounded-br-sm"
                      : "bg-white border border-slate-200 text-slate-800 rounded-bl-sm"
                      }`}
                  >
                    {msg.role === "ai" && (
                      <span className="text-xs text-slate-400 block mb-0.5">
                        🤖 AI_SYSTEM
                      </span>
                    )}
                    {msg.imageUrl && (
                      <Image
                        src={msg.imageUrl}
                        alt="Uploaded photo"
                        width={400}
                        height={160}
                        unoptimized
                        className="w-auto max-h-40 rounded-lg mb-2 object-cover border border-white/20"
                      />
                    )}
                    {msg.exifBadge && (
                      <div className="mb-1">
                        <Badge color={msg.exifBadge.startsWith("📍") ? "green" : "gray"}>
                          {msg.exifBadge}
                        </Badge>
                      </div>
                    )}
                    {msg.content}
                  </div>
                </div>
              ))}

              {loading && (
                <div className="flex justify-start animate-fade-in">
                  <div className="bg-white border border-slate-200 rounded-2xl rounded-bl-sm px-4 py-3 flex items-center gap-2 shadow-sm">
                    <Spinner size={4} />
                    <span className="text-sm text-slate-500">Thinking…</span>
                  </div>
                </div>
              )}

              {/* Draft confirmation */}
              {draft && (
                <DraftConfirmCard
                  draft={draft}
                  labels={labels}
                  citizenName={citizenName}
                  citizenContact={citizenContact}
                  onCitizenNameChange={setCitizenName}
                  onCitizenContactChange={setCitizenContact}
                  onSpeakSummary={playAiSummary}
                  speaking={speaking}
                  onStopSpeaking={stopSpeaking}
                  onConfirm={handleConfirmSubmit}
                  onEdit={() => {
                    stopSpeaking();
                    setDraft(null);
                    addMessage(
                      "ai",
                      "Sure! What would you like to change? Just tell me."
                    );
                  }}
                  submitting={submitting}
                />
              )}

              {error && (
                <AlertBanner
                  type="error"
                  message={error}
                  onClose={() => setError(null)}
                />
              )}

              <div ref={chatEndRef} />
            </div>

            {/* Voice status indicator */}
            {(recording || transcribing) && (
              <div className="mb-2 px-3 py-1.5 rounded-xl bg-blue-50 border border-blue-200 text-xs text-blue-800 flex items-center gap-2">
                {recording ? (
                  <>
                    <span className="w-2 h-2 rounded-full bg-red-500 animate-ping" />
                    <span>
                      Listening ({recordingSeconds}s)… Speak now, then click{" "}
                      <strong>{labels.stop}</strong> to transcribe with Whisper.
                    </span>
                  </>
                ) : (
                  <>
                    <Spinner size={3} />
                    <span>Transcribing speech with Whisper… please wait.</span>
                  </>
                )}
              </div>
            )}

            {/* Input bar */}
            <div className="bg-white border border-slate-200 rounded-2xl shadow-md p-2 flex gap-2 items-end">
              <textarea
                className="flex-1 resize-none text-sm px-3 py-2 focus:outline-none max-h-32 min-h-[44px]"
                placeholder={labels.placeholder}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    sendMessage(input, draft ?? undefined);
                  }
                }}
                rows={1}
              />
              <input
                ref={imageInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp"
                className="hidden"
                onChange={handleImageSelect}
              />
              {/* Photo upload button */}
              <button
                type="button"
                onClick={() => imageInputRef.current?.click()}
                disabled={loading || recording || transcribing}
                className="p-2 rounded-xl text-sm font-medium bg-slate-100 text-slate-600 hover:bg-slate-200 disabled:opacity-50 transition"
                title="Upload photo (reads EXIF GPS location automatically)"
              >
                📷 Photo
              </button>
              {/* Voice button */}
              <button
                onClick={recording ? stopRecording : startRecording}
                disabled={transcribing}
                className={`p-2 rounded-xl text-sm font-medium transition ${recording
                  ? "bg-red-100 text-red-600 animate-pulse"
                  : "bg-slate-100 text-slate-600 hover:bg-slate-200 disabled:opacity-50"
                  }`}
                title="Voice input"
              >
                {recording ? labels.stop : transcribing ? "⏳…" : labels.record}
              </button>
              <button
                onClick={() => sendMessage(input, draft ?? undefined)}
                disabled={loading || transcribing || !input.trim()}
                className="px-4 py-2 bg-blue-600 text-white rounded-xl text-sm font-semibold hover:bg-blue-700 disabled:opacity-50 transition"
              >
                {labels.send}
              </button>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
