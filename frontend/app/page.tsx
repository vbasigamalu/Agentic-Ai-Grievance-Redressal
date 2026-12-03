"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  intakeTurn,
  agentProcess,
  getGrievance,
  confirmResolution,
  disputeResolution,
  transcribeAudio,
  type IntakeDraftOut,
  type AgentProcessOut,
  type GrievanceOut,
} from "@/lib/api";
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
  timestamp: Date;
}

// ── Ticket Created Screen ─────────────────────────────────────────────
function TicketCreatedScreen({
  result,
  labels,
  onNew,
}: {
  result: AgentProcessOut;
  labels: Record<string, string>;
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
        {result.trace?.trace_url && (
          <a
            href={result.trace.trace_url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-xs text-blue-600 underline mt-2 inline-block"
          >
            View Langfuse trace ↗
          </a>
        )}
      </div>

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
              <span className="text-slate-500 flex items-center gap-1">
                AI Summary{" "}
                <Badge color="blue">{labels.ai_label}</Badge>
              </span>
              <p className="mt-1 text-slate-700 italic">{g.ai_summary}</p>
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
  onConfirm: () => void;
  onEdit: () => void;
  submitting: boolean;
}) {
  return (
    <div className="bg-blue-50 border border-blue-200 rounded-xl p-4 space-y-3 animate-fade-in">
      <div className="flex items-center gap-2 mb-1">
        <span className="text-sm font-semibold text-blue-800">
          AI Draft — Please Confirm
        </span>
        <Badge color="blue">{labels.ai_label}</Badge>
        <Badge color={draft.confidence > 0.7 ? "green" : "yellow"}>
          {(draft.confidence * 100).toFixed(0)}% confident
        </Badge>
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

          {grievance.langfuse_trace_url && (
            <a
              href={grievance.langfuse_trace_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-blue-500 underline mt-2 inline-block"
            >
              View AI trace ↗
            </a>
          )}
        </Card>
      )}
    </div>
  );
}

// ── Main Page ─────────────────────────────────────────────────────────
export default function CitizenPage() {
  const [lang, setLang] = useState<LangCode>("en");
  const labels = UI_LABELS[lang];
  const [activeTab, setActiveTab] = useState<"chat" | "track">("chat");

  // Chat state
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState<IntakeDraftOut | null>(null);
  const [citizenName, setCitizenName] = useState("");
  const [citizenContact, setCitizenContact] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [ticketResult, setTicketResult] = useState<AgentProcessOut | null>(null);

  // Voice recording
  const [recording, setRecording] = useState(false);
  const mediaRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);

  const chatEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, draft]);

  const addMessage = (role: ChatMessage["role"], content: string) => {
    setMessages((prev) => [
      ...prev,
      { role, content, timestamp: new Date() },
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

      try {
        const result = await intakeTurn({
          message: text,
          language_hint: lang,
          prior_draft: priorDraft
            ? (priorDraft as unknown as Record<string, unknown>)
            : undefined,
        });

        addMessage("ai", result.follow_up_question ?? result.ai_summary);

        if (result.ready_for_confirmation) {
          setDraft(result);
        }
      } catch (e) {
        setError(String(e));
      } finally {
        setLoading(false);
      }
    },
    [lang]
  );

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
        citizen_confirmed: true,
      });
      setTicketResult(result);
      setDraft(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setSubmitting(false);
    }
  };

  const startRecording = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const rec = new MediaRecorder(stream);
      chunksRef.current = [];
      rec.ondataavailable = (e) => chunksRef.current.push(e.data);
      rec.onstop = async () => {
        const blob = new Blob(chunksRef.current, { type: "audio/webm" });
        try {
          const result = await transcribeAudio(blob, lang);
          if (result.text) {
            setInput((prev) => (prev ? `${prev} ${result.text}` : result.text));
          } else {
            setError("No speech detected in recording. Please speak clearly and try again.");
          }
        } catch (err) {
          setError(
            err instanceof Error
              ? err.message
              : "Voice transcription failed. Please type instead."
          );
        }
        stream.getTracks().forEach((t) => t.stop());
      };
      rec.start();
      mediaRef.current = rec;
      setRecording(true);
    } catch {
      setError("Microphone access denied.");
    }
  };

  const stopRecording = () => {
    mediaRef.current?.stop();
    setRecording(false);
  };

  const handleNew = () => {
    setTicketResult(null);
    setMessages([]);
    setDraft(null);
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
          <div className="flex items-center gap-2">
            {/* Language selector */}
            <div className="flex gap-1">
              {LANG_OPTIONS.map((l) => (
                <button
                  key={l.code}
                  onClick={() => setLang(l.code)}
                  className={`px-2 py-1 rounded text-xs font-medium transition ${
                    lang === l.code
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
          {(["chat", "track"] as const).map((tab) => (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={`py-2 text-sm font-medium border-b-2 transition ${
                activeTab === tab
                  ? "border-blue-500 text-blue-600"
                  : "border-transparent text-slate-500 hover:text-slate-700"
              }`}
            >
              {tab === "chat" ? labels.chat_tab : labels.tracker_tab}
            </button>
          ))}
        </div>
      </header>

      <main className="max-w-2xl mx-auto px-4 py-6">
        {activeTab === "track" ? (
          <StatusTracker labels={labels} />
        ) : ticketResult ? (
          <TicketCreatedScreen
            result={ticketResult}
            labels={labels}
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
                  className={`flex ${
                    msg.role === "citizen" ? "justify-end" : "justify-start"
                  } animate-fade-in`}
                >
                  <div
                    className={`max-w-[80%] rounded-2xl px-4 py-2.5 text-sm shadow-sm ${
                      msg.role === "citizen"
                        ? "bg-blue-600 text-white rounded-br-sm"
                        : "bg-white border border-slate-200 text-slate-800 rounded-bl-sm"
                    }`}
                  >
                    {msg.role === "ai" && (
                      <span className="text-xs text-slate-400 block mb-0.5">
                        🤖 AI_SYSTEM
                      </span>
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
                  onConfirm={handleConfirmSubmit}
                  onEdit={() => {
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
              {/* Voice button */}
              <button
                onClick={recording ? stopRecording : startRecording}
                className={`p-2 rounded-xl text-sm font-medium transition ${
                  recording
                    ? "bg-red-100 text-red-600 animate-pulse"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
                title="Voice input"
              >
                {recording ? labels.stop : labels.record}
              </button>
              <button
                onClick={() => sendMessage(input, draft ?? undefined)}
                disabled={loading || !input.trim()}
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
