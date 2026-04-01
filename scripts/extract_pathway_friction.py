"""
Extract pathway_friction flags from CT.gov eligibility criteria for all trials.

Reads raw CT.gov JSONs, parses eligibilityCriteria text into inclusion and
exclusion sections, then uses Claude Haiku with a strict boolean JSON schema
to classify friction flags.

Also extracts:
  - inclusion_criteria_count   (number of bullet criteria)
  - exclusion_criteria_count
  - total_criteria_count

Only updates null friction fields — existing values are never overwritten.

Usage:
    python scripts/extract_pathway_friction.py                        # all trials
    python scripts/extract_pathway_friction.py --max 50 --dry-run
    python scripts/extract_pathway_friction.py --trialsdir data/gold_trials
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent))
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

import anthropic
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

console = Console()
MODEL = "claude-haiku-4-5"
LLM_SLEEP = 0.15


# ── Eligibility text parsing ──────────────────────────────────────────────────

def _count_bullets(text: str) -> int:
    """Count bullet/numbered criteria items in a text block."""
    bullets = re.findall(r"(?m)^[\s]*[\*\-\•\d]+[\.\)]*\s+\S", text)
    return len(bullets)


def parse_eligibility(criteria_text: str) -> dict[str, Any]:
    """
    Split criteria text into inclusion and exclusion sections.
    Returns dict with keys: inclusion_text, exclusion_text,
    inclusion_count, exclusion_count, full_text.
    """
    if not criteria_text:
        return {
            "inclusion_text": "", "exclusion_text": "",
            "inclusion_count": None, "exclusion_count": None,
            "full_text": "",
        }

    text = criteria_text.strip()

    # Try to split on explicit Inclusion/Exclusion headers (most common in modern trials)
    inc_pattern = re.compile(
        r"(?i)(?:inclusion\s+criteria[:\s]*)(.*?)(?=(?:exclusion\s+criteria)|$)",
        re.DOTALL,
    )
    exc_pattern = re.compile(
        r"(?i)(?:exclusion\s+criteria[:\s]*)(.*?)$",
        re.DOTALL,
    )

    inc_match = inc_pattern.search(text)
    exc_match = exc_pattern.search(text)

    if inc_match or exc_match:
        inc_text = inc_match.group(1).strip() if inc_match else ""
        exc_text = exc_match.group(1).strip() if exc_match else ""
    else:
        # No clear headers — treat whole text as combined (older NCI format)
        inc_text = ""
        exc_text = ""

    inc_count = _count_bullets(inc_text) if inc_text else None
    exc_count = _count_bullets(exc_text) if exc_text else None

    return {
        "inclusion_text": inc_text[:3000],
        "exclusion_text": exc_text[:3000],
        "inclusion_count": inc_count,
        "exclusion_count": exc_count,
        "full_text": text[:5000],
    }


# ── LLM extraction ────────────────────────────────────────────────────────────

_SYSTEM = """You are a clinical trial protocol analyst. Extract pathway friction flags
from eligibility criteria text.

Rules:
- Only mark true if EXPLICITLY required by the criteria text.
- Mark false if the criteria clearly do NOT require it.
- Mark null if the criteria text does not provide enough information.

Definitions:
- requires_labs_pre_enrollment: Blood/urine lab values must be within specific ranges
  to qualify (e.g. HbA1c, creatinine, platelet count, eGFR, ALT/AST thresholds).
- requires_imaging_pre_enrollment: Imaging (CT, MRI, PET, X-ray, ultrasound, ECHO)
  required to confirm eligibility BEFORE enrollment.
- requires_run_in: A run-in, lead-in, or washout period required before randomization.
- requires_in_person_visit_pre_eligibility: On-site visit required to assess eligibility
  (implied if central lab testing or physical exam is mandatory pre-enrollment).
- requires_app_or_diary: Electronic diary, app, wearable, or device compliance required
  as part of eligibility or run-in.
- requires_diagnosis_confirmation: Histological, pathological, or biopsy-confirmed
  diagnosis required (e.g. "histologically confirmed", "biopsy-proven").
- requires_biomarker_or_central_testing: Specific biomarker positivity or central lab
  testing required (e.g. HER2+, EGFR mutation, PD-L1 expression, central lab confirmation)."""

_SCHEMA = {
    "type": "object",
    "properties": {
        "requires_labs_pre_enrollment":          {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_imaging_pre_enrollment":       {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_run_in":                       {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_in_person_visit_pre_eligibility": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_app_or_diary":                 {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_diagnosis_confirmation":       {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "requires_biomarker_or_central_testing": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
    },
    "required": [
        "requires_labs_pre_enrollment",
        "requires_imaging_pre_enrollment",
        "requires_run_in",
        "requires_in_person_visit_pre_eligibility",
        "requires_app_or_diary",
        "requires_diagnosis_confirmation",
        "requires_biomarker_or_central_testing",
    ],
    "additionalProperties": False,
}


def llm_extract_friction(client: anthropic.Anthropic, parsed: dict[str, Any]) -> dict[str, Any]:
    """Call LLM to extract friction flags from parsed eligibility text."""
    inc = parsed["inclusion_text"]
    exc = parsed["exclusion_text"]
    full = parsed["full_text"]

    if inc or exc:
        prompt = (
            "Extract pathway friction flags from the eligibility criteria below.\n\n"
            f"INCLUSION CRITERIA:\n{inc}\n\n"
            f"EXCLUSION CRITERIA:\n{exc}"
        )
    else:
        prompt = (
            "Extract pathway friction flags from the eligibility criteria below.\n\n"
            f"ELIGIBILITY CRITERIA:\n{full}"
        )

    resp = client.messages.create(
        model=MODEL,
        max_tokens=512,
        system=_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
    )
    result = json.loads(next(b.text for b in resp.content if b.type == "text"))
    time.sleep(LLM_SLEEP)
    return result


# ── Merge ─────────────────────────────────────────────────────────────────────

def merge(trial: dict[str, Any], flags: dict[str, Any], parsed: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Write friction flags and counts into trial. Only fills null fields."""
    pf = trial.setdefault("pathway_friction", {})
    changed: list[str] = []

    for field, val in flags.items():
        if val is not None and pf.get(field) is None:
            pf[field] = val
            changed.append(field)

    # Criteria counts — store in pathway_friction for co-location
    for count_field, count_val in [
        ("inclusion_criteria_count",  parsed["inclusion_count"]),
        ("exclusion_criteria_count",  parsed["exclusion_count"]),
    ]:
        if count_val is not None and pf.get(count_field) is None:
            pf[count_field] = count_val
            changed.append(count_field)

    if parsed["inclusion_count"] is not None and parsed["exclusion_count"] is not None:
        total = parsed["inclusion_count"] + parsed["exclusion_count"]
        if pf.get("total_criteria_count") is None:
            pf["total_criteria_count"] = total
            changed.append("total_criteria_count")

    # Provenance
    trial.setdefault("enrichment", {})["pathway_friction"] = {
        "fields_updated": changed,
        "enriched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    return trial, changed


# ── Main ──────────────────────────────────────────────────────────────────────

def process_trial(
    trial_path: Path,
    raw_dir: Path,
    client: anthropic.Anthropic,
    dry_run: bool,
) -> dict[str, Any]:
    trial = json.loads(trial_path.read_text(encoding="utf-8"))
    nct_id = trial.get("trial_id", trial_path.stem)

    # Skip if all friction flags already filled
    pf = trial.get("pathway_friction", {})
    friction_fields = [
        "requires_labs_pre_enrollment", "requires_imaging_pre_enrollment",
        "requires_run_in", "requires_in_person_visit_pre_eligibility",
        "requires_app_or_diary", "requires_diagnosis_confirmation",
        "requires_biomarker_or_central_testing",
    ]
    if all(pf.get(f) is not None for f in friction_fields):
        return {"nct_id": nct_id, "status": "already_complete", "changed": []}

    # Load raw CT.gov JSON for eligibility criteria
    raw_fp = raw_dir / f"{nct_id}.json"
    if not raw_fp.exists():
        return {"nct_id": nct_id, "status": "no_raw_file", "changed": []}

    raw_study = json.loads(raw_fp.read_text(encoding="utf-8"))
    criteria_text = (
        raw_study.get("protocolSection", {})
        .get("eligibilityModule", {})
        .get("eligibilityCriteria", "")
    )

    if not criteria_text.strip():
        return {"nct_id": nct_id, "status": "no_criteria_text", "changed": []}

    parsed = parse_eligibility(criteria_text)
    flags = llm_extract_friction(client, parsed)
    trial, changed = merge(trial, flags, parsed)

    if not dry_run and changed:
        trial_path.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "nct_id": nct_id,
        "status": "enriched" if changed else "no_new_data",
        "changed": changed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract pathway friction from eligibility criteria.")
    parser.add_argument("--trialsdir", default="data/trials",      help="Trial JSON directory")
    parser.add_argument("--rawdir",    default="data/ctgov/raw",    help="CT.gov raw JSON directory")
    parser.add_argument("--max",       type=int, default=0,         help="Max trials (0=all)")
    parser.add_argument("--dry-run",   action="store_true",         help="Extract but do not save")
    args = parser.parse_args()

    trials_dir = Path(args.trialsdir)
    raw_dir    = Path(args.rawdir)
    files      = sorted(trials_dir.glob("NCT*.json"))
    if args.max:
        files = files[:args.max]

    client = anthropic.Anthropic()
    console.print(f"[bold]Pathway friction extractor[/bold] — {len(files)} trials, model={MODEL}")

    summary: dict[str, int] = {}
    fields_updated: dict[str, int] = {}

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console, transient=True) as prog:
        task = prog.add_task("Processing…", total=len(files))
        for fp in files:
            prog.update(task, description=fp.stem)
            try:
                result = process_trial(fp, raw_dir, client, dry_run=args.dry_run)
                status = result["status"]
                summary[status] = summary.get(status, 0) + 1
                for f in result.get("changed", []):
                    fields_updated[f] = fields_updated.get(f, 0) + 1
                if result.get("changed"):
                    console.print(f"  [green]{result['nct_id']}[/green] +{result['changed']}")
            except Exception as e:
                console.print(f"  [red]{fp.stem}: {e}[/red]")
                summary["error"] = summary.get("error", 0) + 1
            prog.advance(task)

    console.print(f"\n[bold]Done.[/bold] {'(dry-run) ' if args.dry_run else ''}{dict(summary)}")
    if fields_updated:
        console.print("[bold]Fields updated:[/bold]", fields_updated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
