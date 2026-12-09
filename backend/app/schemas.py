"""Pydantic schemas for request validation and privacy-safe API responses."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


def mask_contact(contact: Optional[str], identity_hiding: bool) -> Optional[str]:
    """Mask personal contact details whenever identity_hiding is active."""
    if not contact:
        return None
    if identity_hiding:
        return "[REDACTED_IDENTITY_HIDING_POLICY]"
    if "@" in contact:
        user, domain = contact.split("@", 1)
        return f"{user[:2]}***@{domain}"
    if len(contact) > 4:
        return f"***{contact[-4:]}"
    return "***"


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    department_id: str
    department_name: str
    service_scope: str
    jurisdiction_type: str
    jurisdiction_mapping: str
    contact_email_demo: str
    contact_channel: str
    mock_webhook_id: str
    is_real_contact: bool
    notes: str


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    category_id: str
    category: str
    subcategory: str
    responsible_department_id: str
    responsible_department: str
    default_assignee: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    default_priority: str
    auto_resolution_allowed: bool
    policy_note: str


class HistoricalGrievanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    grievance_id: str
    complaint_text: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str
    submission_date: date
    resolution_date: Optional[date] = None
    status: str
    resolution_text: str
    citizen_feedback: str
    priority: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    resolution_actor: str
    ai_auto_closed: bool
    data_origin: str


class GrievanceCreate(BaseModel):
    language: str = Field(default="en", pattern="^(mr|hi|en)$")
    raw_input: str = Field(min_length=5)
    normalized_description: str = Field(min_length=5)
    category_id: str
    broad_location_taluka: str = Field(min_length=2)
    broad_location_locality: str = Field(min_length=2)
    citizen_name: Optional[str] = None
    citizen_contact: Optional[str] = None
    urgency: Optional[str] = Field(default=None, pattern="^(LOW|MEDIUM|HIGH|CRITICAL)$")
    affected_population_estimate: int = Field(default=1, ge=1)
    actor: str = Field(default="CITIZEN")


class GrievanceAssignIn(BaseModel):
    department_id: str
    assignee: str = Field(min_length=2)
    actor: str = Field(default="HUMAN_OFFICER:supervisor")
    reasoning: str = Field(min_length=3)


class GrievanceStatusIn(BaseModel):
    status: str = Field(
        pattern="^(Submitted|Pending Human Review|In Progress|Auto-Resolved|Resolved|Closed|Disputed)$"
    )
    resolution_text: Optional[str] = None
    actor: str = Field(default="HUMAN_OFFICER:duty_officer")
    reasoning: str = Field(min_length=3)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    policy_rule: Optional[str] = None


class GrievanceReopenIn(BaseModel):
    reason: str = Field(min_length=3)
    actor: str = Field(default="CITIZEN")


class GrievanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    reference_number: str
    language: str
    raw_input: str
    normalized_description: str
    category_id: str
    department_id: str
    assignee: str
    broad_location_taluka: str
    broad_location_locality: str
    citizen_name_masked: Optional[str] = None
    citizen_contact_masked: Optional[str] = None
    urgency: str
    affected_population_estimate: int
    priority_score: float
    priority_label: str
    status: str
    is_sensitive: bool
    is_identity_hiding: bool
    ai_summary: Optional[str] = None
    ai_sentiment: Optional[str] = None
    ai_confidence: Optional[float] = None
    policy_rule_applied: Optional[str] = None
    retrieved_evidence_json: Optional[str] = None
    sla_days: int
    submission_date: datetime
    due_date: datetime
    resolved_at: Optional[datetime] = None
    resolution_text: Optional[str] = None
    resolution_actor: str
    dispute_count: int
    dispute_reason: Optional[str] = None
    attachment_filename: Optional[str] = None
    ai_image_assessment: Optional[str] = None
    image_gps_lat: Optional[float] = None
    image_gps_lng: Optional[float] = None
    image_authenticity_status: Optional[str] = None
    image_fraud_risk: Optional[str] = None
    image_authenticity_notes: Optional[str] = None
    langfuse_trace_id: Optional[str] = None
    langfuse_trace_url: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class WorkOrderCreate(BaseModel):
    reference_number: str
    actor: str = Field(default="AI_SYSTEM")
    model_or_agent: str = Field(default="action-router-v1")
    reasoning: str = Field(default="Department routing & mock work-order dispatch.")


class WorkOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    work_order_code: str
    grievance_id: int
    department_id: str
    assignee: str
    mock_webhook_id: str
    payload_json: str
    webhook_status: str
    created_at: datetime


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grievance_id: int
    channel: str
    recipient_masked: str
    subject: str
    message_body: str
    is_simulated: bool
    created_at: datetime


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grievance_id: Optional[int] = None
    actor: str
    model_or_agent: str
    confidence: Optional[float] = None
    action: str
    policy_rule: Optional[str] = None
    affected_record: str
    reasoning: str
    timestamp: datetime


class SlaAlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grievance_id: int
    alert_type: str
    elapsed_days: float
    sla_days: int
    threshold_days: Optional[float] = None
    explanation: str
    acknowledged: bool
    created_at: datetime


class HelloTraceIn(BaseModel):
    message: str = "hello-world"


class HelloTraceOut(BaseModel):
    trace_id: str
    trace_url: Optional[str] = None
    mode: str
    spans: list[dict[str, Any]]


class RagSearchIn(BaseModel):
    query: str = Field(min_length=2)
    top_k: int = Field(default=5, ge=1, le=20)
    taluka: Optional[str] = None
    category_id: Optional[str] = None


class RagCaseOut(BaseModel):
    grievance_id: str
    similarity_score: float
    complaint_text: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str
    status: str
    resolution_text: str
    citizen_feedback: str
    resolution_actor: str
    sensitive: bool
    rationale: str


class RagSearchOut(BaseModel):
    query: str
    resolved_taluka_hint: Optional[str] = None
    evidence_only: bool = True
    evidence_note: str
    results: list[RagCaseOut]


class RagIndexOut(BaseModel):
    history_indexed: int
    categories_indexed: int


class TranscribeOut(BaseModel):
    text: str
    language: str
    provider_used: str
    model_used: str


class SpeakIn(BaseModel):
    text: str = Field(min_length=2, max_length=1500)
    language: str = Field(default="en", pattern="^(mr|hi|en)$")


class IntakeTurnIn(BaseModel):
    message: str = Field(min_length=2)
    language_hint: Optional[str] = Field(default=None, pattern="^(mr|hi|en)$")
    prior_draft: Optional[dict[str, Any]] = None


class IntakeDraftOut(BaseModel):
    language: str
    raw_input: str
    normalized_description: str
    category_id: str
    category: str
    subcategory: str
    confidence: float
    broad_location_taluka: Optional[str] = None
    broad_location_locality: Optional[str] = None
    urgency: str
    sentiment: str
    affected_population_estimate: int
    ai_summary: str
    missing_details: list[str]
    follow_up_question: Optional[str] = None
    ready_for_confirmation: bool
    llm_provider_used: str
    llm_model_used: str
    llm_fallback_note: Optional[str] = None


class AgentProcessIn(BaseModel):
    raw_input: str = Field(min_length=3)
    language: str = Field(default="en", pattern="^(mr|hi|en)$")
    category_id: Optional[str] = None
    normalized_description: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    broad_location_taluka: Optional[str] = None
    broad_location_locality: Optional[str] = None
    citizen_name: Optional[str] = None
    citizen_contact: Optional[str] = None
    urgency: str = Field(default="MEDIUM", pattern="^(LOW|MEDIUM|HIGH|CRITICAL)$")
    affected_population_estimate: int = Field(default=1, ge=1)
    ai_summary: Optional[str] = None
    ai_sentiment: Optional[str] = None
    llm_provider_used: str = "ollama"
    llm_model_used: str = "qwen2.5:7b"
    attachment_filename: Optional[str] = None
    ai_image_assessment: Optional[str] = None
    image_gps_lat: Optional[float] = None
    image_gps_lng: Optional[float] = None
    image_authenticity_status: Optional[str] = None
    image_fraud_risk: Optional[str] = None
    image_authenticity_notes: Optional[str] = None
    citizen_confirmed: bool = False


class ImageAnalyzeOut(BaseModel):
    attachment_filename: str
    attachment_url: str
    exif_gps_found: bool
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location_source: str
    broad_location_taluka: Optional[str] = None
    broad_location_locality: Optional[str] = None
    language: str
    category_id: str
    category: str
    subcategory: str
    confidence: float
    urgency: str
    sentiment: str
    affected_population_estimate: int
    normalized_description: str
    ai_summary: str
    ai_image_assessment: str
    image_authenticity_status: str = "UNVERIFIED_NO_EXIF"
    image_fraud_risk: str = "LOW"
    image_authenticity_notes: Optional[str] = None
    reused_from_reference: Optional[str] = None
    missing_details: list[str]
    follow_up_question: Optional[str] = None
    ready_for_confirmation: bool
    vision_provider_used: str
    vision_model_used: str
    vision_fallback_note: Optional[str] = None


class AgentProcessOut(BaseModel):
    grievance: GrievanceOut
    policy_decision: dict[str, Any]
    retrieved_evidence: dict[str, Any]
    work_order_code: str
    mock_webhook_id: str
    duplicate_group: dict[str, Any] = Field(default_factory=dict)
    sla_alerts_created: list[dict[str, Any]] = Field(default_factory=list)
    trace: dict[str, Any]


class DuplicateGroupConfirmIn(BaseModel):
    confirmation_status: str = Field(pattern="^(Confirmed|Rejected)$")
    officer_actor: str = Field(default="HUMAN_OFFICER:supervisor")
    notes: Optional[str] = None


class DuplicateGroupMemberOut(BaseModel):
    reference_number: str
    status: str
    similarity_score: float
    rationale: str


class DuplicateGroupOut(BaseModel):
    incident_code: str
    category_id: str
    broad_location_taluka: str
    broad_location_locality: str
    summary: str
    confirmation_status: str
    confirmed_by: Optional[str] = None
    created_at: datetime
    members: list[DuplicateGroupMemberOut]


class SlaScanIn(BaseModel):
    reference_now: Optional[datetime] = None


class AlertAckIn(BaseModel):
    actor: str = Field(default="HUMAN_OFFICER:supervisor")


class ConfirmResolutionIn(BaseModel):
    actor: str = Field(default="CITIZEN")
    feedback: str = Field(default="Satisfied")


class AuthRegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    email: str = Field(min_length=5, max_length=256)
    password: str = Field(min_length=6, max_length=72)


class AuthLoginIn(BaseModel):
    email: str = Field(min_length=5, max_length=256)
    password: str = Field(min_length=1, max_length=72)


class AuthUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    role: str
    department_id: Optional[str] = None
    is_active: bool
    created_at: datetime


class AuthTokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: AuthUserOut


class PublicTraceSpanOut(BaseModel):
    id: str
    parent_observation_id: Optional[str] = None
    name: str
    type: str
    level: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    public: Optional[bool] = None
    input: Any = None
    output: Any = None
    metadata: Any = None


class PublicTraceAuditOut(BaseModel):
    actor: str
    model_or_agent: str
    confidence: Optional[float] = None
    action: str
    policy_rule: Optional[str] = None
    reasoning: str
    timestamp: datetime


class PublicTraceWorkOrderOut(BaseModel):
    work_order_code: str
    department_id: str
    assignee: str
    webhook_status: str
    created_at: datetime


class PublicTraceOut(BaseModel):
    reference_number: str
    language: str
    category_id: str
    category_name: Optional[str] = None
    department_id: str
    department_name: Optional[str] = None
    assignee: str
    broad_location_taluka: str
    broad_location_locality: str
    citizen_name_masked: Optional[str] = None
    urgency: str
    affected_population_estimate: int
    priority_score: float
    priority_label: str
    status: str
    is_sensitive: bool
    is_identity_hiding: bool
    ai_summary: Optional[str] = None
    normalized_description: str
    ai_sentiment: Optional[str] = None
    ai_confidence: Optional[float] = None
    policy_rule_applied: Optional[str] = None
    retrieved_evidence: list[dict[str, Any]]
    sla_days: int
    submission_date: datetime
    due_date: datetime
    resolved_at: Optional[datetime] = None
    resolution_actor: str
    langfuse_trace_id: Optional[str] = None
    langfuse_trace_url: Optional[str] = None
    langfuse_public: Optional[bool] = None
    langfuse_spans: list[PublicTraceSpanOut]
    audit_logs: list[PublicTraceAuditOut]
    work_orders: list[PublicTraceWorkOrderOut]
