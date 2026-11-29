"""Local multilingual ChromaDB vector store and RAG retrieval service."""

from __future__ import annotations

import argparse
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import chromadb
from rapidfuzz import fuzz, process, utils
from sentence_transformers import SentenceTransformer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.database import SessionLocal, init_db
from app.db.models import (
    DepartmentDirectory,
    GrievanceCategoryMaster,
    MockGrievanceHistory,
)

HISTORY_COLLECTION = "grievance_history"
CATEGORY_COLLECTION = "grievance_categories"

EVIDENCE_DISCLAIMER = (
    "Retrieved historical cases are supporting evidence only; "
    "policy and closure decisions strictly follow Grievance Category Master."
)


@lru_cache(maxsize=1)
def _load_embedding_model(model_name: str) -> SentenceTransformer:
    try:
        return SentenceTransformer(model_name, local_files_only=True)
    except Exception:
        return SentenceTransformer(model_name)


def _extract_known_talukas(db: Session) -> list[str]:
    talukas: set[str] = set()
    for mapping in db.scalars(select(DepartmentDirectory.jurisdiction_mapping)).all():
        # Format in CSV: "All 16 sample talukas: Nanded; Ardhapur; ..."
        part = mapping.split(":", 1)[-1]
        for item in part.split(";"):
            cleaned = item.strip()
            if cleaned:
                talukas.add(cleaned)
    for t in db.scalars(select(MockGrievanceHistory.broad_location_taluka).distinct()).all():
        if t:
            talukas.add(t.strip())
    return sorted(talukas)


def resolve_taluka_fuzzy(text: str, known_talukas: list[str], score_cutoff: int = 80) -> Optional[str]:
    """Match noisy/transliterated taluka names from citizen text using RapidFuzz."""
    if not text or not known_talukas:
        return None
    tokens = [tok.strip(".,!?;:\"'()[]") for tok in text.split() if len(tok.strip()) >= 3]
    best_match: Optional[str] = None
    best_score = 0.0
    for tok in tokens:
        match = process.extractOne(
            tok,
            known_talukas,
            scorer=fuzz.ratio,
            processor=utils.default_process,
            score_cutoff=score_cutoff,
        )
        if match and match[1] > best_score:
            best_match = match[0]
            best_score = float(match[1])
    return best_match


class RagService:
    """Persistent ChromaDB + multilingual SentenceTransformer RAG engine."""

    def __init__(
        self,
        persist_dir: Optional[str] = None,
        embedding_model_name: Optional[str] = None,
    ) -> None:
        self.persist_dir = str(persist_dir or settings.chroma_persist_dir)
        self.embedding_model_name = embedding_model_name or settings.embedding_model
        Path(self.persist_dir).mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=self.persist_dir)

    def _embed(self, texts: list[str]) -> list[list[float]]:
        model = _load_embedding_model(self.embedding_model_name)
        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return [vec.tolist() for vec in vectors]

    def _get_or_create_collection(self, name: str, recreate: bool = False):
        if recreate:
            try:
                self._client.delete_collection(name)
            except Exception:
                pass
        return self._client.get_or_create_collection(
            name=name,
            metadata={"hnsw:space": "cosine"},
        )

    def index_from_db(self, db: Session, force_rebuild: bool = False) -> dict[str, int]:
        """Embed mock_grievance_history and grievance_category_master into ChromaDB."""
        hist_col = self._get_or_create_collection(HISTORY_COLLECTION, recreate=force_rebuild)
        cat_col = self._get_or_create_collection(CATEGORY_COLLECTION, recreate=force_rebuild)

        history_rows = list(db.scalars(select(MockGrievanceHistory)).all())
        category_rows = list(db.scalars(select(GrievanceCategoryMaster)).all())

        indexed_history = hist_col.count()
        indexed_categories = cat_col.count()

        if force_rebuild or indexed_history < len(history_rows):
            if indexed_history > 0 and not force_rebuild:
                hist_col = self._get_or_create_collection(HISTORY_COLLECTION, recreate=True)

            batch_size = 200
            for start in range(0, len(history_rows), batch_size):
                batch = history_rows[start : start + batch_size]
                docs = [
                    (
                        f"{row.complaint_text} | Category: {row.category} - {row.subcategory} | "
                        f"Location: {row.broad_location_locality}, {row.broad_location_taluka}"
                    )
                    for row in batch
                ]
                embeddings = self._embed(docs)
                hist_col.upsert(
                    ids=[row.grievance_id for row in batch],
                    documents=docs,
                    embeddings=embeddings,
                    metadatas=[
                        {
                            "grievance_id": row.grievance_id,
                            "complaint_text": row.complaint_text,
                            "category_id": row.category_id,
                            "category": row.category,
                            "subcategory": row.subcategory,
                            "department_id": row.department_id,
                            "broad_location_taluka": row.broad_location_taluka,
                            "broad_location_locality": row.broad_location_locality,
                            "status": row.status,
                            "resolution_text": row.resolution_text or "",
                            "citizen_feedback": row.citizen_feedback or "",
                            "priority": row.priority,
                            "sla_days": int(row.sla_days),
                            "sensitive": bool(row.sensitive),
                            "identity_hiding": bool(row.identity_hiding),
                            "resolution_actor": row.resolution_actor,
                            "ai_auto_closed": bool(row.ai_auto_closed),
                        }
                        for row in batch
                    ],
                )
            indexed_history = hist_col.count()

        if force_rebuild or indexed_categories < len(category_rows):
            if indexed_categories > 0 and not force_rebuild:
                cat_col = self._get_or_create_collection(CATEGORY_COLLECTION, recreate=True)
            cat_docs = [
                f"{c.category} - {c.subcategory}. Department: {c.responsible_department}."
                for c in category_rows
            ]
            cat_embeddings = self._embed(cat_docs)
            cat_col.upsert(
                ids=[c.category_id for c in category_rows],
                documents=cat_docs,
                embeddings=cat_embeddings,
                metadatas=[
                    {
                        "category_id": c.category_id,
                        "category": c.category,
                        "subcategory": c.subcategory,
                        "responsible_department_id": c.responsible_department_id,
                        "sensitive": bool(c.sensitive),
                        "identity_hiding": bool(c.identity_hiding),
                        "sla_days": int(c.sla_days),
                    }
                    for c in category_rows
                ],
            )
            indexed_categories = cat_col.count()

        return {
            "history_indexed": indexed_history,
            "categories_indexed": indexed_categories,
        }

    def retrieve_similar_cases(
        self,
        db: Session,
        query_text: str,
        *,
        top_k: int = 5,
        taluka: Optional[str] = None,
        category_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Retrieve top-k historical grievances with similarity scores and rationale."""
        hist_col = self._get_or_create_collection(HISTORY_COLLECTION)
        if hist_col.count() == 0:
            self.index_from_db(db)
            hist_col = self._get_or_create_collection(HISTORY_COLLECTION)

        known_talukas = _extract_known_talukas(db)
        taluka_hint = taluka or resolve_taluka_fuzzy(query_text, known_talukas)

        where_clauses: list[dict[str, Any]] = []
        if category_id:
            where_clauses.append({"category_id": category_id})
        if taluka:
            where_clauses.append({"broad_location_taluka": taluka})

        where: Optional[dict[str, Any]] = None
        if len(where_clauses) == 1:
            where = where_clauses[0]
        elif len(where_clauses) > 1:
            where = {"$and": where_clauses}

        query_embedding = self._embed([query_text])[0]
        available = hist_col.count()
        n_results = min(max(top_k, 1), max(available, 1))

        res = hist_col.query(
            query_embeddings=[query_embedding],
            n_results=n_results,
            where=where,
            include=["metadatas", "distances"],
        )

        # Fallback without filter if strict filter returned fewer than requested
        ids_list = res.get("ids", [[]])[0]
        if where is not None and len(ids_list) == 0:
            res = hist_col.query(
                query_embeddings=[query_embedding],
                n_results=n_results,
                include=["metadatas", "distances"],
            )

        metadatas = res.get("metadatas", [[]])[0]
        distances = res.get("distances", [[]])[0]

        cases: list[dict[str, Any]] = []
        for meta, dist in zip(metadatas, distances):
            sim_score = round(max(0.0, min(1.0, 1.0 - float(dist))), 4)
            loc_match = (
                taluka_hint is not None
                and meta.get("broad_location_taluka", "").lower() == taluka_hint.lower()
            )
            reasons = [
                f"Semantic similarity {sim_score:.2f} with {meta['category']} ({meta['subcategory']})"
            ]
            if loc_match:
                reasons.append(f"same taluka ({meta['broad_location_taluka']})")
            if meta.get("resolution_text"):
                reasons.append(
                    f"past status={meta['status']} via {meta['resolution_actor']}"
                )
            else:
                reasons.append(f"current status={meta['status']} (unresolved precedent)")

            cases.append(
                {
                    "grievance_id": meta["grievance_id"],
                    "similarity_score": sim_score,
                    "complaint_text": meta["complaint_text"],
                    "category_id": meta["category_id"],
                    "category": meta["category"],
                    "subcategory": meta["subcategory"],
                    "department_id": meta["department_id"],
                    "broad_location_taluka": meta["broad_location_taluka"],
                    "broad_location_locality": meta["broad_location_locality"],
                    "status": meta["status"],
                    "resolution_text": meta["resolution_text"],
                    "citizen_feedback": meta["citizen_feedback"],
                    "resolution_actor": meta["resolution_actor"],
                    "sensitive": bool(meta["sensitive"]),
                    "rationale": "; ".join(reasons) + ".",
                }
            )

        return {
            "query": query_text,
            "resolved_taluka_hint": taluka_hint,
            "evidence_only": True,
            "evidence_note": EVIDENCE_DISCLAIMER,
            "results": cases,
        }

    def suggest_categories_semantic(
        self,
        db: Session,
        query_text: str,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """Retrieve top-k semantic category candidates from Category Master."""
        cat_col = self._get_or_create_collection(CATEGORY_COLLECTION)
        if cat_col.count() == 0:
            self.index_from_db(db)
            cat_col = self._get_or_create_collection(CATEGORY_COLLECTION)

        query_embedding = self._embed([query_text])[0]
        res = cat_col.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, max(cat_col.count(), 1)),
            include=["metadatas", "distances"],
        )
        suggestions: list[dict[str, Any]] = []
        for meta, dist in zip(res.get("metadatas", [[]])[0], res.get("distances", [[]])[0]):
            suggestions.append(
                {
                    "category_id": meta["category_id"],
                    "category": meta["category"],
                    "subcategory": meta["subcategory"],
                    "responsible_department_id": meta["responsible_department_id"],
                    "similarity_score": round(max(0.0, min(1.0, 1.0 - float(dist))), 4),
                    "sensitive": bool(meta["sensitive"]),
                    "identity_hiding": bool(meta["identity_hiding"]),
                }
            )
        return suggestions


def main() -> None:
    parser = argparse.ArgumentParser(description="Build ChromaDB multilingual vector index.")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild vector collections from scratch.")
    args = parser.parse_args()

    init_db()
    rag = RagService()
    with SessionLocal() as db:
        stats = rag.index_from_db(db, force_rebuild=args.rebuild)
    print("RAG index summary:", stats)


if __name__ == "__main__":
    main()
