from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn


Stage = Literal[
    "interest",
    "contacted",
    "screened",
    "eligible",
    "consented",
    "enrolled",
    "completed",
]

FailureNode = Literal[
    "interest_to_contacted",
    "contacted_to_screened",
    "screened_to_eligible",
    "eligible_to_consented",
    "consented_to_enrolled",
    "enrolled_to_completed",
    "unknown",
]


STANDARD_STAGES: list[Stage] = [
    "interest",
    "contacted",
    "screened",
    "eligible",
    "consented",
    "enrolled",
    "completed",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_int(x: Any) -> int | None:
    if x is None:
        return None
    if isinstance(x, int):
        return x
    if isinstance(x, str):
        x = x.strip()
        if not x:
            return None
        try:
            return int(x)
        except ValueError:
            return None
    return None


def _get(d: dict[str, Any], path: list[str]) -> Any:
    cur: Any = d
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _nct_id(study: dict[str, Any]) -> str | None:
    v = _get(study, ["protocolSection", "identificationModule", "nctId"])
    return v if isinstance(v, str) and v.startswith("NCT") else None


def _ctgov_link(nct_id: str) -> str:
    return f"https://clinicaltrials.gov/study/{nct_id}"


def _overall_status(study: dict[str, Any]) -> str | None:
    v = _get(study, ["protocolSection", "statusModule", "overallStatus"])
    return v if isinstance(v, str) else None


def _why_stopped(study: dict[str, Any]) -> str | None:
    v = _get(study, ["protocolSection", "statusModule", "whyStopped"])
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return None


def _load_why_stopped_categories(ctgov_dir: Path) -> dict[str, str]:
    """
    Load why_stopped_category from terminated_withdrawn.ndjson (created by ctgov_batch_load.py).
    Returns mapping: NCT_ID -> why_stopped_category.
    """
    path = ctgov_dir / "terminated_withdrawn.ndjson"
    if not path.exists():
        return {}
    mapping: dict[str, str] = {}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            nct = row.get("nct_id")
            cat = row.get("why_stopped_category")
            if isinstance(nct, str) and nct.startswith("NCT") and isinstance(cat, str) and cat.strip():
                mapping[nct] = cat.strip()
    return mapping


def _start_year(study: dict[str, Any]) -> int | None:
    date = _get(study, ["protocolSection", "statusModule", "startDateStruct", "date"])
    if not isinstance(date, str) or not date:
        return None
    m = re.match(r"^(\d{4})", date)
    return int(m.group(1)) if m else None


def _phase(study: dict[str, Any]) -> str | None:
    phases = _get(study, ["protocolSection", "designModule", "phases"])
    if isinstance(phases, list) and phases and isinstance(phases[0], str):
        return phases[0]
    return None


def _indication(study: dict[str, Any]) -> str | None:
    conditions = _get(study, ["protocolSection", "conditionsModule", "conditions"])
    if isinstance(conditions, list) and conditions and isinstance(conditions[0], str):
        return conditions[0]
    return None


def _title(study: dict[str, Any]) -> str | None:
    t = _get(study, ["protocolSection", "identificationModule", "briefTitle"])
    if isinstance(t, str) and t.strip():
        return t.strip()
    t2 = _get(study, ["protocolSection", "identificationModule", "officialTitle"])
    return t2.strip() if isinstance(t2, str) and t2.strip() else None


def _sponsor(study: dict[str, Any]) -> str | None:
    v = _get(study, ["protocolSection", "sponsorCollaboratorsModule", "leadSponsor", "name"])
    return v if isinstance(v, str) and v.strip() else None


def _funding_type(study: dict[str, Any]) -> str | None:
    v = _get(study, ["protocolSection", "sponsorCollaboratorsModule", "leadSponsor", "class"])
    return v if isinstance(v, str) and v.strip() else None


def _enrollment_count(study: dict[str, Any]) -> int | None:
    return _safe_int(_get(study, ["protocolSection", "designModule", "enrollmentInfo", "count"]))


def _participant_flow_module(study: dict[str, Any]) -> dict[str, Any] | None:
    pf = _get(study, ["resultsSection", "participantFlowModule"])
    return pf if isinstance(pf, dict) else None


def _pf_started_completed(study: dict[str, Any]) -> tuple[int | None, int | None]:
    """
    CT.gov results participantFlowModule typically contains periods[].milestones with:
      - STARTED: enrolled/started in period
      - COMPLETED: completed period
    We aggregate across groups for the 'Overall Study' period (if present), else first period.
    """
    pf = _participant_flow_module(study)
    if not pf:
        return None, None

    periods = pf.get("periods")
    if not isinstance(periods, list) or not periods:
        return None, None

    period = None
    for p in periods:
        if isinstance(p, dict) and (p.get("title") == "Overall Study"):
            period = p
            break
    if period is None:
        period = periods[0] if isinstance(periods[0], dict) else None
    if not isinstance(period, dict):
        return None, None

    milestones = period.get("milestones")
    if not isinstance(milestones, list):
        return None, None

    started = None
    completed = None
    for m in milestones:
        if not isinstance(m, dict):
            continue
        mtype = m.get("type")
        achievements = m.get("achievements")
        if not isinstance(mtype, str) or not isinstance(achievements, list):
            continue
        total = 0
        any_num = False
        for a in achievements:
            if not isinstance(a, dict):
                continue
            n = _safe_int(a.get("numSubjects"))
            if n is None:
                continue
            total += n
            any_num = True
        if not any_num:
            continue
        if mtype.upper() == "STARTED":
            started = total
        elif mtype.upper() == "COMPLETED":
            completed = total

    return started, completed


def _conversion(numer: int | None, denom: int | None) -> float | None:
    if numer is None or denom is None or denom == 0:
        return None
    return numer / denom


def _pct(numer: int | None, denom: int | None) -> float | None:
    r = _conversion(numer, denom)
    return None if r is None else 100.0 * r


DROP_TYPE_TO_CATEGORY: dict[str, str] = {
    "Death": "disease_progression",
    "Progressive Disease": "disease_progression",
    "Adverse Event": "adverse_event",
    "Adverse Events": "adverse_event",
    "Withdrawal by Subject": "consent_refusal",
    "Withdrew Consent": "consent_refusal",
    "Lost to Follow-up": "lost_to_follow_up",
    "Protocol Violation": "protocol_deviation",
    "Other": "other",
}


def _dropout_reasons_enrolled_to_completed(study: dict[str, Any]) -> list[dict[str, Any]]:
    pf = _participant_flow_module(study)
    if not pf:
        return []

    periods = pf.get("periods")
    if not isinstance(periods, list) or not periods:
        return []

    period = None
    for p in periods:
        if isinstance(p, dict) and (p.get("title") == "Overall Study"):
            period = p
            break
    if period is None:
        period = periods[0] if isinstance(periods[0], dict) else None
    if not isinstance(period, dict):
        return []

    drop_withdraws = period.get("dropWithdraws")
    if not isinstance(drop_withdraws, list):
        return []

    results: list[dict[str, Any]] = []
    for dw in drop_withdraws:
        if not isinstance(dw, dict):
            continue
        dtype = dw.get("type")
        reasons = dw.get("reasons")
        if not isinstance(dtype, str) or not isinstance(reasons, list):
            continue
        total = 0
        any_num = False
        for r in reasons:
            if not isinstance(r, dict):
                continue
            n = _safe_int(r.get("numSubjects"))
            if n is None:
                continue
            total += n
            any_num = True
        if not any_num or total <= 0:
            continue

        results.append(
            {
                "stage": "enrolled_to_completed",
                "category": DROP_TYPE_TO_CATEGORY.get(dtype, "other"),
                "count": total,
                "source_text": dtype,
            }
        )
    return results


def _biggest_loss_stage(funnel_counts: dict[str, int | None]) -> FailureNode:
    # Only compute for transitions where both counts exist.
    pairs: list[tuple[FailureNode, Stage, Stage]] = [
        ("interest_to_contacted", "interest", "contacted"),
        ("contacted_to_screened", "contacted", "screened"),
        ("screened_to_eligible", "screened", "eligible"),
        ("eligible_to_consented", "eligible", "consented"),
        ("consented_to_enrolled", "consented", "enrolled"),
        ("enrolled_to_completed", "enrolled", "completed"),
    ]
    best: tuple[int, FailureNode] | None = None
    for node, s_from, s_to in pairs:
        a = funnel_counts.get(s_from)
        b = funnel_counts.get(s_to)
        if a is None or b is None:
            continue
        loss = a - b
        if loss < 0:
            continue
        if best is None or loss > best[0]:
            best = (loss, node)
    return best[1] if best else "unknown"


def normalize_one(study: dict[str, Any]) -> dict[str, Any]:
    nct = _nct_id(study) or "unknown"
    status = _overall_status(study)
    started_pf, completed_pf = _pf_started_completed(study)
    enrolled = started_pf if started_pf is not None else _enrollment_count(study)
    completed = completed_pf

    funnel_counts: dict[str, int | None] = {s: None for s in STANDARD_STAGES}
    funnel_counts["enrolled"] = enrolled
    funnel_counts["completed"] = completed

    source_links = [_ctgov_link(nct)] if nct != "unknown" else []

    dropout_reasons = _dropout_reasons_enrolled_to_completed(study)
    biggest_loss = _biggest_loss_stage(funnel_counts)

    # Minimal intelligence defaults until we add manuscript/CONSORT parsing:
    primary_failure_node: FailureNode = biggest_loss
    primary_failure_reason: str | None = None
    failure_type: str = "unknown"
    predictable_upstream: bool | None = None
    intake_ownership: str = "unknown"
    recruitment_model: list[str] = ["unknown"]

    # If trial is stopped, we can at least surface whyStopped.
    why = _why_stopped(study)
    if status in {"TERMINATED", "WITHDRAWN"} and why:
        primary_failure_reason = why
        primary_failure_node = "unknown"
        failure_type = "administrative"
        predictable_upstream = True

    record: dict[str, Any] = {
        "trial_id": nct,
        "title": _title(study),
        "sponsor": _sponsor(study),
        "funding_type": _funding_type(study),
        "phase": _phase(study),
        "indication": _indication(study),
        "year": _start_year(study),
        "source_links": source_links,
        "data_availability": {
            "ctgov_has_results": _participant_flow_module(study) is not None,
            "ctgov_has_participant_flow": _participant_flow_module(study) is not None,
        },
        "funnel_counts": funnel_counts,
        "primary_failure_node": primary_failure_node,
        "primary_failure_reason": primary_failure_reason,
        "failure_type": failure_type,
        "predictable_upstream": predictable_upstream,
        "intake_ownership": intake_ownership,
        "recruitment_model": recruitment_model,
        "pathway_friction": {
            "requires_labs_pre_enrollment": None,
            "requires_imaging_pre_enrollment": None,
            "requires_run_in": None,
            "requires_in_person_visit_pre_eligibility": None,
            "requires_app_or_diary": None,
            "requires_diagnosis_confirmation": None,
            "requires_biomarker_or_central_testing": None,
        },
        "burden_profile": {
            "visit_burden": None,
            "compliance_burden": None,
            "tech_requirement": None,
            "procedure_burden": None,
        },
        "dropout_reasons": dropout_reasons,
        "value_opportunity": {
            "category": "unknown",
            "strength": "unknown",
        },
        "derived_metrics": {
            "completion_rate": _conversion(funnel_counts["completed"], funnel_counts["enrolled"]),
            "completion_over_interest": _conversion(funnel_counts["completed"], funnel_counts["interest"]),
            "enrollment_over_interest": _conversion(funnel_counts["enrolled"], funnel_counts["interest"]),
            "total_attrition_pct": _pct(
                (funnel_counts["enrolled"] - funnel_counts["completed"])
                if funnel_counts["enrolled"] is not None and funnel_counts["completed"] is not None
                else None,
                funnel_counts["enrolled"],
            ),
            "biggest_loss_stage": biggest_loss,
            "pre_enrollment_failure_flag": None,
            "predictable_failure_flag": None,
        },
        "ctgov_status": {
            "overall_status": status,
            "why_stopped": why,
            "why_stopped_category": None,
        },
        "normalized_at_utc": _utc_now_iso(),
    }

    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize CT.gov raw JSON into intel JSON.")
    parser.add_argument(
        "--rawdir",
        default=str(Path("data") / "ctgov" / "raw"),
        help="Directory containing raw CT.gov JSON (default: data/ctgov/raw).",
    )
    parser.add_argument(
        "--ctgov-dir",
        default=str(Path("data") / "ctgov"),
        help="CT.gov output directory containing terminated_withdrawn.ndjson (default: data/ctgov).",
    )
    parser.add_argument(
        "--outdir",
        default=str(Path("data") / "trials"),
        help="Output directory for per-trial JSON (default: data/trials).",
    )
    parser.add_argument(
        "--index",
        default=str(Path("data") / "trials_index.ndjson"),
        help="Output NDJSON index path (default: data/trials_index.ndjson).",
    )
    args = parser.parse_args()

    rawdir = Path(args.rawdir)
    ctgov_dir = Path(args.ctgov_dir)
    outdir = Path(args.outdir)
    index_path = Path(args.index)
    outdir.mkdir(parents=True, exist_ok=True)
    index_path.parent.mkdir(parents=True, exist_ok=True)

    raw_files = sorted(rawdir.glob("NCT*.json"))
    console = Console()
    console.print(f"[bold]Normalize CT.gov -> intel JSON[/bold] ({len(raw_files)} studies)")

    why_cats = _load_why_stopped_categories(ctgov_dir)
    index_rows: list[dict[str, Any]] = []

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), transient=True) as progress:
        task = progress.add_task("Normalizing…", total=len(raw_files))
        for fp in raw_files:
            study = json.loads(fp.read_text(encoding="utf-8"))
            intel = normalize_one(study)
            nct = intel["trial_id"]
            if isinstance(intel.get("ctgov_status"), dict):
                intel["ctgov_status"]["why_stopped_category"] = why_cats.get(nct)

            (outdir / f"{nct}.json").write_text(
                json.dumps(intel, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            index_rows.append(
                {
                    "trial_id": nct,
                    "overall_status": _overall_status(study),
                    "has_participant_flow": _participant_flow_module(study) is not None,
                    "enrolled": intel["funnel_counts"]["enrolled"],
                    "completed": intel["funnel_counts"]["completed"],
                    "year": intel["year"],
                }
            )
            progress.advance(task, 1)

    with index_path.open("w", encoding="utf-8") as f:
        for row in index_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    console.print(f"[bold]Wrote[/bold] {len(raw_files)} trial JSON files to {outdir.resolve()}")
    console.print(f"[bold]Wrote[/bold] index to {index_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

