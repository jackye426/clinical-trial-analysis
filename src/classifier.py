"""
LLM-based classifier for trial intelligence fields.

Takes a Trial with null classification fields, calls Claude with a strict JSON
schema, and returns the trial with fields filled in.

Fields classified:
  - primary_failure_node
  - primary_failure_reason
  - failure_type
  - predictable_upstream
  - intake_ownership
  - recruitment_model
  - value_opportunity (category + strength)
  - burden_profile (all four fields)
"""
from __future__ import annotations
import json
import os
from typing import Optional, TYPE_CHECKING
import anthropic

if TYPE_CHECKING:
    from .schema import Trial

MODEL = "claude-haiku-4-5"

# ── Strict JSON schema for the classification output ──────────────────────────

def _nullable_enum(*values) -> dict:
    """anyOf nullable enum — required by Anthropic structured output schema."""
    return {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}]}


_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "primary_failure_node": {
            **_nullable_enum(
                "interest_to_contacted", "contacted_to_screened", "screened_to_eligible",
                "eligible_to_consented", "consented_to_enrolled", "enrolled_to_completed", "unknown",
            ),
            "description": "Stage transition where the largest proportional drop occurs",
        },
        "primary_failure_reason": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "description": "One-line plain English explanation of why patients were lost at the primary failure node",
        },
        "failure_type": _nullable_enum(
            "eligibility_mismatch", "compliance_failure", "burden_logistics",
            "medical_uncontrollable", "administrative", "unknown",
        ),
        "predictable_upstream": {
            "anyOf": [{"type": "boolean"}, {"type": "null"}],
            "description": "True if detectable before site involvement, false if requires on-site testing",
        },
        "intake_ownership": _nullable_enum("centralized", "site_level", "hybrid", "unknown"),
        "recruitment_model": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": [
                    "self_referral_possible", "referral_required", "site_gated",
                    "digital_first", "clinic_referred", "community_outreach", "unknown",
                ],
            },
            "description": "Multi-label list — may be empty if unknown",
        },
        "value_opportunity_category": _nullable_enum(
            "eligibility_filtering", "compliance_preparation", "burden_expectation_setting",
            "logistics_coordination", "low_or_no_value", "unknown",
        ),
        "value_opportunity_strength": {
            **_nullable_enum("high", "medium", "low", "unknown"),
            "description": "High = predictable + pre-enrollment failure. Low = uncontrollable.",
        },
        "burden_visit": _nullable_enum("low", "medium", "high", "unknown"),
        "burden_compliance": _nullable_enum("low", "medium", "high", "unknown"),
        "burden_tech": _nullable_enum("yes", "no", "unknown"),
        "burden_procedure": _nullable_enum("none", "low", "medium", "high", "unknown"),
        "reasoning": {
            "type": "string",
            "description": "Brief (2-4 sentence) justification for the classifications above",
        },
    },
    "required": [
        "primary_failure_node",
        "primary_failure_reason",
        "failure_type",
        "predictable_upstream",
        "intake_ownership",
        "recruitment_model",
        "value_opportunity_category",
        "value_opportunity_strength",
        "burden_visit",
        "burden_compliance",
        "burden_tech",
        "burden_procedure",
        "reasoning",
    ],
    "additionalProperties": False,
}

_SYSTEM_PROMPT = """You are a clinical trial recruitment analyst. Your job is to classify trials using a strict taxonomy.

## Classification Rules

### failure_type
- lab/biomarker/criteria thresholds not met → eligibility_mismatch
- diary/app/device non-compliance → compliance_failure
- visit burden, travel, scheduling, logistics → burden_logistics
- disease progression, AEs, medical events outside protocol control → medical_uncontrollable
- admin errors, data issues, site failures → administrative

### predictable_upstream
- true: failure is detectable before site involvement (e.g. HbA1c range checkable via GP record, BMI, diagnosis history)
- false: requires on-site testing or a run-in period to discover
- null: insufficient information

### value_opportunity_strength
- high: primary failure is both predictable upstream AND occurs pre-enrollment
- low: failure is uncontrollable or cannot be identified without site involvement
- medium: partially predictable

### burden_profile
- visit_burden: count/frequency of required in-person visits
- compliance_burden: diaries, apps, frequent measurements
- tech_requirement: yes if digital tools required for participation
- procedure_burden: invasive procedures (biopsies, infusions, imaging)

## Hard Rules
- Use null when there is genuinely insufficient information. Do NOT guess.
- primary_failure_reason must be a single plain-English sentence, no jargon.
- recruitment_model can be an empty array if unknown.
- Never invent field values outside the allowed enums."""


def _build_user_message(trial: "Trial") -> str:
    f = trial.funnel_counts
    funnel_lines = []
    for stage in ["interest", "contacted", "screened", "eligible", "consented", "enrolled", "completed"]:
        val = getattr(f, stage)
        funnel_lines.append(f"  {stage}: {val if val is not None else 'unknown'}")

    dropout_lines = []
    for dr in trial.dropout_reasons:
        dropout_lines.append(
            f"  [{dr.stage}] {dr.source_text} ({dr.category}) n={dr.count}"
        )

    friction = trial.pathway_friction
    friction_flags = []
    for field in friction.model_fields:
        val = getattr(friction, field)
        if val is True:
            friction_flags.append(field.replace("requires_", ""))

    parts = [
        f"Trial ID: {trial.trial_id}",
        f"Title: {trial.title}",
        f"Indication: {trial.indication or 'not specified'}",
        f"Phase: {trial.phase or 'unknown'}",
        f"Funding: {trial.funding_type or 'unknown'}",
        f"Year: {trial.year or 'unknown'}",
        "",
        "Funnel counts:",
        *funnel_lines,
    ]

    if trial.derived.biggest_loss_stage:
        parts += [
            "",
            f"Biggest absolute loss stage (auto-computed): {trial.derived.biggest_loss_stage}",
        ]

    if dropout_lines:
        parts += ["", "Dropout reasons:"] + dropout_lines

    if friction_flags:
        parts += ["", f"Pathway friction flags: {', '.join(friction_flags)}"]

    if trial.data_availability:
        parts += ["", f"Data availability: {trial.data_availability}"]

    parts += [
        "",
        "Classify this trial using the strict taxonomy. Use null for any field where there is insufficient evidence.",
    ]
    return "\n".join(parts)


def classify_trial(
    trial: "Trial",
    api_key: Optional[str] = None,
    model: str = MODEL,
) -> tuple["Trial", str]:
    """
    Classify a trial's intelligence fields using Claude.

    Returns:
        (updated_trial, reasoning_text)
    """
    client = anthropic.Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))

    response = client.messages.create(
        model=model,
        max_tokens=2048,
        system=_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": _build_user_message(trial)}],
        output_config={
            "format": {
                "type": "json_schema",
                "schema": _OUTPUT_SCHEMA,
            }
        },
    )

    raw = next(b.text for b in response.content if b.type == "text")
    data: dict = json.loads(raw)

    # Apply classifications back to trial fields
    updated = trial.model_copy(deep=True)
    updated.primary_failure_node = data["primary_failure_node"]
    updated.primary_failure_reason = data["primary_failure_reason"]
    updated.failure_type = data["failure_type"]
    updated.predictable_upstream = data["predictable_upstream"]
    updated.intake_ownership = data["intake_ownership"]
    updated.recruitment_model = data["recruitment_model"] or []

    updated.value_opportunity.category = data["value_opportunity_category"]
    updated.value_opportunity.strength = data["value_opportunity_strength"]

    updated.burden_profile.visit_burden = data["burden_visit"]
    updated.burden_profile.compliance_burden = data["burden_compliance"]
    updated.burden_profile.tech_requirement = data["burden_tech"]
    updated.burden_profile.procedure_burden = data["burden_procedure"]

    # Re-run derived metric computation
    updated = updated.model_validate(updated.model_dump())

    return updated, data.get("reasoning", "")
