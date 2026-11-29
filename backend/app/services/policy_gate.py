"""Deterministic Policy Gatekeeper grounded strictly in Grievance Category Master."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import settings
from app.db.models import GrievanceCategoryMaster


@dataclass(frozen=True)
class PolicyDecision:
    """Immutable deterministic policy outcome returned to decision/action nodes."""

    decision: str  # "AUTO_RESOLVE" | "HUMAN_REVIEW"
    initial_status: str  # "Auto-Resolved" | "Pending Human Review"
    auto_resolve_allowed: bool
    redact_identity: bool
    policy_rule_applied: str
    reason: str
    responsible_department_id: str
    default_assignee: str
    sla_days: int
    default_priority: str
    is_sensitive: bool
    is_identity_hiding: bool


def evaluate_policy_gate(
    category: GrievanceCategoryMaster,
    *,
    confidence: float,
    confidence_threshold: float | None = None,
) -> PolicyDecision:
    """
    Deterministic policy evaluation (never an LLM prompt).
    Hard rules:
    1. Sensitive or auto_resolution_allowed=False cases MUST NEVER auto-close.
    2. Identity-hiding flags enforce redaction and human review.
    3. Confidence below configured threshold routes to human review.
    4. Never auto-reject or determine legal liability.
    """
    threshold = (
        settings.policy_confidence_threshold
        if confidence_threshold is None
        else float(confidence_threshold)
    )
    conf = max(0.0, min(1.0, float(confidence)))

    if category.sensitive or not category.auto_resolution_allowed:
        return PolicyDecision(
            decision="HUMAN_REVIEW",
            initial_status="Pending Human Review",
            auto_resolve_allowed=False,
            redact_identity=bool(category.identity_hiding),
            policy_rule_applied=(
                f"RULE_SENSITIVE_HOLD:{category.category_id}:"
                f"sensitive={category.sensitive},auto_resolution_allowed={category.auto_resolution_allowed}"
            ),
            reason=(
                f"Category {category.category_id} ({category.category} / {category.subcategory}) "
                f"is flagged sensitive={category.sensitive}, identity_hiding={category.identity_hiding}, "
                f"auto_resolution_allowed={category.auto_resolution_allowed}. Mandatory human review; never auto-closed."
            ),
            responsible_department_id=category.responsible_department_id,
            default_assignee=category.default_assignee,
            sla_days=int(category.sla_days),
            default_priority=category.default_priority,
            is_sensitive=bool(category.sensitive),
            is_identity_hiding=bool(category.identity_hiding),
        )

    if category.identity_hiding:
        return PolicyDecision(
            decision="HUMAN_REVIEW",
            initial_status="Pending Human Review",
            auto_resolve_allowed=False,
            redact_identity=True,
            policy_rule_applied=f"RULE_IDENTITY_HIDING_HOLD:{category.category_id}:identity_hiding=True",
            reason=(
                f"Category {category.category_id} requires identity_hiding=True. "
                "Routed to protected human review with complainant identity masked."
            ),
            responsible_department_id=category.responsible_department_id,
            default_assignee=category.default_assignee,
            sla_days=int(category.sla_days),
            default_priority=category.default_priority,
            is_sensitive=bool(category.sensitive),
            is_identity_hiding=True,
        )

    if conf < threshold:
        return PolicyDecision(
            decision="HUMAN_REVIEW",
            initial_status="Pending Human Review",
            auto_resolve_allowed=False,
            redact_identity=False,
            policy_rule_applied=(
                f"RULE_LOW_CONFIDENCE_HOLD:{category.category_id}:"
                f"confidence={conf:.2f}<threshold={threshold:.2f}"
            ),
            reason=(
                f"Classification confidence {conf:.2f} is below configured threshold {threshold:.2f}. "
                "Retained for human officer verification."
            ),
            responsible_department_id=category.responsible_department_id,
            default_assignee=category.default_assignee,
            sla_days=int(category.sla_days),
            default_priority=category.default_priority,
            is_sensitive=False,
            is_identity_hiding=False,
        )

    return PolicyDecision(
        decision="AUTO_RESOLVE",
        initial_status="Auto-Resolved",
        auto_resolve_allowed=True,
        redact_identity=False,
        policy_rule_applied=(
            f"RULE_ALLOW_AUTO_WORKFLOW:{category.category_id}:"
            f"sensitive=False,auto_resolution_allowed=True,confidence={conf:.2f}>={threshold:.2f}"
        ),
        reason=(
            f"Category {category.category_id} ({category.subcategory}) is non-sensitive, "
            f"auto_resolution_allowed=True, and confidence {conf:.2f} >= {threshold:.2f}. "
            "Allowed automated workflow executed with citizen confirmation/dispute option."
        ),
        responsible_department_id=category.responsible_department_id,
        default_assignee=category.default_assignee,
        sla_days=int(category.sla_days),
        default_priority=category.default_priority,
        is_sensitive=False,
        is_identity_hiding=False,
    )
