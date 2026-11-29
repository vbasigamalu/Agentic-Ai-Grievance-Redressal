"""Phase 5 tests: duplicate clustering (both failure modes), priority, SLA pre-breach alerts, bottlenecks, and dispute loop."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_rag_service
from app.db.database import Base, get_db
from app.db.seed import seed_database
from app.main import app
from app.services.priority import compute_holistic_priority
from app.services.rag import RagService


@pytest.fixture(scope="module")
def intel_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("phase5")
    db_file = tmp / "test_phase5.db"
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

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_rag_service] = lambda: rag_svc
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


def test_duplicate_grouping_and_both_failure_modes(intel_client: TestClient):
    # 1. First water pipe leak in Bhokar Town
    r1 = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Main road water pipeline leaking in Bhokar Town",
            "language": "en",
            "category_id": "C003",
            "normalized_description": "Continuous water leakage from damaged pipeline near Bhokar Town market.",
            "confidence": 0.91,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "citizen_contact": "9900000001",
            "urgency": "HIGH",
            "affected_population_estimate": 40,
            "citizen_confirmed": True,
        },
    )
    assert r1.status_code == 201
    ref1 = r1.json()["grievance"]["reference_number"]
    g1_id = r1.json()["grievance"]["id"]

    # 2. Second similar water pipe leak in Bhokar Town -> MUST group into one incident, keeping distinct ref IDs
    r2 = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Bhokar Town bazaar road water pipe broken and water flowing",
            "language": "en",
            "category_id": "C003",
            "normalized_description": "Broken water pipeline leaking near Bhokar Town market road.",
            "confidence": 0.89,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "citizen_contact": "9900000002",
            "urgency": "HIGH",
            "affected_population_estimate": 40,
            "citizen_confirmed": True,
        },
    )
    assert r2.status_code == 201
    b2 = r2.json()
    ref2 = b2["grievance"]["reference_number"]
    g2_id = b2["grievance"]["id"]
    assert ref1 != ref2
    assert b2["duplicate_group"]["grouped"] is True
    inc_code = b2["duplicate_group"]["incident_code"]
    member_refs = {m["reference_number"] for m in b2["duplicate_group"]["members"]}
    assert {ref1, ref2} <= member_refs

    # Both citizens retain individual notifications
    n1 = intel_client.get(f"/api/notifications?grievance_id={g1_id}").json()
    n2 = intel_client.get(f"/api/notifications?grievance_id={g2_id}").json()
    assert len(n1) >= 2 and len(n2) >= 2

    # 3. Failure Mode 1: Same place (Bhokar Town), DIFFERENT issue (streetlight C009 vs tap/water C003)
    diff_issue = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Two streetlights off in Bhokar Town",
            "language": "en",
            "category_id": "C009",
            "normalized_description": "Streetlights not working on lane in Bhokar Town.",
            "confidence": 0.90,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "urgency": "MEDIUM",
            "citizen_confirmed": True,
        },
    )
    assert diff_issue.status_code == 201
    assert diff_issue.json()["duplicate_group"]["grouped"] is False

    # 4. Failure Mode 2: Same issue (water leak C003), DIFFERENT place (Kinwat vs Bhokar)
    diff_place = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Water pipeline leaking near Kinwat Town",
            "language": "en",
            "category_id": "C003",
            "normalized_description": "Continuous water leakage from damaged pipeline near Kinwat Town.",
            "confidence": 0.91,
            "broad_location_taluka": "Kinwat",
            "broad_location_locality": "Kinwat Town",
            "urgency": "HIGH",
            "citizen_confirmed": True,
        },
    )
    assert diff_place.status_code == 201
    assert diff_place.json()["duplicate_group"]["grouped"] is False

    # 5. Officer confirms suggested duplicate cluster
    conf = intel_client.patch(
        f"/api/duplicate-groups/{inc_code}/confirm",
        json={"confirmation_status": "Confirmed", "officer_actor": "HUMAN_OFFICER:sup_01"},
    )
    assert conf.status_code == 200
    assert conf.json()["confirmation_status"] == "Confirmed"


def test_holistic_priority_uses_severity_urgency_population_not_count():
    small_pop = compute_holistic_priority(
        severity_label="HIGH", urgency="HIGH", affected_population_estimate=1
    )
    large_pop = compute_holistic_priority(
        severity_label="HIGH", urgency="HIGH", affected_population_estimate=100
    )
    disputed = compute_holistic_priority(
        severity_label="HIGH", urgency="HIGH", affected_population_estimate=1, dispute_count=1
    )
    assert large_pop["priority_score"] > small_pop["priority_score"]
    assert disputed["priority_score"] > small_pop["priority_score"]


def test_predictive_sla_alert_fires_before_breach_and_bottlenecks(intel_client: TestClient):
    # Create an open grievance with confidence < threshold so it remains Pending Human Review (sla_days=3)
    res = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Water pipe leak near Hadgaon",
            "language": "en",
            "category_id": "C003",
            "normalized_description": "Water pipeline leaking near Hadgaon bus stand.",
            "confidence": 0.60,
            "broad_location_taluka": "Hadgaon",
            "broad_location_locality": "Hadgaon Town",
            "urgency": "HIGH",
            "citizen_confirmed": True,
        },
    )
    assert res.status_code == 201
    g = res.json()["grievance"]
    assert g["status"] == "Pending Human Review"
    assert g["sla_days"] == 3

    # Simulate checking at +2.2 days (BEFORE 3-day SLA deadline!)
    future_check = datetime.now(timezone.utc) + timedelta(days=2, hours=5)
    scan = intel_client.post(
        "/api/alerts/scan",
        json={"reference_now": future_check.isoformat()},
    )
    assert scan.status_code == 200
    assert scan.json()["new_alerts_created"] >= 1

    alerts = intel_client.get("/api/alerts").json()
    g_alerts = [a for a in alerts if a["grievance_id"] == g["id"]]
    assert any(a["alert_type"] in {"P90_RISK", "APPROACHING_BREACH"} for a in g_alerts)
    assert all(a["elapsed_days"] < g["sla_days"] for a in g_alerts if a["alert_type"] in {"P90_RISK", "APPROACHING_BREACH"})

    # Gap 1 check: pre-emptive escalation webhook + simulated supervisor Email/WhatsApp dispatched
    deliveries = intel_client.get(
        f"/api/webhooks/deliveries?grievance_ref={g['reference_number']}"
    ).json()
    assert any(d["status"] == "RECEIVED_MOCK_ESCALATION" for d in deliveries)

    notifs = intel_client.get(f"/api/notifications?grievance_id={g['id']}").json()
    assert any(n["subject"].startswith("[ESCALATION:") for n in notifs)
    assert any(n["recipient_masked"].startswith("SUPERVISOR:") for n in notifs)

    # Gap 2 check: periodic background scanner helper executes cleanly
    from app.main import run_periodic_sla_scan_once

    bg_summary = run_periodic_sla_scan_once()
    assert "scanned_open_count" in bg_summary
    assert "new_alerts_created" in bg_summary

    bottlenecks = intel_client.get("/api/analytics/bottlenecks")
    assert bottlenecks.status_code == 200
    b_body = bottlenecks.json()
    assert len(b_body["department_bottlenecks"]) == 20
    assert len(b_body["high_risk_categories"]) == 10
    assert "p75_days" in b_body["high_risk_categories"][0]
    assert "p90_days" in b_body["high_risk_categories"][0]


def test_dispute_loop_automatically_reopens_and_confirm_closes(intel_client: TestClient):
    # Create an auto-resolved routine ticket
    res = intel_client.post(
        "/api/agents/process",
        json={
            "raw_input": "Park bench broken in Umri Town",
            "language": "en",
            "category_id": "C016",
            "normalized_description": "Broken seating in public park at Umri Town.",
            "confidence": 0.92,
            "broad_location_taluka": "Umri",
            "broad_location_locality": "Umri Town",
            "urgency": "LOW",
            "citizen_confirmed": True,
        },
    )
    assert res.status_code == 201
    g = res.json()["grievance"]
    ref = g["reference_number"]
    assert g["status"] == "Auto-Resolved"
    orig_prio = g["priority_score"]

    # Citizen disputes -> automatically reopens
    disp = intel_client.post(
        f"/api/grievances/{ref}/dispute",
        json={"reason": "Seating is still broken on site.", "actor": "CITIZEN"},
    )
    assert disp.status_code == 200
    reopened = disp.json()
    assert reopened["status"] == "Disputed"
    assert reopened["dispute_count"] == 1
    assert reopened["resolved_at"] is None
    assert reopened["resolution_actor"] == "NOT_RESOLVED"
    assert reopened["priority_score"] > orig_prio

    # After human resolves, citizen confirms satisfaction -> Closed
    intel_client.patch(
        f"/api/grievances/{ref}/status",
        json={
            "status": "Resolved",
            "resolution_text": "Park benches replaced.",
            "actor": "HUMAN_OFFICER:mun_01",
            "reasoning": "Field repair verified.",
        },
    )
    conf = intel_client.post(
        f"/api/grievances/{ref}/confirm-resolution",
        json={"actor": "CITIZEN", "feedback": "Satisfied"},
    )
    assert conf.status_code == 200
    assert conf.json()["status"] == "Closed"
