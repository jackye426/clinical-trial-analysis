from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _get(d: dict[str, Any], path: list[str]) -> Any:
    cur: Any = d
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _evidence_bundle(trial_json: dict[str, Any], raw_ctgov: dict[str, Any]) -> dict[str, Any]:
    return {
        "trial_id": trial_json.get("trial_id"),
        "title": trial_json.get("title"),
        "status": _get(raw_ctgov, ["protocolSection", "statusModule", "overallStatus"]),
        "why_stopped": _get(raw_ctgov, ["protocolSection", "statusModule", "whyStopped"]),
        "enrollment_info": _get(raw_ctgov, ["protocolSection", "designModule", "enrollmentInfo"]),
        "eligibility_criteria": _get(raw_ctgov, ["protocolSection", "eligibilityModule", "eligibilityCriteria"]),
        "contacts_locations": _get(raw_ctgov, ["protocolSection", "contactsLocationsModule"]),
        "participant_flow": _get(raw_ctgov, ["resultsSection", "participantFlowModule"]),
        "ctgov_link": (trial_json.get("source_links") or [None])[0],
    }


ALLOWED = {
    "primary_failure_node": [
        "interest_to_contacted",
        "contacted_to_screened",
        "screened_to_eligible",
        "eligible_to_consented",
        "consented_to_enrolled",
        "enrolled_to_completed",
        "unknown",
    ],
    "failure_type": [
        "eligibility_mismatch",
        "compliance_failure",
        "burden_logistics",
        "medical_uncontrollable",
        "administrative",
        "unknown",
    ],
    "intake_ownership": ["centralized", "site_level", "hybrid", "unknown"],
    "recruitment_model": [
        "self_referral_possible",
        "referral_required",
        "site_gated",
        "digital_first",
        "clinic_referred",
        "community_outreach",
        "unknown",
    ],
    "value_category": [
        "eligibility_filtering",
        "compliance_preparation",
        "burden_expectation_setting",
        "logistics_coordination",
        "low_or_no_value",
        "unknown",
    ],
    "value_strength": ["high", "medium", "low", "unknown"],
}

_FAILURE_NODES = set(ALLOWED["primary_failure_node"])
_FAILURE_TYPES = set(ALLOWED["failure_type"])
_VALUE_STRENGTH = set(ALLOWED["value_strength"])
_VALUE_CATEGORIES = set(ALLOWED["value_category"])


def _sanitize_trial_after_merge(trial: dict[str, Any]) -> dict[str, Any]:
    """Coerce common model mistakes so output matches validate_trials.py enums."""
    if trial.get("primary_failure_node") not in _FAILURE_NODES:
        trial["primary_failure_node"] = "unknown"
    if trial.get("failure_type") not in _FAILURE_TYPES:
        trial["failure_type"] = "unknown"

    vo = trial.get("value_opportunity")
    if isinstance(vo, dict):
        st = vo.get("strength")
        if st not in _VALUE_STRENGTH:
            alt = vo.get("allowed")
            vo["strength"] = alt if alt in _VALUE_STRENGTH else "unknown"
        vo.pop("allowed", None)
        if vo.get("category") not in _VALUE_CATEGORIES:
            vo["category"] = "unknown"
    return trial


def _build_prompt(evidence: dict[str, Any]) -> str:
    return (
        "Classify recruitment funnel intelligence using ONLY the provided CT.gov evidence.\n"
        "Rules:\n"
        "- Do NOT invent funnel counts.\n"
        "- Prefer null/unknown when insufficient evidence.\n"
        "- Output STRICT JSON only (no markdown), matching the keys below.\n\n"
        "Return JSON with keys:\n"
        "primary_failure_node (allowed: "
        + ", ".join(ALLOWED["primary_failure_node"])
        + ")\n"
        "primary_failure_reason (string or null)\n"
        "failure_type (allowed: "
        + ", ".join(ALLOWED["failure_type"])
        + ")\n"
        "predictable_upstream (true/false/null)\n"
        "intake_ownership (allowed: "
        + ", ".join(ALLOWED["intake_ownership"])
        + ")\n"
        "recruitment_model (non-empty array; allowed values: "
        + ", ".join(ALLOWED["recruitment_model"])
        + ")\n"
        "pathway_friction (object with boolean-or-null keys: requires_labs_pre_enrollment, requires_imaging_pre_enrollment, requires_run_in, requires_in_person_visit_pre_eligibility, requires_app_or_diary, requires_diagnosis_confirmation, requires_biomarker_or_central_testing)\n"
        "burden_profile (object: visit_burden low/medium/high/null; compliance_burden low/medium/high/null; tech_requirement yes/no/null; procedure_burden none/low/medium/high/null)\n"
        "value_opportunity (object: category allowed "
        + ", ".join(ALLOWED["value_category"])
        + "; strength allowed "
        + ", ".join(ALLOWED["value_strength"])
        + ")\n"
        "evidence_notes (array of short strings pointing to evidence fields used)\n\n"
        "Evidence JSON:\n"
        + json.dumps(evidence, ensure_ascii=False, indent=2)
    )


def _call_openai_json(prompt: str, *, model: str) -> dict[str, Any]:
    from openai import OpenAI  # type: ignore

    client = OpenAI()
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            # Use Chat Completions JSON mode for broad SDK compatibility.
            resp = client.chat.completions.create(
                model=model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[{"role": "user", "content": prompt}],
            )
            text = ((resp.choices[0].message.content or "") if resp.choices else "").strip()
            if not text:
                raise ValueError("Empty model response")
            # Sometimes models still wrap; grab outermost object
            i = text.find("{")
            j = text.rfind("}")
            if i != -1 and j != -1 and j > i:
                text = text[i : j + 1]
            return json.loads(text)
        except Exception as e:
            last_err = e
            s = str(e).lower()
            if "rate" in s or "429" in s or "overload" in s or "529" in s:
                time.sleep(min(2.0**attempt, 30.0))
                continue
            raise
    assert last_err is not None
    raise last_err


def _merge_intelligence(trial: dict[str, Any], intel: dict[str, Any], model: str) -> dict[str, Any]:
    trial["primary_failure_node"] = intel.get("primary_failure_node", trial.get("primary_failure_node"))
    trial["primary_failure_reason"] = intel.get("primary_failure_reason", trial.get("primary_failure_reason"))
    trial["failure_type"] = intel.get("failure_type", trial.get("failure_type"))
    trial["predictable_upstream"] = intel.get("predictable_upstream", trial.get("predictable_upstream"))
    trial["intake_ownership"] = intel.get("intake_ownership", trial.get("intake_ownership"))
    trial["recruitment_model"] = intel.get("recruitment_model", trial.get("recruitment_model"))
    trial["pathway_friction"] = intel.get("pathway_friction", trial.get("pathway_friction"))
    trial["burden_profile"] = intel.get("burden_profile", trial.get("burden_profile"))
    trial["value_opportunity"] = intel.get("value_opportunity", trial.get("value_opportunity"))
    trial.setdefault("data_availability", {})
    trial["data_availability"]["ai_enriched"] = True
    trial["data_availability"]["ai_provider"] = "openai"
    trial["data_availability"]["ai_model"] = intel.get("model") or model
    trial["data_availability"]["ai_evidence_notes"] = intel.get("evidence_notes", [])
    return _sanitize_trial_after_merge(trial)


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-enrich gold trials using OpenAI GPT (CT.gov evidence only).")
    parser.add_argument("--gold-dir", default=str(Path("data") / "gold_trials"))
    parser.add_argument("--raw-dir", default=str(Path("data") / "ctgov" / "raw"))
    parser.add_argument("--out-dir", default=str(Path("data") / "gold_trials_enriched_openai"))
    parser.add_argument("--model", default="gpt-4.1-nano", help="OpenAI model (default: gpt-4.1-nano).")
    parser.add_argument("--env-file", default="", help="Path to .env file (default: project root .env).")
    parser.add_argument("--sleep-s", type=float, default=0.2)
    parser.add_argument("--max-trials", type=int, default=0, help="0 = no limit")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    project_root = script_dir.parent
    env_path = Path(args.env_file).expanduser() if args.env_file else (project_root / ".env")
    load_dotenv(dotenv_path=env_path, override=True)

    key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if key:
        os.environ["OPENAI_API_KEY"] = key
    if not key:
        raise SystemExit(f"OPENAI_API_KEY not set. Expected it in {env_path.resolve()}")

    gold_dir = Path(args.gold_dir)
    raw_dir = Path(args.raw_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(gold_dir.glob("NCT*.json"))
    if args.max_trials and args.max_trials > 0:
        files = files[: args.max_trials]

    console = Console()
    console.print(f"[bold]OpenAI enrich gold trials[/bold] n={len(files)} model={args.model}")
    console.print(f"[dim]Loaded env from {env_path.resolve()} (override=True; key present={bool(key)})[/dim]")

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), transient=True) as progress:
        task = progress.add_task("Enriching…", total=len(files))
        for fp in files:
            trial = _read_json(fp)
            tid = trial.get("trial_id")
            if not isinstance(tid, str) or not tid.startswith("NCT"):
                progress.advance(task, 1)
                continue
            raw_path = raw_dir / f"{tid}.json"
            if not raw_path.exists():
                _write_json(out_dir / f"{tid}.error.json", {"trial_id": tid, "error": "missing_raw_ctgov"})
                progress.advance(task, 1)
                continue

            raw = _read_json(raw_path)
            evidence = _evidence_bundle(trial, raw)
            prompt = _build_prompt(evidence)

            try:
                intel = _call_openai_json(prompt, model=args.model)
                enriched = _merge_intelligence(trial, intel, model=args.model)
                _write_json(out_dir / f"{tid}.json", enriched)
            except Exception as e:
                _write_json(out_dir / f"{tid}.error.json", {"trial_id": tid, "error": str(e)})

            progress.advance(task, 1)
            time.sleep(max(0.0, float(args.sleep_s)))

    console.print(f"[bold]Wrote[/bold] {out_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

