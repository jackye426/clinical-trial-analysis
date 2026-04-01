# Clinical Trial Funnel Intelligence System

Recruitment intelligence engine that **normalizes published clinical trial participant flow into a standardized funnel** and produces a structured layer answering:

> **Where does conversion break before enrollment, and is that break preventable upstream?**

This is **not** a literature extraction/summarization project. Everything is optimized for **comparability, clarity, classification, and decision-making**.

---

## Objective

Build a scalable system that ingests published clinical trial data and produces, per trial:

- **Standardized funnel counts** (single mandatory schema)
- **Primary failure node** (where the largest loss occurs)
- **Primary failure reason** (one-line)
- **Failure type** (taxonomy)
- **Predictability upstream** (preventable before site involvement)
- **Intake ownership**
- **Recruitment model**
- **Pathway friction** + **burden profile**
- **Value opportunity** (where intervention yields ROI)

---

## Core Principle (Non-Negotiable)

Every trial must be reduced to:

1. Standardized funnel counts
2. Primary failure node
3. Primary failure reason
4. Failure type
5. Predictability upstream
6. Intake ownership
7. Recruitment model
8. Pathway friction
9. Value opportunity

Everything else is secondary.

---

## Standard Funnel Schema (MANDATORY)

All trials must be normalized into **exactly** these stages:

- `interest`
- `contacted`
- `screened`
- `eligible`
- `consented`
- `enrolled`
- `completed`

### Rules

- **Map all source stages** (CONSORT/CT.gov/manuscripts) into this structure.
- Use `null` if a stage count is missing.
- **Do NOT invent alternative stage names**.

---

## Required JSON Output Per Trial

Store **one JSON object per trial** with the fields below.

### Core Metadata

- `trial_id`
- `title`
- `sponsor`
- `funding_type`
- `phase`
- `indication`
- `year`
- `source_links`
- `data_availability`

### Funnel Counts

```json
{
  "funnel_counts": {
    "interest": 1000,
    "contacted": 800,
    "screened": 500,
    "eligible": 220,
    "consented": 140,
    "enrolled": 120,
    "completed": 95
  }
}
```

---

## Core Intelligence Fields (NON-NEGOTIABLE)

### `primary_failure_node`

Allowed values:

- `interest_to_contacted`
- `contacted_to_screened`
- `screened_to_eligible`
- `eligible_to_consented`
- `consented_to_enrolled`
- `enrolled_to_completed`
- `unknown`

### `primary_failure_reason`

One-line explanation (examples):

- `lab thresholds not met`
- `diary non-compliance`
- `patients declined due to time burden`
- `travel/scheduling friction`

### `failure_type`

- `eligibility_mismatch`
- `compliance_failure`
- `burden_logistics`
- `medical_uncontrollable`
- `administrative`
- `unknown`

### `predictable_upstream`

- `true`
- `false`
- `null`

### `intake_ownership`

- `centralized`
- `site_level`
- `hybrid`
- `unknown`

### `recruitment_model` (multi-label)

- `self_referral_possible`
- `referral_required`
- `site_gated`
- `digital_first`
- `clinic_referred`
- `community_outreach`
- `unknown`

### `pathway_friction`

```json
{
  "pathway_friction": {
    "requires_labs_pre_enrollment": true,
    "requires_imaging_pre_enrollment": false,
    "requires_run_in": true,
    "requires_in_person_visit_pre_eligibility": true,
    "requires_app_or_diary": true,
    "requires_diagnosis_confirmation": true,
    "requires_biomarker_or_central_testing": false
  }
}
```

### `burden_profile`

```json
{
  "burden_profile": {
    "visit_burden": "medium",
    "compliance_burden": "high",
    "tech_requirement": "yes",
    "procedure_burden": "none"
  }
}
```

---

## Dropout Reasons (Stage-Attached)

Dropouts must be attached to a **specific stage transition**.

```json
{
  "dropout_reasons": [
    {
      "stage": "screened_to_eligible",
      "category": "lab_fail",
      "count": 75,
      "source_text": "Abnormal lab values"
    }
  ]
}
```

### Allowed `category` values

- `lab_fail`
- `imaging_requirement_not_met`
- `diagnosis_not_confirmed`
- `biomarker_fail`
- `diary_noncompliance`
- `app_or_tech_failure`
- `consent_refusal`
- `burden_time`
- `travel_or_scheduling`
- `administrative_loss`
- `adverse_event`
- `disease_progression`
- `pregnancy_or_status_change`
- `lost_to_follow_up`
- `protocol_deviation`
- `other`
- `unknown`

---

## Value Opportunity

```json
{
  "value_opportunity": {
    "category": "eligibility_filtering",
    "strength": "high"
  }
}
```

### Allowed `category` values

- `eligibility_filtering`
- `compliance_preparation`
- `burden_expectation_setting`
- `logistics_coordination`
- `low_or_no_value`
- `unknown`

---

## Derived Metrics (Auto-Computed)

### Conversion Rates

- `screen_rate`
- `eligibility_rate`
- `consent_rate`
- `enrollment_rate`
- `completion_rate`

### Funnel Efficiency

- `enrollment_over_interest`
- `completion_over_interest`
- `pre_enrollment_loss_pct`
- `total_attrition_pct`

### Failure Diagnostics

- `biggest_loss_stage`
- `predictable_failure_flag`
- `pre_enrollment_failure_flag`

---

## Data Sources (Priority Order)

1. ClinicalTrials.gov
2. CONSORT diagrams
3. Supplementary PDFs
4. Manuscripts

Always store source references (`source_links`) for every extracted/derived field whenever possible.

---

## Pipeline Architecture

### 1) Discovery

- CT.gov queries
- PubMed linking
- Deduplication

### 2) Fetching

- PDFs
- CT.gov JSON
- Supplementary materials

### 3) Parsing

Extract:

- funnel counts
- dropout reasons
- criteria
- recruitment clues

### 4) Normalization (CRITICAL)

- map to standard funnel
- classify failure node
- assign failure type
- assign predictability
- assign value opportunity

### 5) Validation

Ensure:

- logical funnel consistency
- stage alignment
- dropout mapping accuracy

### 6) Storage

- JSON per trial
- central index
- analytics dataset

---

## Analytics Layer: Required Questions

### A) Where do trials fail?

- stage distribution
- largest losses

### B) Why do they fail?

- failure type distribution
- dropout categories

### C) What is fixable?

- % predictable failures
- pre-enrollment losses

### D) Who owns intake?

- centralized vs site vs hybrid

### E) Where is value highest?

- high upstream failure
- high predictability
- early funnel drop-offs

---

## Classification Rules

### Failure Type

- labs/criteria → `eligibility_mismatch`
- diaries/apps → `compliance_failure`
- visits/logistics → `burden_logistics`
- biomarkers/disease → `medical_uncontrollable`

### Predictability

- `true` → detectable before site involvement
- `false` → requires site testing

### Value Opportunity

- **high** → predictable + pre-enrollment
- **low** → uncontrollable / not upstream-preventable

---

## Build Plan

### Phase 1: Manual (30–50 trials)

- validate schema
- create gold dataset

### Phase 2: Semi-automation

- CT.gov ingestion
- parsing
- normalization

### Phase 3: Scale

- 100–500 trials
- cross-indication

### Phase 4: Dashboard

- failure heatmaps
- value scoring
- trial filtering

---

## Success Criteria

The system must answer, per trial and in aggregate:

1. Where do patients drop off?
2. Why do they drop off?
3. Is it predictable upstream?
4. Who owns intake?
5. Which trials are fixable?
6. Where is value extractable?

---

## Constraints (Hard Requirements)

- **No custom funnel schemas**
- **No unlinked dropout reasons**
- **No vague intervention text in place of structured fields**
- Prefer `null` over guessing

---

## Batch Loading (CT.gov)

This project can batch-pull CT.gov studies into two groups:

- **Completed**: `overallStatus=COMPLETED`
- **Stopped**: `overallStatus in {TERMINATED, WITHDRAWN}` with `whyStopped` extracted + classified

Run:

```bash
python scripts/ctgov_batch_load.py --outdir data/ctgov --page-size 100
```

## Rich-trial subset (CT.gov participant flow)

CT.gov rarely contains pre-enrollment funnel stages (`screened/eligible/consented`), but it often contains **results participant flow** (enrolled/completed + drop/withdraw reasons). To focus analytics on records with usable flow data, generate a “rich-only” subset:

```bash
python scripts/filter_rich_trials.py --copy
```

Outputs:

- `data/rich_trials_index.ndjson`: index of rich trials (`has_participant_flow=true`)
- `data/rich_trials/`: copied per-trial JSON for the rich subset

---

## Gold curation workflow (Phase 1: 30–50 trials)

This phase creates a small “gold” set to validate:

- schema adherence (hard constraints)
- classification rules (failure node/type, predictability, value opportunity)
- downstream analytics usefulness

### 1) Select a gold set (default: 40)

```bash
python scripts/gold_select.py --n 40 --seed 1337
```

Outputs:

- `data/gold_trials_index.ndjson`
- `data/gold_trials/`

### 2) Validate gold trials against hard constraints

```bash
python scripts/validate_trials.py --trials-dir data/gold_trials --out data/validation/gold_report.json
```

### 3) AI-enrich the intelligence layer (CT.gov evidence only)

This fills fields like `primary_failure_node`, `failure_type`, `predictable_upstream`, `pathway_friction`, etc. **It does not invent funnel counts**; it should prefer `null`/`unknown` when evidence is insufficient.

```bash
python scripts/enrich_gold_trials_ai.py --gold-dir data/gold_trials --raw-dir data/ctgov/raw --out-dir data/gold_trials_enriched
```

The script loads the project-root `.env` with **`override=True`** so a new key in `.env` replaces any stale `ANTHROPIC_API_KEY` already set in your shell or IDE (otherwise you can get 401 even after updating `.env`).

Default model is **`claude-haiku-4-5-20251001`** (Claude Haiku 4.5). Override with `--model` if needed.

### 3b) AI-enrich with OpenAI (GPT-4.1 nano)

Requires `OPENAI_API_KEY` in `.env`.

```bash
python scripts/enrich_gold_trials_openai.py --gold-dir data/gold_trials --raw-dir data/ctgov/raw --out-dir data/gold_trials_enriched_openai --model gpt-4.1-nano
```

Optional filters:

- Limit volume for testing:

```bash
python scripts/ctgov_batch_load.py --max-studies 200
```

- Add an indication keyword filter:

```bash
python scripts/ctgov_batch_load.py --query-term "asthma"
```

