from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn


CTGOV_RAW_DIR_DEFAULT = Path("data") / "ctgov" / "raw"
TRIALS_DIR_DEFAULT = Path("data") / "trials"
PAPERS_DIR_DEFAULT = Path("data") / "papers" / "pmc"


@dataclass(frozen=True)
class ConsortCounts:
    screened: int | None = None
    eligible: int | None = None
    consented: int | None = None


def _http_get_json(url: str, *, timeout_s: int = 60) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "ct-funnel-intel/0.1"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get_bytes(url: str, *, timeout_s: int = 120) -> tuple[bytes, str | None]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ct-funnel-intel/0.1",
            "Accept": "application/pdf,text/html;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        content_type = None
        try:
            content_type = resp.headers.get("Content-Type")
        except Exception:
            content_type = None
        return resp.read(), content_type


def _safe_int(x: str | None) -> int | None:
    if not x:
        return None
    x = x.replace(",", "").strip()
    try:
        return int(x)
    except ValueError:
        return None


def _trial_id_from_raw(study: dict[str, Any]) -> str | None:
    v = study.get("protocolSection", {}).get("identificationModule", {}).get("nctId")
    return v if isinstance(v, str) and v.startswith("NCT") else None


def _derived_pmids(study: dict[str, Any]) -> list[str]:
    refs = (
        study.get("protocolSection", {})
        .get("referencesModule", {})
        .get("references", [])
    )
    out: list[str] = []
    if not isinstance(refs, list):
        return out
    for r in refs:
        if not isinstance(r, dict):
            continue
        if r.get("type") != "DERIVED":
            continue
        pmid = r.get("pmid")
        if isinstance(pmid, str) and pmid.isdigit():
            out.append(pmid)
    return out

def _derived_citations(study: dict[str, Any]) -> list[str]:
    refs = (
        study.get("protocolSection", {})
        .get("referencesModule", {})
        .get("references", [])
    )
    out: list[str] = []
    if not isinstance(refs, list):
        return out
    for r in refs:
        if not isinstance(r, dict):
            continue
        if r.get("type") != "DERIVED":
            continue
        c = r.get("citation")
        if isinstance(c, str) and c.strip():
            out.append(c.strip())
    return out

def pmid_to_pmcid(pmids: list[str]) -> dict[str, str]:
    """
    Resolve PMID -> PMCID for open-access articles in PMC.
    Uses NCBI PMC ID Converter API.
    """
    if not pmids:
        return {}
    # API supports up to 200 ids per request; keep it simple.
    mapping: dict[str, str] = {}
    chunk_size = 200
    for i in range(0, len(pmids), chunk_size):
        chunk = pmids[i : i + chunk_size]
        url = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?" + urllib.parse.urlencode(
            {
                "ids": ",".join(chunk),
                "format": "json",
                # identify ourselves; email is required by NCBI policies for some APIs
                "tool": "ct-funnel-intel",
                "email": "example@example.com",
            }
        )
        payload = _http_get_json(url)
        records = payload.get("records", [])
        if not isinstance(records, list):
            continue
        for rec in records:
            if not isinstance(rec, dict):
                continue
            pmid = rec.get("pmid")
            pmcid = rec.get("pmcid")
            if isinstance(pmid, int):
                pmid = str(pmid)
            if isinstance(pmid, str) and isinstance(pmcid, str) and pmcid.startswith("PMC"):
                mapping[pmid] = pmcid
        time.sleep(0.34)
    return mapping


def download_pmc_pdf(pmcid: str, dest: Path) -> None:
    """
    Download the PDF from the PMC article page.
    We fetch the article page and find a /articles/PMCxxxx/pdf/... link.
    """
    article_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
    html_bytes, _ = _http_get_bytes(article_url, timeout_s=60)
    html = html_bytes.decode("utf-8", errors="ignore")

    m = re.search(r'href="(/articles/%s/pdf/[^"]+\.pdf)"' % re.escape(pmcid), html)
    if not m:
        # Some pages use data-ga-action or different link formats; try a broader pattern.
        m = re.search(r'(/articles/%s/pdf/[^"<>]+\.pdf)' % re.escape(pmcid), html)
    if not m:
        raise RuntimeError(f"Could not find PDF link on PMC page for {pmcid}")

    pdf_path = m.group(1)
    pdf_url = urllib.parse.urljoin("https://pmc.ncbi.nlm.nih.gov", pdf_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Some PMC endpoints serve HTML unless forced to download.
    for candidate in (pdf_url, f"{pdf_url}?download=1"):
        data, ctype = _http_get_bytes(candidate, timeout_s=120)
        # Heuristic: real PDFs start with %PDF
        if data[:4] == b"%PDF":
            dest.write_bytes(data)
            return
        # Sometimes content-type is accurate even if bytes aren't.
        if ctype and "application/pdf" in ctype.lower() and len(data) > 1000:
            dest.write_bytes(data)
            return

    raise RuntimeError(f"PMC PDF fetch did not return PDF bytes for {pmcid}")


def pdf_to_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    parts: list[str] = []
    for page in reader.pages:
        t = page.extract_text() or ""
        parts.append(t)
    return "\n".join(parts)


def extract_consort_counts(text: str) -> ConsortCounts:
    # Common CONSORT phrases:
    # - Assessed for eligibility (n=XXX)
    # - Eligible (n=XXX)
    # - Provided informed consent (n=XXX)
    rx_assessed = re.search(r"assessed\s+for\s+eligibility\s*\(n\s*=\s*([0-9,]+)\)", text, re.I)
    rx_eligible = re.search(r"\beligible\b\s*\(n\s*=\s*([0-9,]+)\)", text, re.I)
    rx_consent = re.search(r"(informed\s+consent|provided\s+consent|consented)\s*\(n\s*=\s*([0-9,]+)\)", text, re.I)

    screened = _safe_int(rx_assessed.group(1)) if rx_assessed else None
    eligible = _safe_int(rx_eligible.group(1)) if rx_eligible else None
    consented = _safe_int(rx_consent.group(2)) if rx_consent else None

    return ConsortCounts(screened=screened, eligible=eligible, consented=consented)


def merge_into_trial_json(trial_path: Path, *, pmids: list[str], pmcids: dict[str, str], consort: ConsortCounts) -> None:
    trial = json.loads(trial_path.read_text(encoding="utf-8"))
    trial.setdefault("source_links", [])
    trial.setdefault("data_availability", {})

    # Record publication identifiers (even if not downloadable)
    trial["data_availability"]["pubmed_pmids"] = pmids
    trial["data_availability"]["pmc_pmcids"] = sorted(set(pmcids.values()))

    # Merge counts only if they are currently null.
    fc = trial.get("funnel_counts", {})
    if isinstance(fc, dict):
        if fc.get("screened") is None and consort.screened is not None:
            fc["screened"] = consort.screened
        if fc.get("eligible") is None and consort.eligible is not None:
            fc["eligible"] = consort.eligible
        if fc.get("consented") is None and consort.consented is not None:
            fc["consented"] = consort.consented
        trial["funnel_counts"] = fc

    trial["normalized_at_utc"] = trial.get("normalized_at_utc")  # leave original
    trial["consort_ingested_at_utc"] = datetime_utc_iso()
    trial_path.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")


def datetime_utc_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch PMC PDFs and extract CONSORT flow counts.")
    parser.add_argument("--rawdir", default=str(CTGOV_RAW_DIR_DEFAULT))
    parser.add_argument("--trialsdir", default=str(TRIALS_DIR_DEFAULT))
    parser.add_argument("--papersdir", default=str(PAPERS_DIR_DEFAULT))
    parser.add_argument("--max-trials", type=int, default=50, help="Process up to N trials (0 = no limit).")
    parser.add_argument("--sleep-s", type=float, default=0.25)
    parser.add_argument(
        "--only-with-derived",
        action="store_true",
        help="Skip trials without DERIVED PubMed references.",
    )
    args = parser.parse_args()

    rawdir = Path(args.rawdir)
    trialsdir = Path(args.trialsdir)
    papersdir = Path(args.papersdir)

    raw_files = sorted(rawdir.glob("NCT*.json"))
    if args.max_trials and args.max_trials > 0:
        raw_files = raw_files[: args.max_trials]

    console = Console()
    console.print(f"[bold]CONSORT from PMC[/bold] trials={len(raw_files)}")

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), transient=True) as progress:
        task = progress.add_task("Resolving + extracting…", total=len(raw_files))
        for fp in raw_files:
            study = json.loads(fp.read_text(encoding="utf-8"))
            trial_id = _trial_id_from_raw(study)
            if not trial_id:
                progress.advance(task, 1)
                continue

            pmids = _derived_pmids(study)
            citations = _derived_citations(study)
            if args.only_with_derived and not pmids and not citations:
                progress.advance(task, 1)
                continue
            pmcid_map = pmid_to_pmcid(pmids)

            consort = ConsortCounts()
            # Best-effort: try the first PMID that resolves to PMC
            chosen = None
            for pmid in pmids:
                if pmid in pmcid_map:
                    chosen = pmcid_map[pmid]
                    break
            if chosen:
                pdf_path = papersdir / f"{chosen}.pdf"
                if not pdf_path.exists():
                    try:
                        download_pmc_pdf(chosen, pdf_path)
                    except Exception:
                        # If download fails, keep going; we still record IDs.
                        pdf_path = None  # type: ignore[assignment]
                if pdf_path and pdf_path.exists():
                    text = pdf_to_text(pdf_path)
                    consort = extract_consort_counts(text)

            trial_path = trialsdir / f"{trial_id}.json"
            if trial_path.exists():
                merge_into_trial_json(trial_path, pmids=pmids, pmcids=pmcid_map, consort=consort)
                # Also store citations (non-authoritative but useful for manual follow-up)
                trial = json.loads(trial_path.read_text(encoding="utf-8"))
                trial.setdefault("data_availability", {})
                trial["data_availability"]["derived_citations"] = citations
                trial_path.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")

            progress.advance(task, 1)
            time.sleep(max(0.0, float(args.sleep_s)))

    console.print("[bold]Done.[/bold] Updated trial JSON where PMC CONSORT text was found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

