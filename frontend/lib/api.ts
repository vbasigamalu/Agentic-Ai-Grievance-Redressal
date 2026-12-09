/**
 * Typed wrappers for every backend API endpoint.
 * All functions throw on non-2xx responses.
 */

const ENV_BACKEND = (process.env.NEXT_PUBLIC_BACKEND_URL ?? "")
  .trim()
  .replace(/\/+$/, "");
const USE_SAME_ORIGIN_PROXY =
  !ENV_BACKEND ||
  /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(ENV_BACKEND);
const BASE = USE_SAME_ORIGIN_PROXY ? "/api/backend" : ENV_BACKEND;
export const BACKEND_ORIGIN = BASE;

const TOKEN_STORAGE_KEY = "civic_auth_token";

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setAuthToken(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
}

export function authHeaders(): Record<string, string> {
  const tok = getAuthToken();
  return tok ? { Authorization: `Bearer ${tok}` } : {};
}

function handleUnauthorized(status: number, path: string): void {
  if (
    status === 401 &&
    !path.startsWith("/auth/login") &&
    !path.startsWith("/auth/register") &&
    typeof window !== "undefined"
  ) {
    setAuthToken(null);
    window.dispatchEvent(new Event("civic-auth-expired"));
  }
}

async function safeFetch(url: string, init: RequestInit): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  try {
    return await fetch(url, init);
  } catch (err) {
    if (method === "GET") {
      await new Promise((r) => setTimeout(r, 1200));
      try {
        return await fetch(url, init);
      } catch {
        // fall through to clear offline error below
      }
    }
    const detail = err instanceof Error ? err.message : String(err);
    throw new Error(
      `Cannot connect to backend API (${BASE}). Make sure FastAPI is running on port 8000 (wait a few seconds if it is still starting). [${detail}]`
    );
  }
}

async function api<T>(
  path: string,
  opts: RequestInit = {}
): Promise<T> {
  const res = await safeFetch(`${BASE}/api${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
      ...opts.headers,
    },
    ...opts,
  });
  if (!res.ok) {
    handleUnauthorized(res.status, path);
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`API ${path} → ${res.status}: ${text}`);
  }
  return res.json() as Promise<T>;
}

export interface AuthUser {
  id: number;
  name: string;
  email: string;
  role: "citizen" | "officer" | string;
  department_id: string | null;
  is_active: boolean;
  created_at: string;
}

export interface AuthTokenOut {
  access_token: string;
  token_type: string;
  user: AuthUser;
}

export const registerCitizen = (name: string, email: string, password: string) =>
  api<AuthTokenOut>("/auth/register", {
    method: "POST",
    body: JSON.stringify({ name, email, password }),
  });

export const loginUser = (email: string, password: string) =>
  api<AuthTokenOut>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });

export const fetchCurrentUser = () => api<AuthUser>("/auth/me");

export const getMyGrievances = () => api<GrievanceOut[]>("/grievances/my");

// ── Types (mirrors backend schemas) ──────────────────────────────────

export interface Category {
  category_id: string;
  category: string;
  subcategory: string;
  responsible_department: string;
  default_assignee: string;
  sla_days: number;
  sensitive: boolean;
  identity_hiding: boolean;
  default_priority: string;
  auto_resolution_allowed: boolean;
  policy_note: string;
}

export interface Department {
  department_id: string;
  department_name: string;
  service_scope: string;
  jurisdiction_type: string;
  contact_email_demo: string;
  mock_webhook_id: string;
  is_real_contact: boolean;
}

export interface GrievanceOut {
  id: number;
  reference_number: string;
  language: string;
  raw_input: string;
  normalized_description: string;
  category_id: string;
  department_id: string;
  assignee: string;
  broad_location_taluka: string;
  broad_location_locality: string;
  citizen_name_masked: string | null;
  citizen_contact_masked: string | null;
  urgency: string;
  affected_population_estimate: number;
  priority_score: number;
  priority_label: string;
  status: string;
  is_sensitive: boolean;
  is_identity_hiding: boolean;
  ai_summary: string | null;
  ai_sentiment: string | null;
  ai_confidence: number | null;
  policy_rule_applied: string | null;
  retrieved_evidence_json: string | null;
  sla_days: number;
  submission_date: string;
  due_date: string;
  resolved_at: string | null;
  resolution_text: string | null;
  resolution_actor: string;
  dispute_count: number;
  dispute_reason: string | null;
  attachment_filename: string | null;
  ai_image_assessment: string | null;
  image_gps_lat: number | null;
  image_gps_lng: number | null;
  image_authenticity_status?: string | null;
  image_fraud_risk?: string | null;
  image_authenticity_notes?: string | null;
  langfuse_trace_id: string | null;
  langfuse_trace_url: string | null;
  created_at: string;
  updated_at: string;
}

export interface IntakeDraftOut {
  language: string;
  raw_input: string;
  normalized_description: string;
  category_id: string;
  category: string;
  subcategory: string;
  confidence: number;
  broad_location_taluka: string | null;
  broad_location_locality: string | null;
  urgency: string;
  sentiment: string;
  affected_population_estimate: number;
  ai_summary: string;
  missing_details: string[];
  follow_up_question: string | null;
  ready_for_confirmation: boolean;
  llm_provider_used: string;
  llm_model_used: string;
  llm_fallback_note: string | null;
  attachment_filename?: string | null;
  attachment_url?: string | null;
  ai_image_assessment?: string | null;
  image_gps_lat?: number | null;
  image_gps_lng?: number | null;
  image_authenticity_status?: string | null;
  image_fraud_risk?: string | null;
  image_authenticity_notes?: string | null;
  exif_gps_found?: boolean;
  location_source?: string;
}

export interface ImageAnalyzeOut {
  attachment_filename: string;
  attachment_url: string;
  exif_gps_found: boolean;
  latitude: number | null;
  longitude: number | null;
  location_source: string;
  broad_location_taluka: string | null;
  broad_location_locality: string | null;
  language: string;
  category_id: string;
  category: string;
  subcategory: string;
  confidence: number;
  urgency: string;
  sentiment: string;
  affected_population_estimate: number;
  normalized_description: string;
  ai_summary: string;
  ai_image_assessment: string;
  image_authenticity_status?: string;
  image_fraud_risk?: string;
  image_authenticity_notes?: string | null;
  reused_from_reference?: string | null;
  missing_details: string[];
  follow_up_question: string | null;
  ready_for_confirmation: boolean;
  vision_provider_used: string;
  vision_model_used: string;
  vision_fallback_note: string | null;
}

export interface AgentProcessOut {
  grievance: GrievanceOut;
  policy_decision: { action: string; reason: string; confidence: number };
  retrieved_evidence: { results: RagCase[]; evidence_note: string };
  work_order_code: string;
  mock_webhook_id: string;
  duplicate_group: Record<string, unknown>;
  sla_alerts_created: Array<Record<string, unknown>>;
  trace: { trace_id: string; trace_url?: string; mode: string };
}

export interface RagCase {
  grievance_id: string;
  similarity_score: number;
  complaint_text: string;
  category: string;
  subcategory: string;
  broad_location_taluka: string;
  broad_location_locality: string;
  status: string;
  resolution_text: string;
  citizen_feedback: string;
  rationale: string;
}

export interface SlaAlertOut {
  id: number;
  grievance_id: number;
  alert_type: string;
  elapsed_days: number;
  sla_days: number;
  threshold_days: number | null;
  explanation: string;
  acknowledged: boolean;
  created_at: string;
}

export interface DuplicateGroupOut {
  incident_code: string;
  category_id: string;
  broad_location_taluka: string;
  broad_location_locality: string;
  summary: string;
  confirmation_status: string;
  confirmed_by: string | null;
  created_at: string;
  members: Array<{
    reference_number: string;
    status: string;
    similarity_score: number;
    rationale: string;
  }>;
}

export interface AuditLogOut {
  id: number;
  grievance_id: number | null;
  actor: string;
  model_or_agent: string;
  confidence: number | null;
  action: string;
  policy_rule: string | null;
  affected_record: string;
  reasoning: string;
  timestamp: string;
}

export interface NotificationOut {
  id: number;
  grievance_id: number;
  channel: string;
  recipient_masked: string;
  subject: string;
  message_body: string;
  is_simulated: boolean;
  created_at: string;
}

export interface WebhookDeliveryOut {
  id: number;
  webhook_id: string;
  work_order_code: string;
  grievance_ref: string;
  payload_json: string;
  status: string;
  delivered_at: string;
}

export interface BottleneckResponse {
  note: string;
  department_bottlenecks: Array<{
    department_id: string;
    department_name: string;
    avg_breach_rate: number;
    max_p90_days: number;
    open_live_tickets: number;
    active_alerts: number;
  }>;
  high_risk_categories: Array<{
    category_id: string;
    category: string;
    subcategory: string;
    department_id: string;
    configured_sla_days_demo: number;
    p50_days: number;
    p75_days: number;
    p90_days: number;
    historical_breach_rate: number;
  }>;
}

// ── API calls ─────────────────────────────────────────────────────────

export const getCategories = () => api<Category[]>("/categories");
export const getDepartments = () => api<Department[]>("/departments");

export const getGrievances = (params?: {
  status?: string;
  taluka?: string;
  category_id?: string;
  limit?: number;
  offset?: number;
}) => {
  const q = new URLSearchParams();
  if (params?.status) q.set("status", params.status);
  if (params?.taluka) q.set("taluka", params.taluka);
  if (params?.category_id) q.set("category_id", params.category_id);
  if (params?.limit != null) q.set("limit", String(params.limit));
  if (params?.offset != null) q.set("offset", String(params.offset));
  const qs = q.toString();
  return api<GrievanceOut[]>(`/grievances${qs ? `?${qs}` : ""}`);
};

export const getGrievance = (refNo: string) =>
  api<GrievanceOut>(`/grievances/${refNo}`);

export const intakeTurn = (body: {
  message: string;
  language_hint?: string;
  prior_draft?: Record<string, unknown>;
}) => api<IntakeDraftOut>("/intake/turn", { method: "POST", body: JSON.stringify(body) });

export const transcribeAudio = async (blob: Blob, languageHint?: string) => {
  const mime = (blob.type || "").toLowerCase();
  const ext = mime.includes("mp4")
    ? "mp4"
    : mime.includes("ogg")
    ? "ogg"
    : mime.includes("wav")
    ? "wav"
    : "webm";
  const form = new FormData();
  form.append("audio", blob, `recording.${ext}`);
  if (languageHint) {
    form.append("language_hint", languageHint);
  }
  const res = await safeFetch(`${BASE}/api/intake/transcribe`, {
    method: "POST",
    headers: { ...authHeaders() },
    body: form,
  });
  if (!res.ok) {
    handleUnauthorized(res.status, "/intake/transcribe");
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`Transcribe failed (${res.status}): ${text}`);
  }
  return res.json() as Promise<{
    text: string;
    language: string;
    provider_used?: string;
    model_used?: string;
  }>;
};

export const speakSummary = async (text: string, language: string) => {
  const res = await safeFetch(`${BASE}/api/intake/speak`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify({ text, language }),
  });
  if (!res.ok) {
    handleUnauthorized(res.status, "/intake/speak");
    throw new Error(`TTS failed (${res.status})`);
  }
  return res.blob();
};

export const analyzeImage = async (
  file: File,
  caption?: string,
  languageHint?: string
) => {
  const form = new FormData();
  form.append("image", file);
  if (caption) {
    form.append("caption", caption);
  }
  if (languageHint) {
    form.append("language_hint", languageHint);
  }
  const res = await safeFetch(`${BASE}/api/intake/analyze-image`, {
    method: "POST",
    headers: { ...authHeaders() },
    body: form,
  });
  if (!res.ok) {
    handleUnauthorized(res.status, "/intake/analyze-image");
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`Image analysis failed (${res.status}): ${text}`);
  }
  return res.json() as Promise<ImageAnalyzeOut>;
};

export const agentProcess = (body: {
  raw_input: string;
  language: string;
  category_id?: string;
  normalized_description?: string;
  confidence?: number;
  broad_location_taluka?: string;
  broad_location_locality?: string;
  citizen_name?: string;
  citizen_contact?: string;
  urgency?: string;
  affected_population_estimate?: number;
  ai_summary?: string;
  ai_sentiment?: string;
  attachment_filename?: string;
  ai_image_assessment?: string;
  image_gps_lat?: number;
  image_gps_lng?: number;
  image_authenticity_status?: string;
  image_fraud_risk?: string;
  image_authenticity_notes?: string;
  citizen_confirmed?: boolean;
}) => api<AgentProcessOut>("/agents/process", { method: "POST", body: JSON.stringify(body) });

export const updateStatus = (
  refNo: string,
  body: { status: string; resolution_text?: string; actor: string; reasoning: string }
) =>
  api<GrievanceOut>(`/grievances/${refNo}/status`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

export const assignGrievance = (
  refNo: string,
  body: { department_id: string; assignee: string; actor: string; reasoning: string }
) =>
  api<GrievanceOut>(`/grievances/${refNo}/assign`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

export const confirmResolution = (refNo: string, feedback = "Satisfied") =>
  api<GrievanceOut>(`/grievances/${refNo}/confirm-resolution`, {
    method: "POST",
    body: JSON.stringify({ actor: "CITIZEN", feedback }),
  });

export const disputeResolution = (refNo: string, reason: string) =>
  api<GrievanceOut>(`/grievances/${refNo}/dispute`, {
    method: "POST",
    body: JSON.stringify({ actor: "CITIZEN", reason }),
  });

export const getAlerts = (acknowledged?: boolean) => {
  const qs = acknowledged !== undefined ? `?acknowledged=${acknowledged}` : "";
  return api<SlaAlertOut[]>(`/alerts${qs}`);
};
export const acknowledgeAlert = (id: number, actor = "HUMAN_OFFICER:supervisor") =>
  api(`/alerts/${id}/acknowledge`, {
    method: "PATCH",
    body: JSON.stringify({ actor }),
  });

export const scanSla = () =>
  api<{ scanned_open_count: number; new_alerts_created: number; alert_ids: number[] }>(
    "/alerts/scan",
    { method: "POST", body: JSON.stringify({}) }
  );

export const getDuplicateGroups = () =>
  api<DuplicateGroupOut[]>("/duplicate-groups");

export const confirmDuplicateGroup = (
  code: string,
  status: "Confirmed" | "Rejected",
  actor = "HUMAN_OFFICER:supervisor",
  notes?: string
) =>
  api(`/duplicate-groups/${code}/confirm`, {
    method: "PATCH",
    body: JSON.stringify({
      confirmation_status: status,
      officer_actor: actor,
      notes,
    }),
  });

export const getBottlenecks = () =>
  api<BottleneckResponse>("/analytics/bottlenecks");

export const getAuditLogs = () => api<AuditLogOut[]>("/audit-logs");
export const getNotifications = () => api<NotificationOut[]>("/notifications");
export const getWebhookDeliveries = () =>
  api<WebhookDeliveryOut[]>("/webhooks/deliveries");

export interface PublicTraceSpanOut {
  id: string;
  parent_observation_id: string | null;
  name: string;
  type: string;
  level: string | null;
  start_time: string | null;
  end_time: string | null;
  public: boolean | null;
  input: unknown;
  output: unknown;
  metadata: unknown;
}

export interface PublicTraceAuditOut {
  actor: string;
  model_or_agent: string;
  confidence: number | null;
  action: string;
  policy_rule: string | null;
  reasoning: string;
  timestamp: string;
}

export interface PublicTraceWorkOrderOut {
  work_order_code: string;
  department_id: string;
  assignee: string;
  webhook_status: string;
  created_at: string;
}

export interface PublicTraceOut {
  reference_number: string;
  language: string;
  category_id: string;
  category_name: string | null;
  department_id: string;
  department_name: string | null;
  assignee: string;
  broad_location_taluka: string;
  broad_location_locality: string;
  citizen_name_masked: string | null;
  urgency: string;
  affected_population_estimate: number;
  priority_score: number;
  priority_label: string;
  status: string;
  is_sensitive: boolean;
  is_identity_hiding: boolean;
  ai_summary: string | null;
  normalized_description: string;
  ai_sentiment: string | null;
  ai_confidence: number | null;
  policy_rule_applied: string | null;
  retrieved_evidence: Array<Record<string, unknown>>;
  sla_days: number;
  submission_date: string;
  due_date: string;
  resolved_at: string | null;
  resolution_actor: string;
  langfuse_trace_id: string | null;
  langfuse_trace_url: string | null;
  langfuse_public: boolean | null;
  langfuse_spans: PublicTraceSpanOut[];
  audit_logs: PublicTraceAuditOut[];
  work_orders: PublicTraceWorkOrderOut[];
}

export const getPublicTrace = async (refNo: string): Promise<PublicTraceOut> => {
  const res = await safeFetch(`/api/public-trace/${encodeURIComponent(refNo)}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`Public trace load failed (${res.status}): ${text}`);
  }
  return res.json() as Promise<PublicTraceOut>;
};
