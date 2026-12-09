"""Image complaint service: EXIF GPS extraction, reverse geocoding, EXIF stripping, and Vision LLM assessment."""

from __future__ import annotations

import base64
import io
import logging
import uuid
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.intake_agent import (
    _localized_followup,
    detect_language_heuristic,
)
from app.agents.llm import llm_client
from app.config import settings
from app.db.models import Grievance, GrievanceCategoryMaster
from app.services.rag import RagService, _extract_known_talukas, resolve_taluka_fuzzy

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

_AI_METADATA_SIGNATURES = (
    "stable diffusion",
    "automatic1111",
    "comfyui",
    "invokeai",
    "novelai",
    "fooocus",
    "sdxl",
    "midjourney",
    "dall-e",
    "dall·e",
    "trainedalgorithmicmedia",
    "compositewithtrainedalgorithmicmedia",
    "made with google ai",
    "google ai",
    "synthid",
    "adobe firefly",
    "generative fill",
    "bing image creator",
    "ideogram",
    "leonardo.ai",
    "playground ai",
    "civitai",
    "gpt-image",
)
_EDITING_SOFTWARE_SIGNATURES = (
    "photoshop",
    "gimp",
    "canva",
    "snapseed",
    "picsart",
    "lightroom",
    "facetune",
    "pixlr",
)
_AI_TYPICAL_DIMENSIONS = {
    (512, 512),
    (768, 768),
    (1024, 1024),
    (1024, 1792),
    (1792, 1024),
    (896, 1152),
    (1152, 896),
    (1344, 768),
    (768, 1344),
    (1536, 1024),
    (1024, 1536),
    (1408, 768),
    (768, 1408),
}
_DEGENERATE_HASHES = {"0000000000000000", "ffffffffffffffff"}


class _VisionAssessmentSchema(BaseModel):
    category_id: str = ""
    confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    normalized_description: str
    visual_observation: str
    visible_location_text: Optional[str] = None
    urgency: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    sentiment: Literal["CALM", "CONCERNED", "FRUSTRATED", "URGENT_DISTRESS"] = "CONCERNED"
    affected_population_estimate: int = Field(default=10, ge=1)
    is_real_camera_photo: Optional[bool] = None
    suspected_ai_generated: bool = False
    suspected_edited_or_screenshot: bool = False
    authenticity_reason: Optional[str] = None


def compute_image_dhash(image_bytes: bytes) -> Optional[str]:
    """Compute a 64-bit perceptual difference hash (dHash) for duplicate/reuse fraud checks."""
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_bytes)) as img:
            gray = ImageOps.exif_transpose(img).convert("L")
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            small = gray.resize((9, 8), resampling)
            pixels = list(
                small.get_flattened_data()
                if hasattr(small, "get_flattened_data")
                else small.getdata()
            )
        bits = 0
        for row in range(8):
            offset = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
        return f"{bits:016x}"
    except Exception as exc:
        logger.debug("dHash computation skipped: %s", exc)
        return None


def compute_saved_image_dhash(filename: Optional[str]) -> Optional[str]:
    """Compute perceptual dHash from an already-saved file inside UPLOAD_DIR."""
    if not filename:
        return None
    safe_name = Path(filename).name
    if safe_name != filename or ".." in filename:
        return None
    target = (Path(settings.upload_dir) / safe_name).resolve()
    if not target.is_file():
        return None
    try:
        return compute_image_dhash(target.read_bytes())
    except Exception:
        return None


def _hamming_distance_hex(h1: str, h2: str) -> int:
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except Exception:
        return 64


def find_reused_image_reference(
    db: Session,
    phash: Optional[str],
    *,
    max_distance: int = 4,
) -> Optional[str]:
    """Return reference_number of a prior ticket sharing the same/near-identical photo."""
    if not phash or phash in _DEGENERATE_HASHES:
        return None
    rows = db.execute(
        select(Grievance.reference_number, Grievance.image_phash)
        .where(Grievance.image_phash.is_not(None))
        .order_by(Grievance.id.desc())
    ).all()
    for ref_no, prior_hash in rows:
        if not prior_hash or prior_hash in _DEGENERATE_HASHES:
            continue
        if _hamming_distance_hex(phash, prior_hash) <= max_distance:
            return ref_no
    return None


def inspect_image_authenticity(
    db: Session,
    image_bytes: bytes,
    *,
    has_gps_exif: bool,
) -> dict[str, Any]:
    """Inspect pre-strip image metadata, C2PA/PNG chunks, camera EXIF, dimensions, and reuse."""
    text_blobs: list[str] = []
    camera_make_model: Optional[str] = None
    has_camera_exif = has_gps_exif
    width = 0
    height = 0

    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            for k, v in (img.info or {}).items():
                if isinstance(v, (str, bytes)):
                    val = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v
                    text_blobs.append(f"{k}: {val}")
            exif = img.getexif()
            if exif:
                make = str(exif.get(271) or "").strip()
                model = str(exif.get(272) or "").strip()
                dt_orig = str(exif.get(36867) or "").strip()
                if make or model:
                    camera_make_model = " ".join(x for x in (make, model) if x)
                    has_camera_exif = True
                elif dt_orig:
                    has_camera_exif = True
                for tag_id in (270, 271, 272, 305, 315, 33432):
                    val = exif.get(tag_id)
                    if val:
                        text_blobs.append(str(val))
    except Exception as exc:
        logger.debug("Metadata forensic read partial/skipped: %s", exc)

    head_chunk = image_bytes[:262144].decode("latin-1", errors="ignore")
    tail_chunk = image_bytes[-65536:].decode("latin-1", errors="ignore") if len(image_bytes) > 65536 else ""
    combined_meta = "\n".join(text_blobs + [head_chunk, tail_chunk]).lower()

    ai_metadata_hits = [sig for sig in _AI_METADATA_SIGNATURES if sig in combined_meta]
    if "steps:" in combined_meta and "sampler:" in combined_meta and "negative prompt:" in combined_meta:
        ai_metadata_hits.append("stable-diffusion-parameters")

    editing_software_hits = [sig for sig in _EDITING_SOFTWARE_SIGNATURES if sig in combined_meta]
    ai_dimension_suspect = (width, height) in _AI_TYPICAL_DIMENSIONS and not has_camera_exif

    dhash = compute_image_dhash(image_bytes)
    reused_from_reference = find_reused_image_reference(db, dhash)

    return {
        "has_camera_exif": has_camera_exif,
        "camera_make_model": camera_make_model,
        "ai_metadata_hits": list(dict.fromkeys(ai_metadata_hits)),
        "editing_software_hits": list(dict.fromkeys(editing_software_hits)),
        "ai_dimension_suspect": ai_dimension_suspect,
        "dimensions": (width, height),
        "dhash": dhash,
        "reused_from_reference": reused_from_reference,
    }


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
        from PIL import ExifTags, Image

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
        import httpx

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

    from PIL import Image, ImageOps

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

    forensics = inspect_image_authenticity(
        db,
        image_bytes,
        has_gps_exif=(lat is not None and lng is not None),
    )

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
        '  "affected_population_estimate": integer >= 1,\n'
        '  "is_real_camera_photo": true/false (whether photo appears genuine real-world camera photo),\n'
        '  "suspected_ai_generated": true/false (true if synthetic textures, AI artifacts, distorted signs/hands/wires, CGI, or AI watermark visible),\n'
        '  "suspected_edited_or_screenshot": true/false (true if screenshot frame, meme/overlay text, stock watermark, or heavy digital editing visible),\n'
        '  "authenticity_reason": "1 concise sentence explaining visual authenticity signals or null"\n'
        "}\n"
        f"Category Master:\n{cat_catalog_lines}\n"
        "Rules:\n"
        "- Never reject a complaint, determine legal liability/fault, or invent unseen facts.\n"
        "- Carefully evaluate if the image looks AI-generated, CGI, heavily edited, or a screenshot of another screen.\n"
        "- If the photo is blurry, synthetic, edited, or unrelated to civic issues, set confidence <= 0.55 so a human officer verifies it.\n"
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
        vision_is_real = parsed.is_real_camera_photo
        vision_suspected_ai = bool(parsed.suspected_ai_generated)
        vision_suspected_edited = bool(parsed.suspected_edited_or_screenshot)
        vision_auth_reason = parsed.authenticity_reason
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
        vision_is_real = None
        vision_suspected_ai = False
        vision_suspected_edited = False
        vision_auth_reason = None

    # Fuse forensic metadata + perceptual hash reuse + Vision LLM authenticity verdict
    auth_signals: list[str] = []
    if forensics["ai_metadata_hits"]:
        auth_signals.append(
            f"AI generator provenance metadata detected ({', '.join(forensics['ai_metadata_hits'])})"
        )
    if forensics["reused_from_reference"]:
        auth_signals.append(
            f"Near-identical image already submitted under {forensics['reused_from_reference']}"
        )
    if forensics["editing_software_hits"]:
        auth_signals.append(
            f"Image editing software tag detected ({', '.join(forensics['editing_software_hits'])})"
        )
    if forensics["ai_dimension_suspect"]:
        w, h = forensics["dimensions"]
        auth_signals.append(
            f"Exact AI-standard output resolution ({w}x{h}) with no camera EXIF"
        )
    if vision_suspected_ai:
        auth_signals.append(
            vision_auth_reason or "Vision model flagged synthetic/AI-generated visual artifacts"
        )
    elif vision_suspected_edited:
        auth_signals.append(
            vision_auth_reason or "Vision model flagged digital editing, watermark, or screen-capture"
        )
    elif vision_auth_reason:
        auth_signals.append(vision_auth_reason)

    if forensics["ai_metadata_hits"] or vision_suspected_ai or (
        forensics["ai_dimension_suspect"] and vision_is_real is False
    ):
        auth_status = "SUSPECTED_AI_GENERATED"
        fraud_risk = "HIGH"
    elif forensics["reused_from_reference"]:
        auth_status = "SUSPICIOUS_REUSED"
        fraud_risk = "HIGH"
    elif (
        forensics["editing_software_hits"]
        or vision_suspected_edited
        or forensics["ai_dimension_suspect"]
    ):
        auth_status = "SUSPICIOUS_EDITED"
        fraud_risk = "MEDIUM"
    elif forensics["has_camera_exif"] or vision_is_real is True:
        auth_status = "VERIFIED_CAMERA"
        fraud_risk = "LOW"
        if forensics["camera_make_model"]:
            auth_signals.append(f"Camera EXIF present ({forensics['camera_make_model']})")
        elif forensics["has_camera_exif"]:
            auth_signals.append("Camera GPS/capture EXIF present before privacy strip")
    else:
        auth_status = "UNVERIFIED_NO_EXIF"
        fraud_risk = "LOW"
        auth_signals.append(
            "No camera EXIF found (common for WhatsApp/compressed photos; officer check advised)"
        )

    if fraud_risk in {"MEDIUM", "HIGH"}:
        conf = round(min(conf, 0.58), 4)
        vis_assessment = f"{vis_assessment} [Authenticity Check: {auth_status} ({fraud_risk} risk)]"

    auth_notes = "; ".join(dict.fromkeys(auth_signals)) if auth_signals else None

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
        "image_authenticity_status": auth_status,
        "image_fraud_risk": fraud_risk,
        "image_authenticity_notes": auth_notes,
        "reused_from_reference": forensics["reused_from_reference"],
        "missing_details": missing,
        "follow_up_question": follow_up,
        "ready_for_confirmation": ready,
        "vision_provider_used": provider_used,
        "vision_model_used": model_used,
        "vision_fallback_note": err_note,
    }
