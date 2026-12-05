"""Multilingual Conversational Intake Agent (Marathi, Hindi, English)."""

from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.llm import llm_client
from app.db.models import GrievanceCategoryMaster
from app.services.rag import RagService, _extract_known_talukas, resolve_taluka_fuzzy

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
MARATHI_MARKERS = ("आहे", "नाही", "माझ्या", "येथील", "रस्त्या", "पाणी", "aahe", "nahi", "madhe", "mazya", "jhalay")
HINDI_MARKERS = ("है", "नहीं", "मेरा", "यहाँ", "सड़क", "पानी", "कचरा", "hai", "nahi", "mera", "yahan")


class _LLMIntakeSchema(BaseModel):
    language: Literal["mr", "hi", "en"] = "en"
    category_id: str = ""
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    normalized_description: str
    broad_location_taluka: Optional[str] = None
    broad_location_locality: Optional[str] = None
    urgency: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    sentiment: Literal["CALM", "CONCERNED", "FRUSTRATED", "URGENT_DISTRESS"] = "CONCERNED"
    affected_population_estimate: int = Field(default=1, ge=1)
    ai_summary: str
    missing_details: list[str] = Field(default_factory=list)
    follow_up_question: Optional[str] = None


def detect_language_heuristic(text: str, hint: Optional[str] = None) -> Literal["mr", "hi", "en"]:
    if hint in {"mr", "hi", "en"}:
        return hint  # type: ignore[return-value]
    lowered = text.lower()
    if any(m in text or m in lowered for m in MARATHI_MARKERS):
        return "mr"
    if any(m in text or m in lowered for m in HINDI_MARKERS):
        return "hi"
    if DEVANAGARI_RE.search(text):
        return "hi"
    return "en"


def _localized_followup(lang: str, missing: list[str], draft_desc: str, category_name: str, taluka: Optional[str]) -> str:
    if missing:
        need_loc = "broad_location_taluka" in missing or "broad_location_locality" in missing
        if lang == "mr":
            if need_loc:
                return "कृपया तुमचा तालुका आणि परिसर/गावाचे नाव सांगा जेणेकरून तक्रार योग्य विभागाकडे पाठवता येईल."
            return "कृपया समस्येबद्दल थोडी अधिक माहिती द्या."
        if lang == "hi":
            if need_loc:
                return "कृपया अपना तालुका और मोहल्ला/गांव का नाम बताएं ताकि शिकायत सही विभाग को भेजी जा सके।"
            return "कृपया समस्या के बारे में थोड़ा और विवरण दें।"
        if need_loc:
            return "Please share your taluka and locality/town so we can route this grievance to the right department."
        return "Please provide a bit more detail about the issue."

    if lang == "mr":
        return f"तयार मसुदा: {category_name} ({taluka}). सबमिट करण्यासाठी कृपया पुष्टी (Confirm) करा."
    if lang == "hi":
        return f"ड्राफ्ट तैयार है: {category_name} ({taluka}). सबमिट करने के लिए कृपया पुष्टि (Confirm) करें."
    return f"Draft ready: {category_name} in {taluka}. Please confirm to submit this grievance."


def _extract_locality_candidate(text: str, taluka: Optional[str]) -> Optional[str]:
    if not text:
        return None
    # Match English phrases like "near <Place>", "in <Place>", "at <Place>"
    m = re.search(r"\b(?:near|in|at|around)\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)", text)
    if m:
        candidate = m.group(1).strip()
        if len(candidate) >= 3:
            return candidate
    # Match Hindi/Marathi locality landmarks (e.g. "शिवाजी नगर", "वझिराबाद चौक", "स्टेशन रोड")
    deva_m = re.search(
        r"([\u0900-\u097F]+(?:\s+[\u0900-\u097F]+)?)\s*(?:नगर|चौक|रोड|मार्ग|कॉलनी|कॉलोनी|मोहल्ला|गल्ली|गली|गाव|गाँव|गांव|वार्ड|परिसर|तांडा|बस्ती)",
        text,
    )
    if deva_m:
        return deva_m.group(0).strip()
    deva_loc = re.search(
        r"([\u0900-\u097F]{2,}(?:\s+[\u0900-\u097F]{2,})?)\s+(?:मध्ये|येथे|जवळ|में|पर|स्थित)\b",
        text,
    )
    if deva_loc:
        return deva_loc.group(1).strip()
    if taluka and f"{taluka} Town".lower() in text.lower():
        return f"{taluka} Town"
    return taluka


def run_intake_turn(
    db: Session,
    rag: RagService,
    *,
    message: str,
    language_hint: Optional[str] = None,
    prior_draft: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Process a conversational citizen turn (voice transcript or text) and return
    a structured draft with missing_details, follow_up_question, and ready_for_confirmation.
    """
    categories = list(
        db.scalars(
            select(GrievanceCategoryMaster).order_by(GrievanceCategoryMaster.category_id)
        ).all()
    )
    cat_by_id = {c.category_id: c for c in categories}
    known_talukas = _extract_known_talukas(db)

    combined_text = message.strip()
    if prior_draft and prior_draft.get("raw_input"):
        combined_text = f"{prior_draft['raw_input']} | Citizen follow-up: {message.strip()}"

    prior_missing = list(prior_draft.get("missing_details", [])) if prior_draft else []
    is_location_followup = bool(
        prior_draft and "broad_location_taluka" in prior_missing and len(message.strip()) >= 2
    )

    lang_guess = detect_language_heuristic(combined_text, language_hint)
    taluka_hint = (
        resolve_taluka_fuzzy(message, known_talukas)
        or (prior_draft.get("broad_location_taluka") if prior_draft else None)
        or resolve_taluka_fuzzy(combined_text, known_talukas)
    )
    if not taluka_hint and is_location_followup:
        # Citizen explicitly replied to the location prompt with an unlisted town/village/area
        taluka_hint = _extract_locality_candidate(message.strip(), None) or message.strip(".,!?;। ")[:64]
    semantic_candidates = rag.suggest_categories_semantic(db, combined_text, top_k=5)

    cat_catalog_lines = "\n".join(
        f"- {c.category_id}: {c.category} / {c.subcategory} (priority={c.default_priority}, sensitive={c.sensitive})"
        for c in categories
    )
    allowed_cat_ids = ", ".join(c.category_id for c in categories)
    default_cat_id = (
        semantic_candidates[0]["category_id"]
        if semantic_candidates
        else (categories[-1].category_id if categories else "UNSPECIFIED")
    )
    candidate_hint_lines = "\n".join(
        f"- {s['category_id']} ({s['category']} / {s['subcategory']}, sim={s['similarity_score']})"
        for s in semantic_candidates
    )

    system_prompt = (
        "You are an expert multilingual district grievance intake officer fluent in Marathi, Hindi, and English.\n"
        "Convert the citizen's messy or colloquial complaint into strict JSON matching the schema:\n"
        "{\n"
        '  "language": "mr" | "hi" | "en",\n'
        f'  "category_id": "exact category_id from Category Master ({allowed_cat_ids})",\n'
        '  "confidence": 0.0 to 1.0,\n'
        '  "normalized_description": "concise factual English summary of complaint",\n'
        '  "broad_location_taluka": "matched taluka from allowed list or null if missing",\n'
        '  "broad_location_locality": "town/locality/area or null if missing",\n'
        '  "urgency": "LOW" | "MEDIUM" | "HIGH" | "CRITICAL",\n'
        '  "sentiment": "CALM" | "CONCERNED" | "FRUSTRATED" | "URGENT_DISTRESS",\n'
        '  "affected_population_estimate": integer >= 1,\n'
        '  "ai_summary": "1-sentence AI-generated draft summary written in the citizen language (Marathi Devanagari for mr, Hindi Devanagari for hi, English for en)",\n'
        '  "missing_details": ["list of missing fields if any"],\n'
        '  "follow_up_question": "question in citizen language if details missing, else confirmation prompt"\n'
        "}\n"
        f"Allowed talukas: {', '.join(known_talukas)}\n"
        f"Category Master:\n{cat_catalog_lines}\n"
        "Rules:\n"
        "- Never invent a category_id outside the Category Master list above.\n"
        "- Never reject or dismiss a grievance, determine legal liability/fault, or fabricate facts not stated by the citizen.\n"
        "- If taluka is not stated in the complaint or prior draft, set broad_location_taluka=null and include 'broad_location_taluka' in missing_details.\n"
        "- Reply with JSON only."
    )

    user_prompt = (
        f"Citizen input: {combined_text}\n"
        f"Detected language hint: {lang_guess}\n"
        f"Fuzzy taluka hint: {taluka_hint}\n"
        f"Top semantic category hints:\n{candidate_hint_lines}\n"
        f"Prior draft JSON: {prior_draft or {}}"
    )

    parsed, provider_used, model_used, err_note = llm_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema=_LLMIntakeSchema,
        temperature=0.1,
    )

    if parsed is not None and parsed.category_id in cat_by_id:
        cat = cat_by_id[parsed.category_id]
        taluka = parsed.broad_location_taluka or taluka_hint
        if taluka and taluka not in known_talukas:
            taluka = resolve_taluka_fuzzy(taluka, known_talukas) or taluka
        if not taluka and is_location_followup:
            taluka = taluka_hint
        locality = (
            parsed.broad_location_locality
            or _extract_locality_candidate(message, taluka)
            or (prior_draft.get("broad_location_locality") if prior_draft else None)
            or _extract_locality_candidate(combined_text, taluka)
        )
        missing = list(dict.fromkeys(parsed.missing_details))
        if not taluka and "broad_location_taluka" not in missing:
            missing.append("broad_location_taluka")
        if taluka and "broad_location_taluka" in missing:
            missing.remove("broad_location_taluka")
        if locality and "broad_location_locality" in missing:
            missing.remove("broad_location_locality")
        if is_location_followup and "complaint_details" in missing and len(combined_text) >= 12:
            missing.remove("complaint_details")

        ready = len(missing) == 0 and bool(taluka)
        follow_up = parsed.follow_up_question or _localized_followup(
            parsed.language, missing, parsed.normalized_description, f"{cat.category} - {cat.subcategory}", taluka
        )
        return {
            "language": parsed.language,
            "raw_input": combined_text,
            "normalized_description": parsed.normalized_description,
            "category_id": cat.category_id,
            "category": cat.category,
            "subcategory": cat.subcategory,
            "confidence": round(float(parsed.confidence), 4),
            "broad_location_taluka": taluka,
            "broad_location_locality": locality,
            "urgency": parsed.urgency,
            "sentiment": parsed.sentiment,
            "affected_population_estimate": parsed.affected_population_estimate,
            "ai_summary": f"[AI-Generated Draft] {parsed.ai_summary}",
            "missing_details": missing,
            "follow_up_question": follow_up,
            "ready_for_confirmation": ready,
            "llm_provider_used": provider_used,
            "llm_model_used": model_used,
            "llm_fallback_note": err_note,
        }

    # Deterministic semantic offline fallback when neither Ollama nor Groq is available
    top_cat = semantic_candidates[0] if semantic_candidates else None
    cat_id = top_cat["category_id"] if top_cat else default_cat_id
    cat = cat_by_id[cat_id]
    sim = float(top_cat["similarity_score"]) if top_cat else 0.45
    # Map cosine similarity into calibrated confidence [0.45..0.90]
    confidence = round(min(0.90, max(0.45, sim + 0.30)), 4)

    taluka = taluka_hint
    locality = (
        _extract_locality_candidate(message, taluka)
        or (prior_draft.get("broad_location_locality") if prior_draft else None)
        or _extract_locality_candidate(combined_text, taluka)
    )
    missing: list[str] = []
    if not taluka:
        missing.append("broad_location_taluka")
    if len(combined_text.strip()) < 10:
        missing.append("complaint_details")

    ready = len(missing) == 0 and bool(taluka)
    urgency = cat.default_priority
    if any(w in combined_text.lower() for w in ("urgent", "emergency", "danger", "threat", "तत्काळ", "तात्काळ", "तुरंत")):
        urgency = "CRITICAL" if cat.default_priority in {"HIGH", "CRITICAL"} else "HIGH"

    sentiment = "URGENT_DISTRESS" if urgency == "CRITICAL" else "CONCERNED"
    follow_up = _localized_followup(
        lang_guess, missing, combined_text, f"{cat.category} - {cat.subcategory}", taluka
    )

    if lang_guess == "mr":
        localized_summary = (
            f"[AI-Generated Draft] {cat.category} ({cat.subcategory}) बाबत तक्रार — "
            f"ठिकाण: {taluka or 'अनिश्चित तालुका'}."
        )
    elif lang_guess == "hi":
        localized_summary = (
            f"[AI-Generated Draft] {cat.category} ({cat.subcategory}) से संबंधित शिकायत — "
            f"स्थान: {taluka or 'अनिश्चित तालुका'}."
        )
    else:
        localized_summary = (
            f"[AI-Generated Draft] Potential {cat.category} ({cat.subcategory}) issue "
            f"reported in {taluka or 'unspecified taluka'}."
        )

    return {
        "language": lang_guess,
        "raw_input": combined_text,
        "normalized_description": combined_text,
        "category_id": cat.category_id,
        "category": cat.category,
        "subcategory": cat.subcategory,
        "confidence": confidence,
        "broad_location_taluka": taluka,
        "broad_location_locality": locality,
        "urgency": urgency,
        "sentiment": sentiment,
        "affected_population_estimate": 10 if urgency in {"HIGH", "CRITICAL"} else 1,
        "ai_summary": localized_summary,
        "missing_details": missing,
        "follow_up_question": follow_up,
        "ready_for_confirmation": ready,
        "llm_provider_used": provider_used,
        "llm_model_used": model_used,
        "llm_fallback_note": err_note,
    }
