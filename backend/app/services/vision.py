"""Image complaint service: EXIF GPS extraction, reverse geocoding, EXIF stripping, and Vision LLM assessment."""

from __future__ import annotations

import base64
import io
import logging
import uuid
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from PIL import ExifTags, Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.intake_agent import (
    _localized_followup,
    detect_language_heuristic,
)
from app.agents.llm import llm_client
from app.config import settings
from app.db.models import GrievanceCategoryMaster
from app.services.rag import RagService, _extract_known_talukas, resolve_taluka_fuzzy

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB


class _VisionAssessmentSchema(BaseModel):
    category_id: str = ""
    confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    normalized_description: str
    visual_observation: str
    visible_location_text: Optional[str] = None
    urgency: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    sentiment: Literal["CALM", "CONCERNED", "FRUSTRATED", "URGENT_DISTRESS"] = "CONCERNED"
    affected_population_estimate: int = Field(default=10, ge=1)


def _rational_to_float(val: Any) -> float:
    if isinstance(val, tuple) and len(val) == 2 and val[1]:
        return float(val[0]) / float(val[1])
    return float(val)


def _dms_to_decimal(dms: Any, ref: str) -> Optional[float]:
    try:
        if len(dms) != 3:
            return None
        deg = _rational_to_float(dms[0])
        minutes = _rational_to_float(dms[1])
        seconds = _rational_to_float(dms[2])
        decimal = deg + (minutes / 60.0) + (seconds / 3600.0)
        if str(ref).upper() in {"S", "W"}:
            decimal = -abs(decimal)
        return round(decimal, 6)
    except Exception:
        return None


def extract_exif_gps(image_bytes: bytes) -> Optional[tuple[float, float]]:
    """Extract decimal (latitude, longitude) from photo EXIF GPSInfo IFD if present."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            exif = img.getexif()
            if not exif:
                return None

            gps_ifd: dict[Any, Any] = {}
            try:
                gps_ifd = dict(exif.get_ifd(ExifTags.IFD.GPSInfo))
            except Exception:
                raw_gps = exif.get(34853)
                if isinstance(raw_gps, dict):
                    gps_ifd = raw_gps

            if not gps_ifd:
                return None

            lat_vals = gps_ifd.get(2)
            lat_ref = gps_ifd.get(1, "N")
            lon_vals = gps_ifd.get(4)
            lon_ref = gps_ifd.get(3, "E")
            if not lat_vals or not lon_vals:
                return None

            lat = _dms_to_decimal(lat_vals, str(lat_ref))
            lon = _dms_to_decimal(lon_vals, str(lon_ref))
            if lat is None or lon is None:
                return None
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                return None
            return (lat, lon)
    except Exception as exc:
        logger.debug("EXIF GPS extraction skipped: %s", exc)
        return None


def reverse_geocode_coords(
    lat: float,
    lng: float,
    known_talukas: list[str],
) -> tuple[Optional[str], Optional[str]]:
    """
    Reverse geocode EXIF (lat, lng) via OpenStreetMap Nominatim into (taluka, locality).
    Never raises offline; returns (None, None) if unreachable.
    """
    if not settings.reverse_geocode_enabled:
        return (None, None)
    try:
        resp = httpx.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"format": "jsonv2", "lat": lat, "lon": lng, "addressdetails": 1},
            headers={"User-Agent": "CivicGrievancePortal/1.0"},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return (None, None)
        data = resp.json()
        addr = data.get("address", {}) if isinstance(data, dict) else {}

        locality_candidates = [
            addr.get("suburb"),
            addr.get("neighbourhood"),
            addr.get("village"),
            addr.get("town"),
            addr.get("road"),
            addr.get("city"),
        ]
        locality = next((str(x).strip() for x in locality_candidates if x), None)

        taluka_candidates = [
            addr.get("county"),
            addr.get("city_district"),
            addr.get("state_district"),
            addr.get("town"),
            addr.get("city"),
        ]
        matched_taluka: Optional[str] = None
        for cand in taluka_candidates:
            if not cand:
                continue
            cand_str = str(cand).strip()
            fuzzy = resolve_taluka_fuzzy(cand_str, known_talukas, score_cutoff=75)
            if fuzzy:
                matched_taluka = fuzzy
                break
        if not matched_taluka:
            # Fall back to raw administrative subdivision if outside known list
            matched_taluka = next(
                (str(x).strip() for x in taluka_candidates if x),
                None,
            )
        return (matched_taluka, locality)
    except Exception as exc:
        logger.warning("Reverse geocode failed (offline fallback): %s", exc)
        return (None, None)


def save_sanitized_image(image_bytes: bytes, original_filename: str) -> tuple[str, str]:
    """
    Validate and re-encode image without EXIF metadata into UPLOAD_DIR.
    Returns (saved_filename, mime_type).
    """
    if not image_bytes:
        raise ValueError("Empty image upload provided")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds 10 MB limit")

    ext = Path(original_filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        ext = ".jpg"

    upload_root = Path(settings.upload_dir)
    upload_root.mkdir(parents=True, exist_ok=True)

    with Image.open(io.BytesIO(image_bytes)) as raw_img:
        img = ImageOps.exif_transpose(raw_img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        # Resize very large mobile camera photos for fast storage & vision inference
        img.thumbnail((1600, 1600))

        out_buf = io.BytesIO()
        if ext == ".png":
            img.save(out_buf, format="PNG", optimize=True)
            mime_type = "image/png"
        elif ext == ".webp":
            img.save(out_buf, format="WEBP", quality=85)
            mime_type = "image/webp"
        else:
            if img.mode != "RGB":
                img = img.convert("RGB")
            ext = ".jpg"
            img.save(out_buf, format="JPEG", quality=85)
            mime_type = "image/jpeg"

    clean_bytes = out_buf.getvalue()
    filename = f"IMG-{uuid.uuid4().hex[:12].upper()}{ext}"
    (upload_root / filename).write_bytes(clean_bytes)
    return (filename, mime_type)


def analyze_complaint_image(
    db: Session,
    rag: RagService,
    *,
    image_bytes: bytes,
    filename: str = "photo.jpg",
    caption: Optional[str] = None,
    language_hint: Optional[str] = None,
) -> dict[str, Any]:
    """
    Extract EXIF GPS location, reverse-geocode into taluka/locality, strip EXIF,
    and run Vision LLM + RAG grounding to classify the civic grievance from the image.
    """
    categories = list(
        db.scalars(
            select(GrievanceCategoryMaster).order_by(GrievanceCategoryMaster.category_id)
        ).all()
    )
    cat_by_id = {c.category_id: c for c in categories}
    known_talukas = _extract_known_talukas(db)

    coords = extract_exif_gps(image_bytes)
    lat: Optional[float] = coords[0] if coords else None
    lng: Optional[float] = coords[1] if coords else None

    saved_filename, mime_type = save_sanitized_image(image_bytes, filename)
    sanitized_bytes = (Path(settings.upload_dir) / saved_filename).read_bytes()
    b64_img = base64.b64encode(sanitized_bytes).decode("ascii")

    caption_clean = (caption or "").strip()
    lang = detect_language_heuristic(caption_clean, language_hint)

    exif_taluka: Optional[str] = None
    exif_locality: Optional[str] = None
    location_source = "none"
    if lat is not None and lng is not None:
        exif_taluka, exif_locality = reverse_geocode_coords(lat, lng, known_talukas)
        location_source = "exif_gps_geocoded" if exif_taluka else "exif_gps_coords"

    cat_catalog_lines = "\n".join(
        f"- {c.category_id}: {c.category} / {c.subcategory} (priority={c.default_priority}, sensitive={c.sensitive})"
        for c in categories
    )
    allowed_ids = ", ".join(c.category_id for c in categories)
    default_cid = categories[-1].category_id if categories else "C028"

    system_prompt = (
        "You are an expert civic grievance visual triage assistant.\n"
        "Inspect the uploaded photo (and optional citizen caption) and output strict JSON:\n"
        "{\n"
        f'  "category_id": "exact category_id from Category Master ({allowed_ids})",\n'
        '  "confidence": 0.0 to 1.0,\n'
        '  "normalized_description": "concise factual description of the civic issue visible in the photo",\n'
        '  "visual_observation": "1-sentence objective summary of what is visible (mark uncertain details clearly)",\n'
        '  "visible_location_text": "any readable street sign, ward board, or landmark in the photo, else null",\n'
        '  "urgency": "LOW" | "MEDIUM" | "HIGH" | "CRITICAL",\n'
        '  "sentiment": "CALM" | "CONCERNED" | "FRUSTRATED" | "URGENT_DISTRESS",\n'
        '  "affected_population_estimate": integer >= 1\n'
        "}\n"
        f"Category Master:\n{cat_catalog_lines}\n"
        "Rules:\n"
        "- Never reject a complaint, determine legal liability/fault, or invent unseen facts.\n"
        "- If the photo is blurry or unrelated to civic issues, set confidence <= 0.55 so a human officer verifies it.\n"
        "- Reply with JSON only."
    )
    user_prompt = (
        f"Optional citizen caption: {caption_clean or '(none - image only)'}\n"
        f"Known talukas: {', '.join(known_talukas)}"
    )

    parsed, provider_used, model_used, err_note = llm_client.generate_vision_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        image_base64=b64_img,
        mime_type=mime_type,
        schema=_VisionAssessmentSchema,
        temperature=0.1,
    )

    if parsed is not None:
        # Use RAG to refine category if model returned an unrecognized ID
        rag_cands = rag.suggest_categories_semantic(
            db, f"{parsed.normalized_description} {parsed.visual_observation}", top_k=3
        )
        cid = (
            parsed.category_id
            if parsed.category_id in cat_by_id
            else (rag_cands[0]["category_id"] if rag_cands else default_cid)
        )
        cat = cat_by_id[cid]
        conf = round(float(parsed.confidence), 4)
        norm_desc = parsed.normalized_description.strip()
        if caption_clean:
            norm_desc = f"{norm_desc} (Citizen note: {caption_clean})"
        vis_assessment = f"[AI-Generated Visual Assessment • Unverified] {parsed.visual_observation}"
        urgency = parsed.urgency
        sentiment = parsed.sentiment
        pop_est = parsed.affected_population_estimate
        visible_loc = parsed.visible_location_text
    else:
        # Safe offline fallback when no vision model is running
        rag_cands = rag.suggest_categories_semantic(
            db, caption_clean or "civic infrastructure issue photo", top_k=3
        )
        cid = rag_cands[0]["category_id"] if rag_cands else default_cid
        cat = cat_by_id[cid]
        conf = 0.48
        norm_desc = caption_clean or "Photo complaint submitted (awaiting officer visual inspection)."
        vis_assessment = (
            "[AI-Generated Visual Assessment • Unverified] Photo saved with EXIF metadata stripped; "
            "vision model unavailable offline — routed for human officer inspection."
        )
        urgency = cat.default_priority
        sentiment = "CONCERNED"
        pop_est = 1
        visible_loc = None

    taluka = (
        exif_taluka
        or resolve_taluka_fuzzy(caption_clean, known_talukas)
        or (resolve_taluka_fuzzy(visible_loc, known_talukas) if visible_loc else None)
    )
    locality = (
        exif_locality
        or visible_loc
        or (f"GPS ({lat:.5f}, {lng:.5f})" if lat is not None and lng is not None else None)
    )

    missing: list[str] = []
    if not taluka:
        missing.append("broad_location_taluka")

    ready = len(missing) == 0 and bool(taluka)
    follow_up = _localized_followup(
        lang,
        missing,
        norm_desc,
        f"{cat.category} - {cat.subcategory}",
        taluka,
    )

    return {
        "attachment_filename": saved_filename,
        "attachment_url": f"/api/attachments/{saved_filename}",
        "exif_gps_found": lat is not None and lng is not None,
        "latitude": lat,
        "longitude": lng,
        "location_source": location_source,
        "broad_location_taluka": taluka,
        "broad_location_locality": locality,
        "language": lang,
        "category_id": cat.category_id,
        "category": cat.category,
        "subcategory": cat.subcategory,
        "confidence": conf,
        "urgency": urgency,
        "sentiment": sentiment,
        "affected_population_estimate": pop_est,
        "normalized_description": norm_desc,
        "ai_summary": vis_assessment,
        "ai_image_assessment": vis_assessment,
        "missing_details": missing,
        "follow_up_question": follow_up,
        "ready_for_confirmation": ready,
        "vision_provider_used": provider_used,
        "vision_model_used": model_used,
        "vision_fallback_note": err_note,
    }
