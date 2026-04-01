# Pipeline TODO

## 1. Pathway Friction Extractor (highest priority)

Build `scripts/extract_pathway_friction.py`

Parse `eligibilityCriteria` from raw CT.gov JSONs for all 1,002 trials.
Split into inclusion and exclusion sections — both are in a single text block in CT.gov.

**Inclusion criteria** → what patients must have to qualify:
- `requires_diagnosis_confirmation` — confirmed diagnosis required (biopsy, imaging, lab)
- `requires_biomarker_or_central_testing` — specific biomarker positivity (HER2+, EGFR mutation, etc.)
- `requires_labs_pre_enrollment` — lab values must be in range (HbA1c, eGFR, creatinine, etc.)
- `requires_imaging_pre_enrollment` — imaging required to confirm eligibility

**Exclusion criteria** → what screens patients out:
- `requires_run_in` — washout period, lead-in phase before randomization
- `requires_in_person_visit_pre_eligibility` — on-site testing required to confirm eligibility
- `requires_app_or_diary` — digital tool compliance required during run-in
- Exclusion count — number of disqualifying criteria (high count = more friction)

**Additional derived fields:**
- `inclusion_criteria_count` — number of inclusion criteria items
- `exclusion_criteria_count` — number of exclusion criteria items
- `total_criteria_count` — combined (strong predictor of screened→eligible drop)

**Approach:** LLM with strict boolean JSON schema. Every trial has eligibility criteria text → 100% coverage achievable.

---

## 2. Full-Scale Pre-Enrollment Funnel Enrichment

Run `scripts/enrich_funnel_llm.py` over all 1,002 trials (currently only run on 40 gold trials).

- Completed trials (~500): expect ~25-35% to yield a screened count via PubMed/PMC
- Terminated trials (~500): lower odds of finding published papers, but worth running — some termination papers exist and CT.gov free text (recruitmentDetails, preAssignmentDetails) still covers ~50%
- Terminated trials with pre-enrollment counts are especially valuable: they show how far into the funnel recruitment got before collapse

Run with `--trialsdir data/trials --rawdir data/ctgov/raw`

---

## 3. Classification Fields at Scale

Run LLM classification over all 1,002 trials for currently empty fields:
- `primary_failure_node` — 90% unknown
- `predictable_upstream` — 55% unknown
- `intake_ownership` — 100% unknown
- `recruitment_model` — 100% unknown
- `value_opportunity.category` + `value_opportunity.strength` — 100% unknown

Build `scripts/classify_trials_batch.py` using OpenAI Batch API (same pattern as `reclassify_stopped_batch.py`).

Input per trial: indication, phase, funding_type, sponsor, why_stopped (if terminated), eligibility criteria summary (once #1 is done), pathway_friction flags (once #1 is done).

---

## 4. Analytics Refresh

Re-run / update analytics once #1 and #2 are done:
- Update `scripts/rich_analytics.py` or build a new `scripts/full_analytics.py` over all 1,002 trials
- Key stats to surface:
  - Screened→enrolled conversion rate by therapeutic area, phase, funding type
  - Pathway friction flag frequency and correlation with conversion drop
  - Exclusion criteria count vs screened→eligible rate
  - `predictable_upstream` distribution across completed vs terminated trials
  - Recruitment model breakdown

---

## 5. Normalizer Fix

In `scripts/ctgov_normalize_to_intel_json.py` lines 363–367:

Remove blanket `failure_type = "administrative"` and `predictable_upstream = True` for all terminated trials.
These fields should be `"unknown"` / `null` at normalization time — classification fills them.

Affects future batch loads only (existing trials already fixed by reclassify_stopped_batch.py).

---

## 6. Schema Alignment (low priority)

`src/schema.py` Pydantic models have drifted from the pipeline-native JSON format used in `data/trials/`:
- `derived` vs `derived_metrics`
- `data_availability` as string vs dict
- Missing `ctgov_status` block
- Missing `normalized_at_utc`

Either update `src/schema.py` to match the canonical format, or document that `src/` is legacy and the pipeline-native JSON is the source of truth.
