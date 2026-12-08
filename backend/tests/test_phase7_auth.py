"""Phase 7 tests: Email + bcrypt + PyJWT authentication and citizen/officer role guards."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_rag_service
from app.config import settings as real_settings
from app.db.database import Base, get_db
from app.db.models import User
from app.db.seed import seed_database
from app.main import app
from app.services.rag import RagService


@pytest.fixture(scope="module")
def auth_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("phase7_auth")
    db_file = tmp / "test_phase7.db"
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
    enforced_settings = replace(real_settings, auth_required=True)

    with patch("app.services.auth.settings", enforced_settings):
        with TestClient(app) as client:
            yield client, TestingSession
    app.dependency_overrides.clear()


def test_bcrypt_register_login_and_role_guards(auth_client):
    client, SessionCls = auth_client

    # 1. Unauthenticated access must fail with 401 when auth_required=True
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/grievances/my").status_code == 401
    assert client.get("/api/grievances").status_code == 401

    # 2. Register citizen account with email + password
    reg_res = client.post(
        "/api/auth/register",
        json={
            "name": "Meera Patil",
            "email": "meera.patil@example.com",
            "password": "StrongPassword123",
        },
    )
    assert reg_res.status_code == 201, reg_res.text
    reg_data = reg_res.json()
    assert reg_data["user"]["role"] == "citizen"
    assert reg_data["user"]["email"] == "meera.patil@example.com"
    citizen_token = reg_data["access_token"]

    # Verify bcrypt hash stored in SQLite (not plaintext)
    with SessionCls() as db:
        user_row = db.scalar(select(User).where(User.email == "meera.patil@example.com"))
        assert user_row is not None
        assert user_row.password_hash.startswith("$2")
        assert "StrongPassword123" not in user_row.password_hash

    # Duplicate email rejected cleanly
    dup_res = client.post(
        "/api/auth/register",
        json={
            "name": "Duplicate",
            "email": "meera.patil@example.com",
            "password": "StrongPassword123",
        },
    )
    assert dup_res.status_code == 409

    # Wrong password rejected with 401
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "meera.patil@example.com", "password": "WrongPassword"},
    )
    assert bad_login.status_code == 401

    citizen_headers = {"Authorization": f"Bearer {citizen_token}"}

    # 3. Citizen can fetch /auth/me and submit a complaint
    me_res = client.get("/api/auth/me", headers=citizen_headers)
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "meera.patil@example.com"

    proc_res = client.post(
        "/api/agents/process",
        headers=citizen_headers,
        json={
            "raw_input": "Streetlight broken in Bhokar main square.",
            "language": "en",
            "category_id": "C009",
            "normalized_description": "Streetlight broken in Bhokar main square.",
            "confidence": 0.91,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Main Square",
            "urgency": "MEDIUM",
            "affected_population_estimate": 15,
            "citizen_confirmed": True,
        },
    )
    assert proc_res.status_code == 201, proc_res.text
    ref_no = proc_res.json()["grievance"]["reference_number"]

    # Citizen sees their own complaint under /api/grievances/my
    my_res = client.get("/api/grievances/my", headers=citizen_headers)
    assert my_res.status_code == 200
    assert any(g["reference_number"] == ref_no for g in my_res.json())

    # 4. Citizen must receive 403 Forbidden on officer-only endpoints
    assert client.get("/api/grievances", headers=citizen_headers).status_code == 403
    assert (
        client.patch(
            f"/api/grievances/{ref_no}/status",
            headers=citizen_headers,
            json={"status": "In Progress", "reasoning": "Citizen attempt"},
        ).status_code
        == 403
    )
    assert client.get("/api/analytics/bottlenecks", headers=citizen_headers).status_code == 403

    # 5. Seeded officer login succeeds and accesses officer endpoints
    off_login = client.post(
        "/api/auth/login",
        json={"email": "officer@civic.gov.in", "password": "Officer@123"},
    )
    assert off_login.status_code == 200, off_login.text
    off_data = off_login.json()
    assert off_data["user"]["role"] == "officer"
    officer_headers = {"Authorization": f"Bearer {off_data['access_token']}"}

    assert client.get("/api/grievances", headers=officer_headers).status_code == 200
    upd_res = client.patch(
        f"/api/grievances/{ref_no}/status",
        headers=officer_headers,
        json={
            "status": "In Progress",
            "actor": "HUMAN_OFFICER:officer",
            "reasoning": "Field crew scheduled.",
        },
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["status"] == "In Progress"

    # 6. Public trace endpoint works WITHOUT authentication (jury / incognito access)
    pub_res = client.get(f"/api/traces/{ref_no}")
    assert pub_res.status_code == 200, pub_res.text
    pub_data = pub_res.json()
    assert pub_data["reference_number"] == ref_no
    assert pub_data["is_identity_hiding"] is False
    assert pub_data["broad_location_locality"] == "Main Square"
    assert len(pub_data["audit_logs"]) >= 1
    assert len(pub_data["work_orders"]) == 1
    assert "citizen_contact_masked" not in pub_data

    # 7. Sensitive identity_hiding ticket redacts PII and street locality on public trace
    sens_res = client.post(
        "/api/agents/process",
        headers=citizen_headers,
        json={
            "raw_input": "Threat near private residence lane 4.",
            "language": "en",
            "category_id": "C026",
            "normalized_description": "Threat near private residence lane 4.",
            "confidence": 0.92,
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Secret Street Lane 4",
            "citizen_name": "Confidential Citizen",
            "citizen_contact": "secret@example.com",
            "urgency": "CRITICAL",
            "affected_population_estimate": 2,
            "citizen_confirmed": True,
        },
    )
    assert sens_res.status_code == 201, sens_res.text
    sens_ref = sens_res.json()["grievance"]["reference_number"]

    sens_pub = client.get(f"/api/traces/{sens_ref}")
    assert sens_pub.status_code == 200, sens_pub.text
    sens_data = sens_pub.json()
    assert sens_data["is_identity_hiding"] is True
    assert sens_data["broad_location_locality"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
    assert sens_data["citizen_name_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
    assert "Secret Street Lane 4" not in str(sens_data)
    assert "secret@example.com" not in str(sens_data)
    assert "Confidential Citizen" not in str(sens_data)
