"""Phase 6 tests: grievance list filters, identity-hiding masking in list responses, and outbound webhook safety."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import ExifTags, Image
from PIL.TiffImagePlugin import IFDRational
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_rag_service
from app.db.database import Base, get_db
from app.db.seed import seed_database
from app.main import app
from app.services.rag import RagService
from app.services.webhook_dispatcher import dispatch_external_webhook


@pytest.fixture(scope="module")
def phase6_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("phase6")
    db_file = tmp / "test_phase6.db"
    chroma_dir = tmp / "chroma_db"

    test_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(test_engine, "connect")
    def _fk_on(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.close()

    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, future=True)
    Base.metadata.create_all(bind=test_engine)

    rag_svc = RagService(persist_dir=str(chroma_dir))
    with TestingSession() as db:
        seed_database(db)
        rag_svc.index_from_db(db)

    def _override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_rag_service] = lambda: rag_svc
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_grievances_list_filters_and_identity_hiding(phase6_client: TestClient):
    # Create one routine ticket (C002) and one identity-hiding sensitive ticket (C027)
    routine_resp = phase6_client.post(
        "/api/agents/process",
        json={
            "raw_input": "No water supply in Shivaji Nagar, Bhokar for 3 days.",
            "language": "en",
            "category_id": "C002",
            "normalized_description": "No water supply in Shivaji Nagar, Bhokar.",
            "confidence": 0.92,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Shivaji Nagar",
            "citizen_name": "Ramesh Deshmukh",
            "citizen_contact": "ramesh@example.com",
            "urgency": "HIGH",
            "affected_population_estimate": 50,
            "citizen_confirmed": True,
        },
    )
    assert routine_resp.status_code == 201, routine_resp.text

    sensitive_resp = phase6_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Confidential medical-service access concern near Wardha Road, Nanded.",
            "language": "en",
            "category_id": "C030",
            "normalized_description": "Confidential medical-service access concern.",
            "confidence": 0.91,
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "House 42 Wardha Road",
            "citizen_name": "Secret Whistleblower",
            "citizen_contact": "whistleblower@secret.org",
            "urgency": "HIGH",
            "affected_population_estimate": 1,
            "citizen_confirmed": True,
        },
    )
    assert sensitive_resp.status_code == 201, sensitive_resp.text

    # Filter by taluka + category_id
    bhokar_list = phase6_client.get("/api/grievances?taluka=Bhokar&category_id=C002")
    assert bhokar_list.status_code == 200
    bhokar_rows = bhokar_list.json()
    assert len(bhokar_rows) >= 1
    assert all(r["broad_location_taluka"] == "Bhokar" and r["category_id"] == "C002" for r in bhokar_rows)

    # Filter sensitive=true and verify identity_hiding redaction in list response
    sens_list = phase6_client.get("/api/grievances?sensitive=true")
    assert sens_list.status_code == 200
    sens_rows = sens_list.json()
    assert len(sens_rows) >= 1
    serialized = str(sens_rows)
    assert "Secret Whistleblower" not in serialized
    assert "whistleblower@secret.org" not in serialized
    assert "House 42 Wardha Road" not in serialized
    assert any(r["citizen_contact_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]" for r in sens_rows)


def test_outbound_webhook_dispatcher_redacts_identity_hiding():
    mock_resp = MagicMock()
    mock_resp.status_code = 200

    with patch("app.services.webhook_dispatcher.settings") as mock_settings, patch(
        "app.services.webhook_dispatcher.httpx.post", return_value=mock_resp
    ) as mock_post:
        mock_settings.external_webhook_url = "http://localhost:3000/api/notify"

        ok = dispatch_external_webhook(
            to="whistleblower@secret.org",
            subject="[GRV-1] Sensitive Update",
            body="Pending Human Review",
            reference_number="GRV-1",
            is_identity_hiding=True,
            is_simulated=False,
        )
        assert ok is True
        mock_post.assert_called_once()
        sent_json = mock_post.call_args.kwargs["json"]
        assert sent_json["to"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
        assert sent_json["is_simulated"] is True
        assert sent_json["is_identity_hiding"] is True


def test_status_update_dispatches_email_webhook_and_preserves_masking(phase6_client: TestClient):
    with patch("app.services.webhook_dispatcher.settings") as mock_settings, patch(
        "app.services.webhook_dispatcher.httpx.post"
    ) as mock_post:
        mock_settings.external_webhook_url = "http://localhost:3000/api/notify"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        # 1. Create a routine ticket with a real email
        create_resp = phase6_client.post(
            "/api/agents/process",
            json={
                "raw_input": "Broken streetlight in Mukhed main road.",
                "language": "en",
                "category_id": "C009",
                "normalized_description": "Broken streetlight in Mukhed main road.",
                "confidence": 0.90,
                "broad_location_taluka": "Mukhed",
                "broad_location_locality": "Main Road",
                "citizen_name": "Anita Kulkarni",
                "citizen_contact": "anita.kulkarni@example.com",
                "urgency": "MEDIUM",
                "affected_population_estimate": 10,
                "citizen_confirmed": True,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        ref_no = create_resp.json()["grievance"]["reference_number"]
        assert "citizen_contact_delivery" not in create_resp.json()["grievance"]
        assert mock_post.call_count >= 1

        mock_post.reset_mock()

        # 2. Officer updates status -> citizen receives status update webhook to unmasked email
        upd_resp = phase6_client.patch(
            f"/api/grievances/{ref_no}/status",
            json={
                "status": "In Progress",
                "resolution_text": "Line crew dispatched.",
                "actor": "HUMAN_OFFICER:supervisor",
                "reasoning": "Technician assigned to replace bulb.",
            },
        )
        assert upd_resp.status_code == 200, upd_resp.text
        upd_data = upd_resp.json()
        assert upd_data["status"] == "In Progress"
        assert "citizen_contact_delivery" not in upd_data
        assert upd_data["citizen_contact_masked"] == "an***@example.com"

        mock_post.assert_called_once()
        sent = mock_post.call_args.kwargs["json"]
        assert sent["to"] == "anita.kulkarni@example.com"
        assert sent["event_type"] == "STATUS_UPDATED"
        assert sent["is_simulated"] is False
        assert "In Progress" in sent["subject"]
        assert sent["body"].startswith("Dear Anita Kulkarni,")
        assert "Warm regards,\nCivic Grievance Redressal Desk" in sent["body"]
        assert "Line crew dispatched." in sent["body"]

        from app.services.webhook_dispatcher import format_citizen_email

        redacted_body = format_citizen_email(
            reference_number="GRV-SECRET-1",
            event_type="GRIEVANCE_CREATED",
            status="Pending Human Review",
            citizen_name="Secret Whistleblower",
            is_identity_hiding=True,
        )
        assert redacted_body.startswith("Dear Citizen,")
        assert "Secret Whistleblower" not in redacted_body

        # 3. Sensitive + identity_hiding complaint (C017) with real citizen email still sends
        # a private receipt directly to citizen while keeping DB/API fields & locality redacted
        mock_post.reset_mock()
        sens_create = phase6_client.post(
            "/api/agents/process",
            json={
                "raw_input": "Women safety harassment concern near Malegaon Road, Nanded.",
                "language": "en",
                "category_id": "C017",
                "normalized_description": "Women safety harassment concern near Malegaon Road.",
                "confidence": 0.95,
                "broad_location_taluka": "Nanded",
                "broad_location_locality": "Malegaon Road",
                "citizen_name": "Priya Protected",
                "citizen_contact": "priya.private@example.com",
                "urgency": "CRITICAL",
                "affected_population_estimate": 1,
                "citizen_confirmed": True,
            },
        )
        assert sens_create.status_code == 201, sens_create.text
        sg = sens_create.json()["grievance"]
        assert sg["is_identity_hiding"] is True
        assert sg["citizen_name_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
        assert sg["citizen_contact_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
        assert "citizen_contact_delivery" not in sg

        mock_post.assert_called_once()
        sens_sent = mock_post.call_args.kwargs["json"]
        assert sens_sent["to"] == "priya.private@example.com"
        assert sens_sent["citizen_self_receipt"] is True
        assert sens_sent["is_simulated"] is False
        assert sens_sent["is_identity_hiding"] is True
        assert sens_sent["body"].startswith("Dear Citizen,")
        assert "Priya Protected" not in sens_sent["body"]
        assert sens_sent["extra"]["locality"] == "[REDACTED]"

        # 4. Officer updates status on the sensitive complaint -> citizen STILL receives status email privately
        mock_post.reset_mock()
        sens_upd = phase6_client.patch(
            f"/api/grievances/{sg['reference_number']}/status",
            json={
                "status": "In Progress",
                "resolution_text": "Women safety cell patrol assigned.",
                "actor": "HUMAN_OFFICER:supervisor",
                "reasoning": "Assigned field officer for priority review.",
            },
        )
        assert sens_upd.status_code == 200, sens_upd.text
        assert sens_upd.json()["status"] == "In Progress"
        mock_post.assert_called_once()
        sens_upd_sent = mock_post.call_args.kwargs["json"]
        assert sens_upd_sent["to"] == "priya.private@example.com"
        assert sens_upd_sent["event_type"] == "STATUS_UPDATED"
        assert sens_upd_sent["citizen_self_receipt"] is True
        assert sens_upd_sent["is_simulated"] is False
        assert sens_upd_sent["body"].startswith("Dear Citizen,")
        assert "In Progress" in sens_upd_sent["body"]
        assert "Women safety cell patrol assigned." in sens_upd_sent["body"]
        assert "Priya Protected" not in sens_upd_sent["body"]


def _make_jpeg_with_gps(lat_deg: int = 19, lat_min: int = 8, lat_sec: float = 17.88,
                        lon_deg: int = 77, lon_min: int = 19, lon_sec: float = 15.6) -> bytes:
    img = Image.new("RGB", (64, 64), color=(120, 160, 200))
    exif = Image.Exif()
    exif[ExifTags.IFD.GPSInfo] = {
        1: "N",
        2: (IFDRational(lat_deg), IFDRational(lat_min), IFDRational(int(lat_sec * 100), 100)),
        3: "E",
        4: (IFDRational(lon_deg), IFDRational(lon_min), IFDRational(int(lon_sec * 100), 100)),
    }
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def test_image_exif_gps_stripping_vision_and_identity_hiding(phase6_client: TestClient, tmp_path):
    from app.services.vision import _VisionAssessmentSchema, extract_exif_gps

    raw_jpeg = _make_jpeg_with_gps()
    coords = extract_exif_gps(raw_jpeg)
    assert coords is not None
    assert abs(coords[0] - 19.1383) < 0.01
    assert abs(coords[1] - 77.3210) < 0.01

    mock_parsed = _VisionAssessmentSchema(
        category_id="C001",
        confidence=0.89,
        normalized_description="Deep pothole on main road visible in photo.",
        visual_observation="Large damaged road pothole filled with water.",
        visible_location_text=None,
        urgency="HIGH",
        sentiment="CONCERNED",
        affected_population_estimate=25,
    )

    from app.config import settings as real_settings

    test_settings = replace(real_settings, upload_dir=str(tmp_path))

    with patch("app.services.vision.settings", test_settings), patch(
        "app.api.routes.settings", test_settings
    ), patch(
        "app.services.vision.reverse_geocode_coords", return_value=("Bhokar", "Station Road")
    ), patch(
        "app.services.vision.llm_client.generate_vision_structured",
        return_value=(mock_parsed, "ollama", "qwen2.5vl:7b", None),
    ):
        resp = phase6_client.post(
            "/api/intake/analyze-image",
            files={"image": ("road.jpg", raw_jpeg, "image/jpeg")},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["exif_gps_found"] is True
        assert abs(data["latitude"] - 19.1383) < 0.01
        assert data["broad_location_taluka"] == "Bhokar"
        assert data["broad_location_locality"] == "Station Road"
        assert data["category_id"] == "C001"
        assert data["ready_for_confirmation"] is True
        assert "[AI-Generated Visual Assessment • Unverified]" in data["ai_image_assessment"]

        # Saved file MUST have EXIF stripped
        saved_file = tmp_path / data["attachment_filename"]
        assert saved_file.is_file()
        assert extract_exif_gps(saved_file.read_bytes()) is None

        # Attachment fetch endpoint serves the sanitized image
        img_get = phase6_client.get(data["attachment_url"])
        assert img_get.status_code == 200

    # Identity-hiding (C030) MUST redact photo GPS coordinates
    sens_submit = phase6_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Photo complaint under confidential health access category.",
            "language": "en",
            "category_id": "C030",
            "normalized_description": "Confidential health access photo issue.",
            "confidence": 0.90,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Station Road",
            "attachment_filename": data["attachment_filename"],
            "ai_image_assessment": data["ai_image_assessment"],
            "image_gps_lat": data["latitude"],
            "image_gps_lng": data["longitude"],
            "citizen_confirmed": True,
        },
    )
    assert sens_submit.status_code == 201, sens_submit.text
    g = sens_submit.json()["grievance"]
    assert g["is_identity_hiding"] is True
    assert g["image_gps_lat"] is None
    assert g["image_gps_lng"] is None
    assert g["attachment_filename"] == data["attachment_filename"]


def test_tts_speak_summary_endpoint_and_voice_selection(phase6_client: TestClient):
    from unittest.mock import AsyncMock
    from app.services.tts import sanitize_summary_for_speech, select_voice

    assert sanitize_summary_for_speech("[AI-Generated Draft] Water leak in Bhokar.") == "Water leak in Bhokar."
    assert select_voice("पाणी पुरवठा बंद आहे.", "mr") == "mr-IN-AarohiNeural"
    assert select_voice("सड़क पर गड्ढा है।", "hi") == "hi-IN-SwaraNeural"
    assert select_voice("Water pipe broken in Bhokar.", "mr") == "en-IN-NeerjaNeural"

    with patch(
        "app.api.routes.synthesize_summary_speech",
        new=AsyncMock(return_value=b"ID3-FAKE-MP3-BYTES"),
    ) as mock_synth:
        resp = phase6_client.post(
            "/api/intake/speak",
            json={"text": "[AI-Generated Draft] Water pipe broken in Bhokar.", "language": "en"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "audio/mpeg"
        assert resp.content == b"ID3-FAKE-MP3-BYTES"
        mock_synth.assert_awaited_once()


def _make_textured_png(ai_comment: str | None = None) -> bytes:
    from PIL import PngImagePlugin

    img = Image.new("RGB", (64, 64))
    for y in range(64):
        for x in range(64):
            img.putpixel((x, y), ((x * 7 + y * 3) % 256, (x * 5 + y * 11) % 256, (x + y * 13) % 256))
    buf = BytesIO()
    if ai_comment:
        meta = PngImagePlugin.PngInfo()
        meta.add_text("parameters", ai_comment)
        img.save(buf, format="PNG", pnginfo=meta)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def test_ai_generated_and_reused_image_detection_holds_for_human_review(
    phase6_client: TestClient, tmp_path
):
    from app.config import settings as real_settings
    from app.services.vision import _VisionAssessmentSchema

    test_settings = replace(real_settings, upload_dir=str(tmp_path))

    # 1. AI-generated metadata signature -> SUSPECTED_AI_GENERATED (HIGH risk) + Policy Gate Hold
    ai_png = _make_textured_png("pothole road\nSteps: 20, Sampler: Euler a, ComfyUI")
    high_conf_parsed = _VisionAssessmentSchema(
        category_id="C001",
        confidence=0.95,
        normalized_description="Damaged road pothole.",
        visual_observation="Synthetic-looking asphalt crater.",
        visible_location_text=None,
        urgency="HIGH",
        sentiment="CONCERNED",
        affected_population_estimate=20,
        is_real_camera_photo=False,
        suspected_ai_generated=True,
        authenticity_reason="Plastic lighting texture typical of generative AI.",
    )

    with patch("app.services.vision.settings", test_settings), patch(
        "app.api.routes.settings", test_settings
    ), patch(
        "app.services.vision.llm_client.generate_vision_structured",
        return_value=(high_conf_parsed, "ollama", "qwen2.5vl:7b", None),
    ):
        res_ai = phase6_client.post(
            "/api/intake/analyze-image",
            files={"image": ("fake_ai.png", ai_png, "image/png")},
            data={"caption": "Road damage in Bhokar"},
        )
        assert res_ai.status_code == 200, res_ai.text
        ai_data = res_ai.json()
        assert ai_data["image_authenticity_status"] == "SUSPECTED_AI_GENERATED"
        assert ai_data["image_fraud_risk"] == "HIGH"
        assert ai_data["confidence"] <= 0.58
        assert "AI generator provenance" in (ai_data["image_authenticity_notes"] or "")

        proc_ai = phase6_client.post(
            "/api/agents/process",
            json={
                "raw_input": "Road damage in Bhokar",
                "language": "en",
                "category_id": "C001",
                "normalized_description": ai_data["normalized_description"],
                "confidence": 0.95,  # Even if caller passes high confidence, Policy Gate must hold!
                "broad_location_taluka": "Bhokar",
                "broad_location_locality": "Main Road",
                "attachment_filename": ai_data["attachment_filename"],
                "ai_image_assessment": ai_data["ai_image_assessment"],
                "image_authenticity_status": ai_data["image_authenticity_status"],
                "image_fraud_risk": ai_data["image_fraud_risk"],
                "image_authenticity_notes": ai_data["image_authenticity_notes"],
                "citizen_confirmed": True,
            },
        )
        assert proc_ai.status_code == 201, proc_ai.text
        proc_json = proc_ai.json()
        assert proc_json["grievance"]["status"] == "Pending Human Review"
        assert "RULE_IMAGE_AUTHENTICITY_HOLD" in proc_json["policy_decision"]["policy_rule_applied"]
        assert proc_json["grievance"]["image_authenticity_status"] == "SUSPECTED_AI_GENERATED"

    # 2. Reusing the same photo on another complaint -> SUSPICIOUS_REUSED (HIGH risk)
    reused_png = _make_textured_png(None)
    normal_parsed = _VisionAssessmentSchema(
        category_id="C001",
        confidence=0.91,
        normalized_description="Road damage photo.",
        visual_observation="Road damage visible.",
        visible_location_text=None,
        urgency="MEDIUM",
        sentiment="CONCERNED",
        affected_population_estimate=10,
        is_real_camera_photo=True,
        suspected_ai_generated=False,
    )
    with patch("app.services.vision.settings", test_settings), patch(
        "app.api.routes.settings", test_settings
    ), patch(
        "app.services.vision.llm_client.generate_vision_structured",
        return_value=(normal_parsed, "ollama", "qwen2.5vl:7b", None),
    ):
        res_dup = phase6_client.post(
            "/api/intake/analyze-image",
            files={"image": ("reupload.png", reused_png, "image/png")},
            data={"caption": "Another fake road complaint in Bhokar"},
        )
        assert res_dup.status_code == 200, res_dup.text
        dup_data = res_dup.json()
        assert dup_data["image_authenticity_status"] == "SUSPICIOUS_REUSED"
        assert dup_data["image_fraud_risk"] == "HIGH"
        assert dup_data["reused_from_reference"] == proc_json["grievance"]["reference_number"]

        proc_dup = phase6_client.post(
            "/api/agents/process",
            json={
                "raw_input": "Duplicate photo fraud test in Bhokar",
                "language": "en",
                "category_id": "C001",
                "normalized_description": dup_data["normalized_description"],
                "confidence": 0.91,
                "broad_location_taluka": "Bhokar",
                "broad_location_locality": "Main Road",
                "attachment_filename": dup_data["attachment_filename"],
                "ai_image_assessment": dup_data["ai_image_assessment"],
                "image_authenticity_status": dup_data["image_authenticity_status"],
                "image_fraud_risk": dup_data["image_fraud_risk"],
                "image_authenticity_notes": dup_data["image_authenticity_notes"],
                "citizen_confirmed": True,
            },
        )
        assert proc_dup.status_code == 201, proc_dup.text
        assert proc_dup.json()["grievance"]["status"] == "Pending Human Review"
        assert "RULE_IMAGE_AUTHENTICITY_HOLD" in proc_dup.json()["policy_decision"]["policy_rule_applied"]



