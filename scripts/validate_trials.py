from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from rich.console import Console


STAGES = ["interest", "contacted", "screened", "eligible", "consented", "enrolled", "completed"]
FAILURE_NODES = {
    "interest_to_contacted",
    "contacted_to_screened",
    "screened_to_eligible",
    "eligible_to_consented",
    "consented_to_enrolled",
    "enrolled_to_completed",
    "unknown",
}
FAILURE_TYPES = {
    "eligibility_mismatch",
    "compliance_failure",
    "burden_logistics",
    "medical_uncontrollable",
    "administrative",
    "unknown",
}
INTAKE_OWNERSHIP = {"centralized", "site_level", "hybrid", "unknown"}
RECRUITMENT_MODEL = {
    "self_referral_possible",
    "referral_required",
    "site_gated",
    "digital_first",
    "clinic_referred",
    "community_outreach",
    "unknown",
}
DROPOUT_CATEGORIES = {
    "lab_fail",
    "imaging_requirement_not_met",
    "diagnosis_not_confirmed",
    "biomarker_fail",
    "diary_noncompliance",
    "app_or_tech_failure",
    "consent_refusal",
    "burden_time",
    "travel_or_scheduling",
    "administrative_loss",
    "adverse_event",
    "disease_progression",
    "pregnancy_or_status_change",
    "lost_to_follow_up",
    "protocol_deviation",
    "other",
    "unknown",
}
VALUE_CATEGORIES = {
    "eligibility_filtering",
    "compliance_preparation",
    "burden_expectation_setting",
    "logistics_coordination",
    "low_or_no_value",
    "unknown",
}
VALUE_STRENGTH = {"high", "medium", "low", "unknown"}


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_int_or_none(x: Any) -> bool:
    return x is None or isinstance(x, int)


def _validate_one(trial: dict[str, Any]) -> list[str]:
    errs: list[str] = []

    # Required top-level keys
    for k in [
        "trial_id",
        "title",
        "sponsor",
        "funding_type",
        "phase",
        "indication",
        "year",
        "source_links",
        "data_availability",
        "funnel_counts",
        "primary_failure_node",
        "primary_failure_reason",
        "failure_type",
        "predictable_upstream",
        "intake_ownership",
        "recruitment_model",
        "pathway_friction",
        "burden_profile",
        "dropout_reasons",
        "value_opportunity",
    ]:
        if k not in trial:
            errs.append(f"missing_key:{k}")

    # Funnel counts schema
    fc = trial.get("funnel_counts")
    if not isinstance(fc, dict):
        errs.append("funnel_counts:not_object")
    else:
        for s in STAGES:
            if s not in fc:
                errs.append(f"funnel_counts:missing_stage:{s}")
            elif not _is_int_or_none(fc.get(s)):
                errs.append(f"funnel_counts:bad_type:{s}")

        # Monotonicity where both counts exist (should not increase downstream)
        last = None
        last_stage = None
        for s in STAGES:
            v = fc.get(s)
            if v is None:
                continue
            if last is not None and isinstance(v, int) and isinstance(last, int) and v > last:
                errs.append(f"funnel_counts:non_monotonic:{last_stage}->{s}:{last}->{v}")
            last = v
            last_stage = s

    # Enums
    if trial.get("primary_failure_node") not in FAILURE_NODES:
        errs.append("primary_failure_node:invalid")
    if trial.get("failure_type") not in FAILURE_TYPES:
        errs.append("failure_type:invalid")
    pu = trial.get("predictable_upstream")
    if pu not in (True, False, None):
        errs.append("predictable_upstream:invalid")
    if trial.get("intake_ownership") not in INTAKE_OWNERSHIP:
        errs.append("intake_ownership:invalid")

    rm = trial.get("recruitment_model")
    if not isinstance(rm, list) or not rm:
        errs.append("recruitment_model:invalid")
    else:
        for x in rm:
            if x not in RECRUITMENT_MODEL:
                errs.append(f"recruitment_model:invalid_value:{x}")

    # Dropout reasons must be stage-attached + allowed category
    dr = trial.get("dropout_reasons")
    if not isinstance(dr, list):
        errs.append("dropout_reasons:not_list")
    else:
        for i, r in enumerate(dr):
            if not isinstance(r, dict):
                errs.append(f"dropout_reasons:{i}:not_object")
                continue
            stage = r.get("stage")
            if stage not in {
                "interest_to_contacted",
                "contacted_to_screened",
                "screened_to_eligible",
                "eligible_to_consented",
                "consented_to_enrolled",
                "enrolled_to_completed",
            }:
                errs.append(f"dropout_reasons:{i}:bad_stage")
            cat = r.get("category")
            if cat not in DROPOUT_CATEGORIES:
                errs.append(f"dropout_reasons:{i}:bad_category:{cat}")
            cnt = r.get("count")
            if not isinstance(cnt, int) or cnt < 0:
                errs.append(f"dropout_reasons:{i}:bad_count")
            st = r.get("source_text")
            if st is not None and not isinstance(st, str):
                errs.append(f"dropout_reasons:{i}:bad_source_text_type")

    # Value opportunity
    vo = trial.get("value_opportunity")
    if not isinstance(vo, dict):
        errs.append("value_opportunity:not_object")
    else:
        if vo.get("category") not in VALUE_CATEGORIES:
            errs.append("value_opportunity:bad_category")
        if vo.get("strength") not in VALUE_STRENGTH:
            errs.append("value_opportunity:bad_strength")

    # Sources
    sl = trial.get("source_links")
    if not isinstance(sl, list) or not all(isinstance(x, str) for x in sl):
        errs.append("source_links:invalid")

    return errs


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate trial JSONs against project constraints.")
    parser.add_argument("--trials-dir", default=str(Path("data") / "gold_trials"))
    parser.add_argument("--out", default=str(Path("data") / "validation" / "gold_report.json"))
    args = parser.parse_args()

    trials_dir = Path(args.trials_dir)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(trials_dir.glob("NCT*.json"))
    results: dict[str, Any] = {"n_trials": len(files), "n_ok": 0, "failures": {}}

    for fp in files:
        t = _read_json(fp)
        errs = _validate_one(t)
        if errs:
            results["failures"][fp.name] = errs
        else:
            results["n_ok"] += 1

    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    console = Console()
    console.print(f"[bold]Validated[/bold] {len(files)} trials; ok={results['n_ok']} fail={len(results['failures'])}")
    console.print(f"[bold]Wrote[/bold] {out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

