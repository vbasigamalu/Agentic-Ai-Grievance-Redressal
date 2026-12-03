"""Langfuse observability integration (v5 SDK) with safe local fallback."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

try:
    from langfuse import Langfuse, propagate_attributes
except ImportError:  # pragma: no cover
    Langfuse = None  # type: ignore[assignment]
    propagate_attributes = None  # type: ignore[assignment]


@dataclass
class TraceSpanRecord:
    """Structured span record returned in API responses / local fallback."""

    name: str
    as_type: str
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ObservabilityTracer:
    """Langfuse v5 wrapper ensuring one public, structured trace per grievance."""

    def __init__(self) -> None:
        self._client: Optional[Any] = None
        if (
            settings.langfuse_enabled
            and Langfuse is not None
            and settings.langfuse_public_key
            and settings.langfuse_secret_key
        ):
            self._client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                host=settings.langfuse_host,
            )

    @property
    def is_live(self) -> bool:
        return self._client is not None

    def record_grievance_pipeline_trace(
        self,
        *,
        reference_number: str,
        language: str,
        category_id: str,
        is_sensitive: bool,
        is_identity_hiding: bool,
        spans: list[TraceSpanRecord],
        final_output: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Emit one complete trace per grievance covering:
        Intake Agent -> RAG Retrieval -> Policy Agent -> Decision -> Action/Webhook.
        Excludes complainant PII and private chain-of-thought.
        """
        trace_id = f"hf-{reference_number.lower()}-{uuid.uuid4().hex[:8]}"
        trace_url: Optional[str] = None
        mode = "local_dry_run"

        safe_metadata = {
            "reference_number": reference_number,
            "language": language,
            "category_id": category_id,
            "is_sensitive": is_sensitive,
            "is_identity_hiding": is_identity_hiding,
            "privacy_mode": "REDACTED" if is_identity_hiding else "STANDARD",
        }

        if self._client is not None:
            try:
                with self._client.start_as_current_observation(
                    name=f"grievance-redressal:{reference_number}",
                    as_type="chain",
                    input={"reference_number": reference_number, "language": language},
                    metadata=safe_metadata,
                ) as root_span:
                    self._client.set_current_trace_as_public()
                    tags = ["grievance-redressal", f"lang:{language}", f"cat:{category_id}"]
                    if is_sensitive:
                        tags.append("sensitive")

                    if propagate_attributes is not None:
                        with propagate_attributes(tags=tags):
                            for s in spans:
                                with self._client.start_as_current_observation(
                                    name=s.name,
                                    as_type=s.as_type,
                                    input=s.input_summary,
                                    output=s.output_summary,
                                ) as child_span:
                                    child_span.set_trace_as_public()
                    else:
                        for s in spans:
                            with self._client.start_as_current_observation(
                                name=s.name,
                                as_type=s.as_type,
                                input=s.input_summary,
                                output=s.output_summary,
                            ) as child_span:
                                child_span.set_trace_as_public()

                    root_span.update(output=final_output)
                    live_trace_id = self._client.get_current_trace_id()
                    if live_trace_id:
                        trace_id = live_trace_id
                    trace_url = self._client.get_trace_url(trace_id=trace_id)

                self._client.flush()
                mode = "langfuse_live"
            except Exception as exc:
                logger.warning("Langfuse trace upload failed; falling back to local dry run: %s", exc)
                trace_id = f"hf-{reference_number.lower()}-{uuid.uuid4().hex[:8]}"
                trace_url = None
                mode = "local_dry_run"

        return {
            "trace_id": trace_id,
            "trace_url": trace_url,
            "mode": mode,
            "spans": [
                {
                    "name": s.name,
                    "as_type": s.as_type,
                    "input": s.input_summary,
                    "output": s.output_summary,
                    "timestamp": s.timestamp,
                }
                for s in spans
            ],
        }

    def create_hello_trace(self, message: str = "hello-world") -> dict[str, Any]:
        """Emit a Phase 2 hello-world trace verifying Langfuse v5 connectivity & spans."""
        spans = [
            TraceSpanRecord(
                name="system.startup_check",
                as_type="span",
                input_summary={"message": message},
                output_summary={"status": "ok", "policy_source": "grievance_category_master"},
            ),
            TraceSpanRecord(
                name="audit.verify_actor",
                as_type="tool",
                input_summary={"actor": "AI_SYSTEM"},
                output_summary={"audit_logging": "ready"},
            ),
        ]
        return self.record_grievance_pipeline_trace(
            reference_number="HELLO-WORLD",
            language="en",
            category_id="SYSTEM",
            is_sensitive=False,
            is_identity_hiding=False,
            spans=spans,
            final_output={"status": "ok", "spans_recorded": len(spans)},
        )


tracer = ObservabilityTracer()
