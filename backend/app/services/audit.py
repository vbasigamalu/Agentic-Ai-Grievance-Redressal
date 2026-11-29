"""Mandatory audit logger separating AI_SYSTEM actions from human actions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import AuditLog

AI_ACTOR = "AI_SYSTEM"


def log_audit_event(
    db: Session,
    *,
    actor: str,
    model_or_agent: str,
    action: str,
    affected_record: str,
    reasoning: str,
    confidence: Optional[float] = None,
    policy_rule: Optional[str] = None,
    grievance_id: Optional[int] = None,
) -> AuditLog:
    """Persist an immutable audit log entry for AI or human governance review."""
    entry = AuditLog(
        grievance_id=grievance_id,
        actor=actor,
        model_or_agent=model_or_agent,
        confidence=confidence,
        action=action,
        policy_rule=policy_rule,
        affected_record=affected_record,
        reasoning=reasoning,
        timestamp=datetime.now(timezone.utc),
    )
    db.add(entry)
    db.flush()
    return entry
