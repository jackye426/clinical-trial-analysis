# CLAUDE.md — Clinical Trial Funnel Intelligence System

## What This Project Is

A recruitment intelligence pipeline that normalizes published clinical trial participant flow into a **standardized 7-stage funnel** and classifies where and why recruitment fails. Output is structured JSON per trial, not summaries.

---

## Current State (as of 2026-03-31)

### Data
- **1,002 trials** normalized in `data/trials/` — full CT.gov batch
- **212 "rich" trials** in `data/rich_trials/` — filtered subset with better data
- **40 gold trials** in `data/gold_trials/` — stratified sample, OpenAI-enriched, 40/40 validated
- **Analytics** in `data/analytics/` — summary stats, dropout distributions, loss stage breakdown
- **CT.gov raw** in `data/ctgov/raw/` — original API responses (large)

### Pipeline (scripts/ — the live pipeline)
| Script | Purpose |
|---|---|
| `ctgov_batch_load.py` | Batch fetch raw CT.gov JSON |
| `ctgov_normalize_to_intel_json.py` | Normalize raw → intel JSON (the canonical normalizer) |
| `ctgov_stopped_summary.py` | Summarize terminated/withdrawn trials |
| `filter_rich_trials.py` | Filter to "rich" subset |
| `gold_select.py` | Stratified sampling → 40-trial gold set |
| `rich_analytics.py` | Aggregate analytics over rich trials |
| `validate_trials.py` | Validate trial JSONs against schema |
| `consort_from_pmc.py` | Extract CONSORT funnel data from PMC |
| `classify_trial.py` | LLM classification via Claude Haiku |
| `fetch_trial.py` | Single-trial CT.gov fetch |
| `add_trial.py` | Manual trial entry / review |

### src/ — library modules (used by scripts)
- `schema.py` — Pydantic models
- `mapper.py` — CT.gov API → Trial mapping
- `classifier.py` — Claude Haiku classifier (structured JSON output)
- `validator.py`, `storage.py`, `fetcher.py`

---

## Canonical JSON Schema (intel format)

The **gold_trials/** and pipeline output use this format — note differences from early Pydantic schema:

```json
{
  "trial_id": "NCT...",
  "title": "...",
  "sponsor": "...",
  "funding_type": "INDUSTRY|NIH|OTHER_GOV|NETWORK|OTHER",
  "phase": "PHASE1|PHASE2|PHASE3|PHASE4|...",
  "indication": "...",
  "year": 2022,
  "source_links": ["https://clinicaltrials.gov/study/NCT..."],
  "data_availability": {
    "ctgov_has_results": true,
    "ctgov_has_participant_flow": true
  },
  "funnel_counts": { "interest": null, "contacted": null, "screened": null,
                     "eligible": null, "consented": null, "enrolled": 140, "completed": 118 },
  "primary_failure_node": "enrolled_to_completed",
  "primary_failure_reason": "...",
  "failure_type": "...",
  "predictable_upstream": true,
  "intake_ownership": "...",
  "recruitment_model": ["clinic_referred"],
  "pathway_friction": { ... },
  "burden_profile": { ... },
  "dropout_reasons": [ { "stage": "...", "category": "...", "count": 12, "source_text": "..." } ],
  "value_opportunity": { "category": "...", "strength": "..." },
  "derived_metrics": {
    "completion_rate": 0.84,
    "completion_over_interest": null,
    "enrollment_over_interest": null,
    "total_attrition_pct": 16.0,
    "biggest_loss_stage": "enrolled_to_completed",
    "pre_enrollment_failure_flag": null,
    "predictable_failure_flag": null
  },
  "ctgov_status": {
    "overall_status": "COMPLETED|TERMINATED|WITHDRAWN",
    "why_stopped": "...",
    "why_stopped_category": "recruitment_failure|safety|funding|..."
  },
  "normalized_at_utc": "2026-03-31T20:41:51+00:00"
}
```

Key differences from original Pydantic schema:
- `derived_metrics` (not `derived`)
- `data_availability` is a dict (not a string)
- `ctgov_status` block added
- `funding_type` is raw CT.gov class string (not mapped)
- `normalized_at_utc` timestamp added

---

## Hard Constraints (Never Violate)

- **No custom funnel stage names** — only the 7 standard stages
- **No unlinked dropout reasons** — every dropout must attach to a specific stage transition
- **No vague intervention text** in place of structured fields
- Use `null` over guessing for missing data
- Every extracted field must include `source_links` where possible

## Standard Funnel Stages (MANDATORY, in order)

```
interest → contacted → screened → eligible → consented → enrolled → completed
```

---

## Classification Rules (Quick Reference)

| Situation | Field | Value |
|---|---|---|
| labs/criteria failures | `failure_type` | `eligibility_mismatch` |
| diaries/app failures | `failure_type` | `compliance_failure` |
| visits/logistics | `failure_type` | `burden_logistics` |
| biomarkers/disease | `failure_type` | `medical_uncontrollable` |
| detectable before site | `predictable_upstream` | `true` |
| requires site testing | `predictable_upstream` | `false` |
| predictable + pre-enrollment | `value_opportunity.strength` | `high` |
| uncontrollable / not upstream | `value_opportunity.strength` | `low` |

---

## Analytics Summary (212 rich trials)
- 95 COMPLETED, 117 TERMINATED
- Mean completion rate (completed trials): 81.2%
- Mean enrollment: 422
- Top dropout categories: other, disease_progression, consent_refusal, adverse_event, lost_to_follow_up
- Top stop reason: other (59), recruitment_failure (18), safety (12), funding (10)
- All biggest_loss_stage = `enrolled_to_completed` (CT.gov only has post-enrollment flow)

## Gold Set (40 trials)
- Stratified: ~20 completed, ~10 recruitment_failure stopped, ~10 other stopped
- OpenAI-enriched, 40/40 validated clean
- Located: `data/gold_trials/`
- Validation report: `data/validation/gold_openai_report.json`

---

## Build Phase

**Phase 1 complete** — gold dataset of 40 validated trials exists.
**Next**: Phase 2 — semi-automation, CT.gov ingestion at scale, classification pipeline over full dataset.
