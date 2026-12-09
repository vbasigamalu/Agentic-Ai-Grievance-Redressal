"""SQLAlchemy database engine, session factory, and SQLite FK enforcement."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def _build_engine(database_url: str) -> Engine:
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    eng = create_engine(database_url, connect_args=connect_args, future=True)

    if database_url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()

    return eng


engine = _build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def init_db() -> None:
    """Create all tables defined on Base metadata and apply lightweight column migrations."""
    from app.db import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "users" in table_names:
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "google_sub" in user_cols or "password_hash" not in user_cols:
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE users"))
            models.User.__table__.create(bind=engine)
    if "grievances" in table_names:
        cols = {c["name"] for c in inspector.get_columns("grievances")}
        migrations = {
            "citizen_contact_delivery": "VARCHAR(256)",
            "citizen_user_id": "INTEGER",
            "attachment_filename": "VARCHAR(256)",
            "ai_image_assessment": "TEXT",
            "image_gps_lat": "FLOAT",
            "image_gps_lng": "FLOAT",
            "image_phash": "VARCHAR(32)",
            "image_authenticity_status": "VARCHAR(32)",
            "image_fraud_risk": "VARCHAR(16)",
            "image_authenticity_notes": "TEXT",
        }
        with engine.begin() as conn:
            for col_name, col_type in migrations.items():
                if col_name not in cols:
                    conn.execute(
                        text(f"ALTER TABLE grievances ADD COLUMN {col_name} {col_type}")
                    )


def get_db() -> Generator[Session, None, None]:
    """Yield a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
