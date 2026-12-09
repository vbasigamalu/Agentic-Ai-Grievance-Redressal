"""Langfuse observability integration (v5 SDK) with safe local fallback."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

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

@dataclass
class TraceSpanRecord:
    """Structured span record returned in API responses / Langfuse conversation traces."""

    name: str
    as_type: str
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    capability_index: Optional[int] = None
    agent_role: Optional[str] = None
    handoff_from: Optional[str] = None
    handoff_to: Optional[str] = None
    reasoning: Optional[str] = None
    attributes: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ObservabilityTracer:
    """Langfuse v5 wrapper ensuring one public, structured trace per grievance."""

    def __init__(self) -> None:
        self._client_instance: Optional[Any] = None
        self._client_initialized: bool = False
        self._propagate_attributes: Optional[Any] = None

    def _ensure_client(self) -> Optional[Any]:
        if self._client_initialized:
            return self._client_instance
        self._client_initialized = True
        if (
            settings.langfuse_enabled
            and settings.langfuse_public_key
            and settings.langfuse_secret_key
        ):
            try:
                from langfuse import Langfuse, propagate_attributes

                self._propagate_attributes = propagate_attributes
                self._client_instance = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key,
                    host=settings.langfuse_host,
                    timeout=15,
                )
            except ImportError:  # pragma: no cover
                self._client_instance = None
            except Exception as exc:
                logger.warning("Langfuse initialization failed; using local fallback: %s", exc)
                self._client_instance = None
        return self._client_instance

    @property
    def _client(self) -> Optional[Any]:
        return self._ensure_client()

    @property
    def is_live(self) -> bool:
        return self._ensure_client() is not None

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
        root_input_summary: Optional[dict[str, Any]] = None,
        trace_attributes: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Emit one complete multi-agent conversation trace per grievance covering all 6 capabilities:
        Intake -> RAG -> Policy Gate -> Decision -> Action Dispatch -> Duplicate & SLA Intelligence.
        Excludes complainant PII and private chain-of-thought.
        """
        trace_id = f"hf-{reference_number.lower()}-{uuid.uuid4().hex[:8]}"
        trace_url: Optional[str] = None
        mode = "local_dry_run"

        safe_metadata: dict[str, Any] = {
            "reference_number": reference_number,
            "language": language,
            "category_id": category_id,
            "is_sensitive": is_sensitive,
            "is_identity_hiding": is_identity_hiding,
            "privacy_mode": "REDACTED" if is_identity_hiding else "STANDARD",
            "capabilities_executed": len(spans),
        }
        if trace_attributes:
            safe_metadata.update(_redact_trace_payload(trace_attributes, is_identity_hiding))

        conversation_turns = []
        for idx, s in enumerate(spans, start=1):
            turn_num = s.capability_index or idx
            clean_in = _redact_trace_payload(s.input_summary, is_identity_hiding)
            clean_out = _redact_trace_payload(s.output_summary, is_identity_hiding)
            clean_attrs = _redact_trace_payload(s.attributes, is_identity_hiding)
            conversation_turns.append(
                {
                    "turn": turn_num,
                    "span": s.name,
                    "agent_role": s.agent_role or s.name,
                    "from": s.handoff_from or ("Citizen" if turn_num == 1 else "Previous Agent"),
                    "to": s.handoff_to or "Next Agent",
                    "received": clean_in.get("handoff_message") if isinstance(clean_in, dict) else None,
                    "message": clean_out.get("handoff_message") if isinstance(clean_out, dict) else None,
                    "reasoning": s.reasoning,
                    "attributes": clean_attrs,
                    "output": clean_out,
                }
            )

        safe_root_input = _redact_trace_payload(
            {
                "reference_number": reference_number,
                "language": language,
                "category_id": category_id,
                "capabilities": [t["agent_role"] for t in conversation_turns],
                **(root_input_summary or {}),
            },
            is_identity_hiding,
        )
        safe_root_output = _redact_trace_payload(
            {
                **final_output,
                "agent_conversation": conversation_turns,
                "reasoning_chain": [
                    f"#{t['turn']} {t['agent_role']}: {t['reasoning']}"
                    for t in conversation_turns
                    if t.get("reasoning")
                ],
            },
            is_identity_hiding,
        )

        # OpenTelemetry / Langfuse propagate_attributes expects flat string metadata values
        otlp_metadata = {
            str(k): str(v)[:200]
            for k, v in safe_metadata.items()
            if v is not None
        }

        client = self._ensure_client()
        if client is not None:
            try:
                with client.start_as_current_observation(
                    name=f"grievance-redressal:{reference_number}",
                    as_type="chain",
                    input=safe_root_input,
                    output=safe_root_output,
                    metadata=safe_metadata,
                ) as root_span:
                    client.set_current_trace_as_public()
                    if hasattr(root_span, "set_trace_as_public"):
                        root_span.set_trace_as_public()
                    tags = [
                        "grievance-redressal",
                        f"lang:{language}",
                        f"cat:{category_id}",
                        f"capabilities:{len(spans)}",
                    ]
                    if is_sensitive:
                        tags.append("sensitive")

                    def _emit_child_spans() -> None:
                        for idx, s in enumerate(spans, start=1):
                            turn_num = s.capability_index or idx
                            span_in = _redact_trace_payload(
                                {
                                    "handoff_from": s.handoff_from,
                                    "received_context": s.input_summary,
                                },
                                is_identity_hiding,
                            )
                            span_out = _redact_trace_payload(
                                {
                                    "handoff_to": s.handoff_to,
                                    "reasoning": s.reasoning,
                                    **s.output_summary,
                                },
                                is_identity_hiding,
                            )
                            span_meta = _redact_trace_payload(
                                {
                                    "capability_index": turn_num,
                                    "agent_role": s.agent_role or s.name,
                                    "handoff_from": s.handoff_from,
                                    "handoff_to": s.handoff_to,
                                    "reasoning": s.reasoning,
                                    **s.attributes,
                                },
                                is_identity_hiding,
                            )
                            with client.start_as_current_observation(
                                name=s.name,
                                as_type=s.as_type,
                                input=span_in,
                                output=span_out,
                                metadata=span_meta,
                            ) as child_span:
                                child_span.set_trace_as_public()

                    if self._propagate_attributes is not None:
                        with self._propagate_attributes(
                            session_id=reference_number,
                            trace_name=f"grievance-redressal:{reference_number}",
                            tags=tags,
                            metadata=otlp_metadata,
                        ):
                            _emit_child_spans()
                    else:
                        _emit_child_spans()

                    root_span.update(output=safe_root_output, metadata=safe_metadata)
                    live_trace_id = client.get_current_trace_id()
                    if live_trace_id:
                        trace_id = live_trace_id
                    trace_url = client.get_trace_url(trace_id=trace_id)

                client.flush()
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
            "conversation": conversation_turns,
            "spans": [
                {
                    "capability_index": s.capability_index or idx,
                    "name": s.name,
                    "as_type": s.as_type,
                    "agent_role": s.agent_role,
                    "handoff_from": s.handoff_from,
                    "handoff_to": s.handoff_to,
                    "reasoning": s.reasoning,
                    "attributes": _redact_trace_payload(s.attributes, is_identity_hiding),
                    "input": _redact_trace_payload(s.input_summary, is_identity_hiding),
                    "output": _redact_trace_payload(s.output_summary, is_identity_hiding),
                    "timestamp": s.timestamp,
                }
                for idx, s in enumerate(spans, start=1)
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
            import httpx

            res = httpx.get(
                url,
                params={
                    "traceId": trace_id,
                    "limit": 50,
                    "fields": "core,basic,io,metadata",
                },
                auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                timeout=8.0,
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
            def _maybe_parse_json(val: Any) -> Any:
                if isinstance(val, str):
                    stripped = val.strip()
                    if stripped.startswith(("{", "[")):
                        try:
                            import json

                            return json.loads(stripped)
                        except Exception:
                            return val
                return val

            for item in raw_items:
                if isinstance(item.get("public"), bool):
                    if item.get("isRootObservation") or langfuse_public is None:
                        langfuse_public = item.get("public")
                raw_meta = item.get("metadata")
                if isinstance(raw_meta, dict):
                    raw_meta = {
                        k: v
                        for k, v in raw_meta.items()
                        if not str(k).startswith(("scope.", "resourceAttributes."))
                    }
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
                        "input": _redact_trace_payload(
                            _maybe_parse_json(item.get("input")), identity_hiding
                        ),
                        "output": _redact_trace_payload(
                            _maybe_parse_json(item.get("output")), identity_hiding
                        ),
                        "metadata": _redact_trace_payload(raw_meta, identity_hiding),
                    }
                )
            return {"langfuse_public": langfuse_public, "spans": spans}
        except Exception as exc:
            logger.warning("Failed to fetch Langfuse observations for %s: %s", trace_id, exc)
            return {"langfuse_public": None, "spans": []}


tracer = ObservabilityTracer()
