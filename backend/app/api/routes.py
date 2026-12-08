"""Mock Backend REST API routes for the Agentic AI Grievance Redressal System."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import (
    AuditLog,
    DepartmentDirectory,
    DuplicateGroup,
    DuplicateGroupMember,
    Grievance,
    GrievanceCategoryMaster,
    MockGrievanceHistory,
    NotificationLog,
    SlaAlert,
    User,
    WebhookDelivery,
    WorkOrder,
)
from app.schemas import (
    AgentProcessIn,
    AgentProcessOut,
    AlertAckIn,
    AuditLogOut,
    AuthLoginIn,
    AuthRegisterIn,
    AuthTokenOut,
    AuthUserOut,
    CategoryOut,
    ConfirmResolutionIn,
    DepartmentOut,
    DuplicateGroupConfirmIn,
    DuplicateGroupOut,
    GrievanceAssignIn,
    GrievanceCreate,
    GrievanceOut,
    GrievanceReopenIn,
    GrievanceStatusIn,
    HelloTraceIn,
    HelloTraceOut,
    HistoricalGrievanceOut,
    ImageAnalyzeOut,
    IntakeDraftOut,
    IntakeTurnIn,
    NotificationOut,
    PublicTraceAuditOut,
    PublicTraceOut,
    PublicTraceSpanOut,
    PublicTraceWorkOrderOut,
    RagIndexOut,
    RagSearchIn,
    RagSearchOut,
    SlaAlertOut,
    SlaScanIn,
    SpeakIn,
    TranscribeOut,
    WorkOrderCreate,
    WorkOrderOut,
    mask_contact,
)
from app.agents.graph import run_grievance_graph
from app.agents.intake_agent import run_intake_turn
from app.services.audit import AI_ACTOR, log_audit_event
from app.services.auth import (
    create_access_token,
    get_current_user,
    get_portal_user,
    hash_password,
    require_officer,
    verify_password,
)
from app.services.observability import tracer
from app.services.priority import compute_holistic_priority
from app.services.rag import RagService
from app.services.sla_predictor import (
    get_supervisor_bottlenecks,
    scan_open_grievances_sla,
)
from app.config import settings
from app.services.stt import transcribe_audio_bytes
from app.services.tts import synthesize_summary_speech
from app.services.vision import analyze_complaint_image
from app.services.webhook_dispatcher import notify_citizen_status_update

router = APIRouter(prefix="/api", tags=["grievance-backend"])


# ── Authentication (Email + bcrypt password + JWT) ────────────────────
@router.post("/auth/register", response_model=AuthTokenOut, status_code=201)
def register_citizen(
    payload: AuthRegisterIn,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Register a citizen account with email + bcrypt password."""
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email or "." not in clean_email.split("@", 1)[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if db.scalar(select(User).where(User.email == clean_email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    try:
        pw_hash = hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    user = User(
        name=payload.name.strip(),
        email=clean_email,
        password_hash=pw_hash,
        role="citizen",
        department_id=None,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token(user)
    return {"access_token": token, "token_type": "bearer", "user": user}


@router.post("/auth/login", response_model=AuthTokenOut)
def login_with_email_password(
    payload: AuthLoginIn,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Authenticate a citizen or officer using email and bcrypt password."""
    clean_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == clean_email))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is disabled.")
    token = create_access_token(user)
    return {"access_token": token, "token_type": "bearer", "user": user}


@router.get("/auth/me", response_model=AuthUserOut)
def get_authenticated_profile(
    current_user: User = Depends(get_current_user),
) -> User:
    """Return the authenticated citizen or officer profile for the current JWT."""
    return current_user


def _next_reference_number(db: Session) -> str:
    count = db.query(Grievance).count() + 1
    return f"GRV-LIVE-{count:05d}"


def _get_grievance_or_404(db: Session, ref_no: str) -> Grievance:
    grievance = db.scalar(
        select(Grievance).where(Grievance.reference_number == ref_no)
    )
    if not grievance:
        raise HTTPException(status_code=404, detail=f"Grievance '{ref_no}' not found")
    return grievance


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(
    sensitive: Optional[bool] = None,
    department_id: Optional[str] = None,
    db: Session = Depends(get_db),
) -> list[GrievanceCategoryMaster]:
    stmt = select(GrievanceCategoryMaster).order_by(GrievanceCategoryMaster.category_id)
    if sensitive is not None:
        stmt = stmt.where(GrievanceCategoryMaster.sensitive == sensitive)
    if department_id:
        stmt = stmt.where(
            GrievanceCategoryMaster.responsible_department_id == department_id
        )
    return list(db.scalars(stmt).all())


@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(db: Session = Depends(get_db)) -> list[DepartmentDirectory]:
    stmt = select(DepartmentDirectory).order_by(DepartmentDirectory.department_id)
    return list(db.scalars(stmt).all())


@router.get("/grievances/history", response_model=list[HistoricalGrievanceOut])
def query_history(
    category_id: Optional[str] = None,
    department_id: Optional[str] = None,
    taluka: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[MockGrievanceHistory]:
    stmt = select(MockGrievanceHistory)
    if category_id:
        stmt = stmt.where(MockGrievanceHistory.category_id == category_id)
    if department_id:
        stmt = stmt.where(MockGrievanceHistory.department_id == department_id)
    if taluka:
        stmt = stmt.where(MockGrievanceHistory.broad_location_taluka.ilike(f"%{taluka}%"))
    if status:
        stmt = stmt.where(MockGrievanceHistory.status == status)
    if q:
        stmt = stmt.where(
            or_(
                MockGrievanceHistory.complaint_text.ilike(f"%{q}%"),
                MockGrievanceHistory.resolution_text.ilike(f"%{q}%"),
            )
        )
    stmt = stmt.order_by(MockGrievanceHistory.grievance_id).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@router.post("/grievances", response_model=GrievanceOut, status_code=201)
def create_grievance(
    payload: GrievanceCreate,
    db: Session = Depends(get_db),
    portal_user: Optional[User] = Depends(get_portal_user),
) -> Grievance:
    category = db.scalar(
        select(GrievanceCategoryMaster).where(
            GrievanceCategoryMaster.category_id == payload.category_id
        )
    )
    if not category:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown category_id '{payload.category_id}' in Category Master",
        )

    now = datetime.now(timezone.utc)
    due = now + timedelta(days=category.sla_days)
    ref_no = _next_reference_number(db)

    urgency = payload.urgency or category.default_priority
    initial_status = "Pending Human Review" if category.sensitive else "Submitted"

    resolved_name = payload.citizen_name or (portal_user.name if portal_user else None)
    resolved_contact = payload.citizen_contact or (portal_user.email if portal_user else None)
    masked_name = (
        "[REDACTED_IDENTITY_HIDING_POLICY]"
        if category.identity_hiding
        else resolved_name
    )
    masked_contact = mask_contact(resolved_contact, category.identity_hiding)
    delivery_contact = (resolved_contact or "").strip() or None

    grievance = Grievance(
        reference_number=ref_no,
        language=payload.language,
        raw_input=payload.raw_input,
        normalized_description=payload.normalized_description,
        category_id=category.category_id,
        department_id=category.responsible_department_id,
        assignee=category.default_assignee,
        broad_location_taluka=payload.broad_location_taluka,
        broad_location_locality=(
            "[BROAD_AREA_ONLY]" if category.identity_hiding else payload.broad_location_locality
        ),
        citizen_name_masked=masked_name,
        citizen_contact_masked=masked_contact,
        citizen_contact_delivery=delivery_contact,
        citizen_user_id=portal_user.id if portal_user else None,
        urgency=urgency,
        affected_population_estimate=payload.affected_population_estimate,
        priority_score=50.0,
        priority_label=category.default_priority,
        status=initial_status,
        is_sensitive=category.sensitive,
        is_identity_hiding=category.identity_hiding,
        sla_days=category.sla_days,
        submission_date=now,
        due_date=due,
    )
    db.add(grievance)
    db.flush()

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=payload.actor,
        model_or_agent="mock-backend-api",
        action="CREATE_GRIEVANCE",
        affected_record=ref_no,
        policy_rule=f"CATEGORY_MASTER:{category.category_id}:sensitive={category.sensitive}",
        reasoning=(
            f"Created grievance {ref_no} under {category.category} / {category.subcategory}. "
            f"Assigned SLA={category.sla_days}d (demo), initial_status={initial_status}."
        ),
    )
    notify_citizen_status_update(
        db,
        grievance,
        subject=f"[{ref_no}] Complaint Registered ({initial_status})",
        event_type="GRIEVANCE_CREATED",
        department_name=category.responsible_department,
        category_label=f"{category.category} - {category.subcategory}",
    )
    db.commit()
    db.refresh(grievance)
    return grievance


@router.get("/grievances/my", response_model=list[GrievanceOut])
def list_my_grievances(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[Grievance]:
    """List grievances filed by the currently signed-in citizen."""
    stmt = (
        select(Grievance)
        .where(Grievance.citizen_user_id == current_user.id)
        .order_by(desc(Grievance.created_at))
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/grievances", response_model=list[GrievanceOut])
def list_grievances(
    status: Optional[str] = None,
    department_id: Optional[str] = None,
    taluka: Optional[str] = None,
    category_id: Optional[str] = None,
    sensitive: Optional[bool] = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[Grievance]:
    stmt = select(Grievance)
    if status:
        stmt = stmt.where(Grievance.status == status)
    if department_id:
        stmt = stmt.where(Grievance.department_id == department_id)
    if taluka:
        stmt = stmt.where(Grievance.broad_location_taluka == taluka)
    if category_id:
        stmt = stmt.where(Grievance.category_id == category_id)
    if sensitive is not None:
        stmt = stmt.where(Grievance.is_sensitive == sensitive)
    stmt = stmt.order_by(desc(Grievance.created_at)).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/grievances/{ref_no}", response_model=GrievanceOut)
def get_grievance(
    ref_no: str,
    db: Session = Depends(get_db),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> Grievance:
    return _get_grievance_or_404(db, ref_no)


@router.patch("/grievances/{ref_no}/assign", response_model=GrievanceOut)
def assign_grievance(
    ref_no: str,
    payload: GrievanceAssignIn,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> Grievance:
    grievance = _get_grievance_or_404(db, ref_no)
    dept = db.scalar(
        select(DepartmentDirectory).where(
            DepartmentDirectory.department_id == payload.department_id
        )
    )
    if not dept:
        raise HTTPException(
            status_code=400, detail=f"Unknown department_id '{payload.department_id}'"
        )

    prev_dept = grievance.department_id
    prev_assignee = grievance.assignee
    grievance.department_id = dept.department_id
    grievance.assignee = payload.assignee

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=payload.actor,
        model_or_agent="human-officer-console" if payload.actor != AI_ACTOR else "routing-agent",
        action="ASSIGN_DEPARTMENT",
        affected_record=ref_no,
        reasoning=(
            f"Reassigned from {prev_dept} ({prev_assignee}) to "
            f"{dept.department_id} ({payload.assignee}). Reason: {payload.reasoning}"
        ),
    )
    notify_citizen_status_update(
        db,
        grievance,
        subject=f"[{ref_no}] Assigned to {dept.department_name}",
        event_type="GRIEVANCE_ASSIGNED",
        department_name=dept.department_name,
        assignee=payload.assignee,
        note=payload.reasoning,
    )
    db.commit()
    db.refresh(grievance)
    return grievance


@router.patch("/grievances/{ref_no}/status", response_model=GrievanceOut)
def update_grievance_status(
    ref_no: str,
    payload: GrievanceStatusIn,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> Grievance:
    grievance = _get_grievance_or_404(db, ref_no)

    # Hard safety invariant: AI_SYSTEM can NEVER auto-close or auto-resolve a sensitive grievance
    if (
        grievance.is_sensitive
        and payload.actor == AI_ACTOR
        and payload.status in {"Auto-Resolved", "Resolved", "Closed"}
    ):
        raise HTTPException(
            status_code=403,
            detail="POLICY_VIOLATION: AI_SYSTEM is prohibited from closing or auto-resolving sensitive grievances.",
        )

    prev_status = grievance.status
    grievance.status = payload.status
    if payload.resolution_text is not None:
        grievance.resolution_text = payload.resolution_text
    if payload.status in {"Auto-Resolved", "Resolved", "Closed"}:
        grievance.resolved_at = datetime.now(timezone.utc)
        grievance.resolution_actor = payload.actor

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=payload.actor,
        model_or_agent="policy-action" if payload.actor == AI_ACTOR else "human-officer-console",
        confidence=payload.confidence,
        action="UPDATE_STATUS",
        policy_rule=payload.policy_rule,
        affected_record=ref_no,
        reasoning=f"Status changed {prev_status} -> {payload.status}. {payload.reasoning}",
    )
    notify_citizen_status_update(
        db,
        grievance,
        subject=f"[{ref_no}] Status Updated: {payload.status}",
        event_type="STATUS_UPDATED",
        previous_status=prev_status,
        note=payload.reasoning,
        resolution_text=grievance.resolution_text,
        extra={"previous_status": prev_status, "new_status": payload.status, "updated_by": payload.actor},
    )
    db.commit()
    db.refresh(grievance)
    return grievance


def _execute_reopen(db: Session, grievance: Grievance, *, reason: str, actor: str) -> Grievance:
    prev_status = grievance.status
    grievance.status = "Disputed"
    grievance.dispute_count += 1
    grievance.dispute_reason = reason
    grievance.resolved_at = None
    grievance.resolution_actor = "NOT_RESOLVED"

    cat = db.scalar(
        select(GrievanceCategoryMaster).where(
            GrievanceCategoryMaster.category_id == grievance.category_id
        )
    )
    prio = compute_holistic_priority(
        severity_label=cat.default_priority if cat else grievance.priority_label,
        urgency=grievance.urgency,
        affected_population_estimate=grievance.affected_population_estimate,
        dispute_count=grievance.dispute_count,
    )
    grievance.priority_score = prio["priority_score"]
    grievance.priority_label = prio["priority_label"]

    db.add(
        SlaAlert(
            grievance_id=grievance.id,
            alert_type="DISPUTE_REOPENED",
            elapsed_days=0.0,
            sla_days=grievance.sla_days,
            threshold_days=0.0,
            explanation=(
                f"Citizen disputed resolution on {grievance.reference_number} "
                f"(dispute #{grievance.dispute_count}): {reason}"
            ),
            acknowledged=False,
        )
    )
    notify_citizen_status_update(
        db,
        grievance,
        subject=f"[{grievance.reference_number}] Reopened for Human Review",
        event_type="GRIEVANCE_DISPUTED",
        previous_status=prev_status,
        note=reason,
    )
    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=actor,
        model_or_agent="citizen-dispute-loop",
        action="REOPEN_DISPUTED",
        affected_record=grievance.reference_number,
        policy_rule="CITIZEN_DISPUTE_AUTO_REOPEN",
        reasoning=(
            f"Reopened from {prev_status} -> Disputed (#{grievance.dispute_count}). "
            f"Priority updated to {grievance.priority_label} ({grievance.priority_score}). Reason: {reason}"
        ),
    )
    db.commit()
    db.refresh(grievance)
    return grievance


@router.post("/grievances/{ref_no}/reopen", response_model=GrievanceOut)
def reopen_grievance(
    ref_no: str,
    payload: GrievanceReopenIn,
    db: Session = Depends(get_db),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> Grievance:
    grievance = _get_grievance_or_404(db, ref_no)
    return _execute_reopen(db, grievance, reason=payload.reason, actor=payload.actor)


@router.post("/grievances/{ref_no}/dispute", response_model=GrievanceOut)
def dispute_grievance_resolution(
    ref_no: str,
    payload: GrievanceReopenIn,
    db: Session = Depends(get_db),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> Grievance:
    """Citizen disputes a resolution, automatically reopening the grievance for human review."""
    grievance = _get_grievance_or_404(db, ref_no)
    return _execute_reopen(db, grievance, reason=payload.reason, actor=payload.actor)


@router.post("/grievances/{ref_no}/confirm-resolution", response_model=GrievanceOut)
def confirm_grievance_resolution(
    ref_no: str,
    payload: ConfirmResolutionIn,
    db: Session = Depends(get_db),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> Grievance:
    """Citizen confirms satisfaction with a resolved/auto-resolved grievance."""
    grievance = _get_grievance_or_404(db, ref_no)
    prev_status = grievance.status
    grievance.status = "Closed"
    if grievance.resolved_at is None:
        grievance.resolved_at = datetime.now(timezone.utc)

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=payload.actor,
        model_or_agent="citizen-portal",
        action="CITIZEN_CONFIRM_RESOLUTION",
        affected_record=ref_no,
        policy_rule="CITIZEN_CONFIRMATION_CLOSURE",
        reasoning=f"Citizen confirmed resolution ({prev_status} -> Closed). Feedback: {payload.feedback}",
    )
    notify_citizen_status_update(
        db,
        grievance,
        subject=f"[{ref_no}] Complaint Closed (Resolution Confirmed)",
        event_type="GRIEVANCE_CLOSED",
        previous_status=prev_status,
        note=f"Citizen feedback recorded: {payload.feedback}" if payload.feedback else None,
    )
    db.commit()
    db.refresh(grievance)
    return grievance


@router.post("/work-orders", response_model=WorkOrderOut, status_code=201)
def create_work_order(
    payload: WorkOrderCreate,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> WorkOrder:
    grievance = _get_grievance_or_404(db, payload.reference_number)
    dept = db.scalar(
        select(DepartmentDirectory).where(
            DepartmentDirectory.department_id == grievance.department_id
        )
    )
    if not dept:
        raise HTTPException(status_code=404, detail="Assigned department not found")

    wo_code = f"WO-{uuid.uuid4().hex[:8].upper()}"

    # Enforce identity-hiding on outbound mock webhook payload
    outbound_payload = {
        "work_order_code": wo_code,
        "reference_number": grievance.reference_number,
        "department_id": dept.department_id,
        "department_name": dept.department_name,
        "assignee": grievance.assignee,
        "category_id": grievance.category_id,
        "taluka": grievance.broad_location_taluka,
        "locality": "[REDACTED]" if grievance.is_identity_hiding else grievance.broad_location_locality,
        "urgency": grievance.urgency,
        "is_sensitive": grievance.is_sensitive,
        "is_identity_hiding": grievance.is_identity_hiding,
        "summary": grievance.ai_summary or grievance.normalized_description,
    }
    payload_str = json.dumps(outbound_payload)

    wo = WorkOrder(
        work_order_code=wo_code,
        grievance_id=grievance.id,
        department_id=dept.department_id,
        assignee=grievance.assignee,
        mock_webhook_id=dept.mock_webhook_id,
        payload_json=payload_str,
        webhook_status="DELIVERED_MOCK",
    )
    db.add(wo)

    delivery = WebhookDelivery(
        webhook_id=dept.mock_webhook_id,
        work_order_code=wo_code,
        grievance_ref=grievance.reference_number,
        payload_json=payload_str,
        status="RECEIVED_MOCK",
    )
    db.add(delivery)

    # Simulated Email & WhatsApp notifications (never really sent)
    recipient = (
        "[PROTECTED_CHANNEL]"
        if grievance.is_identity_hiding
        else (grievance.citizen_contact_masked or "demo-citizen@example.invalid")
    )
    db.add_all(
        [
            NotificationLog(
                grievance_id=grievance.id,
                channel="EMAIL_SIM",
                recipient_masked=recipient,
                subject=f"[{grievance.reference_number}] Work Order {wo_code} Dispatched",
                message_body=(
                    f"Simulated Email: Your grievance {grievance.reference_number} has been routed "
                    f"to {dept.department_name} ({wo_code}). SLA (demo): {grievance.sla_days} day(s)."
                ),
                is_simulated=True,
            ),
            NotificationLog(
                grievance_id=grievance.id,
                channel="WHATSAPP_SIM",
                recipient_masked=recipient,
                subject=f"Update {grievance.reference_number}",
                message_body=(
                    f"Simulated WhatsApp: Ticket {grievance.reference_number} assigned to "
                    f"{dept.department_name}. Ref: {wo_code}."
                ),
                is_simulated=True,
            ),
        ]
    )

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=payload.actor,
        model_or_agent=payload.model_or_agent,
        action="DISPATCH_WORK_ORDER_AND_NOTIFY",
        affected_record=f"{grievance.reference_number}/{wo_code}",
        policy_rule=f"IDENTITY_HIDING={grievance.is_identity_hiding}",
        reasoning=f"{payload.reasoning} Mock webhook={dept.mock_webhook_id}.",
    )
    db.commit()
    db.refresh(wo)
    return wo


@router.post("/webhooks/mock/{webhook_id}")
def receive_mock_webhook(
    webhook_id: str,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Local mock webhook receiver standing in for n8n/Zapier."""
    delivery = WebhookDelivery(
        webhook_id=webhook_id,
        work_order_code=payload.get("work_order_code"),
        grievance_ref=payload.get("reference_number"),
        payload_json=json.dumps(payload),
        status="RECEIVED_MOCK",
    )
    db.add(delivery)
    db.commit()
    db.refresh(delivery)
    return {"ok": True, "delivery_id": delivery.id, "webhook_id": webhook_id, "status": delivery.status}


@router.get("/alerts", response_model=list[SlaAlertOut])
def list_alerts(
    acknowledged: Optional[bool] = None,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[SlaAlert]:
    stmt = select(SlaAlert).order_by(desc(SlaAlert.created_at))
    if acknowledged is not None:
        stmt = stmt.where(SlaAlert.acknowledged == acknowledged)
    return list(db.scalars(stmt).all())


@router.get("/notifications", response_model=list[NotificationOut])
def list_notifications(
    grievance_id: Optional[int] = None,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[NotificationLog]:
    stmt = select(NotificationLog).order_by(desc(NotificationLog.created_at))
    if grievance_id is not None:
        stmt = stmt.where(NotificationLog.grievance_id == grievance_id)
    return list(db.scalars(stmt.limit(100)).all())


@router.get("/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(
    actor: Optional[str] = None,
    grievance_id: Optional[int] = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(desc(AuditLog.timestamp))
    if actor:
        stmt = stmt.where(AuditLog.actor == actor)
    if grievance_id is not None:
        stmt = stmt.where(AuditLog.grievance_id == grievance_id)
    return list(db.scalars(stmt.limit(limit)).all())


@router.post("/observability/hello", response_model=HelloTraceOut)
def langfuse_hello_world(payload: HelloTraceIn) -> dict[str, Any]:
    """Emit a Phase 2 Langfuse hello-world trace."""
    return tracer.create_hello_trace(message=payload.message)


_rag_service: Optional[RagService] = None


def get_rag_service() -> RagService:
    global _rag_service
    if _rag_service is None:
        _rag_service = RagService()
    return _rag_service


@router.post("/rag/index", response_model=RagIndexOut)
def build_rag_index(
    force_rebuild: bool = False,
    db: Session = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
) -> dict[str, int]:
    """Build or refresh the multilingual ChromaDB vector index from seeded SQLite history."""
    return rag.index_from_db(db, force_rebuild=force_rebuild)


@router.post("/rag/search", response_model=RagSearchOut)
def search_similar_cases(
    payload: RagSearchIn,
    db: Session = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Retrieve top-k similar historical cases as supporting evidence only."""
    return rag.retrieve_similar_cases(
        db,
        payload.query,
        top_k=payload.top_k,
        taluka=payload.taluka,
        category_id=payload.category_id,
    )


@router.post("/intake/transcribe", response_model=TranscribeOut)
async def transcribe_citizen_voice(
    audio: UploadFile = File(...),
    language_hint: Optional[str] = Form(default=None),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> dict[str, Any]:
    """Transcribe spoken citizen complaint (Marathi/Hindi/English) via local Whisper or Groq fallback."""
    audio_bytes = await audio.read()
    try:
        return transcribe_audio_bytes(
            audio_bytes,
            filename=audio.filename or "recording.webm",
            language_hint=language_hint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/intake/speak")
async def speak_ai_summary(
    payload: SpeakIn,
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> Response:
    """Synthesize natural MP3 speech for the AI summary only (Marathi/Hindi/English)."""
    try:
        audio_bytes = await synthesize_summary_speech(
            payload.text,
            language=payload.language,
        )
        return Response(content=audio_bytes, media_type="audio/mpeg")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/intake/turn", response_model=IntakeDraftOut)
def intake_conversational_turn(
    payload: IntakeTurnIn,
    db: Session = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> dict[str, Any]:
    """Convert messy Marathi/Hindi/English text or voice transcript into a structured draft."""
    return run_intake_turn(
        db,
        rag,
        message=payload.message,
        language_hint=payload.language_hint,
        prior_draft=payload.prior_draft,
    )


@router.post("/intake/analyze-image", response_model=ImageAnalyzeOut)
async def analyze_citizen_image(
    image: UploadFile = File(...),
    caption: Optional[str] = Form(default=None),
    language_hint: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
    _portal_user: Optional[User] = Depends(get_portal_user),
) -> dict[str, Any]:
    """Extract EXIF GPS location, reverse geocode, strip EXIF, and run Vision LLM grievance analysis."""
    image_bytes = await image.read()
    try:
        return analyze_complaint_image(
            db,
            rag,
            image_bytes=image_bytes,
            filename=image.filename or "photo.jpg",
            caption=caption,
            language_hint=language_hint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid image upload: {exc}") from exc


@router.get("/attachments/{filename}")
def get_sanitized_attachment(filename: str):
    """Serve an EXIF-stripped uploaded complaint image safely."""
    safe_name = Path(filename).name
    if safe_name != filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid attachment filename")
    file_path = (Path(settings.upload_dir) / safe_name).resolve()
    upload_root = Path(settings.upload_dir).resolve()
    if not str(file_path).startswith(str(upload_root)) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found")
    return FileResponse(path=str(file_path))


@router.post("/agents/process", response_model=AgentProcessOut, status_code=201)
def process_confirmed_grievance(
    payload: AgentProcessIn,
    db: Session = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
    portal_user: Optional[User] = Depends(get_portal_user),
) -> dict[str, Any]:
    """Run LangGraph Intake -> RAG -> Policy Gate -> Decision -> Action on a confirmed draft."""
    if not payload.citizen_confirmed:
        raise HTTPException(
            status_code=400,
            detail="Citizen confirmation gate: set citizen_confirmed=true after reviewing the draft.",
        )
    confirmed_data = payload.model_dump()
    if portal_user is not None:
        confirmed_data["citizen_user_id"] = portal_user.id
        if not confirmed_data.get("citizen_name"):
            confirmed_data["citizen_name"] = portal_user.name
        if not confirmed_data.get("citizen_contact"):
            confirmed_data["citizen_contact"] = portal_user.email
    try:
        result = run_grievance_graph(
            db,
            rag,
            confirmed_payload=confirmed_data,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    grievance = _get_grievance_or_404(db, result["reference_number"])
    return {
        "grievance": grievance,
        "policy_decision": result["policy_decision"],
        "retrieved_evidence": result["rag_result"],
        "work_order_code": result["work_order_code"],
        "mock_webhook_id": result["mock_webhook_id"],
        "duplicate_group": result.get("duplicate_group", {}),
        "sla_alerts_created": result.get("sla_alerts_created", []),
        "trace": result["trace"],
    }


@router.get("/duplicate-groups", response_model=list[DuplicateGroupOut])
def list_duplicate_groups(
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[dict[str, Any]]:
    groups = list(
        db.scalars(select(DuplicateGroup).order_by(desc(DuplicateGroup.created_at))).all()
    )
    out: list[dict[str, Any]] = []
    for grp in groups:
        member_rows = list(
            db.scalars(
                select(DuplicateGroupMember).where(DuplicateGroupMember.group_id == grp.id)
            ).all()
        )
        members_out = []
        for m in member_rows:
            g_row = db.scalar(select(Grievance).where(Grievance.id == m.grievance_id))
            if g_row:
                members_out.append(
                    {
                        "reference_number": g_row.reference_number,
                        "status": g_row.status,
                        "similarity_score": m.similarity_score,
                        "rationale": m.rationale,
                    }
                )
        out.append(
            {
                "incident_code": grp.incident_code,
                "category_id": grp.category_id,
                "broad_location_taluka": grp.broad_location_taluka,
                "broad_location_locality": grp.broad_location_locality,
                "summary": grp.summary,
                "confirmation_status": grp.confirmation_status,
                "confirmed_by": grp.confirmed_by,
                "created_at": grp.created_at,
                "members": members_out,
            }
        )
    return out


@router.patch("/duplicate-groups/{incident_code}/confirm")
def confirm_duplicate_group(
    incident_code: str,
    payload: DuplicateGroupConfirmIn,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> dict[str, Any]:
    grp = db.scalar(
        select(DuplicateGroup).where(DuplicateGroup.incident_code == incident_code)
    )
    if not grp:
        raise HTTPException(status_code=404, detail=f"Incident group '{incident_code}' not found")

    grp.confirmation_status = payload.confirmation_status
    grp.confirmed_by = payload.officer_actor
    log_audit_event(
        db,
        actor=payload.officer_actor,
        model_or_agent="human-officer-console",
        action=f"DUPLICATE_GROUP_{payload.confirmation_status.upper()}",
        affected_record=incident_code,
        policy_rule="HUMAN_CONFIRM_DUPLICATE_CLUSTER",
        reasoning=payload.notes or f"Officer marked incident group {incident_code} as {payload.confirmation_status}.",
    )
    db.commit()
    return {
        "incident_code": grp.incident_code,
        "confirmation_status": grp.confirmation_status,
        "confirmed_by": grp.confirmed_by,
    }


@router.post("/alerts/scan")
def run_sla_and_recurrence_scan(
    payload: Optional[SlaScanIn] = None,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> dict[str, Any]:
    """Scan open grievances against demo SLA days and historical p75/p90 baselines."""
    ref_now = payload.reference_now if payload else None
    return scan_open_grievances_sla(db, reference_now=ref_now)


@router.patch("/alerts/{alert_id}/acknowledge")
def acknowledge_alert(
    alert_id: int,
    payload: AlertAckIn,
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> dict[str, Any]:
    alert = db.scalar(select(SlaAlert).where(SlaAlert.id == alert_id))
    if not alert:
        raise HTTPException(status_code=404, detail=f"Alert {alert_id} not found")
    alert.acknowledged = True
    log_audit_event(
        db,
        grievance_id=alert.grievance_id,
        actor=payload.actor,
        model_or_agent="human-officer-console",
        action="ACKNOWLEDGE_SLA_ALERT",
        affected_record=f"ALERT-{alert.id}",
        reasoning=f"Acknowledged {alert.alert_type} alert.",
    )
    db.commit()
    return {"alert_id": alert.id, "acknowledged": True}


@router.get("/analytics/bottlenecks")
def supervisor_bottlenecks(
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> dict[str, Any]:
    """Return department & category p75/p90 bottleneck insights for supervisors."""
    return get_supervisor_bottlenecks(db)


@router.get("/webhooks/deliveries")
def list_webhook_deliveries(
    grievance_ref: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _officer: Optional[User] = Depends(require_officer),
) -> list[dict[str, Any]]:
    """List mock work-order and pre-breach escalation webhook deliveries."""
    stmt = select(WebhookDelivery).order_by(desc(WebhookDelivery.received_at))
    if grievance_ref:
        stmt = stmt.where(WebhookDelivery.grievance_ref == grievance_ref)
    rows = list(db.scalars(stmt.limit(limit)).all())
    return [
        {
            "id": r.id,
            "webhook_id": r.webhook_id,
            "work_order_code": r.work_order_code,
            "grievance_ref": r.grievance_ref,
            "payload_json": r.payload_json,
            "status": r.status,
            "received_at": r.received_at,
        }
        for r in rows
    ]


@router.get("/traces/{ref_no}", response_model=PublicTraceOut)
def get_public_grievance_trace(
    ref_no: str,
    db: Session = Depends(get_db),
) -> PublicTraceOut:
    """
    Unauthenticated, PII-redacted public execution trace endpoint for jury / incognito review.
    Combines local multi-agent AuditLog + RAG + WorkOrder records with server-side Langfuse spans.
    """
    grievance = _get_grievance_or_404(db, ref_no)
    category = db.scalar(
        select(GrievanceCategoryMaster).where(
            GrievanceCategoryMaster.category_id == grievance.category_id
        )
    )
    dept = db.scalar(
        select(DepartmentDirectory).where(
            DepartmentDirectory.department_id == grievance.department_id
        )
    )
    audit_rows = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.grievance_id == grievance.id)
            .order_by(AuditLog.timestamp)
        ).all()
    )
    work_orders = list(
        db.scalars(
            select(WorkOrder)
            .where(WorkOrder.grievance_id == grievance.id)
            .order_by(WorkOrder.created_at)
        ).all()
    )

    retrieved_evidence: list[dict[str, Any]] = []
    if grievance.retrieved_evidence_json:
        try:
            parsed = json.loads(grievance.retrieved_evidence_json)
            if isinstance(parsed, dict):
                results = parsed.get("results") or []
                if isinstance(results, list):
                    retrieved_evidence = results
            elif isinstance(parsed, list):
                retrieved_evidence = parsed
        except Exception:
            retrieved_evidence = []

    live_trace = tracer.fetch_trace_observations(
        grievance.langfuse_trace_id,
        identity_hiding=grievance.is_identity_hiding,
    )

    if grievance.is_identity_hiding:
        safe_locality = "[REDACTED_IDENTITY_HIDING_POLICY]"
        safe_name = "[REDACTED_IDENTITY_HIDING_POLICY]"
        safe_description = (
            grievance.ai_summary
            or "[Redacted under identity-hiding policy; broad category and taluka metadata preserved.]"
        )
    else:
        safe_locality = grievance.broad_location_locality
        safe_name = grievance.citizen_name_masked
        safe_description = grievance.normalized_description

    return PublicTraceOut(
        reference_number=grievance.reference_number,
        language=grievance.language,
        category_id=grievance.category_id,
        category_name=f"{category.category} — {category.subcategory}" if category else None,
        department_id=grievance.department_id,
        department_name=dept.department_name if dept else None,
        assignee=grievance.assignee,
        broad_location_taluka=grievance.broad_location_taluka,
        broad_location_locality=safe_locality,
        citizen_name_masked=safe_name,
        urgency=grievance.urgency,
        affected_population_estimate=grievance.affected_population_estimate,
        priority_score=grievance.priority_score,
        priority_label=grievance.priority_label,
        status=grievance.status,
        is_sensitive=grievance.is_sensitive,
        is_identity_hiding=grievance.is_identity_hiding,
        ai_summary=grievance.ai_summary,
        normalized_description=safe_description,
        ai_sentiment=grievance.ai_sentiment,
        ai_confidence=grievance.ai_confidence,
        policy_rule_applied=grievance.policy_rule_applied,
        retrieved_evidence=retrieved_evidence,
        sla_days=grievance.sla_days,
        submission_date=grievance.submission_date,
        due_date=grievance.due_date,
        resolved_at=grievance.resolved_at,
        resolution_actor=grievance.resolution_actor,
        langfuse_trace_id=grievance.langfuse_trace_id,
        langfuse_trace_url=grievance.langfuse_trace_url,
        langfuse_public=live_trace["langfuse_public"],
        langfuse_spans=[
            PublicTraceSpanOut(**span) for span in live_trace["spans"]
        ],
        audit_logs=[
            PublicTraceAuditOut(
                actor=row.actor,
                model_or_agent=row.model_or_agent,
                confidence=row.confidence,
                action=row.action,
                policy_rule=row.policy_rule,
                reasoning=row.reasoning,
                timestamp=row.timestamp,
            )
            for row in audit_rows
        ],
        work_orders=[
            PublicTraceWorkOrderOut(
                work_order_code=wo.work_order_code,
                department_id=wo.department_id,
                assignee=wo.assignee,
                webhook_status=wo.webhook_status,
                created_at=wo.created_at,
            )
            for wo in work_orders
        ],
    )
