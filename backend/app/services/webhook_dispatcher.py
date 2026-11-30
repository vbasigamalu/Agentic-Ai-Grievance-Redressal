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
) -> bool:
    """
    POST an outbound notification payload to EXTERNAL_WEBHOOK_URL when configured.

    Never sends unredacted PII if `is_identity_hiding` is True, and never raises
    if the external target is offline or times out.
    """
    url = (settings.external_webhook_url or "").strip()
    if not url:
        return False

    safe_to = "[REDACTED_IDENTITY_HIDING_POLICY]" if is_identity_hiding else to
    payload: dict[str, Any] = {
        "event_type": event_type,
        "reference_number": reference_number,
        "to": safe_to,
        "subject": subject,
        "body": body,
        "is_identity_hiding": is_identity_hiding,
        "is_simulated": is_simulated or is_identity_hiding,
    }
    if extra:
        payload["extra"] = extra

    try:
        resp = httpx.post(url, json=payload, timeout=5.0)
        return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning("Outbound webhook dispatch to %s failed: %s", url, exc)
        return False


def notify_citizen_status_update(
    db: "Session",
    grievance: "Grievance",
    *,
    subject: str,
    body: str,
    event_type: str = "STATUS_UPDATE",
    extra: Optional[dict[str, Any]] = None,
) -> None:
    """Log notification in `notifications_log` and dispatch outbound email/webhook when applicable."""
    from app.db.models import NotificationLog

    redact = bool(grievance.is_identity_hiding)
    recipient_masked = (
        "[PROTECTED_CHANNEL]"
        if redact
        else (grievance.citizen_contact_masked or "demo-citizen@example.invalid")
    )
    delivery_target = None if redact else (grievance.citizen_contact_delivery or None)
    simulated = not bool(delivery_target)

    db.add(
        NotificationLog(
            grievance_id=grievance.id,
            channel="EMAIL_SIM",
            recipient_masked=recipient_masked,
            subject=subject,
            message_body=body,
            is_simulated=simulated,
        )
    )

    dispatch_external_webhook(
        to=delivery_target or recipient_masked,
        subject=subject,
        body=body,
        reference_number=grievance.reference_number,
        is_identity_hiding=redact,
        is_simulated=simulated,
        event_type=event_type,
        extra=extra,
    )
