"""
Enrich gold trial JSONs with pre-enrollment funnel stages using an LLM.

Sources pulled per trial (in priority order):
  1. CT.gov free text  — recruitmentDetails, preAssignmentDetails, briefSummary, detailedDescription
  2. PubMed abstracts  — searched by NCT ID via E-utilities [si] field
  3. PMC full text     — first ~6 000 chars of OA article if PMCID resolves

The LLM is asked to extract only what is explicitly stated in the text.
Only null funnel fields are updated; existing values are never overwritten.

Usage:
    python scripts/enrich_funnel_llm.py                        # gold_trials (default)
    python scripts/enrich_funnel_llm.py --trialsdir data/trials --max 100
    python scripts/enrich_funnel_llm.py --dry-run              # print without saving
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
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
NCBI_SLEEP = 0.4   # respect NCBI rate limit (3 req/s without API key)
LLM_SLEEP  = 0.2


# ── NCBI helpers ─────────────────────────────────────────────────────────────

def _http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(
        url, headers={"User-Agent": "ct-funnel-intel/0.1 (research@example.com)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def pubmed_search(nct_id: str) -> list[str]:
    """Return PubMed IDs for papers linked to this trial."""
    pmids: list[str] = []
    for field in ("si", "Clinicaltrialsgov"):
        url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + \
            urllib.parse.urlencode({
                "db": "pubmed", "term": f"{nct_id}[{field}]",
                "retmode": "json", "retmax": 5,
                "tool": "ct-funnel-intel", "email": "research@example.com",
            })
        try:
            data = json.loads(_http_get(url))
            hits = data.get("esearchresult", {}).get("idlist", [])
            pmids.extend(h for h in hits if h not in pmids)
        except Exception:
            pass
        time.sleep(NCBI_SLEEP)
    return pmids[:5]


def pubmed_abstracts(pmids: list[str]) -> str:
    """Fetch and concatenate PubMed abstracts for a list of PMIDs."""
    if not pmids:
        return ""
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?" + \
        urllib.parse.urlencode({
            "db": "pubmed", "id": ",".join(pmids[:3]),
            "rettype": "abstract", "retmode": "text",
            "tool": "ct-funnel-intel", "email": "research@example.com",
        })
    try:
        text = _http_get(url, timeout=30).decode("utf-8", errors="replace")
        time.sleep(NCBI_SLEEP)
        return text[:6000]
    except Exception:
        return ""


def pmid_to_pmcid(pmids: list[str]) -> dict[str, str]:
    """Resolve PMID -> PMCID for open-access articles."""
    if not pmids:
        return {}
    url = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?" + \
        urllib.parse.urlencode({
            "ids": ",".join(pmids), "format": "json",
            "tool": "ct-funnel-intel", "email": "research@example.com",
        })
    try:
        records = json.loads(_http_get(url)).get("records", [])
        time.sleep(NCBI_SLEEP)
        return {
            str(r["pmid"]): r["pmcid"]
            for r in records
            if isinstance(r, dict) and r.get("pmcid", "").startswith("PMC")
        }
    except Exception:
        return {}


def pmc_fulltext(pmcid: str) -> str:
    """Fetch PMC full text XML and return plain text excerpt (~6 000 chars)."""
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?" + \
        urllib.parse.urlencode({
            "db": "pmc", "id": pmcid.replace("PMC", ""),
            "rettype": "full", "retmode": "text",
            "tool": "ct-funnel-intel", "email": "research@example.com",
        })
    try:
        text = _http_get(url, timeout=45).decode("utf-8", errors="replace")
        time.sleep(NCBI_SLEEP)
        return text[:8000]
    except Exception:
        return ""


# ── CT.gov text extraction ────────────────────────────────────────────────────

def ctgov_ref_pmids(raw_study: dict[str, Any]) -> list[str]:
    """Extract DERIVED/RESULT PMIDs registered directly on the CT.gov record."""
    refs = raw_study.get("protocolSection", {}).get("referencesModule", {}).get("references", [])
    return [
        r["pmid"] for r in refs
        if r.get("pmid") and r.get("type") in ("DERIVED", "RESULT")
    ]


def ctgov_text(raw_study: dict[str, Any]) -> str:
    """Pull all free-text fields that might mention screening/enrollment numbers."""
    proto = raw_study.get("protocolSection", {})
    results = raw_study.get("resultsSection", {})
    pf = results.get("participantFlowModule", {})

    parts: list[str] = []

    for field, path in [
        ("Recruitment details", ["recruitmentDetails"]),
        ("Pre-assignment details", ["preAssignmentDetails"]),
    ]:
        val = pf
        for k in path:
            val = val.get(k, "") if isinstance(val, dict) else ""
        if val:
            parts.append(f"{field}: {val}")

    desc = proto.get("descriptionModule", {})
    for field, key in [("Brief summary", "briefSummary"), ("Detailed description", "detailedDescription")]:
        val = desc.get(key, "")
        if val:
            parts.append(f"{field}: {val[:1500]}")

    return "\n\n".join(parts)[:5000]


# ── LLM extraction ────────────────────────────────────────────────────────────

_SYSTEM = """You are a clinical trial data extractor. Your only job is to find
explicit numeric counts for patient flow stages from the provided text.

Rules:
- Only extract numbers that are EXPLICITLY stated in the text.
- Do NOT infer, estimate, or calculate.
- If a number is not clearly stated, return null.
- "Assessed for eligibility", "screened", "evaluated" → screened
- "Met inclusion criteria", "eligible", "passed screening" → eligible
- "Consented", "signed consent", "agreed to participate" → consented
- "Enrolled", "randomised", "allocated", "started" → enrolled (only if different from what we already know)
- "Interested", "expressed interest", "inquired" → interest
- "Contacted", "reached out to", "phone screened" → contacted
- primary_failure_reason: one sentence describing where/why most patients were lost BEFORE enrollment, or null."""

_SCHEMA = {
    "type": "object",
    "properties": {
        "screened":               {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "eligible":               {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "consented":              {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "interest":               {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "contacted":              {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "pre_enrollment_failure_reason": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "source_used":            {"type": "string", "enum": ["ctgov_text", "pubmed_abstract", "pmc_fulltext", "none"]},
    },
    "required": ["screened", "eligible", "consented", "interest", "contacted", "pre_enrollment_failure_reason", "source_used"],
    "additionalProperties": False,
}


def llm_extract(client: anthropic.Anthropic, text: str, source_label: str) -> dict[str, Any]:
    if not text.strip():
        return {"screened": None, "eligible": None, "consented": None,
                "interest": None, "contacted": None,
                "pre_enrollment_failure_reason": None, "source_used": "none"}

    prompt = f"Extract pre-enrollment patient flow counts from this text.\n\nSOURCE: {source_label}\n\n{text}"
    resp = client.messages.create(
        model=MODEL,
        max_tokens=512,
        system=_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
    )
    result = json.loads(next(b.text for b in resp.content if b.type == "text"))
    result["source_used"] = source_label
    time.sleep(LLM_SLEEP)
    return result


# ── Merge ─────────────────────────────────────────────────────────────────────

def merge(trial: dict[str, Any], extracted: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Update only null funnel fields. Returns updated trial + list of changed fields."""
    fc = trial.setdefault("funnel_counts", {})
    changed: list[str] = []

    for stage in ("screened", "eligible", "consented", "interest", "contacted"):
        val = extracted.get(stage)
        if val is not None and fc.get(stage) is None:
            fc[stage] = val
            changed.append(stage)

    # Update primary_failure_reason if null and we got something
    reason = extracted.get("pre_enrollment_failure_reason")
    if reason and not trial.get("primary_failure_reason"):
        trial["primary_failure_reason"] = reason
        changed.append("primary_failure_reason")

    # Track enrichment provenance
    trial.setdefault("enrichment", {})["funnel_llm"] = {
        "source_used": extracted.get("source_used", "none"),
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

    # Skip if all pre-enrollment stages already filled
    fc = trial.get("funnel_counts", {})
    if all(fc.get(s) is not None for s in ("screened", "eligible", "consented")):
        return {"nct_id": nct_id, "status": "already_complete", "changed": []}

    # ── 1. CT.gov free text + embedded PMIDs ──
    raw_fp = raw_dir / f"{nct_id}.json"
    ctgov_t = ""
    ct_pmids: list[str] = []
    if raw_fp.exists():
        raw_study = json.loads(raw_fp.read_text(encoding="utf-8"))
        ctgov_t = ctgov_text(raw_study)
        ct_pmids = ctgov_ref_pmids(raw_study)

    # ── 2. PubMed — prefer CT.gov-embedded PMIDs, fall back to search ──
    pmids = ct_pmids if ct_pmids else pubmed_search(nct_id)
    abstract_t = pubmed_abstracts(pmids) if pmids else ""

    # ── 3. PMC full text ──
    pmcid_map = pmid_to_pmcid(pmids) if pmids else {}
    pmc_t = ""
    if pmcid_map:
        first_pmcid = next(iter(pmcid_map.values()))
        pmc_t = pmc_fulltext(first_pmcid)

    # ── Choose best text & label ──
    if pmc_t:
        text, label = pmc_t, "pmc_fulltext"
    elif abstract_t:
        text, label = abstract_t, "pubmed_abstract"
    elif ctgov_t:
        text, label = ctgov_t, "ctgov_text"
    else:
        return {"nct_id": nct_id, "status": "no_text", "changed": []}

    # ── LLM extraction ──
    extracted = llm_extract(client, text, label)
    trial, changed = merge(trial, extracted)

    if not dry_run and changed:
        trial_path.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "nct_id": nct_id,
        "status": "enriched" if changed else "no_new_data",
        "changed": changed,
        "source": label,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich funnel stages via LLM.")
    parser.add_argument("--trialsdir", default="data/gold_trials", help="Trial JSON directory")
    parser.add_argument("--rawdir",    default="data/ctgov/raw",    help="CT.gov raw JSON directory")
    parser.add_argument("--max",       type=int, default=0,         help="Max trials to process (0=all)")
    parser.add_argument("--dry-run",   action="store_true",         help="Extract but do not save")
    args = parser.parse_args()

    trials_dir = Path(args.trialsdir)
    raw_dir    = Path(args.rawdir)
    files      = sorted(trials_dir.glob("NCT*.json"))
    if args.max:
        files = files[:args.max]

    client = anthropic.Anthropic()
    console.print(f"[bold]Enrich funnel LLM[/bold] — {len(files)} trials, model={MODEL}")

    summary = {"enriched": 0, "no_new_data": 0, "no_text": 0, "already_complete": 0, "error": 0}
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
                    console.print(
                        f"  [green]{result['nct_id']}[/green] +{result['changed']} "
                        f"([dim]{result.get('source','')}[/dim])"
                    )
            except Exception as e:
                console.print(f"  [red]{fp.stem}: {e}[/red]")
                summary["error"] += 1
            prog.advance(task)

    console.print(f"\n[bold]Done.[/bold] {'(dry-run) ' if args.dry_run else ''}{dict(summary)}")
    if fields_updated:
        console.print("[bold]Fields updated:[/bold]", fields_updated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
