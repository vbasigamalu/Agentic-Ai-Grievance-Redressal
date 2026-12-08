"""Outbound webhook dispatcher for real-world notifications (e.g., Next.js /api/notify, n8n, Zapier)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Optional

import httpx

from app.config import settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from app.db.models import Grievance

logger = logging.getLogger(__name__)


_REDACTED_PLACEHOLDERS = {
    "",
    "[REDACTED_IDENTITY_HIDING_POLICY]",
    "[PROTECTED_CHANNEL]",
    "[REDACTED]",
    "anonymous",
}

_EVENT_OPENINGS = {
    "GRIEVANCE_CREATED": (
        "Thank you for contacting the Civic Grievance Redressal Portal. "
        "Your complaint has been officially registered and routed to the appropriate team for review."
    ),
    "GRIEVANCE_ASSIGNED": (
        "We are writing to inform you that your grievance has been assigned to the concerned "
        "department and officer for necessary action."
    ),
    "STATUS_UPDATED": (
        "We are writing to share an official status update regarding your submitted grievance."
    ),
    "GRIEVANCE_DISPUTED": (
        "Thank you for sharing your feedback. Your grievance has been reopened and escalated "
        "for priority review by a human officer."
    ),
    "GRIEVANCE_CLOSED": (
        "Thank you for confirming the resolution of your grievance. "
        "We are pleased to let you know that your ticket has now been marked as closed."
    ),
}


def format_citizen_email(
    *,
    reference_number: str,
    event_type: str,
    status: str,
    department_name: Optional[str] = None,
    category_label: Optional[str] = None,
    sla_days: Optional[int] = None,
    work_order_code: Optional[str] = None,
    citizen_name: Optional[str] = None,
    previous_status: Optional[str] = None,
    assignee: Optional[str] = None,
    note: Optional[str] = None,
    resolution_text: Optional[str] = None,
    is_identity_hiding: bool = False,
) -> str:
    """Build a polite, well-structured official notification email for the citizen."""
    clean_name = (citizen_name or "").strip()
    if is_identity_hiding or clean_name.lower() in {p.lower() for p in _REDACTED_PLACEHOLDERS}:
        salutation = "Dear Citizen,"
    else:
        salutation = f"Dear {clean_name},"

    opening = _EVENT_OPENINGS.get(
        event_type,
        "We are writing to share an official update regarding your submitted grievance.",
    )

    status_line = (
        f"{previous_status} -> {status}"
        if previous_status and previous_status != status
        else status
    )

    detail_rows: list[tuple[str, str]] = [
        ("Reference Number", reference_number),
        ("Current Status", status_line),
    ]
    if category_label:
        detail_rows.append(("Category", category_label))
    if department_name:
        detail_rows.append(("Assigned Department", department_name))
    if work_order_code:
        detail_rows.append(("Work Order", work_order_code))
    if assignee:
        detail_rows.append(("Assigned Officer / Team", assignee))
    if sla_days is not None:
        detail_rows.append(("Expected Resolution SLA", f"{sla_days} day(s)"))
    if note and note.strip():
        detail_rows.append(("Update Details", note.strip()))
    if resolution_text and resolution_text.strip():
        detail_rows.append(("Resolution Notes", resolution_text.strip()))

    details_block = "\n".join(f"{label}: {value}" for label, value in detail_rows)

    if event_type == "GRIEVANCE_CLOSED":
        closing_note = (
            "We appreciate your patience and cooperation in helping us serve your community better. "
            "Should you need any further assistance, please feel free to reach out on the Citizen Grievance Portal."
        )
    else:
        closing_note = (
            "You can track real-time progress or provide feedback anytime on the Citizen Grievance Portal "
            "using your Reference Number."
        )

    return (
        f"{salutation}\n\n"
        f"{opening}\n\n"
        f"{details_block}\n\n"
        f"{closing_note}\n\n"
        "Warm regards,\n"
        "Civic Grievance Redressal Desk"
    )


def dispatch_external_webhook(
    *,
    to: str,
    subject: str,
    body: str,
    reference_number: str,
    is_identity_hiding: bool = False,
    is_simulated: bool = False,
    event_type: str = "STATUS_UPDATE",
    extra: Optional[dict[str, Any]] = None,
    citizen_self_receipt: bool = False,
) -> bool:
    """
    POST an outbound notification payload to EXTERNAL_WEBHOOK_URL when configured.

    Never sends unredacted PII to external webhooks if `is_identity_hiding` is True,
    unless `citizen_self_receipt` is explicitly enabled to email the citizen privately
    (with citizen name and locality still redacted from the message and metadata).
    """
    url = (settings.external_webhook_url or "").strip()
    if not url:
        return False

    clean_to = (to or "").strip()
    can_private_receipt = (
        citizen_self_receipt
        and "@" in clean_to
        and not clean_to.lower().endswith(".invalid")
        and clean_to not in _REDACTED_PLACEHOLDERS
    )
    redact_recipient = is_identity_hiding and not can_private_receipt
    safe_to = "[REDACTED_IDENTITY_HIDING_POLICY]" if redact_recipient else clean_to
    payload: dict[str, Any] = {
        "event_type": event_type,
        "reference_number": reference_number,
        "to": safe_to,
        "subject": subject,
        "body": body,
        "is_identity_hiding": is_identity_hiding,
        "is_simulated": is_simulated or redact_recipient,
        "citizen_self_receipt": can_private_receipt,
    }
    if extra:
        payload["extra"] = extra

    try:
        resp = httpx.post(url, json=payload, timeout=20.0)
        if not (200 <= resp.status_code < 300):
            logger.warning(
                "Outbound webhook %s returned HTTP %s: %s",
                url,
                resp.status_code,
                resp.text[:250],
            )
            return False
        return True
    except httpx.ConnectError as exc:
        # Windows Next.js dev server may listen only on 127.0.0.1 while localhost resolves ::1 first
        if "://localhost:" in url:
            fallback_url = url.replace("://localhost:", "://127.0.0.1:", 1)
            try:
                resp = httpx.post(fallback_url, json=payload, timeout=20.0)
                if 200 <= resp.status_code < 300:
                    return True
                logger.warning(
                    "Outbound webhook %s returned HTTP %s: %s",
                    fallback_url,
                    resp.status_code,
                    resp.text[:250],
                )
                return False
            except Exception as inner_exc:
                logger.warning("Outbound webhook dispatch to %s failed: %s", fallback_url, inner_exc)
                return False
        logger.warning("Outbound webhook dispatch to %s failed: %s", url, exc)
        return False
    except Exception as exc:
        logger.warning("Outbound webhook dispatch to %s failed: %s", url, exc)
        return False


def notify_citizen_status_update(
    db: "Session",
    grievance: "Grievance",
    *,
    subject: str,
    body: Optional[str] = None,
    event_type: str = "STATUS_UPDATE",
    extra: Optional[dict[str, Any]] = None,
    department_name: Optional[str] = None,
    category_label: Optional[str] = None,
    previous_status: Optional[str] = None,
    assignee: Optional[str] = None,
    note: Optional[str] = None,
    resolution_text: Optional[str] = None,
    work_order_code: Optional[str] = None,
) -> None:
    """Log notification in `notifications_log` and dispatch outbound email/webhook when applicable."""
    from sqlalchemy import select
    from app.db.models import DepartmentDirectory, GrievanceCategoryMaster, NotificationLog, User

    redact = bool(grievance.is_identity_hiding)
    recipient_masked = (
        "[PROTECTED_CHANNEL]"
        if redact
        else (grievance.citizen_contact_masked or "demo-citizen@example.invalid")
    )
    delivery_target = (grievance.citizen_contact_delivery or "").strip() or None
    if not delivery_target and grievance.citizen_user_id:
        owner = db.scalar(select(User).where(User.id == grievance.citizen_user_id))
        if owner and owner.email:
            delivery_target = owner.email.strip()
    has_real_email = bool(
        delivery_target
        and "@" in delivery_target
        and not delivery_target.lower().endswith(".invalid")
    )
    simulated = not has_real_email

    dept_name = department_name
    if not dept_name and grievance.department_id:
        dept = db.scalar(
            select(DepartmentDirectory).where(
                DepartmentDirectory.department_id == grievance.department_id
            )
        )
        dept_name = dept.department_name if dept else grievance.department_id

    cat_label = category_label
    if not cat_label and grievance.category_id:
        cat = db.scalar(
            select(GrievanceCategoryMaster).where(
                GrievanceCategoryMaster.category_id == grievance.category_id
            )
        )
        cat_label = f"{cat.category} - {cat.subcategory}" if cat else grievance.category_id

    formatted_body = body or format_citizen_email(
        reference_number=grievance.reference_number,
        event_type=event_type,
        status=grievance.status,
        department_name=dept_name,
        category_label=cat_label,
        sla_days=grievance.sla_days,
        work_order_code=work_order_code,
        citizen_name=None if redact else grievance.citizen_name_masked,
        previous_status=previous_status,
        assignee=assignee or grievance.assignee,
        note=note,
        resolution_text=resolution_text if resolution_text is not None else grievance.resolution_text,
        is_identity_hiding=redact,
    )

    merged_extra: dict[str, Any] = {
        "department_name": dept_name,
        "category": cat_label,
        "status": grievance.status,
        "sla_days": grievance.sla_days,
        **(extra or {}),
    }

    email_sent = dispatch_external_webhook(
        to=delivery_target or recipient_masked,
        subject=subject,
        body=formatted_body,
        reference_number=grievance.reference_number,
        is_identity_hiding=redact,
        is_simulated=simulated,
        event_type=event_type,
        extra=merged_extra,
        citizen_self_receipt=has_real_email,
    )

    db.add(
        NotificationLog(
            grievance_id=grievance.id,
            channel="EMAIL_SIM",
            recipient_masked=recipient_masked,
            subject=subject,
            message_body=formatted_body,
            is_simulated=not (has_real_email and email_sent),
        )
    )
