"""Holistic priority scoring based on severity, urgency, affected population, and dispute escalation."""

from __future__ import annotations

from typing import Any

PRIORITY_WEIGHTS = {
    "LOW": 20.0,
    "MEDIUM": 45.0,
    "HIGH": 70.0,
    "CRITICAL": 90.0,
}


def compute_holistic_priority(
    *,
    severity_label: str,
    urgency: str,
    affected_population_estimate: int = 1,
    dispute_count: int = 0,
) -> dict[str, Any]:
    """
    Compute explainable priority from severity + urgency + affected population (+ dispute boost).
    Deliberately NEVER uses raw duplicate submission count.
    """
    sev_score = PRIORITY_WEIGHTS.get(severity_label.upper(), 45.0)
    urg_score = PRIORITY_WEIGHTS.get(urgency.upper(), 45.0)
    pop_est = max(1, int(affected_population_estimate))
    pop_boost = min(15.0, max(0.0, (pop_est - 1) * 0.15))
    dispute_boost = min(15.0, max(0, int(dispute_count)) * 10.0)

    total = round(min(100.0, (0.5 * sev_score) + (0.4 * urg_score) + pop_boost + dispute_boost), 2)
    if total >= 80.0:
        label = "CRITICAL"
    elif total >= 60.0:
        label = "HIGH"
    elif total >= 35.0:
        label = "MEDIUM"
    else:
        label = "LOW"

    explanation = (
        f"[AI-Generated Priority] Score={total} ({label}) from severity={severity_label} "
        f"(50%), urgency={urgency} (40%), affected_population={pop_est} (+{pop_boost:.2f}), "
        f"disputes={dispute_count} (+{dispute_boost:.2f}). Raw complaint count is excluded."
    )
    return {
        "priority_score": total,
        "priority_label": label,
        "explanation": explanation,
    }
