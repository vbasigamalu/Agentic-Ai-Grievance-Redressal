"""Local multilingual ChromaDB vector store and RAG retrieval service."""

from __future__ import annotations

import argparse
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from rapidfuzz import fuzz, process, utils
from sqlalchemy import select
from sqlalchemy.orm import Session

if TYPE_CHECKING:  # pragma: no cover
    from sentence_transformers import SentenceTransformer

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


_EMBEDDING_MODEL_READY = False


def is_embedding_model_ready() -> bool:
    """Return True once the SentenceTransformer model is already warm in memory."""
    return _EMBEDDING_MODEL_READY


@lru_cache(maxsize=1)
def _load_embedding_model(model_name: str) -> "SentenceTransformer":
    global _EMBEDDING_MODEL_READY
    from sentence_transformers import SentenceTransformer

    try:
        model = SentenceTransformer(model_name, local_files_only=True)
    except Exception:
        model = SentenceTransformer(model_name)
    _EMBEDDING_MODEL_READY = True
    return model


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


_DEVA_INDEPENDENT_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "अं": "am",
    "ऑ": "o", "ॲ": "a",
}
_DEVA_MATRAS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॉ": "o", "ॅ": "a", "ं": "n", "ँ": "n", "ः": "h",
}
_DEVA_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ऱ": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f",
}
_VIRAMA = "्"
_NUKTA = "़"
_DEVA_RE = re.compile(r"[\u0900-\u097F]")
_CASE_SUFFIX_RE = re.compile(
    r"(?:मध्ये|मधून|मधील|येथील|येथे|जवळ|पासून|कडे|तालुका|तहसील|जिल्हा|गावात|गावातील|शहरात|रोडवर|मध्येच|में|से|का|की|के|को|पर|तक|स्थित)$"
)


def _devanagari_to_latin(text: str) -> str:
    """Lightweight phonetic Devanagari -> Latin transliterator for Marathi/Hindi place names."""
    if not text or not _DEVA_RE.search(text):
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        # Handle nukta digraphs if present
        if i + 1 < n and text[i + 1] == _NUKTA and (ch + _NUKTA) in _DEVA_CONSONANTS:
            ch = ch + _NUKTA
            i += 1

        if ch in _DEVA_INDEPENDENT_VOWELS:
            out.append(_DEVA_INDEPENDENT_VOWELS[ch])
        elif ch in _DEVA_CONSONANTS:
            out.append(_DEVA_CONSONANTS[ch])
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == _VIRAMA:
                i += 1
            elif nxt in _DEVA_MATRAS:
                pass
            else:
                # Inherent 'a' except word-final consonant schwa deletion
                is_word_end = (i + 1 >= n) or not _DEVA_RE.match(nxt)
                if not is_word_end:
                    out.append("a")
        elif ch in _DEVA_MATRAS:
            out.append(_DEVA_MATRAS[ch])
        elif ch == _VIRAMA or ch == _NUKTA:
            pass
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def resolve_taluka_fuzzy(text: str, known_talukas: list[str], score_cutoff: int = 76) -> Optional[str]:
    """Match English, noisy/transliterated, or Devanagari (Hindi/Marathi) taluka names via RapidFuzz."""
    if not text or not known_talukas:
        return None

    raw_tokens: list[str] = []
    for raw_tok in text.split():
        cleaned = raw_tok.strip(".,!?;:\"'()[]।॥-|/\\")
        if len(cleaned) < 2:
            continue
        stripped = _CASE_SUFFIX_RE.sub("", cleaned).strip()
        for candidate in (cleaned, stripped):
            if len(candidate) >= 2:
                raw_tokens.append(candidate)
                if _DEVA_RE.search(candidate):
                    latin = _devanagari_to_latin(candidate)
                    if len(latin) >= 2:
                        raw_tokens.append(latin)
                        # Normalize common Marathi/Hindi vowel/consonant/place-suffix equivalences
                        raw_tokens.append(latin.replace("v", "w"))
                        raw_tokens.append(
                            latin.replace("aa", "a").replace("ee", "i").replace("oo", "u")
                        )
                        norm_place = re.sub(r"gaa?v$", "gaon", latin)
                        raw_tokens.append(norm_place)
                        raw_tokens.append(norm_place.replace("ay", "ai"))

    # Add 2-word sliding window phrases (for multi-word taluka names)
    split_words = [w.strip(".,!?;:\"'()[]।॥-|/\\") for w in text.split() if len(w.strip()) >= 2]
    for idx in range(len(split_words) - 1):
        phrase = f"{split_words[idx]} {split_words[idx + 1]}"
        raw_tokens.append(phrase)
        if _DEVA_RE.search(phrase):
            raw_tokens.append(_devanagari_to_latin(phrase))

    # Deduplicate preserving order
    candidates = list(dict.fromkeys(raw_tokens))

    # Exact case-insensitive match first
    known_lower = {k.lower(): k for k in known_talukas}
    for tok in candidates:
        if tok.lower() in known_lower:
            return known_lower[tok.lower()]

    best_match: Optional[str] = None
    best_score = 0.0
    for tok in candidates:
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
        import chromadb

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
        """Retrieve top-k semantic category candidates (fast RapidFuzz fallback while model warms)."""
        if not _EMBEDDING_MODEL_READY:
            category_rows = list(db.scalars(select(GrievanceCategoryMaster)).all())
            scored: list[tuple[float, GrievanceCategoryMaster]] = []
            for c in category_rows:
                label = f"{c.category} {c.subcategory} {c.policy_note}"
                score = fuzz.token_set_ratio(query_text, label) / 100.0
                scored.append((round(min(0.95, max(0.35, score)), 4), c))
            scored.sort(key=lambda item: item[0], reverse=True)
            return [
                {
                    "category_id": c.category_id,
                    "category": c.category,
                    "subcategory": c.subcategory,
                    "responsible_department_id": c.responsible_department_id,
                    "similarity_score": sim,
                    "sensitive": bool(c.sensitive),
                    "identity_hiding": bool(c.identity_hiding),
                }
                for sim, c in scored[:top_k]
            ]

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
