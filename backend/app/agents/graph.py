"""LangGraph end-to-end grievance orchestration: Intake -> RAG -> Policy Gate -> Decision -> Action."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, TypedDict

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
from app.services.vision import compute_saved_image_dhash, find_reused_image_reference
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
    image_phash: Optional[str]
    image_authenticity_status: Optional[str]
    image_fraud_risk: Optional[str]
    image_authenticity_notes: Optional[str]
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

        # Server-side tamper-proof dHash + reuse check for attached photo
        img_hash = compute_saved_image_dhash(state.get("attachment_filename"))
        if img_hash:
            update["image_phash"] = img_hash
            prior_ref = find_reused_image_reference(db, img_hash)
            if prior_ref and state.get("image_authenticity_status") not in {
                "SUSPECTED_AI_GENERATED",
                "SUSPICIOUS_REUSED",
            }:
                update["image_authenticity_status"] = "SUSPICIOUS_REUSED"
                update["image_fraud_risk"] = "HIGH"
                existing_note = (state.get("image_authenticity_notes") or "").strip()
                reuse_note = f"Near-identical image already submitted under {prior_ref}"
                update["image_authenticity_notes"] = (
                    f"{reuse_note}; {existing_note}" if existing_note else reuse_note
                )

        intake_lang = update.get("language", state.get("language", "en"))
        intake_cat = update.get("category_id", state.get("category_id", ""))
        intake_conf = float(update.get("confidence", state.get("confidence", 0.7)) or 0.7)
        intake_urg = update.get("urgency", state.get("urgency", "MEDIUM"))
        intake_sent = update.get("ai_sentiment", state.get("ai_sentiment", "CONCERNED"))
        intake_taluka = update.get("broad_location_taluka", state.get("broad_location_taluka", ""))
        intake_auth = update.get("image_authenticity_status", state.get("image_authenticity_status"))
        intake_risk = update.get("image_fraud_risk", state.get("image_fraud_risk"))
        intake_provider = update["llm_provider_used"]
        intake_model = update["llm_model_used"]

        spans.append(
            TraceSpanRecord(
                capability_index=1,
                name="01_intake_agent.multilingual_and_vision",
                as_type="agent",
                agent_role="Multilingual & Multimodal Intake Agent",
                handoff_from="Citizen Portal",
                handoff_to="02. RAG Precedent Retrieval Agent",
                reasoning=(
                    f"Normalized {intake_lang.upper()} citizen input using {intake_provider}:{intake_model} "
                    f"into category={intake_cat} (confidence={intake_conf:.2f}), urgency={intake_urg}, "
                    f"sentiment={intake_sent}, taluka={intake_taluka or 'Unspecified'}. "
                    + (
                        f"Attached photo authenticity={intake_auth} (fraud_risk={intake_risk or 'LOW'})."
                        if state.get("attachment_filename")
                        else "Text/voice complaint without photo attachment."
                    )
                ),
                attributes={
                    "provider": intake_provider,
                    "model": intake_model,
                    "language": intake_lang,
                    "category_id": intake_cat,
                    "confidence": round(intake_conf, 4),
                    "urgency": intake_urg,
                    "sentiment": intake_sent,
                    "has_image": bool(state.get("attachment_filename")),
                    "has_exif_gps": state.get("image_gps_lat") is not None,
                    "image_authenticity_status": intake_auth or "NONE",
                    "image_fraud_risk": intake_risk or "NONE",
                },
                input_summary={
                    "handoff_message": (
                        f"Citizen confirmed {intake_lang.upper()} grievance draft for structuring and triage."
                    ),
                    "language": intake_lang,
                    "citizen_confirmed": True,
                    "taluka": intake_taluka,
                    "has_image": bool(state.get("attachment_filename")),
                    "has_exif_gps": state.get("image_gps_lat") is not None,
                    "image_authenticity_status": intake_auth,
                },
                output_summary={
                    "handoff_message": (
                        f"Structured complaint in {intake_taluka or 'district'} under {intake_cat} "
                        f"(conf={intake_conf:.2f}, urgency={intake_urg}). Asking RAG Agent for similar historical precedents."
                    ),
                    "proposed_category_id": intake_cat,
                    "confidence": round(intake_conf, 4),
                    "urgency": intake_urg,
                    "sentiment": intake_sent,
                    "taluka": intake_taluka,
                    "provider": intake_provider,
                    "image_authenticity_status": intake_auth,
                    "image_fraud_risk": intake_risk,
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
        results = rag_res.get("results", [])
        top_id = results[0]["grievance_id"] if results else "NONE"
        top_score = results[0]["similarity_score"] if results else 0.0
        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                capability_index=2,
                name="02_rag_agent.historical_precedent_retrieval",
                as_type="retriever",
                agent_role="RAG Historical Precedent Agent",
                handoff_from="01. Multilingual & Multimodal Intake Agent",
                handoff_to="03. Deterministic Policy Gatekeeper Agent",
                reasoning=(
                    f"Queried ChromaDB with paraphrase-multilingual-MiniLM-L12-v2 for taluka={state.get('broad_location_taluka')}. "
                    f"Retrieved {len(results)} supporting historical cases (top={top_id}, similarity={top_score}). "
                    "Flagged evidence_only=True so Grievance Category Master policy rules strictly govern closure."
                ),
                attributes={
                    "vector_store": "chromadb",
                    "embedding_model": "paraphrase-multilingual-MiniLM-L12-v2",
                    "evidence_only": True,
                    "retrieved_count": len(results),
                    "top_case_id": top_id,
                    "top_similarity": top_score,
                },
                input_summary={
                    "handoff_message": (
                        f"Retrieve top 5 multilingual precedents for category {state.get('category_id')} in {state.get('broad_location_taluka')}."
                    ),
                    "taluka": state.get("broad_location_taluka"),
                    "category_id": state.get("category_id"),
                    "top_k": 5,
                },
                output_summary={
                    "handoff_message": (
                        f"Retrieved {len(results)} historical precedents (top match {top_id} at {top_score}). "
                        f"Forwarding evidence + confidence={state.get('confidence')} to Policy Gatekeeper for deterministic rule check."
                    ),
                    "evidence_only": True,
                    "retrieved_count": len(results),
                    "retrieved_case_ids": [r["grievance_id"] for r in results],
                    "top_scores": [r["similarity_score"] for r in results],
                    "precedent_resolutions": [
                        {
                            "grievance_id": r["grievance_id"],
                            "similarity_score": r["similarity_score"],
                            "resolution_text": str(r.get("resolution_text", ""))[:140],
                        }
                        for r in results[:2]
                    ],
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
            image_authenticity_status=state.get("image_authenticity_status"),
            image_fraud_risk=state.get("image_fraud_risk"),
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
            "category": cat.category,
            "subcategory": cat.subcategory,
        }
        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                capability_index=3,
                name="03_policy_agent.deterministic_category_gate",
                as_type="guardrail",
                agent_role="Deterministic Policy Gatekeeper Agent",
                handoff_from="02. RAG Historical Precedent Agent",
                handoff_to="04. Prioritization & Routing Decision Agent",
                reasoning=decision.reason,
                attributes={
                    "policy_rule_applied": decision.policy_rule_applied,
                    "decision": decision.decision,
                    "auto_resolve_allowed": decision.auto_resolve_allowed,
                    "is_sensitive": decision.is_sensitive,
                    "is_identity_hiding": decision.is_identity_hiding,
                    "redact_identity": decision.redact_identity,
                    "sla_days": decision.sla_days,
                    "department_id": decision.responsible_department_id,
                },
                input_summary={
                    "handoff_message": (
                        f"Evaluate Category Master rules for {state['category_id']} (conf={state['confidence']}, "
                        f"photo_status={state.get('image_authenticity_status') or 'NONE'})."
                    ),
                    "category_id": state["category_id"],
                    "confidence": state["confidence"],
                    "image_authenticity_status": state.get("image_authenticity_status"),
                    "image_fraud_risk": state.get("image_fraud_risk"),
                },
                output_summary={
                    "handoff_message": (
                        f"Policy Gate verdict: {decision.decision} ({decision.initial_status}) under {decision.policy_rule_applied}. "
                        f"Identity redaction={'ON' if decision.redact_identity else 'OFF'}. Passing to Decision Agent for priority & routing."
                    ),
                    "decision": decision.decision,
                    "initial_status": decision.initial_status,
                    "policy_rule_applied": decision.policy_rule_applied,
                    "is_sensitive": decision.is_sensitive,
                    "is_identity_hiding": decision.is_identity_hiding,
                    "redact_identity": decision.redact_identity,
                    "sla_days": decision.sla_days,
                },
            )
        )
        return {"policy_decision": policy_dict, "spans": spans}

    def decision_node(state: GrievanceWorkflowState) -> GrievanceWorkflowState:
        pol = state["policy_decision"]
        pop_est = int(state.get("affected_population_estimate", 1))
        prio_info = compute_holistic_priority(
            severity_label=pol["default_priority"],
            urgency=state.get("urgency", pol["default_priority"]),
            affected_population_estimate=pop_est,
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
                f"Priority={prio_label} ({prio_score}) from severity={pol['default_priority']}, "
                f"urgency={state.get('urgency')}, affected_population={pop_est}."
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
                f"Priority={prio_label} ({prio_score}) from severity={pol['default_priority']}, "
                f"urgency={state.get('urgency')}, affected_population={pop_est}."
            )

        spans = list(state.get("spans", []))
        spans.append(
            TraceSpanRecord(
                capability_index=4,
                name="04_decision_agent.prioritize_and_route",
                as_type="evaluator",
                agent_role="Prioritization & Routing Decision Agent",
                handoff_from="03. Deterministic Policy Gatekeeper Agent",
                handoff_to="05. Work-Order & Notification Dispatch Agent",
                reasoning=reason,
                attributes={
                    "priority_label": prio_label,
                    "priority_score": prio_score,
                    "final_status": final_status,
                    "resolution_actor": resolution_actor,
                    "department_id": pol["responsible_department_id"],
                    "sla_days": pol["sla_days"],
                    "affected_population": pop_est,
                },
                input_summary={
                    "handoff_message": (
                        f"Compute holistic priority and final workflow status for {pol['decision']} verdict."
                    ),
                    "policy_decision": pol["decision"],
                    "default_priority": pol["default_priority"],
                    "urgency": state.get("urgency"),
                    "affected_population": pop_est,
                },
                output_summary={
                    "handoff_message": (
                        f"Locked final_status='{final_status}', Priority={prio_label} ({prio_score}), "
                        f"Target={pol['responsible_department_id']} ({pol['default_assignee']}). "
                        "Instructing Action Agent to create work order & notify citizen."
                    ),
                    "final_status": final_status,
                    "priority_label": prio_label,
                    "priority_score": prio_score,
                    "assigned_department_id": pol["responsible_department_id"],
                    "assignee": pol["default_assignee"],
                    "resolution_actor": resolution_actor,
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
            image_phash=state.get("image_phash"),
            image_authenticity_status=state.get("image_authenticity_status"),
            image_fraud_risk=state.get("image_fraud_risk"),
            image_authenticity_notes=state.get("image_authenticity_notes"),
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
        spans.append(
            TraceSpanRecord(
                capability_index=5,
                name="05_action_agent.work_order_and_notify",
                as_type="tool",
                agent_role="Work-Order & Privacy-Safe Notification Agent",
                handoff_from="04. Prioritization & Routing Decision Agent",
                handoff_to="06. Duplicate & SLA Intelligence Agent",
                reasoning=(
                    f"Persisted grievance {ref_no} in SQLite and created WorkOrder {wo_code} for {dept.department_name} "
                    f"via webhook {dept.mock_webhook_id}. Sent citizen notification (real_email={has_real_email}, "
                    f"email_dispatched={email_dispatched}, identity_redacted={redact}) and logged AI_SYSTEM audit events."
                ),
                attributes={
                    "work_order_code": wo_code,
                    "department_id": dept.department_id,
                    "department_name": dept.department_name,
                    "mock_webhook_id": dept.mock_webhook_id,
                    "email_dispatched": bool(has_real_email and email_dispatched),
                    "identity_redacted": redact,
                },
                input_summary={
                    "handoff_message": (
                        f"Persist {ref_no}, dispatch work order to {dept.department_name}, and send privacy-safe citizen notification."
                    ),
                    "reference_number": ref_no,
                    "department_id": dept.department_id,
                    "department_name": dept.department_name,
                    "mock_webhook_id": dept.mock_webhook_id,
                    "identity_redacted": redact,
                },
                output_summary={
                    "handoff_message": (
                        f"Work order {wo_code} delivered ({dept.mock_webhook_id}) and receipt logged. "
                        f"Handing {ref_no} to Intelligence Agent for duplicate clustering and P75/P90 SLA scan."
                    ),
                    "work_order_code": wo_code,
                    "webhook_status": "DELIVERED_MOCK",
                    "email_dispatched": bool(has_real_email and email_dispatched),
                    "notifications_logged": ["EMAIL_SIM", "WHATSAPP_SIM"],
                    "identity_redacted": redact,
                },
            )
        )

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

        dup_reason = str(dup_result.get("reason") or "No semantic+geo duplicate cluster crossed threshold.")
        sla_summary = (
            "; ".join(f"{a['alert_type']}: {a['explanation']}" for a in sla_alerts_out)
            if sla_alerts_out
            else "No immediate P75/P90 pre-breach or chronic recurrence threshold crossed."
        )
        spans.append(
            TraceSpanRecord(
                capability_index=6,
                name="06_intelligence_agent.duplicate_and_sla_monitor",
                as_type="agent",
                agent_role="Duplicate Clustering & SLA Intelligence Agent",
                handoff_from="05. Work-Order & Notification Dispatch Agent",
                handoff_to="Officer Workbench & Citizen Tracker",
                reasoning=f"Duplicate check: {dup_reason} SLA/Recurrence check: {sla_summary}",
                attributes={
                    "duplicate_grouped": bool(dup_result.get("grouped")),
                    "duplicate_band": dup_result.get("band") or "NONE",
                    "incident_code": dup_result.get("incident_code") or "NONE",
                    "sla_alerts_count": len(sla_alerts_out),
                    "sla_alert_types": [a["alert_type"] for a in sla_alerts_out],
                },
                input_summary={
                    "handoff_message": (
                        f"Scan {ref_no} ({state['category_id']} in {state['broad_location_taluka']}) "
                        "for duplicate incident clusters and P75/P90 SLA or chronic recurrence signals."
                    ),
                    "reference_number": ref_no,
                    "category_id": state["category_id"],
                    "taluka": state["broad_location_taluka"],
                    "sla_days": int(pol["sla_days"]),
                },
                output_summary={
                    "handoff_message": (
                        f"Intelligence scan finished: duplicate_band={dup_result.get('band') or 'NONE'}, "
                        f"incident_code={dup_result.get('incident_code') or 'NONE'}, sla_alerts={len(sla_alerts_out)}."
                    ),
                    "duplicate_grouped": bool(dup_result.get("grouped")),
                    "duplicate_band": dup_result.get("band"),
                    "incident_code": dup_result.get("incident_code"),
                    "duplicate_reason": dup_reason,
                    "sla_alerts_count": len(sla_alerts_out),
                    "sla_alerts": sla_alerts_out,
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
            root_input_summary={
                "taluka": state["broad_location_taluka"],
                "locality": "[REDACTED]" if redact else state["broad_location_locality"],
                "complaint_summary": state.get("ai_summary") or state["normalized_description"],
                "has_image": bool(state.get("attachment_filename")),
                "image_authenticity_status": state.get("image_authenticity_status"),
            },
            trace_attributes={
                "department_id": dept.department_id,
                "department_name": dept.department_name,
                "policy_rule_applied": pol["policy_rule_applied"],
                "confidence": round(float(state["confidence"]), 4),
                "priority_label": state["priority_label"],
                "priority_score": state["priority_score"],
                "sla_days": int(pol["sla_days"]),
                "final_status": state["final_status"],
                "image_authenticity_status": state.get("image_authenticity_status") or "NONE",
                "duplicate_band": dup_result.get("band") or "NONE",
                "sla_alerts_count": len(sla_alerts_out),
            },
            final_output={
                "reference_number": ref_no,
                "status": state["final_status"],
                "department": f"{dept.department_id} ({dept.department_name})",
                "priority": f"{state['priority_label']} ({state['priority_score']})",
                "policy_rule_applied": pol["policy_rule_applied"],
                "work_order_code": wo_code,
                "incident_code": dup_result.get("incident_code"),
                "sla_alerts_count": len(sla_alerts_out),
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

    from langgraph.graph import END, START, StateGraph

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
        "image_authenticity_status": confirmed_payload.get("image_authenticity_status"),
        "image_fraud_risk": confirmed_payload.get("image_fraud_risk"),
        "image_authenticity_notes": confirmed_payload.get("image_authenticity_notes"),
        "citizen_confirmed": True,
        "spans": [],
    }
    return compiled.invoke(initial_state)
