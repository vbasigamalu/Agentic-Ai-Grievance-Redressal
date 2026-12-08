"""Langfuse observability integration (v5 SDK) with safe local fallback."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_ALWAYS_REDACTED_KEYS = {
    "citizen_name",
    "citizen_contact",
    "citizen_contact_delivery",
    "email",
    "phone",
    "mobile",
}
_IDENTITY_HIDING_KEYS = {
    "broad_location_locality",
    "locality",
    "street",
    "address",
    "citizen_name_masked",
    "citizen_contact_masked",
}


def _redact_trace_payload(value: Any, identity_hiding: bool) -> Any:
    """Recursively redact PII fields before exposing trace payloads publicly."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if key_lower in _ALWAYS_REDACTED_KEYS:
                sanitized[k] = "[REDACTED]"
            elif identity_hiding and key_lower in _IDENTITY_HIDING_KEYS:
                sanitized[k] = "[REDACTED_IDENTITY_HIDING_POLICY]"
            else:
                sanitized[k] = _redact_trace_payload(v, identity_hiding)
        return sanitized
    if isinstance(value, list):
        return [_redact_trace_payload(item, identity_hiding) for item in value]
    return value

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
                    if hasattr(root_span, "set_trace_as_public"):
                        root_span.set_trace_as_public()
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

    def fetch_trace_observations(
        self,
        trace_id: Optional[str],
        *,
        identity_hiding: bool = False,
    ) -> dict[str, Any]:
        """Fetch sanitized observation spans for a Langfuse trace server-side."""
        if (
            not trace_id
            or trace_id.startswith("hf-")
            or self._client is None
            or not settings.langfuse_public_key
            or not settings.langfuse_secret_key
        ):
            return {"langfuse_public": None, "spans": []}

        url = f"{settings.langfuse_host.rstrip('/')}/api/public/v2/observations"
        try:
            res = httpx.get(
                url,
                params={"traceId": trace_id, "limit": 50},
                auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                timeout=6.0,
            )
            if res.status_code != 200:
                logger.warning(
                    "Langfuse observations fetch returned %s for trace %s",
                    res.status_code,
                    trace_id,
                )
                return {"langfuse_public": None, "spans": []}

            raw_items = res.json().get("data") or []
            raw_items.sort(key=lambda item: str(item.get("startTime") or ""))

            langfuse_public: Optional[bool] = None
            spans: list[dict[str, Any]] = []
            for item in raw_items:
                if isinstance(item.get("public"), bool):
                    if item.get("isRootObservation") or langfuse_public is None:
                        langfuse_public = item.get("public")
                spans.append(
                    {
                        "id": str(item.get("id") or ""),
                        "parent_observation_id": item.get("parentObservationId"),
                        "name": str(item.get("name") or "span"),
                        "type": str(item.get("type") or "SPAN"),
                        "level": item.get("level"),
                        "start_time": item.get("startTime"),
                        "end_time": item.get("endTime"),
                        "public": item.get("public"),
                        "input": _redact_trace_payload(item.get("input"), identity_hiding),
                        "output": _redact_trace_payload(item.get("output"), identity_hiding),
                        "metadata": _redact_trace_payload(item.get("metadata"), identity_hiding),
                    }
                )
            return {"langfuse_public": langfuse_public, "spans": spans}
        except Exception as exc:
            logger.warning("Failed to fetch Langfuse observations for %s: %s", trace_id, exc)
            return {"langfuse_public": None, "spans": []}


tracer = ObservabilityTracer()
