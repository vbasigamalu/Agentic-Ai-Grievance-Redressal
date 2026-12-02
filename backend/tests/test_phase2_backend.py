"""Phase 2 verification tests: DB joins, mock backend endpoints, audit logger, and Langfuse hello trace."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.db.database import Base, get_db
from app.db.seed import seed_database
from app.main import app
from app.services.audit import AI_ACTOR


@pytest.fixture()
def client(tmp_path):
    db_file = tmp_path / "test_grievance.db"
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

    with TestingSession() as db:
        seed_database(db)

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_seeded_reference_and_history_endpoints(client: TestClient):
    cats = client.get("/api/categories").json()
    depts = client.get("/api/departments").json()
    hist = client.get("/api/grievances/history?limit=10").json()
    assert len(cats) == 30
    assert len(depts) == 20
    assert len(hist) == 10

    sensitive_cats = client.get("/api/categories?sensitive=true").json()
    assert {c["category_id"] for c in sensitive_cats} == {"C010", "C017", "C018", "C026", "C030"}


def test_create_work_order_audit_and_sensitive_protection(client: TestClient):
    # 1. Create routine grievance (C003 - Pipeline leakage)
    res = client.post(
        "/api/grievances",
        json={
            "language": "mr",
            "raw_input": "Bhokar madhe pipeline futli aahe",
            "normalized_description": "Water pipeline leaking near Bhokar Town main road.",
            "category_id": "C003",
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "citizen_name": "Ramesh Demo",
            "citizen_contact": "9876543210",
            "affected_population_estimate": 40,
        },
    )
    assert res.status_code == 201
    routine = res.json()
    ref = routine["reference_number"]
    assert routine["status"] == "Submitted"
    assert routine["department_id"] == "D002"
    assert routine["is_sensitive"] is False
    assert routine["citizen_contact_masked"] == "***3210"

    # 2. Dispatch work order + mock webhook + simulated notifications
    wo_res = client.post(
        "/api/work-orders",
        json={
            "reference_number": ref,
            "actor": AI_ACTOR,
            "model_or_agent": "action-router-v1",
            "reasoning": "Routine water leakage routed to D002.",
        },
    )
    assert wo_res.status_code == 201
    wo = wo_res.json()
    assert wo["mock_webhook_id"] == "MOCK-WEBHOOK-D002"
    assert wo["webhook_status"] == "DELIVERED_MOCK"

    notifs = client.get(f"/api/notifications?grievance_id={routine['id']}").json()
    assert {n["channel"] for n in notifs} == {"EMAIL_SIM", "WHATSAPP_SIM"}

    # 3. Create sensitive + identity-hiding grievance (C017)
    sens_res = client.post(
        "/api/grievances",
        json={
            "language": "hi",
            "raw_input": "Mahila suraksha sambandhit samasya",
            "normalized_description": "Confidential women-safety concern reported in Nanded.",
            "category_id": "C017",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad Street 4",
            "citizen_name": "Confidential User",
            "citizen_contact": "secret@example.invalid",
        },
    )
    assert sens_res.status_code == 201
    sens = sens_res.json()
    assert sens["is_sensitive"] is True
    assert sens["is_identity_hiding"] is True
    assert sens["status"] == "Pending Human Review"
    assert sens["citizen_name_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
    assert sens["citizen_contact_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
    assert sens["broad_location_locality"] == "[BROAD_AREA_ONLY]"

    # 4. AI_SYSTEM must NEVER auto-close sensitive grievance
    blocked = client.patch(
        f"/api/grievances/{sens['reference_number']}/status",
        json={
            "status": "Closed",
            "actor": AI_ACTOR,
            "reasoning": "Attempted AI closure",
        },
    )
    assert blocked.status_code == 403

    # 5. Human officer CAN update sensitive grievance + citizen can reopen
    human_ok = client.patch(
        f"/api/grievances/{sens['reference_number']}/status",
        json={
            "status": "Resolved",
            "resolution_text": "Handled by authorized Women Support Cell officer.",
            "actor": "HUMAN_OFFICER:wcd_01",
            "reasoning": "Verified resolution after protected follow-up.",
        },
    )
    assert human_ok.status_code == 200
    assert human_ok.json()["resolution_actor"] == "HUMAN_OFFICER:wcd_01"

    reopen = client.post(
        f"/api/grievances/{sens['reference_number']}/reopen",
        json={"reason": "Follow-up assistance still needed.", "actor": "CITIZEN"},
    )
    assert reopen.status_code == 200
    assert reopen.json()["status"] == "Disputed"
    assert reopen.json()["dispute_count"] == 1

    # 6. Audit logs clearly separate AI_SYSTEM vs HUMAN_OFFICER vs CITIZEN
    audits = client.get("/api/audit-logs").json()
    actors = {a["actor"] for a in audits}
    assert AI_ACTOR in actors
    assert "HUMAN_OFFICER:wcd_01" in actors
    assert "CITIZEN" in actors


def test_langfuse_hello_world_endpoint(client: TestClient):
    res = client.post("/api/observability/hello", json={"message": "phase-2-check"})
    assert res.status_code == 200
    body = res.json()
    if body["mode"] == "local_dry_run":
        assert body["trace_id"].startswith("hf-hello-")
    else:
        assert body["mode"] == "langfuse_live"
        assert len(body["trace_id"]) >= 8
    assert len(body["spans"]) == 2
