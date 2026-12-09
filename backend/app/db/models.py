"""SQLAlchemy ORM models matching the grievance dataset pack and live backend."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DepartmentDirectory(Base):
    """Sample department routing entries from department_directory.csv."""

    __tablename__ = "department_directory"

    department_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    department_name: Mapped[str] = mapped_column(String(128), nullable=False)
    service_scope: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_type: Mapped[str] = mapped_column(String(64), nullable=False)
    jurisdiction_mapping: Mapped[str] = mapped_column(Text, nullable=False)
    contact_email_demo: Mapped[str] = mapped_column(String(128), nullable=False)
    contact_channel: Mapped[str] = mapped_column(String(64), nullable=False)
    mock_webhook_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    is_real_contact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")

    categories: Mapped[list["GrievanceCategoryMaster"]] = relationship(
        back_populates="department"
    )
    historical_grievances: Mapped[list["MockGrievanceHistory"]] = relationship(
        back_populates="department"
    )


class GrievanceCategoryMaster(Base):
    """Category policy source of truth from grievance_category_master.csv."""

    __tablename__ = "grievance_category_master"

    category_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(128), nullable=False)
    responsible_department_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("department_directory.department_id"),
        nullable=False,
        index=True,
    )
    responsible_department: Mapped[str] = mapped_column(String(128), nullable=False)
    default_assignee: Mapped[str] = mapped_column(String(128), nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_priority: Mapped[str] = mapped_column(String(16), nullable=False)
    auto_resolution_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    policy_note: Mapped[str] = mapped_column(Text, nullable=False, default="")

    department: Mapped["DepartmentDirectory"] = relationship(back_populates="categories")
    historical_grievances: Mapped[list["MockGrievanceHistory"]] = relationship(
        back_populates="category_ref"
    )


class MockGrievanceHistory(Base):
    """Synthetic historical grievances from mock_grievance_history.csv."""

    __tablename__ = "mock_grievance_history"

    grievance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    complaint_text: Mapped[str] = mapped_column(Text, nullable=False)
    category_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("grievance_category_master.category_id"),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(128), nullable=False)
    department_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("department_directory.department_id"),
        nullable=False,
        index=True,
    )
    broad_location_taluka: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    broad_location_locality: Mapped[str] = mapped_column(String(128), nullable=False)
    submission_date: Mapped[date] = mapped_column(Date, nullable=False)
    resolution_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    resolution_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    citizen_feedback: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolution_actor: Mapped[str] = mapped_column(String(32), nullable=False)
    ai_auto_closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="SYNTHETIC_DEMO")

    category_ref: Mapped["GrievanceCategoryMaster"] = relationship(
        back_populates="historical_grievances"
    )
    department: Mapped["DepartmentDirectory"] = relationship(
        back_populates="historical_grievances"
    )


class User(Base):
    """Registered citizen and officer accounts (email + bcrypt password)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str] = mapped_column(String(256), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="citizen", index=True)
    department_id: Mapped[Optional[str]] = mapped_column(
        String(16),
        ForeignKey("department_directory.department_id"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Grievance(Base):
    """Live citizen grievances processed by the agentic redressal system."""

    __tablename__ = "grievances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reference_number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    raw_input: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_description: Mapped[str] = mapped_column(Text, nullable=False)

    category_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("grievance_category_master.category_id"),
        nullable=False,
        index=True,
    )
    department_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("department_directory.department_id"),
        nullable=False,
        index=True,
    )
    assignee: Mapped[str] = mapped_column(String(128), nullable=False)

    broad_location_taluka: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    broad_location_locality: Mapped[str] = mapped_column(String(128), nullable=False)
    citizen_name_masked: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    citizen_contact_masked: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Internal-only notification target (never exposed in API schemas; always None for identity_hiding)
    citizen_contact_delivery: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    citizen_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )

    urgency: Mapped[str] = mapped_column(String(16), nullable=False, default="MEDIUM")
    affected_population_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    priority_score: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)
    priority_label: Mapped[str] = mapped_column(String(16), nullable=False, default="MEDIUM")

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="Submitted", index=True)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    ai_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_sentiment: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    ai_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    policy_rule_applied: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    retrieved_evidence_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    submission_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolution_actor: Mapped[str] = mapped_column(String(64), nullable=False, default="NOT_RESOLVED")

    dispute_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dispute_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attachment_filename: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    ai_image_assessment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image_gps_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    image_gps_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    image_phash: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    image_authenticity_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    image_fraud_risk: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    image_authenticity_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    langfuse_trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    langfuse_trace_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    category_ref: Mapped["GrievanceCategoryMaster"] = relationship()
    department: Mapped["DepartmentDirectory"] = relationship()
    work_orders: Mapped[list["WorkOrder"]] = relationship(back_populates="grievance")
    alerts: Mapped[list["SlaAlert"]] = relationship(back_populates="grievance")
    notifications: Mapped[list["NotificationLog"]] = relationship(back_populates="grievance")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="grievance")


class DuplicateGroup(Base):
    """Incident-level cluster linking semantically/geographically similar grievances."""

    __tablename__ = "duplicate_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    category_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("grievance_category_master.category_id"), nullable=False
    )
    broad_location_taluka: Mapped[str] = mapped_column(String(64), nullable=False)
    broad_location_locality: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    confirmation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="Suggested"
    )
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    members: Mapped[list["DuplicateGroupMember"]] = relationship(back_populates="group")


class DuplicateGroupMember(Base):
    """Per-grievance membership inside an incident cluster (preserves each grievance ID)."""

    __tablename__ = "duplicate_group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("duplicate_groups.id"), nullable=False, index=True
    )
    grievance_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("grievances.id"), nullable=False, index=True
    )
    similarity_score: Mapped[float] = mapped_column(Float, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    group: Mapped["DuplicateGroup"] = relationship(back_populates="members")


class WorkOrder(Base):
    """Mock department assignment / work-order action."""

    __tablename__ = "work_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_order_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    grievance_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("grievances.id"), nullable=False, index=True
    )
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False
    )
    assignee: Mapped[str] = mapped_column(String(128), nullable=False)
    mock_webhook_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    webhook_status: Mapped[str] = mapped_column(String(32), nullable=False, default="SENT")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    grievance: Mapped["Grievance"] = relationship(back_populates="work_orders")


class WebhookDelivery(Base):
    """Local mock webhook receiver log standing in for n8n/Zapier."""

    __tablename__ = "webhook_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    webhook_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    work_order_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    grievance_ref: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RECEIVED_MOCK")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class SlaAlert(Base):
    """Predictive SLA breach and chronic recurrence alerts."""

    __tablename__ = "sla_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    grievance_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("grievances.id"), nullable=False, index=True
    )
    alert_type: Mapped[str] = mapped_column(String(32), nullable=False)
    elapsed_days: Mapped[float] = mapped_column(Float, nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    threshold_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    grievance: Mapped["Grievance"] = relationship(back_populates="alerts")


class NotificationLog(Base):
    """Simulated Email / WhatsApp notifications stored for inspection."""

    __tablename__ = "notifications_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    grievance_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("grievances.id"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient_masked: Mapped[str] = mapped_column(String(128), nullable=False)
    subject: Mapped[str] = mapped_column(String(256), nullable=False)
    message_body: Mapped[str] = mapped_column(Text, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    grievance: Mapped["Grievance"] = relationship(back_populates="notifications")


class AuditLog(Base):
    """Mandatory audit trail separating AI_SYSTEM actions from human officer/citizen actions."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    grievance_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("grievances.id"), nullable=True, index=True
    )
    actor: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model_or_agent: Mapped[str] = mapped_column(String(128), nullable=False)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_rule: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    affected_record: Mapped[str] = mapped_column(String(128), nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)

    grievance: Mapped[Optional["Grievance"]] = relationship(back_populates="audit_logs")
