"""FastAPI entrypoint with startup seeding and periodic background SLA scanning."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router as api_router
from app.config import settings
from app.db.database import SessionLocal, init_db
from app.db.seed import seed_database
from app.services.sla_predictor import scan_open_grievances_sla

logger = logging.getLogger(__name__)


def run_periodic_sla_scan_once() -> dict[str, int]:
    """Run one background SLA scan cycle using a fresh scoped DB session."""
    with SessionLocal() as db:
        result = scan_open_grievances_sla(db)
        return {
            "scanned_open_count": int(result["scanned_open_count"]),
            "new_alerts_created": int(result["new_alerts_created"]),
        }


async def _sla_background_scanner(interval_seconds: int) -> None:
    while True:
        try:
            await asyncio.to_thread(run_periodic_sla_scan_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background SLA scan cycle failed: %s", exc)
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed_database(db)

    scanner_task: asyncio.Task[None] | None = None
    if settings.sla_scan_interval_seconds > 0:
        scanner_task = asyncio.create_task(
            _sla_background_scanner(settings.sla_scan_interval_seconds)
        )
    try:
        yield
    finally:
        if scanner_task is not None:
            scanner_task.cancel()
            with suppress(asyncio.CancelledError):
                await scanner_task


app = FastAPI(
    title="HackFusion Agentic Grievance Redressal System",
    version="0.5.0",
    description="Mock CMS backend, audit logging, RAG, LangGraph agents, and proactive SLA intelligence.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok", "version": "0.5.0"}
