"""Phase 3 verification tests: multilingual ChromaDB vector store and RAG retrieval."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_rag_service
from app.db.database import Base, get_db
from app.db.seed import seed_database
from app.main import app
from app.services.rag import RagService, resolve_taluka_fuzzy


@pytest.fixture(scope="module")
def rag_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("phase3")
    db_file = tmp / "test_rag.db"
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

    with TestingSession() as db:
        seed_database(db)

    rag_svc = RagService(persist_dir=str(chroma_dir))

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_rag_service] = lambda: rag_svc
    with TestClient(app) as tc:
        yield tc, rag_svc
    app.dependency_overrides.clear()


def test_fuzzy_taluka_resolution():
    talukas = ["Bhokar", "Kinwat", "Ardhapur", "Hadgaon", "Nanded"]
    assert resolve_taluka_fuzzy("bhoakr madhe pani nahi", talukas) == "Bhokar"
    assert resolve_taluka_fuzzy("kinvat bus stop broken", talukas) == "Kinwat"


def test_rag_index_and_multilingual_search(rag_client):
    client, _ = rag_client

    idx_res = client.post("/api/rag/index?force_rebuild=true")
    assert idx_res.status_code == 200
    assert idx_res.json()["history_indexed"] == 800
    assert idx_res.json()["categories_indexed"] == 30

    # English query -> water pipeline leakage
    en_res = client.post(
        "/api/rag/search",
        json={"query": "Water pipe is leaking continuously onto the road in Bhokar", "top_k": 3},
    )
    assert en_res.status_code == 200
    en_body = en_res.json()
    assert en_body["evidence_only"] is True
    assert en_body["resolved_taluka_hint"] == "Bhokar"
    assert len(en_body["results"]) == 3
    assert en_body["results"][0]["category_id"] == "C003"
    assert 0.0 < en_body["results"][0]["similarity_score"] <= 1.0
    assert en_body["results"][0]["rationale"]

    # Hindi Devanagari query -> garbage/waste collection
    hi_res = client.post(
        "/api/rag/search",
        json={"query": "सड़क के किनारे कचरा जमा है और सफाई नहीं हो रही है", "top_k": 3},
    )
    assert hi_res.status_code == 200
    hi_cats = {r["category_id"] for r in hi_res.json()["results"]}
    assert hi_cats & {"C006", "C007", "C012"}

    # Marathi Devanagari query -> streetlight / electricity
    mr_res = client.post(
        "/api/rag/search",
        json={"query": "रस्त्यावरचा दिवा बंद आहे आणि अंधार आहे", "top_k": 3},
    )
    assert mr_res.status_code == 200
    mr_cats = {r["category_id"] for r in mr_res.json()["results"]}
    assert mr_cats & {"C009", "C010"}
