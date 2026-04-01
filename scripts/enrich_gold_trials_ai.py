from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Literal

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
    """
    Keep evidence tight: only include CT.gov fields relevant to recruitment funnel + attrition + feasibility.
    """
    return {
        "trial_id": trial_json.get("trial_id"),
        "title": trial_json.get("title"),
        "status": _get(raw_ctgov, ["protocolSection", "statusModule", "overallStatus"]),
        "why_stopped": _get(raw_ctgov, ["protocolSection", "statusModule", "whyStopped"]),
        "enrollment_info": _get(raw_ctgov, ["protocolSection", "designModule", "enrollmentInfo"]),
        "eligibility_criteria": _get(raw_ctgov, ["protocolSection", "eligibilityModule", "eligibilityCriteria"]),
        "contacts_locations": _get(raw_ctgov, ["protocolSection", "contactsLocationsModule"]),
        "participant_flow": _get(raw_ctgov, ["resultsSection", "participantFlowModule"]),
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


def _build_prompt(evidence: dict[str, Any]) -> str:
    return (
        "You are classifying clinical trial recruitment funnel failure using ONLY the provided CT.gov evidence.\n"
        "Do not invent funnel counts or reasons. Prefer null/unknown when evidence is insufficient.\n\n"
        "Return STRICT JSON ONLY with these keys:\n"
        "- primary_failure_node (allowed: "
        + ", ".join(ALLOWED["primary_failure_node"])
        + ")\n"
        "- primary_failure_reason (one line string or null)\n"
        "- failure_type (allowed: "
        + ", ".join(ALLOWED["failure_type"])
        + ")\n"
        "- predictable_upstream (true/false/null)\n"
        "- intake_ownership (allowed: "
        + ", ".join(ALLOWED["intake_ownership"])
        + ")\n"
        "- recruitment_model (array of allowed: "
        + ", ".join(ALLOWED["recruitment_model"])
        + "; must be non-empty)\n"
        "- pathway_friction (object with boolean-or-null keys: requires_labs_pre_enrollment, requires_imaging_pre_enrollment, requires_run_in, requires_in_person_visit_pre_eligibility, requires_app_or_diary, requires_diagnosis_confirmation, requires_biomarker_or_central_testing)\n"
        "- burden_profile (object: visit_burden one of low/medium/high/null; compliance_burden low/medium/high/null; tech_requirement yes/no/null; procedure_burden none/low/medium/high/null)\n"
        "- value_opportunity (object: category allowed "
        + ", ".join(ALLOWED["value_category"])
        + "; strength allowed "
        + ", ".join(ALLOWED["value_strength"])
        + ")\n"
        "- evidence_notes (array of short strings quoting the specific evidence fields used)\n\n"
        "Evidence JSON:\n"
        + json.dumps(evidence, ensure_ascii=False, indent=2)
    )


def _response_text(msg: Any) -> str:
    parts: list[str] = []
    for block in getattr(msg, "content", None) or []:
        t = getattr(block, "text", None)
        if isinstance(t, str):
            parts.append(t)
    return "\n".join(parts).strip()


def _parse_json_object(text: str) -> dict[str, Any]:
    """Accept raw JSON or fenced ```json ...``` / prose with embedded object."""
    s = text.strip()
    if "```" in s:
        # strip common markdown fences
        for marker in ("```json", "```JSON", "```"):
            if marker in s:
                start = s.find(marker) + len(marker)
                end = s.find("```", start)
                if end != -1:
                    s = s[start:end].strip()
                    break
    # Find outermost JSON object
    i = s.find("{")
    j = s.rfind("}")
    if i != -1 and j != -1 and j > i:
        s = s[i : j + 1]
    return json.loads(s)


def _call_anthropic_json(prompt: str, *, model: str) -> dict[str, Any]:
    # Import locally so the repo can be used without anthropic installed in non-AI steps
    from anthropic import Anthropic  # type: ignore

    client = Anthropic()
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            msg = client.messages.create(
                model=model,
                max_tokens=1200,
                temperature=0,
                messages=[{"role": "user", "content": prompt}],
            )
            text = _response_text(msg)
            if not text:
                raise ValueError("Empty model response")
            return _parse_json_object(text)
        except Exception as e:
            last_err = e
            err_str = str(e).lower()
            if "529" in err_str or "overloaded" in err_str or "429" in err_str or "rate" in err_str:
                time.sleep(min(2.0**attempt, 30.0))
                continue
            raise
    assert last_err is not None
    raise last_err


def _merge_intelligence(trial: dict[str, Any], intel: dict[str, Any]) -> dict[str, Any]:
    # Only overwrite the intelligence-layer fields; never touch funnel_counts here.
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
    trial["data_availability"]["ai_evidence_notes"] = intel.get("evidence_notes", [])
    return trial


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-enrich gold trials using CT.gov evidence only.")
    parser.add_argument("--gold-dir", default=str(Path("data") / "gold_trials"))
    parser.add_argument("--raw-dir", default=str(Path("data") / "ctgov" / "raw"))
    parser.add_argument("--out-dir", default=str(Path("data") / "gold_trials_enriched"))
    parser.add_argument(
        "--model",
        default="claude-haiku-4-5-20251001",
        help="Anthropic model id (default: Claude Haiku 4.5). Override with --model if needed.",
    )
    parser.add_argument(
        "--env-file",
        default="",
        help="Path to .env file (default: project root .env).",
    )
    parser.add_argument("--sleep-s", type=float, default=0.2)
    parser.add_argument("--max-trials", type=int, default=0, help="0 = no limit")
    args = parser.parse_args()

    # Always prefer the project root `.env` (not any random working directory).
    script_dir = Path(__file__).resolve().parent
    project_root = script_dir.parent
    env_path = Path(args.env_file).expanduser() if args.env_file else (project_root / ".env")
    # override=True: a new key in .env must replace any stale ANTHROPIC_API_KEY already in the
    # shell / IDE environment (override=False would keep the old invalid key and cause 401).
    load_dotenv(dotenv_path=env_path, override=True)
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if key:
        os.environ["ANTHROPIC_API_KEY"] = key
    if not key:
        raise SystemExit(f"ANTHROPIC_API_KEY not set. Expected it in {env_path.resolve()}")

    gold_dir = Path(args.gold_dir)
    raw_dir = Path(args.raw_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(gold_dir.glob("NCT*.json"))
    if args.max_trials and args.max_trials > 0:
        files = files[: args.max_trials]

    console = Console()
    console.print(f"[bold]AI enrich gold trials[/bold] n={len(files)} model={args.model}")
    console.print(f"[dim]Loaded env from {env_path.resolve()} (override=True; key len={len(key)})[/dim]")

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
                progress.advance(task, 1)
                continue

            raw = _read_json(raw_path)
            evidence = _evidence_bundle(trial, raw)
            prompt = _build_prompt(evidence)

            try:
                intel = _call_anthropic_json(prompt, model=args.model)
                enriched = _merge_intelligence(trial, intel)
                _write_json(out_dir / f"{tid}.json", enriched)
            except Exception as e:
                # Save a minimal error artifact for debugging
                _write_json(out_dir / f"{tid}.error.json", {"trial_id": tid, "error": str(e)})

            progress.advance(task, 1)
            time.sleep(max(0.0, float(args.sleep_s)))

    console.print(f"[bold]Wrote[/bold] {out_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

