"""
Batch-reclassify terminated/withdrawn trials using OpenAI Batch API.

Targets trials where:
  - failure_type == "unknown"  (recruitment_failure / efficacy_or_futility cohorts)
  - why_stopped_category == "other"  (regex fell through — needs fresh category)

Two fields output per trial:
  why_stopped_category  — refined if it was "other", else confirmed/corrected
  failure_type          — eligibility_mismatch | burden_logistics | compliance_failure |
                          medical_uncontrollable | administrative | unknown

Uses gpt-4o-mini via OpenAI Batch API (50% cost discount, 24h window).

Usage:
    python scripts/reclassify_stopped_batch.py submit   # build JSONL + submit
    python scripts/reclassify_stopped_batch.py status   # check batch status
    python scripts/reclassify_stopped_batch.py apply    # download + write results
    python scripts/reclassify_stopped_batch.py run      # submit, wait, apply (all-in-one)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

import openai
from rich.console import Console

console = Console()

MODEL = "gpt-4o-mini"
BATCH_DIR = Path("data/batch")
BATCH_INPUT  = BATCH_DIR / "reclassify_stopped_input.jsonl"
BATCH_ID_FILE = BATCH_DIR / "reclassify_stopped_batch_id.txt"
TRIALS_DIR = Path("data/trials")

WHY_STOPPED_CATEGORIES = [
    "recruitment_failure", "safety", "efficacy_or_futility", "funding",
    "sponsor_business", "operational", "protocol_or_design", "regulatory",
    "dropout_or_retention", "covid19", "unknown",
]
FAILURE_TYPES = [
    "eligibility_mismatch", "burden_logistics", "compliance_failure",
    "medical_uncontrollable", "administrative", "unknown",
]

_SCHEMA = {
    "type": "object",
    "properties": {
        "why_stopped_category": {"type": "string", "enum": WHY_STOPPED_CATEGORIES},
        "failure_type":         {"type": "string", "enum": FAILURE_TYPES},
        "reasoning":            {"type": "string"},
    },
    "required": ["why_stopped_category", "failure_type", "reasoning"],
    "additionalProperties": False,
}

_SYSTEM = """You are a clinical trial analyst. Classify terminated/withdrawn trials.

why_stopped_category rules:
- slow/poor/lack of enrollment, recruitment, accrual → recruitment_failure
- adverse events, toxicity, safety signals → safety
- interim analysis showed no effect, futility, did not meet endpoint → efficacy_or_futility
- no funding, budget cut, grant ended → funding
- sponsor decision, business strategy, company discontinued → sponsor_business
- PI left, site closed, drug supply, logistics, study never opened → operational
- protocol amended, design changed → protocol_or_design
- IRB, FDA, regulatory issue → regulatory
- high dropout, non-compliance → dropout_or_retention
- COVID/pandemic → covid19
- cannot determine → unknown

failure_type rules (HOW recruitment specifically failed, most relevant for recruitment_failure):
- lab values, biomarker positivity, diagnosis criteria not met → eligibility_mismatch
- visit frequency, travel, procedure burden → burden_logistics
- diary, app, device compliance → compliance_failure
- disease progression, adverse events, medical events → medical_uncontrollable
- sponsor/funding/PI/administrative stop → administrative
- insufficient information → unknown

If why_stopped_category is not recruitment_failure, failure_type is usually administrative or medical_uncontrollable."""


def _build_request(nct_id: str, why_stopped: str, current_category: str) -> dict:
    user_msg = (
        f"Trial: {nct_id}\n"
        f"Current category: {current_category}\n"
        f"Why stopped: {why_stopped}\n\n"
        "Classify why_stopped_category and failure_type."
    )
    return {
        "custom_id": nct_id,
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {
            "model": MODEL,
            "max_tokens": 256,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "stop_classification",
                    "strict": True,
                    "schema": _SCHEMA,
                },
            },
        },
    }


def collect_trials() -> list[dict]:
    rows = []
    for fp in sorted(TRIALS_DIR.glob("NCT*.json")):
        t = json.loads(fp.read_text(encoding="utf-8"))
        status = t.get("ctgov_status", {}).get("overall_status", "")
        if status not in ("TERMINATED", "WITHDRAWN"):
            continue
        why = t.get("ctgov_status", {}).get("why_stopped") or ""
        cat  = t.get("ctgov_status", {}).get("why_stopped_category")
        ft   = t.get("failure_type")
        if why and (ft == "unknown" or cat == "other"):
            rows.append({"nct_id": t["trial_id"], "why_stopped": why, "category": cat})
    return rows


def cmd_submit(client: openai.OpenAI) -> None:
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    rows = collect_trials()
    console.print(f"Building batch for [bold]{len(rows)}[/bold] trials…")

    with BATCH_INPUT.open("w", encoding="utf-8") as f:
        for r in rows:
            req = _build_request(r["nct_id"], r["why_stopped"], r["category"])
            f.write(json.dumps(req) + "\n")

    console.print(f"Uploading {BATCH_INPUT}…")
    with BATCH_INPUT.open("rb") as fh:
        file_obj = client.files.create(file=fh, purpose="batch")

    batch = client.batches.create(
        input_file_id=file_obj.id,
        endpoint="/v1/chat/completions",
        completion_window="24h",
    )
    BATCH_ID_FILE.write_text(batch.id, encoding="utf-8")
    console.print(f"[green]Batch submitted:[/green] {batch.id}  status={batch.status}")


def cmd_status(client: openai.OpenAI) -> None:
    if not BATCH_ID_FILE.exists():
        console.print("[red]No batch ID found. Run 'submit' first.[/red]")
        return
    batch_id = BATCH_ID_FILE.read_text().strip()
    batch = client.batches.retrieve(batch_id)
    c = batch.request_counts
    console.print(
        f"Batch [bold]{batch_id}[/bold]  status=[bold]{batch.status}[/bold]\n"
        f"  total={c.total}  completed={c.completed}  failed={c.failed}"
    )


def cmd_apply(client: openai.OpenAI) -> None:
    if not BATCH_ID_FILE.exists():
        console.print("[red]No batch ID found.[/red]")
        return
    batch_id = BATCH_ID_FILE.read_text().strip()
    batch = client.batches.retrieve(batch_id)

    if batch.status != "completed":
        console.print(f"[yellow]Batch not complete yet: {batch.status}[/yellow]")
        return

    console.print("Downloading results…")
    content = client.files.content(batch.output_file_id).content
    lines = content.decode("utf-8").splitlines()

    results: dict[str, dict] = {}
    errors = 0
    for line in lines:
        row = json.loads(line)
        nct_id = row["custom_id"]
        if row.get("error"):
            errors += 1
            continue
        body = row["response"]["body"]
        try:
            data = json.loads(body["choices"][0]["message"]["content"])
            results[nct_id] = data
        except Exception:
            errors += 1

    console.print(f"Parsed {len(results)} results, {errors} errors")

    updated = 0
    for fp in sorted(TRIALS_DIR.glob("NCT*.json")):
        nct_id = fp.stem
        if nct_id not in results:
            continue
        trial = json.loads(fp.read_text(encoding="utf-8"))
        data = results[nct_id]

        old_cat = trial.get("ctgov_status", {}).get("why_stopped_category")
        new_cat = data["why_stopped_category"]
        new_ft  = data["failure_type"]

        # Only update category if it was "other" — don't overwrite high-confidence regex
        if old_cat == "other":
            trial["ctgov_status"]["why_stopped_category"] = new_cat
            trial["ctgov_status"]["why_stopped_confidence"] = "llm"

        # Always update failure_type if it was unknown
        if trial.get("failure_type") == "unknown":
            trial["failure_type"] = new_ft

        fp.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")
        updated += 1

    console.print(f"[green]Applied to {updated} trial files.[/green]")


def cmd_run(client: openai.OpenAI) -> None:
    cmd_submit(client)
    batch_id = BATCH_ID_FILE.read_text().strip()
    console.print("Polling for completion (checking every 30s)…")
    while True:
        batch = client.batches.retrieve(batch_id)
        c = batch.request_counts
        console.print(f"  status={batch.status}  completed={c.completed}/{c.total}")
        if batch.status == "completed":
            break
        if batch.status in ("failed", "expired", "cancelled"):
            console.print(f"[red]Batch {batch.status}[/red]")
            return
        time.sleep(30)
    cmd_apply(client)


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch-reclassify stopped trials via OpenAI.")
    parser.add_argument("command", choices=["submit", "status", "apply", "run"])
    args = parser.parse_args()

    client = openai.OpenAI()

    if args.command == "submit":
        cmd_submit(client)
    elif args.command == "status":
        cmd_status(client)
    elif args.command == "apply":
        cmd_apply(client)
    elif args.command == "run":
        cmd_run(client)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
