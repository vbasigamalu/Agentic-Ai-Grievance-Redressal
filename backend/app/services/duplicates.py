"""Duplicate detection & incident grouping preserving every grievance's reference number."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.llm import llm_client
from app.config import settings
from app.db.models import (
    DepartmentDirectory,
    DuplicateGroup,
    DuplicateGroupMember,
    Grievance,
    GrievanceCategoryMaster,
)
from app.services.audit import AI_ACTOR, log_audit_event
from app.services.rag import RagService

HIGH_BAND_THRESHOLD = 0.80
MIDDLE_BAND_THRESHOLD = 0.60


class _DuplicateJudgeOut(BaseModel):
    same_incident: bool
    reason: str


def _category_time_window_days(category: GrievanceCategoryMaster) -> int:
    """Category-aware duplicate window scaled from SLA days, bounded [3, 30]."""
    base = max(3, min(30, int(category.sla_days) * 3))
    return max(base, min(settings.duplicate_time_window_days, 30)) if category.sla_days >= 5 else base


def _cosine_dot(vec_a: list[float], vec_b: list[float]) -> float:
    # RagService._embed returns L2-normalized vectors, so dot product == cosine similarity
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    return max(0.0, min(1.0, float(dot)))


def _location_match_score(
    taluka_a: str,
    locality_a: str,
    taluka_b: str,
    locality_b: str,
    jurisdiction_mapping: str,
) -> tuple[float, bool]:
    """Compare broad location strings + Department Directory jurisdiction."""
    ta = taluka_a.strip().lower()
    tb = taluka_b.strip().lower()
    if not ta or ta != tb:
        return 0.0, False

    # Verify taluka is within department's mapped jurisdiction (if listed)
    in_jurisdiction = ta in jurisdiction_mapping.lower() if jurisdiction_mapping else True
    la = locality_a.strip().lower()
    lb = locality_b.strip().lower()
    if la and lb and (la == lb or la in lb or lb in la):
        return (1.0 if in_jurisdiction else 0.85), True
    return (0.70 if in_jurisdiction else 0.55), True


def _llm_or_semantic_judge(
    desc_a: str,
    desc_b: str,
    semantic_sim: float,
    taluka: str,
) -> tuple[bool, str]:
    """Middle-band tie-breaker using LLM if online, else conservative semantic check."""
    parsed, prov, _, _ = llm_client.generate_structured(
        system_prompt=(
            "You are a grievance duplicate-detection judge. Decide if two complaints "
            "from the same taluka and category describe the SAME root physical incident.\n"
            'Reply JSON only: {"same_incident": true|false, "reason": "short explanation"}'
        ),
        user_prompt=(
            f"Taluka: {taluka}\n"
            f"Complaint A: {desc_a}\n"
            f"Complaint B: {desc_b}\n"
            f"Semantic similarity: {semantic_sim:.3f}"
        ),
        schema=_DuplicateJudgeOut,
        temperature=0.0,
    )
    if parsed is not None:
        return parsed.same_incident, f"{prov}-judge: {parsed.reason}"

    same = semantic_sim >= 0.58
    return same, f"semantic-fallback-judge (sim={semantic_sim:.2f})"


def detect_and_group_duplicates(
    db: Session,
    rag: RagService,
    grievance: Grievance,
) -> dict[str, Any]:
    """
    Two-stage duplicate clustering:
    1) SQL candidate filter by category_id + broad_location_taluka + category time window.
    2) Weighted score = 0.60*semantic + 0.25*location + 0.15*time_decay.
    3) Three bands: HIGH (>=0.80), MIDDLE (0.60..0.80), LOW (<0.60).
    Never merges or deletes any grievance; preserves each reference_number.
    """
    if grievance.is_identity_hiding or grievance.is_sensitive:
        return {
            "grouped": False,
            "band": "SKIPPED_PRIVACY",
            "reason": "Sensitive/Identity-Hiding cases are isolated and never cross-linked publicly.",
            "incident_code": None,
            "members": [],
        }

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
    if not category:
        return {"grouped": False, "band": "NO_CATEGORY", "incident_code": None, "members": []}

    window_days = _category_time_window_days(category)
    sub_dt = grievance.submission_date
    if sub_dt.tzinfo is None:
        sub_dt = sub_dt.replace(tzinfo=timezone.utc)
    cutoff = sub_dt - timedelta(days=window_days)

    # Stage 1: Cheap SQL candidate generation
    candidates = list(
        db.scalars(
            select(Grievance).where(
                Grievance.id != grievance.id,
                Grievance.category_id == grievance.category_id,
                Grievance.broad_location_taluka == grievance.broad_location_taluka,
                Grievance.is_identity_hiding == False,  # noqa: E712
                Grievance.is_sensitive == False,  # noqa: E712
                Grievance.submission_date >= cutoff,
            )
        ).all()
    )

    if not candidates:
        return {
            "grouped": False,
            "band": "LOW",
            "reason": f"No candidates in category {grievance.category_id}, taluka {grievance.broad_location_taluka} within {window_days}d.",
            "incident_code": None,
            "members": [],
        }

    # Stage 2: Weighted similarity scoring
    texts = [grievance.normalized_description] + [c.normalized_description for c in candidates]
    vectors = rag._embed(texts)
    target_vec = vectors[0]
    jurisdiction = dept.jurisdiction_mapping if dept else ""

    best_candidate: Optional[Grievance] = None
    best_score = -1.0
    best_details: dict[str, Any] = {}

    for cand, cand_vec in zip(candidates, vectors[1:]):
        sem_sim = _cosine_dot(target_vec, cand_vec)
        loc_score, same_taluka = _location_match_score(
            grievance.broad_location_taluka,
            grievance.broad_location_locality,
            cand.broad_location_taluka,
            cand.broad_location_locality,
            jurisdiction,
        )
        if not same_taluka:
            continue

        cand_dt = cand.submission_date
        if cand_dt.tzinfo is None:
            cand_dt = cand_dt.replace(tzinfo=timezone.utc)
        age_days = abs((sub_dt - cand_dt).total_seconds()) / 86400.0
        time_decay = max(0.0, 1.0 - (age_days / float(window_days)))

        weighted = round((0.60 * sem_sim) + (0.25 * loc_score) + (0.15 * time_decay), 4)
        if weighted > best_score:
            best_score = weighted
            best_candidate = cand
            best_details = {
                "semantic_similarity": round(sem_sim, 4),
                "location_score": round(loc_score, 4),
                "time_decay": round(time_decay, 4),
                "weighted_score": weighted,
                "window_days": window_days,
            }

    if best_candidate is None or best_score < MIDDLE_BAND_THRESHOLD:
        return {
            "grouped": False,
            "band": "LOW",
            "reason": f"Top candidate weighted_score={max(0.0, best_score):.3f} < {MIDDLE_BAND_THRESHOLD}; treated as new incident.",
            "incident_code": None,
            "members": [],
            "scores": best_details,
        }

    if best_score >= HIGH_BAND_THRESHOLD:
        band = "HIGH"
        conf_status = "Suggested"
        rationale = (
            f"High-band match ({best_score:.3f} >= {HIGH_BAND_THRESHOLD}): "
            f"sem={best_details['semantic_similarity']}, loc={best_details['location_score']}, "
            f"time={best_details['time_decay']}. Pending officer confirmation."
        )
    else:
        band = "MIDDLE"
        same_inc, judge_note = _llm_or_semantic_judge(
            grievance.normalized_description,
            best_candidate.normalized_description,
            best_details["semantic_similarity"],
            grievance.broad_location_taluka,
        )
        if not same_inc:
            return {
                "grouped": False,
                "band": "MIDDLE_REJECTED",
                "reason": f"Middle-band score {best_score:.3f} rejected by judge: {judge_note}",
                "incident_code": None,
                "members": [],
                "scores": best_details,
            }
        conf_status = "Needs Officer Review"
        rationale = (
            f"Middle-band match ({best_score:.3f}) verified by {judge_note}. "
            "Flagged for officer confirmation."
        )

    # Reuse existing DuplicateGroup if candidate already belongs to one
    existing_member = db.scalar(
        select(DuplicateGroupMember).where(
            DuplicateGroupMember.grievance_id == best_candidate.id
        )
    )
    if existing_member:
        group = db.scalar(
            select(DuplicateGroup).where(DuplicateGroup.id == existing_member.group_id)
        )
        assert group is not None
    else:
        inc_code = f"INC-{uuid.uuid4().hex[:6].upper()}"
        group = DuplicateGroup(
            incident_code=inc_code,
            category_id=grievance.category_id,
            broad_location_taluka=grievance.broad_location_taluka,
            broad_location_locality=grievance.broad_location_locality,
            summary=(
                f"[AI-Generated Cluster] {category.category} ({category.subcategory}) "
                f"in {grievance.broad_location_locality}, {grievance.broad_location_taluka}"
            ),
            confirmation_status=conf_status,
        )
        db.add(group)
        db.flush()
        db.add(
            DuplicateGroupMember(
                group_id=group.id,
                grievance_id=best_candidate.id,
                similarity_score=best_score,
                rationale="Anchor grievance for incident cluster; individual reference number preserved.",
            )
        )

    db.add(
        DuplicateGroupMember(
            group_id=group.id,
            grievance_id=grievance.id,
            similarity_score=best_score,
            rationale=rationale,
        )
    )
    log_audit_event(
        db,
        grievance_id=grievance.id,
        actor=AI_ACTOR,
        model_or_agent="duplicate-cluster-v1",
        confidence=best_score,
        action="SUGGEST_DUPLICATE_GROUP",
        policy_rule=f"DUPLICATE_BAND_{band}:PRESERVE_INDIVIDUAL_REF_IDS",
        affected_record=f"{grievance.reference_number}->{group.incident_code}",
        reasoning=rationale,
    )
    db.flush()

    member_rows = list(
        db.scalars(
            select(DuplicateGroupMember).where(DuplicateGroupMember.group_id == group.id)
        ).all()
    )
    member_refs = []
    for m in member_rows:
        g_row = db.scalar(select(Grievance).where(Grievance.id == m.grievance_id))
        if g_row:
            member_refs.append(
                {
                    "reference_number": g_row.reference_number,
                    "similarity_score": m.similarity_score,
                    "status": g_row.status,
                }
            )

    return {
        "grouped": True,
        "band": band,
        "confirmation_status": group.confirmation_status,
        "incident_code": group.incident_code,
        "reason": rationale,
        "scores": best_details,
        "members": member_refs,
    }
