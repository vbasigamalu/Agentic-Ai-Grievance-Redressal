"""CSV validator and idempotent SQLite seeder following README_DATASET.txt."""

from __future__ import annotations

import argparse
import csv
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.database import Base, SessionLocal, engine, init_db
from app.db.models import (
    DepartmentDirectory,
    GrievanceCategoryMaster,
    MockGrievanceHistory,
    User,
)
from app.services.auth import hash_password

DEFAULT_DEMO_USERS = [
    {
        "name": "District Supervisor Officer",
        "email": "officer@civic.gov.in",
        "password": "Officer@123",
        "role": "officer",
        "department_id": None,
    },
    {
        "name": "Water Supply Duty Officer",
        "email": "water.officer@civic.gov.in",
        "password": "Officer@123",
        "role": "officer",
        "department_id": "D002",
    },
    {
        "name": "Demo Citizen",
        "email": "citizen@civic.gov.in",
        "password": "Citizen@123",
        "role": "citizen",
        "department_id": None,
    },
]


def seed_default_users(db: Session) -> int:
    """Idempotently seed default officer and demo citizen accounts."""
    created = 0
    for spec in DEFAULT_DEMO_USERS:
        existing = db.scalar(select(User).where(User.email == spec["email"]))
        if existing is None:
            db.add(
                User(
                    name=spec["name"],
                    email=spec["email"],
                    password_hash=hash_password(spec["password"]),
                    role=spec["role"],
                    department_id=spec["department_id"],
                    is_active=True,
                )
            )
            created += 1
    if created:
        db.commit()
    return created

DEPT_REQUIRED_COLS = {
    "department_id",
    "department_name",
    "service_scope",
    "jurisdiction_type",
    "jurisdiction_mapping",
    "contact_email_demo",
    "contact_channel",
    "mock_webhook_id",
    "is_real_contact",
    "notes",
}

CAT_REQUIRED_COLS = {
    "category_id",
    "category",
    "subcategory",
    "responsible_department_id",
    "responsible_department",
    "default_assignee",
    "sla_days",
    "sensitive",
    "identity_hiding",
    "default_priority",
    "auto_resolution_allowed",
    "policy_note",
}

HIST_REQUIRED_COLS = {
    "grievance_id",
    "complaint_text",
    "category_id",
    "category",
    "subcategory",
    "department_id",
    "broad_location_taluka",
    "broad_location_locality",
    "submission_date",
    "resolution_date",
    "status",
    "resolution_text",
    "citizen_feedback",
    "priority",
    "sla_days",
    "sensitive",
    "identity_hiding",
    "resolution_actor",
    "ai_auto_closed",
    "data_origin",
}


def _parse_bool(value: str, field_name: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"Invalid boolean '{value}' for field '{field_name}'")


def _parse_optional_date(value: str) -> date | None:
    stripped = value.strip()
    if not stripped:
        return None
    return date.fromisoformat(stripped)


def _read_csv_rows(path: Path, required_cols: set[str]) -> list[dict[str, str]]:
    if not path.exists():
        raise FileNotFoundError(f"Required dataset file missing: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"Empty CSV header in {path}")
        missing = required_cols - set(reader.fieldnames)
        if missing:
            raise ValueError(f"Missing columns in {path.name}: {sorted(missing)}")
        return list(reader)


def _validate_unique_ids(rows: list[dict[str, str]], id_col: str, filename: str) -> set[str]:
    seen: set[str] = set()
    for row in rows:
        val = row[id_col].strip()
        if not val:
            raise ValueError(f"Blank {id_col} found in {filename}")
        if val in seen:
            raise ValueError(f"Duplicate {id_col} '{val}' found in {filename}")
        seen.add(val)
    return seen


def seed_database(
    db: Session,
    data_dir: Path | None = None,
    reset: bool = False,
) -> dict[str, int]:
    """Validate all three CSVs, verify relational joins, and seed SQLite."""
    target_dir = data_dir or settings.data_dir

    dept_rows = _read_csv_rows(target_dir / "department_directory.csv", DEPT_REQUIRED_COLS)
    cat_rows = _read_csv_rows(target_dir / "grievance_category_master.csv", CAT_REQUIRED_COLS)
    hist_rows = _read_csv_rows(target_dir / "mock_grievance_history.csv", HIST_REQUIRED_COLS)

    dept_ids = _validate_unique_ids(dept_rows, "department_id", "department_directory.csv")
    cat_ids = _validate_unique_ids(cat_rows, "category_id", "grievance_category_master.csv")
    _validate_unique_ids(hist_rows, "grievance_id", "mock_grievance_history.csv")

    # Enforce relational join rules from README_DATASET.txt before any DB write
    for row in cat_rows:
        if row["responsible_department_id"] not in dept_ids:
            raise ValueError(
                f"Category {row['category_id']} references unknown department "
                f"{row['responsible_department_id']}"
            )

    for row in hist_rows:
        if row["category_id"] not in cat_ids:
            raise ValueError(
                f"History {row['grievance_id']} references unknown category {row['category_id']}"
            )
        if row["department_id"] not in dept_ids:
            raise ValueError(
                f"History {row['grievance_id']} references unknown department {row['department_id']}"
            )
        if _parse_bool(row["sensitive"], "sensitive") and _parse_bool(
            row["ai_auto_closed"], "ai_auto_closed"
        ):
            raise ValueError(
                f"Policy invariant violated in {row['grievance_id']}: sensitive=True with ai_auto_closed=True"
            )

    if reset:
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)

    existing_depts = db.scalar(select(func.count()).select_from(DepartmentDirectory)) or 0
    existing_cats = db.scalar(select(func.count()).select_from(GrievanceCategoryMaster)) or 0
    existing_hist = db.scalar(select(func.count()).select_from(MockGrievanceHistory)) or 0

    if existing_depts == len(dept_rows) and existing_cats == len(cat_rows) and existing_hist == len(hist_rows):
        seed_default_users(db)
        return {
            "departments_seeded": existing_depts,
            "categories_seeded": existing_cats,
            "history_seeded": existing_hist,
            "skipped_already_seeded": 1,
        }

    if existing_depts == 0:
        db.add_all(
            [
                DepartmentDirectory(
                    department_id=r["department_id"].strip(),
                    department_name=r["department_name"].strip(),
                    service_scope=r["service_scope"].strip(),
                    jurisdiction_type=r["jurisdiction_type"].strip(),
                    jurisdiction_mapping=r["jurisdiction_mapping"].strip(),
                    contact_email_demo=r["contact_email_demo"].strip(),
                    contact_channel=r["contact_channel"].strip(),
                    mock_webhook_id=r["mock_webhook_id"].strip(),
                    is_real_contact=_parse_bool(r["is_real_contact"], "is_real_contact"),
                    notes=r["notes"].strip(),
                )
                for r in dept_rows
            ]
        )
        db.flush()

    if existing_cats == 0:
        db.add_all(
            [
                GrievanceCategoryMaster(
                    category_id=r["category_id"].strip(),
                    category=r["category"].strip(),
                    subcategory=r["subcategory"].strip(),
                    responsible_department_id=r["responsible_department_id"].strip(),
                    responsible_department=r["responsible_department"].strip(),
                    default_assignee=r["default_assignee"].strip(),
                    sla_days=int(r["sla_days"]),
                    sensitive=_parse_bool(r["sensitive"], "sensitive"),
                    identity_hiding=_parse_bool(r["identity_hiding"], "identity_hiding"),
                    default_priority=r["default_priority"].strip(),
                    auto_resolution_allowed=_parse_bool(
                        r["auto_resolution_allowed"], "auto_resolution_allowed"
                    ),
                    policy_note=r["policy_note"].strip(),
                )
                for r in cat_rows
            ]
        )
        db.flush()

    if existing_hist == 0:
        db.add_all(
            [
                MockGrievanceHistory(
                    grievance_id=r["grievance_id"].strip(),
                    complaint_text=r["complaint_text"].strip(),
                    category_id=r["category_id"].strip(),
                    category=r["category"].strip(),
                    subcategory=r["subcategory"].strip(),
                    department_id=r["department_id"].strip(),
                    broad_location_taluka=r["broad_location_taluka"].strip(),
                    broad_location_locality=r["broad_location_locality"].strip(),
                    submission_date=date.fromisoformat(r["submission_date"].strip()),
                    resolution_date=_parse_optional_date(r["resolution_date"]),
                    status=r["status"].strip(),
                    resolution_text=r["resolution_text"].strip(),
                    citizen_feedback=r["citizen_feedback"].strip(),
                    priority=r["priority"].strip(),
                    sla_days=int(r["sla_days"]),
                    sensitive=_parse_bool(r["sensitive"], "sensitive"),
                    identity_hiding=_parse_bool(r["identity_hiding"], "identity_hiding"),
                    resolution_actor=r["resolution_actor"].strip(),
                    ai_auto_closed=_parse_bool(r["ai_auto_closed"], "ai_auto_closed"),
                    data_origin=r["data_origin"].strip(),
                )
                for r in hist_rows
            ]
        )

    db.commit()
    seed_default_users(db)
    return {
        "departments_seeded": len(dept_rows),
        "categories_seeded": len(cat_rows),
        "history_seeded": len(hist_rows),
        "skipped_already_seeded": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed grievance SQLite database.")
    parser.add_argument("--reset", action="store_true", help="Drop and recreate tables before seeding.")
    parser.add_argument(
        "--with-vectors",
        action="store_true",
        help="Also build/rebuild the ChromaDB multilingual vector index.",
    )
    args = parser.parse_args()

    init_db()
    with SessionLocal() as db:
        summary = seed_database(db, reset=args.reset)
        print("Seed summary:", summary)
        if args.with_vectors:
            from app.services.rag import RagService

            rag = RagService()
            vec_summary = rag.index_from_db(db, force_rebuild=args.reset)
            print("Vector summary:", vec_summary)


if __name__ == "__main__":
    main()
