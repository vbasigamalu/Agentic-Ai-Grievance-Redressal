"""Phase 4 verification tests: Intake Agent, Policy Gate, LangGraph pipeline, STT, LLM fallback."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_rag_service
from app.agents.llm import UnifiedLLMClient
from app.db.database import Base, get_db
from app.db.models import GrievanceCategoryMaster, WebhookDelivery
from app.db.seed import seed_database
from app.main import app
from app.services.policy_gate import evaluate_policy_gate
from app.services.rag import RagService


@pytest.fixture(scope="module")
def agent_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("phase4")
    db_file = tmp / "test_phase4.db"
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
        yield tc, TestingSession
    app.dependency_overrides.clear()


def test_deterministic_policy_gate_invariants(agent_client):
    _, SessionCls = agent_client
    with SessionCls() as db:
        cats = {
            c.category_id: c
            for c in db.scalars(select(GrievanceCategoryMaster)).all()
        }

    # Sensitive categories must NEVER auto-resolve even at 0.99 confidence
    for cid in ("C010", "C017", "C018", "C026", "C030"):
        dec = evaluate_policy_gate(cats[cid], confidence=0.99, confidence_threshold=0.75)
        assert dec.decision == "HUMAN_REVIEW"
        assert dec.auto_resolve_allowed is False
        assert dec.initial_status == "Pending Human Review"
        assert dec.redact_identity is True
        assert dec.policy_rule_applied.startswith("RULE_SENSITIVE_HOLD")

    # Low confidence on routine category must route to human review
    low_dec = evaluate_policy_gate(cats["C003"], confidence=0.55, confidence_threshold=0.75)
    assert low_dec.decision == "HUMAN_REVIEW"
    assert low_dec.auto_resolve_allowed is False
    assert low_dec.policy_rule_applied.startswith("RULE_LOW_CONFIDENCE_HOLD")

    # High confidence on non-sensitive category permits automated workflow
    ok_dec = evaluate_policy_gate(cats["C003"], confidence=0.91, confidence_threshold=0.75)
    assert ok_dec.decision == "AUTO_RESOLVE"
    assert ok_dec.auto_resolve_allowed is True
    assert ok_dec.policy_rule_applied.startswith("RULE_ALLOW_AUTO_WORKFLOW")


def test_conversational_intake_missing_details_and_confirmation_gate(agent_client):
    client, _ = agent_client

    # Turn 1: Missing location in Marathi -> must ask follow-up and NOT be ready
    t1 = client.post(
        "/api/intake/turn",
        json={"message": "माझ्या गल्लीत पाण्याची पाईप फुटली आहे", "language_hint": "mr"},
    )
    assert t1.status_code == 200
    d1 = t1.json()
    assert d1["language"] == "mr"
    assert "broad_location_taluka" in d1["missing_details"]
    assert d1["ready_for_confirmation"] is False
    assert d1["follow_up_question"]

    # Turn 2: Citizen provides taluka -> draft becomes ready for confirmation
    t2 = client.post(
        "/api/intake/turn",
        json={"message": "Bhokar Town, Bhokar", "prior_draft": d1},
    )
    assert t2.status_code == 200
    d2 = t2.json()
    assert d2["broad_location_taluka"] == "Bhokar"
    assert d2["ready_for_confirmation"] is True

    # Processing without citizen_confirmed=True must be rejected
    unconfirmed = client.post(
        "/api/agents/process",
        json={
            "raw_input": d2["raw_input"],
            "language": d2["language"],
            "category_id": "C003",
            "normalized_description": "Water pipeline leaking in Bhokar Town.",
            "confidence": 0.92,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "citizen_confirmed": False,
        },
    )
    assert unconfirmed.status_code == 400


def test_langgraph_end_to_end_routine_and_sensitive_flows(agent_client):
    client, SessionCls = agent_client

    # 1. Routine automated flow (C003, confidence=0.92)
    routine_res = client.post(
        "/api/agents/process",
        json={
            "raw_input": "Bhokar Town madhe main road var pani pipe futla aahe",
            "language": "mr",
            "category_id": "C003",
            "normalized_description": "Continuous water pipeline leakage near Bhokar Town main road.",
            "confidence": 0.92,
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "citizen_name": "Asha Citizen",
            "citizen_contact": "9811223344",
            "urgency": "HIGH",
            "affected_population_estimate": 50,
            "citizen_confirmed": True,
        },
    )
    assert routine_res.status_code == 201
    r_body = routine_res.json()
    g_routine = r_body["grievance"]
    assert g_routine["status"] == "Auto-Resolved"
    assert g_routine["department_id"] == "D002"
    assert r_body["policy_decision"]["decision"] == "AUTO_RESOLVE"
    assert len(r_body["retrieved_evidence"]["results"]) == 5
    assert r_body["retrieved_evidence"]["evidence_only"] is True
    assert len(r_body["trace"]["spans"]) == 6
    assert [s["name"] for s in r_body["trace"]["spans"]] == [
        "01_intake_agent.multilingual_and_vision",
        "02_rag_agent.historical_precedent_retrieval",
        "03_policy_agent.deterministic_category_gate",
        "04_decision_agent.prioritize_and_route",
        "05_action_agent.work_order_and_notify",
        "06_intelligence_agent.duplicate_and_sla_monitor",
    ]
    assert len(r_body["trace"]["conversation"]) == 6
    for turn in r_body["trace"]["conversation"]:
        assert turn["reasoning"]
        assert turn["from"] and turn["to"]
        assert turn["message"]
        assert isinstance(turn["attributes"], dict) and len(turn["attributes"]) >= 3

    # 2. Sensitive + Identity-Hiding flow (C017, even at 0.99 confidence!)
    sens_res = client.post(
        "/api/agents/process",
        json={
            "raw_input": "CONFIDENTIAL women safety harassment complaint in Vazirabad Nanded",
            "language": "en",
            "category_id": "C017",
            "normalized_description": "Confidential women safety concern near Vazirabad.",
            "confidence": 0.99,
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad Lane 3",
            "citizen_name": "Priya Protected",
            "citizen_contact": "priya.private@example.invalid",
            "urgency": "CRITICAL",
            "affected_population_estimate": 1,
            "citizen_confirmed": True,
        },
    )
    assert sens_res.status_code == 201
    s_body = sens_res.json()
    g_sens = s_body["grievance"]
    assert g_sens["status"] == "Pending Human Review"
    assert g_sens["is_sensitive"] is True
    assert g_sens["is_identity_hiding"] is True
    assert g_sens["resolution_actor"] == "NOT_RESOLVED"
    assert g_sens["citizen_name_masked"] == "[REDACTED_IDENTITY_HIDING_POLICY]"
    assert g_sens["broad_location_locality"] == "[BROAD_AREA_ONLY]"
    assert s_body["policy_decision"]["decision"] == "HUMAN_REVIEW"
    assert "RULE_SENSITIVE_HOLD" in g_sens["policy_rule_applied"]

    # Confirm outbound mock webhook stripped locality for identity_hiding=True
    with SessionCls() as db:
        delivery = db.scalar(
            select(WebhookDelivery).where(
                WebhookDelivery.grievance_ref == g_sens["reference_number"]
            )
        )
        assert delivery is not None
        assert '"locality": "[REDACTED]"' in delivery.payload_json
        assert "Priya Protected" not in delivery.payload_json


def test_llm_ollama_to_groq_fallback_and_stt_endpoint(agent_client):
    client, _ = agent_client

    # Test Ollama failure -> Groq automatic failover
    from pydantic import BaseModel

    class DummyOut(BaseModel):
        ok: bool

    with (
        patch("app.agents.llm.settings") as mock_settings,
        patch("app.agents.llm.OpenAI") as mock_openai,
    ):
        mock_settings.llm_provider = "ollama"
        mock_settings.llm_fallback_provider = "groq"
        mock_settings.ollama_base_url = "http://localhost:11434/v1"
        mock_settings.ollama_model = "qwen2.5:7b"
        mock_settings.groq_api_key = "test-groq-key"
        mock_settings.groq_base_url = "https://api.groq.com/openai/v1"
        mock_settings.groq_model = "llama-3.3-70b-versatile"
        mock_settings.llm_timeout_seconds = 10

        ollama_client = MagicMock()
        ollama_client.chat.completions.create.side_effect = ConnectionError("Ollama down")

        groq_resp = MagicMock()
        groq_resp.choices = [MagicMock(message=MagicMock(content='{"ok": true}'))]
        groq_client = MagicMock()
        groq_client.chat.completions.create.return_value = groq_resp

        mock_openai.side_effect = [ollama_client, groq_client]

        parsed, prov, model, _ = UnifiedLLMClient().generate_structured(
            system_prompt="sys",
            user_prompt="usr",
            schema=DummyOut,
        )
        assert parsed is not None and parsed.ok is True
        assert prov == "groq"
        assert model == "llama-3.3-70b-versatile"

    # Test Whisper STT endpoint (empty rejected, valid mocked audio transcribed)
    empty_res = client.post(
        "/api/intake/transcribe",
        files={"audio": ("empty.webm", b"", "audio/webm")},
    )
    assert empty_res.status_code == 400

    with patch("app.api.routes.transcribe_audio_bytes") as mock_stt:
        mock_stt.return_value = {
            "text": "Bhokar madhe nala block zala aahe",
            "language": "mr",
            "provider_used": "local_faster_whisper",
            "model_used": "small",
        }
        ok_res = client.post(
            "/api/intake/transcribe",
            files={"audio": ("voice.webm", b"fake-webm-bytes", "audio/webm")},
            data={"language_hint": "mr"},
        )
        assert ok_res.status_code == 200
        assert ok_res.json()["provider_used"] == "local_faster_whisper"


def test_hindi_marathi_devanagari_location_and_no_followup_loop(agent_client):
    client, _ = agent_client

    # 1. Marathi sentence with Devanagari taluka + locality should resolve immediately
    mr_res = client.post(
        "/api/intake/turn",
        json={"message": "भोकर शिवाजी नगर मध्ये गेल्या तीन दिवसांपासून पाणी येत नाही", "language_hint": "mr"},
    )
    assert mr_res.status_code == 200
    mr_body = mr_res.json()
    assert mr_body["broad_location_taluka"] == "Bhokar"
    assert mr_body["ready_for_confirmation"] is True

    # 2. Hindi complaint missing location -> follow-up with Devanagari or unlisted village NEVER loops
    t1 = client.post(
        "/api/intake/turn",
        json={"message": "मेरे इलाके में पानी नहीं आ रहा है", "language_hint": "hi"},
    )
    assert t1.status_code == 200
    b1 = t1.json()
    assert b1["ready_for_confirmation"] is False
    assert "broad_location_taluka" in b1["missing_details"]

    # Reply with Devanagari taluka -> resolved immediately
    t2_known = client.post(
        "/api/intake/turn",
        json={"message": "हदगाव", "language_hint": "hi", "prior_draft": b1},
    )
    assert t2_known.status_code == 200
    b2_known = t2_known.json()
    assert b2_known["broad_location_taluka"] == "Hadgaon"
    assert b2_known["ready_for_confirmation"] is True

    # Reply with an unlisted Hindi village/mohalla -> accepted on turn 2 without infinite loop
    t2_unlisted = client.post(
        "/api/intake/turn",
        json={"message": "रामपुर मोहल्ला", "language_hint": "hi", "prior_draft": b1},
    )
    assert t2_unlisted.status_code == 200
    b2_unlisted = t2_unlisted.json()
    assert b2_unlisted["broad_location_taluka"] == "रामपुर मोहल्ला"
    assert b2_unlisted["ready_for_confirmation"] is True


def test_groq_whisper_turbo_primary_and_localized_summary(agent_client):
    from dataclasses import replace
    from app.config import settings as real_settings
    from app.services.stt import transcribe_audio_bytes

    groq_settings = replace(
        real_settings,
        groq_api_key="test-groq-key",
        stt_primary="auto",
        whisper_mode="groq",
        groq_stt_model="whisper-large-v3-turbo",
    )
    mock_resp = MagicMock()
    mock_resp.text = "भोकर मध्ये पाणी येत नाही"
    mock_resp.language = "marathi"
    mock_client = MagicMock()
    mock_client.audio.transcriptions.create.return_value = mock_resp

    with (
        patch("app.services.stt.settings", groq_settings),
        patch("app.services.stt.OpenAI", return_value=mock_client),
    ):
        res = transcribe_audio_bytes(b"fake-webm", filename="voice.webm", language_hint="mr")
        assert res["provider_used"] == "groq_whisper"
        assert res["model_used"] == "whisper-large-v3-turbo"
        assert res["language"] == "mr"
        assert "भोकर" in res["text"]
        call_kw = mock_client.audio.transcriptions.create.call_args.kwargs
        assert call_kw["model"] == "whisper-large-v3-turbo"
        assert call_kw["language"] == "mr"
        assert "पाणी" in call_kw["prompt"]

    # Localized Marathi summary check
    client, _ = agent_client
    mr_turn = client.post(
        "/api/intake/turn",
        json={"message": "भोकर मध्ये पाणी येत नाही", "language_hint": "mr"},
    )
    assert mr_turn.status_code == 200
    assert any("\u0900" <= ch <= "\u097f" for ch in mr_turn.json()["ai_summary"])



