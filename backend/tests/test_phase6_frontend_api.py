"""Phase 6 tests: grievance list filters, identity-hiding masking in list responses, and outbound webhook safety."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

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
        assert "Line crew dispatched." in sent["body"]

