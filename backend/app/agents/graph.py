"""LangGraph end-to-end grievance orchestration: Intake -> RAG -> Policy Gate -> Decision -> Action."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.intake_agent import run_intake_turn
from app.schemas import mask_contact
from app.db.models import (
    DepartmentDirectory,
    Grievance,
    GrievanceCategoryMaster,
    NotificationLog,
    WebhookDelivery,
    WorkOrder,
)
from app.services.audit import AI_ACTOR, log_audit_event
from app.services.duplicates import detect_and_group_duplicates
from app.services.observability import TraceSpanRecord, tracer
from app.services.policy_gate import PolicyDecision, evaluate_policy_gate
from app.services.priority import compute_holistic_priority
from app.services.rag import RagService
from app.services.sla_predictor import evaluate_grievance_sla_and_recurrence
from app.services.webhook_dispatcher import dispatch_external_webhook, format_citizen_email


class GrievanceWorkflowState(TypedDict, total=False):
    # Inputs
    raw_input: str
    language: str
    category_id: str
    normalized_description: str
    confidence: float
    broad_location_taluka: str
    broad_location_locality: str
    citizen_name: Optional[str]
    citizen_contact: Optional[str]
    citizen_user_id: Optional[int]
    urgency: str
    affected_population_estimate: int
    ai_summary: str
    ai_sentiment: str
    llm_provider_used: str
    llm_model_used: str
    attachment_filename: Optional[str]
    ai_image_assessment: Optional[str]
    image_gps_lat: Optional[float]
    image_gps_lng: Optional[float]
    citizen_confirmed: bool

    # Computed intermediate states
    rag_result: dict[str, Any]
    policy_decision: dict[str, Any]
    priority_score: float
    priority_label: str
    final_status: str
    resolution_text: Optional[str]
    resolution_actor: str
    decision_reason: str

    # Outputs
    reference_number: str
    grievance_id: int
    work_order_code: str
    mock_webhook_id: str
    trace: dict[str, Any]
    spans: list[TraceSpanRecord]
    duplicate_group: dict[str, Any]
    sla_alerts_created: list[dict[str, Any]]


def run_grievance_graph(
    db: Session,
    rag: RagService,
    *,
    confirmed_payload: dict[str, Any],
) -> dict[str, Any]:
    """Execute the LangGraph pipeline for a citizen-confirmed grievance."""
    if not confirmed_payload.get("citizen_confirmed", False):
        raise ValueError("Citizen confirmation is mandatory before running the redressal pipeline.")

    def intake_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        spans = list(state.get("spans", []))
        # If caller supplied raw_input without pre-extracted fields, enrich via Intake Agent
        if not state.get("category_id") or state.get("confidence") is None:
            draft = run_intake_turn(
                db,
                rag,
                message=state["raw_input"],
                language_hint=state.get("language"),
            )
            update: GrievanceWorkflowState = {
                "language": draft["language"],
                "category_id": state.get("category_id") or draft["category_id"],
                "normalized_description": state.get("normalized_description") or draft["normalized_description"],
                "confidence": float(state["confidence"]) if state.get("confidence") is not None else draft["confidence"],
                "broad_location_taluka": state.get("broad_location_taluka") or (draft["broad_location_taluka"] or "Unspecified"),
                "broad_location_locality": state.get("broad_location_locality") or (draft["broad_location_locality"] or "Unspecified"),
                "urgency": state.get("urgency") or draft["urgency"],
                "ai_summary": state.get("ai_summary") or draft["ai_summary"],
                "ai_sentiment": state.get("ai_sentiment") or draft["sentiment"],
                "llm_provider_used": draft["llm_provider_used"],
                "llm_model_used": draft["llm_model_used"],
            }
        else:
            update = {
                "llm_provider_used": state.get("llm_provider_used", "citizen_confirmed_draft"),
                "llm_model_used": state.get("llm_model_used", "intake-agent-v1"),
            }

        spans.append(
            TraceSpanRecord(
                name="intake_agent.structure_and_confirm",
                as_type="agent",
                input_summary={
                    "language": update.get("language", state.get("language")),
                    "citizen_confirmed": True,
                    "taluka": update.get("broad_location_taluka", state.get("broad_location_taluka")),
                    "has_image": bool(state.get("attachment_filename")),
                    "has_exif_gps": state.get("image_gps_lat") is not None,
                },
                output_summary={
                    "proposed_category_id": update.get("category_id", state.get("category_id")),
                    "confidence": update.get("confidence", state.get("confidence")),
                    "urgency": update.get("urgency", state.get("urgency")),
                    "provider": update["llm_provider_used"],
                },
            )
        )
        update["spans"] = spans
        return update

    def rag_retrieval_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        rag_res = rag.retrieve_similar_cases(
            db,
            state["normalized_description"],
            top_k=5,
            taluka=state.get("broad_location_taluka"),
        )
        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                name="rag_retrieval.case_memory",
                as_type="retriever",
                input_summary={
                    "taluka": state.get("broad_location_taluka"),
                    "top_k": 5,
                },
                output_summary={
                    "evidence_only": True,
                    "retrieved_case_ids": [r["grievance_id"] for r in rag_res["results"]],
                    "top_scores": [r["similarity_score"] for r in rag_res["results"]],
                },
            )
        )
        return {"rag_result": rag_res, "spans": spans}

    def policy_gate_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        cat = db.scalar(
            select(GrievanceCategoryMaster).where(
                GrievanceCategoryMaster.category_id == state["category_id"]
            )
        )
        if not cat:
            raise ValueError(f"Unknown category_id '{state['category_id']}' in Category Master")

        decision: PolicyDecision = evaluate_policy_gate(
            cat,
            confidence=float(state["confidence"]),
        )
        policy_dict = {
            "decision": decision.decision,
            "initial_status": decision.initial_status,
            "auto_resolve_allowed": decision.auto_resolve_allowed,
            "redact_identity": decision.redact_identity,
            "policy_rule_applied": decision.policy_rule_applied,
            "reason": decision.reason,
            "responsible_department_id": decision.responsible_department_id,
            "default_assignee": decision.default_assignee,
            "sla_days": decision.sla_days,
            "default_priority": decision.default_priority,
            "is_sensitive": decision.is_sensitive,
            "is_identity_hiding": decision.is_identity_hiding,
        }
        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                name="policy_agent.category_master_gate",
                as_type="guardrail",
                input_summary={
                    "category_id": state["category_id"],
                    "confidence": state["confidence"],
                },
                output_summary={
                    "decision": decision.decision,
                    "policy_rule_applied": decision.policy_rule_applied,
                    "is_sensitive": decision.is_sensitive,
                    "is_identity_hiding": decision.is_identity_hiding,
                    "redact_identity": decision.redact_identity,
                },
            )
        )
        return {"policy_decision": policy_dict, "spans": spans}

    def decision_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        pol = state["policy_decision"]
        prio_info = compute_holistic_priority(
            severity_label=pol["default_priority"],
            urgency=state.get("urgency", pol["default_priority"]),
            affected_population_estimate=int(state.get("affected_population_estimate", 1)),
        )
        prio_score = prio_info["priority_score"]
        prio_label = prio_info["priority_label"]

        # Defense-in-depth invariant: sensitive cases NEVER auto-resolve
        if pol["is_sensitive"] or not pol["auto_resolve_allowed"]:
            final_status = "Pending Human Review"
            resolution_text = None
            resolution_actor = "NOT_RESOLVED"
            reason = (
                f"Routed to HUMAN_REVIEW under {pol['policy_rule_applied']}. "
                f"Priority={prio_label} ({prio_score})."
            )
        else:
            final_status = "Auto-Resolved"
            resolution_text = (
                f"[AI-Generated Automated Workflow] Work order dispatched to "
                f"{pol['responsible_department_id']} ({pol['default_assignee']}). "
                f"Citizen may confirm or dispute this resolution."
            )
            resolution_actor = AI_ACTOR
            reason = (
                f"Approved for automated workflow under {pol['policy_rule_applied']}. "
                f"Priority={prio_label} ({prio_score})."
            )

        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                name="decision_agent.route_and_prioritize",
                as_type="evaluator",
                input_summary={
                    "policy_decision": pol["decision"],
                    "affected_population": state.get("affected_population_estimate", 1),
                },
                output_summary={
                    "final_status": final_status,
                    "priority_label": prio_label,
                    "priority_score": prio_score,
                    "reason": reason,
                },
            )
        )
        return {
            "priority_score": prio_score,
            "priority_label": prio_label,
            "final_status": final_status,
            "resolution_text": resolution_text,
            "resolution_actor": resolution_actor,
            "decision_reason": reason,
            "spans": spans,
        }

    def action_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        pol = state["policy_decision"]
        dept = db.scalar(
            select(DepartmentDirectory).where(
                DepartmentDirectory.department_id == pol["responsible_department_id"]
            )
        )
        if not dept:
            raise ValueError(f"Department {pol['responsible_department_id']} missing in Directory")

        now = datetime.now(timezone.utc)
        due = now + timedelta(days=int(pol["sla_days"]))
        next_num = db.query(Grievance).count() + 1
        ref_no = f"GRV-LIVE-{next_num:05d}"

        redact = bool(pol["redact_identity"])
        masked_name = "[REDACTED_IDENTITY_HIDING_POLICY]" if redact else state.get("citizen_name")
        masked_contact = mask_contact(state.get("citizen_contact"), redact)
        raw_contact = (state.get("citizen_contact") or "").strip()
        delivery_contact = raw_contact or None
        safe_locality = "[BROAD_AREA_ONLY]" if redact else state["broad_location_locality"]

        evidence_cases = state["rag_result"]["results"]
        grievance = Grievance(
            reference_number=ref_no,
            language=state["language"],
            raw_input=state["raw_input"],
            normalized_description=state["normalized_description"],
            category_id=state["category_id"],
            department_id=dept.department_id,
            assignee=pol["default_assignee"],
            broad_location_taluka=state["broad_location_taluka"],
            broad_location_locality=safe_locality,
            citizen_name_masked=masked_name,
            citizen_contact_masked=masked_contact,
            citizen_contact_delivery=delivery_contact,
            citizen_user_id=state.get("citizen_user_id"),
            urgency=state["urgency"],
            affected_population_estimate=int(state.get("affected_population_estimate", 1)),
            priority_score=float(state["priority_score"]),
            priority_label=state["priority_label"],
            status=state["final_status"],
            is_sensitive=bool(pol["is_sensitive"]),
            is_identity_hiding=bool(pol["is_identity_hiding"]),
            ai_summary=state.get("ai_summary") or f"[AI-Generated] {state['normalized_description']}",
            ai_sentiment=state.get("ai_sentiment", "CONCERNED"),
            ai_confidence=float(state["confidence"]),
            policy_rule_applied=pol["policy_rule_applied"],
            retrieved_evidence_json=json.dumps(evidence_cases),
            sla_days=int(pol["sla_days"]),
            submission_date=now,
            due_date=due,
            resolved_at=now if state["final_status"] == "Auto-Resolved" else None,
            resolution_text=state.get("resolution_text"),
            resolution_actor=state["resolution_actor"],
            attachment_filename=state.get("attachment_filename"),
            ai_image_assessment=state.get("ai_image_assessment"),
            image_gps_lat=None if redact else state.get("image_gps_lat"),
            image_gps_lng=None if redact else state.get("image_gps_lng"),
        )
        db.add(grievance)
        db.flush()

        wo_code = f"WO-{uuid.uuid4().hex[:8].upper()}"
        outbound_payload = {
            "work_order_code": wo_code,
            "reference_number": ref_no,
            "department_id": dept.department_id,
            "department_name": dept.department_name,
            "assignee": pol["default_assignee"],
            "category_id": state["category_id"],
            "taluka": state["broad_location_taluka"],
            "locality": "[REDACTED]" if redact else state["broad_location_locality"],
            "priority": state["priority_label"],
            "status": state["final_status"],
            "is_sensitive": bool(pol["is_sensitive"]),
            "is_identity_hiding": bool(pol["is_identity_hiding"]),
        }
        payload_str = json.dumps(outbound_payload)

        db.add(
            WorkOrder(
                work_order_code=wo_code,
                grievance_id=grievance.id,
                department_id=dept.department_id,
                assignee=pol["default_assignee"],
                mock_webhook_id=dept.mock_webhook_id,
                payload_json=payload_str,
                webhook_status="DELIVERED_MOCK",
            )
        )
        db.add(
            WebhookDelivery(
                webhook_id=dept.mock_webhook_id,
                work_order_code=wo_code,
                grievance_ref=ref_no,
                payload_json=payload_str,
                status="RECEIVED_MOCK",
            )
        )

        recipient = "[PROTECTED_CHANNEL]" if redact else (masked_contact or "demo-citizen@example.invalid")
        cat_label = (
            f"{pol.get('category')} - {pol.get('subcategory')}"
            if pol.get("category") and pol.get("subcategory")
            else state.get("category_id")
        )
        polite_email_body = format_citizen_email(
            reference_number=ref_no,
            event_type="GRIEVANCE_CREATED",
            status=state["final_status"],
            department_name=dept.department_name,
            category_label=cat_label,
            sla_days=int(pol["sla_days"]),
            work_order_code=wo_code,
            citizen_name=None if redact else state.get("citizen_name"),
            assignee=pol.get("default_assignee"),
            resolution_text=state.get("resolution_text"),
            is_identity_hiding=redact,
        )
        # Optional outbound webhook (e.g. Next.js /api/notify or n8n/Zapier)
        has_real_email = bool(
            raw_contact and "@" in raw_contact and not raw_contact.lower().endswith(".invalid")
        )
        email_dispatched = dispatch_external_webhook(
            to=raw_contact or recipient,
            subject=f"[{ref_no}] Complaint Registered: {state['final_status']} ({wo_code})",
            body=polite_email_body,
            reference_number=ref_no,
            is_identity_hiding=redact,
            is_simulated=not has_real_email,
            event_type="GRIEVANCE_CREATED",
            extra=outbound_payload,
            citizen_self_receipt=has_real_email,
        )

        db.add_all(
            [
                NotificationLog(
                    grievance_id=grievance.id,
                    channel="EMAIL_SIM",
                    recipient_masked=recipient,
                    subject=f"[{ref_no}] Complaint Registered: {state['final_status']} ({wo_code})",
                    message_body=polite_email_body,
                    is_simulated=not (has_real_email and email_dispatched),
                ),
                NotificationLog(
                    grievance_id=grievance.id,
                    channel="WHATSAPP_SIM",
                    recipient_masked=recipient,
                    subject=f"Update {ref_no}",
                    message_body=(
                        f"Simulated WhatsApp: {ref_no} -> {dept.department_name} [{state['final_status']}]."
                    ),
                    is_simulated=True,
                ),
            ]
        )

        # Mandatory AI_SYSTEM audit entries
        model_label = f"{state.get('llm_provider_used', 'ollama')}:{state.get('llm_model_used', 'qwen2.5:7b')}"
        log_audit_event(
            db,
            grievance_id=grievance.id,
            actor=AI_ACTOR,
            model_or_agent=model_label,
            confidence=float(state["confidence"]),
            action="INTAKE_AND_RAG_ASSESSMENT",
            policy_rule=pol["policy_rule_applied"],
            affected_record=ref_no,
            reasoning=(
                f"Structured intake in lang={state['language']}; retrieved "
                f"{len(evidence_cases)} supporting historical cases."
            ),
        )
        log_audit_event(
            db,
            grievance_id=grievance.id,
            actor=AI_ACTOR,
            model_or_agent="deterministic-policy-gate-v1",
            confidence=float(state["confidence"]),
            action="POLICY_DECISION_AND_ACTION",
            policy_rule=pol["policy_rule_applied"],
            affected_record=f"{ref_no}/{wo_code}",
            reasoning=(
                f"{state['decision_reason']} Dispatched {wo_code} to "
                f"{dept.mock_webhook_id} and logged simulated Email/WhatsApp."
            ),
        )

        spans = list(state.get("spans", []))

        dup_result = detect_and_group_duplicates(db, rag, grievance)
        sla_alerts = evaluate_grievance_sla_and_recurrence(db, grievance)
        sla_alerts_out = [
            {
                "id": a.id,
                "alert_type": a.alert_type,
                "explanation": a.explanation,
            }
            for a in sla_alerts
        ]

        spans.append(
            TraceSpanRecord(
                name="action_tool.dispatch_work_order_and_notify",
                as_type="tool",
                input_summary={
                    "reference_number": ref_no,
                    "department_id": dept.department_id,
                    "mock_webhook_id": dept.mock_webhook_id,
                },
                output_summary={
                    "work_order_code": wo_code,
                    "webhook_status": "DELIVERED_MOCK",
                    "notifications_logged": ["EMAIL_SIM", "WHATSAPP_SIM"],
                    "identity_redacted": redact,
                    "duplicate_band": dup_result.get("band"),
                    "incident_code": dup_result.get("incident_code"),
                    "sla_alerts_count": len(sla_alerts_out),
                },
            )
        )

        trace_info = tracer.record_grievance_pipeline_trace(
            reference_number=ref_no,
            language=state["language"],
            category_id=state["category_id"],
            is_sensitive=bool(pol["is_sensitive"]),
            is_identity_hiding=bool(pol["is_identity_hiding"]),
            spans=spans,
            final_output={
                "reference_number": ref_no,
                "status": state["final_status"],
                "policy_rule_applied": pol["policy_rule_applied"],
                "work_order_code": wo_code,
                "incident_code": dup_result.get("incident_code"),
            },
        )

        grievance.langfuse_trace_id = trace_info["trace_id"]
        grievance.langfuse_trace_url = trace_info["trace_url"]
        db.commit()
        db.refresh(grievance)

        return {
            "reference_number": ref_no,
            "grievance_id": grievance.id,
            "work_order_code": wo_code,
            "mock_webhook_id": dept.mock_webhook_id,
            "duplicate_group": dup_result,
            "sla_alerts_created": sla_alerts_out,
            "trace": trace_info,
            "spans": spans,
        }

    graph_builder = StateGraph(GrievanceWorkflowState)
    graph_builder.add_node("intake_node", intake_node)
    graph_builder.add_node("rag_retrieval_node", rag_retrieval_node)
    graph_builder.add_node("policy_gate_node", policy_gate_node)
    graph_builder.add_node("decision_node", decision_node)
    graph_builder.add_node("action_node", action_node)

    graph_builder.add_edge(START, "intake_node")
    graph_builder.add_edge("intake_node", "rag_retrieval_node")
    graph_builder.add_edge("rag_retrieval_node", "policy_gate_node")
    graph_builder.add_edge("policy_gate_node", "decision_node")
    graph_builder.add_edge("decision_node", "action_node")
    graph_builder.add_edge("action_node", END)

    compiled = graph_builder.compile()
    initial_state: GrievanceWorkflowState = {
        "raw_input": confirmed_payload["raw_input"],
        "language": confirmed_payload.get("language", "en"),
        "category_id": confirmed_payload.get("category_id", ""),
        "normalized_description": confirmed_payload.get("normalized_description", confirmed_payload["raw_input"]),
        "confidence": float(confirmed_payload["confidence"]) if confirmed_payload.get("confidence") is not None else None,  # type: ignore[arg-type]
        "broad_location_taluka": confirmed_payload.get("broad_location_taluka", ""),
        "broad_location_locality": confirmed_payload.get("broad_location_locality", ""),
        "citizen_name": confirmed_payload.get("citizen_name"),
        "citizen_contact": confirmed_payload.get("citizen_contact"),
        "citizen_user_id": confirmed_payload.get("citizen_user_id"),
        "urgency": confirmed_payload.get("urgency", "MEDIUM"),
        "affected_population_estimate": int(confirmed_payload.get("affected_population_estimate", 1)),
        "ai_summary": confirmed_payload.get("ai_summary", ""),
        "ai_sentiment": confirmed_payload.get("ai_sentiment", "CONCERNED"),
        "llm_provider_used": confirmed_payload.get("llm_provider_used", "ollama"),
        "llm_model_used": confirmed_payload.get("llm_model_used", "qwen2.5:7b"),
        "attachment_filename": confirmed_payload.get("attachment_filename"),
        "ai_image_assessment": confirmed_payload.get("ai_image_assessment"),
        "image_gps_lat": confirmed_payload.get("image_gps_lat"),
        "image_gps_lng": confirmed_payload.get("image_gps_lng"),
        "citizen_confirmed": True,
        "spans": [],
    }
    return compiled.invoke(initial_state)
