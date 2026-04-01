"""Funnel consistency validation — runs after schema parsing."""
from __future__ import annotations
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .schema import Trial


@dataclass
class ValidationResult:
    valid: bool
    errors: list[str]
    warnings: list[str]


_STAGE_ORDER = ["interest", "contacted", "screened", "eligible", "consented", "enrolled", "completed"]


def validate_trial(trial: "Trial") -> ValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    f = trial.funnel_counts

    counts = {s: getattr(f, s) for s in _STAGE_ORDER}

    # Funnel must be monotonically non-increasing where values exist
    prev_stage = None
    prev_val = None
    for stage in _STAGE_ORDER:
        val = counts[stage]
        if val is not None:
            if val < 0:
                errors.append(f"funnel_counts.{stage} is negative ({val})")
            if prev_val is not None and val > prev_val:
                errors.append(
                    f"funnel_counts.{stage} ({val}) > funnel_counts.{prev_stage} ({prev_val}) — funnel must not increase"
                )
            prev_stage = stage
            prev_val = val

    # trial_id required
    if not trial.trial_id:
        errors.append("trial_id is required")

    # Warn if no funnel data at all
    if all(v is None for v in counts.values()):
        warnings.append("No funnel counts provided — trial cannot be analyzed")

    # Warn if primary_failure_node is set but failure_type is missing
    if trial.primary_failure_node and trial.primary_failure_node != "unknown" and not trial.failure_type:
        warnings.append("primary_failure_node is set but failure_type is missing")

    # Warn if no source links
    if not trial.source_links:
        warnings.append("No source_links — provenance cannot be verified")

    # Dropout reasons must reference valid stage transitions
    valid_nodes = {
        "interest_to_contacted", "contacted_to_screened", "screened_to_eligible",
        "eligible_to_consented", "consented_to_enrolled", "enrolled_to_completed", "unknown",
    }
    for i, dr in enumerate(trial.dropout_reasons):
        if dr.stage not in valid_nodes:
            errors.append(f"dropout_reasons[{i}].stage '{dr.stage}' is not a valid failure node")

    return ValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)
