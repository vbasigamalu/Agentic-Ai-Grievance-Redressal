"""Predictive SLA breach escalation & supervisor bottleneck analytics from historical durations."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
from typing import Any, Optional

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    DepartmentDirectory,
    Grievance,
    GrievanceCategoryMaster,
    MockGrievanceHistory,
    NotificationLog,
    SlaAlert,
    WebhookDelivery,
)
from app.services.audit import AI_ACTOR, log_audit_event
from app.services.webhook_dispatcher import dispatch_external_webhook

OPEN_STATUSES = {"Submitted", "Pending Human Review", "In Progress", "Disputed"}


def compute_historical_sla_baselines(db: Session) -> dict[str, dict[str, Any]]:
    """
    Compute p50, p75, p90 historical resolution durations (in days) per category_id
    against configured demo SLA days from Grievance Category Master.
    """
    cats = {
        c.category_id: c
        for c in db.scalars(select(GrievanceCategoryMaster)).all()
    }
    hist_rows = list(
        db.scalars(
            select(MockGrievanceHistory).where(
                MockGrievanceHistory.resolution_date.is_not(None)
            )
        ).all()
    )

    durations_by_cat: dict[str, list[float]] = defaultdict(list)
    for row in hist_rows:
        if row.resolution_date and row.submission_date:
            delta = (row.resolution_date - row.submission_date).days
            durations_by_cat[row.category_id].append(float(max(0, delta)))

    baselines: dict[str, dict[str, Any]] = {}
    for cid, cat in cats.items():
        vals = durations_by_cat.get(cid, [])
        if vals:
            arr = np.array(vals, dtype=float)
            p50 = float(np.percentile(arr, 50))
            p75 = float(np.percentile(arr, 75))
            p90 = float(np.percentile(arr, 90))
            avg = float(np.mean(arr))
            breach_rate = float(np.mean(arr > float(cat.sla_days)))
        else:
            p50 = p75 = p90 = avg = float(cat.sla_days)
            breach_rate = 0.0

        baselines[cid] = {
            "category_id": cid,
            "category": cat.category,
            "subcategory": cat.subcategory,
            "department_id": cat.responsible_department_id,
            "configured_sla_days_demo": int(cat.sla_days),
            "sample_count": len(vals),
            "avg_days": round(avg, 2),
            "p50_days": round(p50, 2),
            "p75_days": round(p75, 2),
            "p90_days": round(p90, 2),
            "historical_breach_rate": round(breach_rate, 3),
        }
    return baselines


def _create_alert_if_new(
    db: Session,
    *,
    grievance: Grievance,
    alert_type: str,
    elapsed_days: float,
    threshold_days: float,
    explanation: str,
) -> Optional[SlaAlert]:
    existing = db.scalar(
        select(SlaAlert).where(
            SlaAlert.grievance_id == grievance.id,
            SlaAlert.alert_type == alert_type,
        )
    )
    if existing:
        return None

    alert = SlaAlert(
        grievance_id=grievance.id,
        alert_type=alert_type,
        elapsed_days=round(elapsed_days, 2),
        sla_days=int(grievance.sla_days),
        threshold_days=round(threshold_days, 2),
        explanation=explanation,
        acknowledged=False,
    )
    db.add(alert)
    db.flush()

    dept = db.scalar(
        select(DepartmentDirectory).where(
            DepartmentDirectory.department_id == grievance.department_id
        )
    )
    escalation_webhook_id = (
        f"{dept.mock_webhook_id}-ESCALATION"
        if dept
        else f"MOCK-WEBHOOK-{grievance.department_id}-ESCALATION"
    )
    esc_code = f"ESC-{alert.id:05d}"
    esc_payload = {
        "escalation_code": esc_code,
        "alert_id": alert.id,
        "alert_type": alert_type,
        "reference_number": grievance.reference_number,
        "department_id": grievance.department_id,
        "department_name": dept.department_name if dept else grievance.department_id,
        "assignee": grievance.assignee,
        "taluka": grievance.broad_location_taluka,
        "locality": "[REDACTED]" if grievance.is_identity_hiding else grievance.broad_location_locality,
        "elapsed_days": alert.elapsed_days,
        "sla_days": alert.sla_days,
        "priority": grievance.priority_label,
        "is_sensitive": grievance.is_sensitive,
        "is_identity_hiding": grievance.is_identity_hiding,
        "explanation": explanation,
    }
    db.add(
        WebhookDelivery(
            webhook_id=escalation_webhook_id,
            work_order_code=esc_code,
            grievance_ref=grievance.reference_number,
            payload_json=json.dumps(esc_payload),
            status="RECEIVED_MOCK_ESCALATION",
        )
    )
    supervisor_email = dept.contact_email_demo if dept else "demo-supervisor@example.invalid"
    db.add_all(
        [
            NotificationLog(
                grievance_id=grievance.id,
                channel="EMAIL_SIM",
                recipient_masked=supervisor_email,
                subject=f"[ESCALATION:{alert_type}] {grievance.reference_number} ({esc_code})",
                message_body=f"Simulated Supervisor Escalation Email: {explanation}",
                is_simulated=True,
            ),
            NotificationLog(
                grievance_id=grievance.id,
                channel="WHATSAPP_SIM",
                recipient_masked=f"SUPERVISOR:{grievance.department_id}",
                subject=f"Escalation {esc_code}",
                message_body=f"Simulated Supervisor WhatsApp [{alert_type}]: {grievance.reference_number} -> {explanation}",
                is_simulated=True,
            ),
        ]
    )

    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=AI_ACTOR,
        model_or_agent="sla-predictor-v1",
        action=f"RAISE_ALERT_{alert_type}",
        policy_rule=f"DEMO_SLA_{grievance.sla_days}D_PREDICTIVE_ESCALATION",
        affected_record=f"{grievance.reference_number}/{esc_code}",
        reasoning=f"{explanation} Dispatched mock escalation webhook {escalation_webhook_id} and simulated supervisor alerts.",
    )
    if dept and dept.is_real_contact:
        dispatch_external_webhook(
            to=supervisor_email,
            subject=f"[ESCALATION:{alert_type}] {grievance.reference_number} ({esc_code})",
            body=f"Supervisor Escalation Alert: {explanation}",
            reference_number=grievance.reference_number,
            is_identity_hiding=bool(grievance.is_identity_hiding),
            is_simulated=False,
            event_type=f"SLA_ESCALATION_{alert_type}",
            extra=esc_payload,
        )
    return alert


def evaluate_grievance_sla_and_recurrence(
    db: Session,
    grievance: Grievance,
    *,
    baselines: Optional[dict[str, dict[str, Any]]] = None,
    reference_now: Optional[datetime] = None,
) -> list[SlaAlert]:
    """
    Evaluate a single open grievance for:
    - BREACHED: elapsed >= sla_days
    - P90_RISK / APPROACHING_BREACH: pre-breach warning based on elapsed vs sla_days & historical p75/p90
    - CHRONIC_RECURRENCE: repeated historical/open cases in same category + taluka
    """
    if grievance.status not in OPEN_STATUSES:
        return []

    now = reference_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    sub_dt = grievance.submission_date
    if sub_dt.tzinfo is None:
        sub_dt = sub_dt.replace(tzinfo=timezone.utc)

    elapsed_days = max(0.0, (now - sub_dt).total_seconds() / 86400.0)
    sla_days = float(grievance.sla_days)

    if baselines is None:
        baselines = compute_historical_sla_baselines(db)
    base = baselines.get(grievance.category_id, {})
    p75 = float(base.get("p75_days", sla_days))
    p90 = float(base.get("p90_days", sla_days))
    breach_rate = float(base.get("historical_breach_rate", 0.0))

    created: list[SlaAlert] = []

    if elapsed_days >= sla_days:
        alert = _create_alert_if_new(
            db,
            grievance=grievance,
            alert_type="BREACHED",
            elapsed_days=elapsed_days,
            threshold_days=sla_days,
            explanation=(
                f"[AI-Generated Predictive Alert] Grievance {grievance.reference_number} has elapsed "
                f"{elapsed_days:.2f}d >= demo SLA {sla_days:.0f}d (historical p75={p75:.1f}d, p90={p90:.1f}d)."
            ),
        )
        if alert:
            created.append(alert)
    else:
        # Pre-breach escalation triggers BEFORE deadline passes
        # Trigger earlier when historical p75/p90 already exceed configured demo SLA
        pre_breach_trigger = sla_days * (0.50 if p75 > sla_days else 0.70)
        if elapsed_days >= pre_breach_trigger:
            alert_type = "P90_RISK" if p90 > sla_days else "APPROACHING_BREACH"
            remaining = max(0.0, sla_days - elapsed_days)
            alert = _create_alert_if_new(
                db,
                grievance=grievance,
                alert_type=alert_type,
                elapsed_days=elapsed_days,
                threshold_days=pre_breach_trigger,
                explanation=(
                    f"[AI-Generated Pre-Breach Alert] {grievance.reference_number} is {elapsed_days:.2f}d old "
                    f"({remaining:.2f}d left before {sla_days:.0f}d demo SLA). Historical {grievance.category_id} "
                    f"resolution p75={p75:.1f}d, p90={p90:.1f}d ({breach_rate*100:.0f}% historical breach rate)."
                ),
            )
            if alert:
                created.append(alert)

    # Chronic recurrence check: combine historical cases + live grievances in same category & taluka
    hist_same_area = db.query(MockGrievanceHistory).filter(
        MockGrievanceHistory.category_id == grievance.category_id,
        MockGrievanceHistory.broad_location_taluka == grievance.broad_location_taluka,
    ).count()
    hist_unresolved = db.query(MockGrievanceHistory).filter(
        MockGrievanceHistory.category_id == grievance.category_id,
        MockGrievanceHistory.broad_location_taluka == grievance.broad_location_taluka,
        MockGrievanceHistory.resolution_actor == "NOT_RESOLVED",
    ).count()
    live_same_area = db.query(Grievance).filter(
        Grievance.category_id == grievance.category_id,
        Grievance.broad_location_taluka == grievance.broad_location_taluka,
    ).count()
    live_open_or_disputed = db.query(Grievance).filter(
        Grievance.category_id == grievance.category_id,
        Grievance.broad_location_taluka == grievance.broad_location_taluka,
        Grievance.status.in_(OPEN_STATUSES),
    ).count()

    cat_label = f"{base.get('category', '')} {base.get('subcategory', '')}".lower()
    is_recurring_category = any(
        kw in cat_label for kw in ("repeated", "recurring", "unresolved")
    )
    total_same_area = hist_same_area + live_same_area

    if (
        is_recurring_category
        or hist_unresolved >= 2
        or live_open_or_disputed >= 3
        or total_same_area >= 4
    ):
        alert = _create_alert_if_new(
            db,
            grievance=grievance,
            alert_type="CHRONIC_RECURRENCE",
            elapsed_days=elapsed_days,
            threshold_days=float(total_same_area),
            explanation=(
                f"[AI-Generated Recurrence Insight] Chronic pattern detected for {grievance.category_id} "
                f"in {grievance.broad_location_taluka}: {hist_same_area} historical ({hist_unresolved} unresolved) "
                f"+ {live_same_area} live ({live_open_or_disputed} open/disputed) cases. "
                "Recommend supervisor root-cause review."
            ),
        )
        if alert:
            created.append(alert)

    return created


def scan_open_grievances_sla(
    db: Session,
    *,
    reference_now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Scan all open live grievances and raise pre-breach / recurrence alerts."""
    baselines = compute_historical_sla_baselines(db)
    open_rows = list(
        db.scalars(
            select(Grievance).where(Grievance.status.in_(OPEN_STATUSES))
        ).all()
    )
    new_alerts: list[SlaAlert] = []
    for row in open_rows:
        new_alerts.extend(
            evaluate_grievance_sla_and_recurrence(
                db,
                row,
                baselines=baselines,
                reference_now=reference_now,
            )
        )
    db.commit()
    return {
        "scanned_open_count": len(open_rows),
        "new_alerts_created": len(new_alerts),
        "alert_ids": [a.id for a in new_alerts],
    }


def get_supervisor_bottlenecks(db: Session) -> dict[str, Any]:
    """Surface explainable department & category SLA bottleneck insights to supervisors."""
    baselines = compute_historical_sla_baselines(db)
    depts = {
        d.department_id: d.department_name
        for d in db.scalars(select(DepartmentDirectory)).all()
    }

    dept_stats: dict[str, dict[str, Any]] = {
        did: {
            "department_id": did,
            "department_name": dname,
            "categories": [],
            "avg_breach_rate": 0.0,
            "max_p90_days": 0.0,
            "open_live_tickets": 0,
            "active_alerts": 0,
        }
        for did, dname in depts.items()
    }
    for b in baselines.values():
        did = b["department_id"]
        if did not in dept_stats:
            dept_stats[did] = {
                "department_id": did,
                "department_name": depts.get(did, did),
                "categories": [],
                "avg_breach_rate": 0.0,
                "max_p90_days": 0.0,
                "open_live_tickets": 0,
                "active_alerts": 0,
            }
        dept_stats[did]["categories"].append(b)
        dept_stats[did]["max_p90_days"] = max(dept_stats[did]["max_p90_days"], b["p90_days"])

    for did, info in dept_stats.items():
        cats = info["categories"]
        info["avg_breach_rate"] = round(
            sum(c["historical_breach_rate"] for c in cats) / max(len(cats), 1), 3
        )
        info["open_live_tickets"] = db.query(Grievance).filter(
            Grievance.department_id == did,
            Grievance.status.in_(OPEN_STATUSES),
        ).count()
        info["active_alerts"] = (
            db.query(SlaAlert)
            .join(Grievance, SlaAlert.grievance_id == Grievance.id)
            .filter(Grievance.department_id == did, SlaAlert.acknowledged == False)  # noqa: E712
            .count()
        )

    ranked_depts = sorted(
        dept_stats.values(),
        key=lambda d: (d["active_alerts"], d["avg_breach_rate"], d["max_p90_days"]),
        reverse=True,
    )
    high_risk_categories = sorted(
        baselines.values(),
        key=lambda c: (c["historical_breach_rate"], c["p90_days"] - c["configured_sla_days_demo"]),
        reverse=True,
    )[:10]

    return {
        "note": "Demo SLA baselines computed from synthetic mock_grievance_history (800 rows) vs configured Category Master SLAs.",
        "department_bottlenecks": ranked_depts,
        "high_risk_categories": high_risk_categories,
    }
