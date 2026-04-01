from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn


CTGOV_BASE_URL = "https://clinicaltrials.gov/api/v2/studies"

Status = Literal["COMPLETED", "TERMINATED", "WITHDRAWN"]


@dataclass(frozen=True)
class StopClassification:
    category: str
    confidence: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _http_get_json(url: str, *, timeout_s: int = 60) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "ct-funnel-intel/0.1"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _build_ctgov_url(
    *,
    overall_statuses: list[Status],
    page_size: int,
    page_token: str | None,
    query_term: str | None,
) -> str:
    params: dict[str, str] = {
        "filter.overallStatus": ",".join(overall_statuses),
        "pageSize": str(page_size),
    }
    if page_token:
        params["pageToken"] = page_token
    if query_term:
        params["query.term"] = query_term
    return f"{CTGOV_BASE_URL}?{urllib.parse.urlencode(params)}"


def _extract_nct_id(study: dict[str, Any]) -> str | None:
    ident = (
        study.get("protocolSection", {})
        .get("identificationModule", {})
        .get("nctId")
    )
    if isinstance(ident, str) and ident.startswith("NCT"):
        return ident
    return None


def _status_module(study: dict[str, Any]) -> dict[str, Any]:
    return study.get("protocolSection", {}).get("statusModule", {}) or {}


def _get_overall_status(study: dict[str, Any]) -> str | None:
    v = _status_module(study).get("overallStatus")
    return v if isinstance(v, str) else None


def _get_why_stopped(study: dict[str, Any]) -> str | None:
    v = _status_module(study).get("whyStopped")
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return None


_RX = lambda s: re.compile(s, re.IGNORECASE)  # noqa: E731


STOP_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    # ── recruitment / accrual ────────────────────────────────────────────────
    ("recruitment_failure", "high", _RX(r"\b(poor|slow|low|minimal|very poor|limited)\s+(recruit\w*|accru\w*|enroll\w*|enrolment)\b")),
    ("recruitment_failure", "high", _RX(r"\b(insufficient|inadequate)\s+(recruit\w*|accru\w*|enroll\w*)\b")),
    ("recruitment_failure", "high", _RX(r"\b(lack of|due to lack of)\s+(accrual|enrollment|enrolment|recruitment|inclusions|participants|subjects)\b")),
    ("recruitment_failure", "high", _RX(r"\b(no|not enough|unable to|failure to|could not|never)\s+\w{0,10}\s*(enroll\w*|recruit\w*|accru\w*)\b")),
    ("recruitment_failure", "high", _RX(r"\b(difficulty|difficulties|difficult|diffculty)\s+(in\s+|with\s+|of\s+)?(recruit\w*|enroll\w*|enrolment|accrual|inclusions|including subjects|participant enrollment)\b")),
    ("recruitment_failure", "high", _RX(r"\b(challenges? in recruiting|recruitment challenges?)\b")),
    ("recruitment_failure", "high", _RX(r"\b(study failed to recruit|terminated due to.{0,30}recruit\w*|stopped.{0,30}(enrollment|recruitment))\b")),
    ("recruitment_failure", "high", _RX(r"\b(enrollment|enrolment|accrual|recruitment|inclusions)\s+(difficulties|issues|problems|rate|too low|not reached|never began|slowed|took too long)\b")),
    ("recruitment_failure", "high", _RX(r"\b(not enough patients|no patient uptake|no accrual|no inclusions|no local inclusions)\b")),
    ("recruitment_failure", "high", _RX(r"\b(insufficient|inadequate|insufficient number of subjects meeting) inclusion criteria\b")),
    ("recruitment_failure", "high", _RX(r"\binability to recruit patients.{0,30}(meet|criteria)\b")),
    ("recruitment_failure", "medium", _RX(r"\b(enrollment|accrual)\b.{0,40}\b(fail|issue|problem|difficulty)\b")),
    ("recruitment_failure", "medium", _RX(r"\b(lack of participants|unable to recruit|not suffici\w+ recruit\w*)\b")),
    ("recruitment_failure", "medium", _RX(r"\b(slow\w*|poor)\s+patient\s+(recruit\w*|enroll\w*)\b")),
    ("recruitment_failure", "medium", _RX(r"\brecruitment (not reached|not meeting expectations)\b")),
    ("recruitment_failure", "high", _RX(r"\bno participants? enrolled\b")),
    ("recruitment_failure", "high", _RX(r"\b(prematurely stopped|terminated prematurely).{0,50}(enroll\w*|patient|recruit\w*|accrual|subject)\b")),
    ("recruitment_failure", "high", _RX(r"\b(terminated|stopped|withdrawn).{0,50}(insufficient|lack of).{0,30}(participant|patient|subject|enrollment|enrolment)\b")),
    ("recruitment_failure", "high", _RX(r"\b(small number of study participants|study subjects to recruit|great difficulty in finding patients)\b")),
    ("recruitment_failure", "high", _RX(r"\b(rate of inclusion too low|lack of sufficient accrual|no plan to continue enrollment)\b")),
    ("recruitment_failure", "medium", _RX(r"\bissues with recruitment\b")),
    ("recruitment_failure", "medium", _RX(r"\benrollments? slowed\b")),
    # ── retention / dropout / compliance ────────────────────────────────────
    ("dropout_or_retention", "high", _RX(r"\b(high|excessive)\s+(dropout|attrition)\b")),
    ("dropout_or_retention", "medium", _RX(r"\b(noncompliance|non-compliance|poor adherence)\b")),
    ("dropout_or_retention", "medium", _RX(r"\b(lost to follow[- ]up)\b")),
    # ── safety ───────────────────────────────────────────────────────────────
    ("safety", "high", _RX(r"\b(safety|adverse event|serious adverse|toxicolog\w*|drug.related harm)\b")),
    ("safety", "high", _RX(r"\b(high rate of morbidity|unexpected toxicity|benefit.risk ratio)\b")),
    # ── efficacy / futility ──────────────────────────────────────────────────
    ("efficacy_or_futility", "high", _RX(r"\b(futility|ineffective|lack of efficacy|not efficacious)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(interim analysis|DSMB|DMC|data review).{0,80}(terminat|stop|halt|end|no (effect|trend|tendency|difference|benefit)|result|interrupt)\w*")),
    ("efficacy_or_futility", "high", _RX(r"\bDSMB interim anal\w*\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(did not meet|not meeting|failed to meet)\s+(its\s+)?(primary\s+)?(efficacy|endpoint|hypothesis|target efficacy profile)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(no statistical|no significant)\s+(difference|benefit|effect)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(inferior to|showed no benefit|superseded by|no response of the treatment|no reponse)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(insufficient power|insufficient power to show)\b")),
    ("efficacy_or_futility", "high", _RX(r"\bthis study was (terminated|stopped).{0,30}(interim analysis|results of.{0,20}study)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(larger studies?|phase (ii|iii|2|3) study).{0,60}(failed to show|showed no|demonstrated no)\b")),
    ("efficacy_or_futility", "high", _RX(r"\b(experimental treatment not superior|little evidence of clinical activity)\b")),
    ("efficacy_or_futility", "medium", _RX(r"\b(efficacy)\b.{0,30}\b(low|insufficient|lack)\b")),
    ("efficacy_or_futility", "medium", _RX(r"\b(results from (interim|sister|another|prior) study|dose escalation.{0,30}did not identify)\b")),
    ("efficacy_or_futility", "medium", _RX(r"\b(preliminary (findings|analysis|results)).{0,80}(unlikely|not|faulty|no)\b")),
    # ── sponsor / business ───────────────────────────────────────────────────
    ("sponsor_business", "high", _RX(r"\b(sponsor decision|business decision|strategic decision)\b")),
    ("sponsor_business", "high", _RX(r"\b(company|sponsor|business)\s+(decision|strategy|objectives?|priorities|resource constraints|discontinued|no longer)\b")),
    ("sponsor_business", "high", _RX(r"\b(stopped|terminated|closed|discontinued|withdrawn)\s+by the sponsor\b")),
    ("sponsor_business", "high", _RX(r"\bsponsor (decided|will discontinue|terminated|did not fund|is re-evaluating|asset acquired)\b")),
    ("sponsor_business", "high", _RX(r"\b(discontinuation of (all|the|development|program)|discontinued (development|all projects))\b")),
    ("sponsor_business", "high", _RX(r"\b(no longer pursuing|no longer developing|clinical development.{0,30}discontinued)\b")),
    ("sponsor_business", "high", _RX(r"\b(removed from (oncology|development|program)|stopping the marketing|change (of|in) (business|company) strategy)\b")),
    ("sponsor_business", "high", _RX(r"\b(program terminated|development terminated|development path)\b")),
    ("sponsor_business", "high", _RX(r"\b(has decided to discontinue|decided to (end|close|terminate|discontinue))\b")),
    ("sponsor_business", "high", _RX(r"\b(scientific and business considerations|business planning purposes)\b")),
    ("sponsor_business", "high", _RX(r"\b(NX Development|corporate collaboration discontinued|inability to continue corporate)\b")),
    ("sponsor_business", "medium", _RX(r"\b(no longer developing|no longer pursuing)\b")),
    # ── funding ───────────────────────────────────────────────────────────────
    ("funding", "high", _RX(r"\b(funding|budget|financial\w*)\b")),
    ("funding", "high", _RX(r"\b(lack of|no|without|not)\s+(fund\w*|financ\w*)\b")),
    ("funding", "high", _RX(r"\b(trial not funded|run out of.{0,20}grant|reimbursement.{0,20}not feasible|no financement)\b")),
    # ── operational / logistics ───────────────────────────────────────────────
    ("operational", "high", _RX(r"\b(logistic|feasib\w*|operational|staffing|resources)\b")),
    ("operational", "high", _RX(r"\bP\.?I\.?\b.{0,40}\b(left|leav\w*|relocat\w*|resign\w*|retired|transfer\w*|no longer|leaving|not available|decision|closed this study|changed work|transitioning|has left|is transitioning|decided to|has decided)\b")),
    ("operational", "high", _RX(r"\b(investigator|researcher|fellow|doctor|therapist|principal investigator)\b.{0,40}\b(left|leav\w*|relocat\w*|resign\w*|retired|transfer\w*|no longer|sabbatical|completing residency|choice|decision)\b")),
    ("operational", "high", _RX(r"\b(drug supply|IMP|investigational (medicinal|drug)|study drug).{0,30}(issue|unavailab|shortage|supply)\b")),
    ("operational", "high", _RX(r"\b(study (never (started|began|initiated|opened|activated)|not initiated|was not initiated|cancelled|canceled|never started))\b")),
    ("operational", "high", _RX(r"\b(trial (did not activate|never opened|was never opened))\b")),
    ("operational", "high", _RX(r"\b(never been started|the trial was never opened|withdrawn.{0,20}never opened)\b")),
    ("operational", "high", _RX(r"\b(shortage of.{0,20}study drug|supply of.{0,20}drug|drug.{0,20}supply)\b")),
    ("operational", "high", _RX(r"\b(breakdown of communication|lack of personnel|limitations in.{0,20}personnel)\b")),
    ("operational", "high", _RX(r"\b(site)\b.{0,30}\b(closure|closed|not participating)\b")),
    ("operational", "medium", _RX(r"\b(collaborat\w+).{0,30}(left|discontinued|no longer)\b")),
    ("operational", "medium", _RX(r"\b(because of|due to)\s+(logistical|administrative|equipment|supply)\b")),
    ("operational", "high", _RX(r"\b(IMP\b|investigational medicinal product)\b")),
    ("operational", "high", _RX(r"\btemporarily closed.{0,30}(pending|availab)\b")),
    ("operational", "high", _RX(r"\b(due to limited support staff|unable to get started|study unable to get started)\b")),
    ("operational", "high", _RX(r"\b(problems with the provision of|unable to engage)\b")),
    ("operational", "high", _RX(r"\b(study never started|never opened to accrual|the trial was never opened|never been started)\b")),
    # ── protocol / design changes ─────────────────────────────────────────────
    ("protocol_or_design", "high", _RX(r"\b(protocol)\b.{0,30}\b(amend|change|modif|cumbersome|replaced|revision)\w*\b")),
    ("protocol_or_design", "high", _RX(r"\b(study hypothesis was faulty|database sample size was inadequate|change in procedure)\b")),
    ("protocol_or_design", "medium", _RX(r"\b(replaced by (another|a new|different) protocol|this study is being replaced)\b")),
    # ── regulatory / ethics ───────────────────────────────────────────────────
    ("regulatory", "high", _RX(r"\b(IRB|ethics|regulator\w*|FDA|IND withdrawn|IDE submission)\b")),
    ("regulatory", "medium", _RX(r"\b(authorit\w+|authorities).{0,30}(forbidden|prohibited|vorbidden|issue)\b")),
    ("regulatory", "medium", _RX(r"\b(withdrawn prior to (gaining|receiving) approvals|late approval)\b")),
    # ── external events ───────────────────────────────────────────────────────
    ("covid19", "high", _RX(r"\b(COVID|SARS-CoV-2|pandemic)\b")),
]


def classify_why_stopped(why_stopped: str | None) -> StopClassification:
    if not why_stopped:
        return StopClassification(category="unknown", confidence="unknown")
    for cat, conf, rx in STOP_RULES:
        if rx.search(why_stopped):
            return StopClassification(category=cat, confidence=conf)
    return StopClassification(category="other", confidence="low")


def iter_ctgov_studies(
    *,
    statuses: list[Status],
    page_size: int,
    max_studies: int | None,
    sleep_s: float,
    query_term: str | None,
) -> Iterable[dict[str, Any]]:
    token: str | None = None
    yielded = 0
    while True:
        url = _build_ctgov_url(
            overall_statuses=statuses,
            page_size=page_size,
            page_token=token,
            query_term=query_term,
        )
        payload = _http_get_json(url)
        studies = payload.get("studies") or []
        if not isinstance(studies, list) or not studies:
            return

        for s in studies:
            if not isinstance(s, dict):
                continue
            yield s
            yielded += 1
            if max_studies is not None and yielded >= max_studies:
                return

        token = payload.get("nextPageToken")
        if not token:
            return
        if sleep_s > 0:
            time.sleep(sleep_s)


def write_ndjson(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch load CT.gov studies by status.")
    parser.add_argument(
        "--outdir",
        default=str(Path("data") / "ctgov"),
        help="Output directory (default: data/ctgov).",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="CT.gov pageSize (v2 API).",
    )
    parser.add_argument(
        "--max-studies",
        type=int,
        default=0,
        help="Stop after N studies (0 = no limit).",
    )
    parser.add_argument(
        "--sleep-s",
        type=float,
        default=0.1,
        help="Sleep between pages to be polite.",
    )
    parser.add_argument(
        "--query-term",
        type=str,
        default="",
        help="Optional query.term filter (e.g. indication keyword).",
    )
    args = parser.parse_args()

    outdir = Path(args.outdir)
    page_size = max(1, min(int(args.page_size), 1000))
    max_studies = None if int(args.max_studies) <= 0 else int(args.max_studies)
    sleep_s = max(0.0, float(args.sleep_s))
    query_term = args.query_term.strip() or None

    raw_dir = outdir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    console = Console()
    console.print(f"[bold]CT.gov batch load[/bold] -> {outdir.resolve()}")

    def ingest(statuses: list[Status], label: str) -> int:
        rows: list[dict[str, Any]] = []
        with Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            transient=True,
        ) as progress:
            task = progress.add_task(f"Fetching {label}…", total=None)
            for study in iter_ctgov_studies(
                statuses=statuses,
                page_size=page_size,
                max_studies=max_studies,
                sleep_s=sleep_s,
                query_term=query_term,
            ):
                nct = _extract_nct_id(study) or "unknown"
                overall = _get_overall_status(study)
                why = _get_why_stopped(study)
                stop_cls = classify_why_stopped(why) if overall in {"TERMINATED", "WITHDRAWN"} else None

                # Persist raw record per trial for downstream parsing/normalization.
                raw_path = raw_dir / f"{nct}.json"
                raw_path.write_text(json.dumps(study, ensure_ascii=False, indent=2), encoding="utf-8")

                row: dict[str, Any] = {
                    "nct_id": nct,
                    "overall_status": overall,
                    "why_stopped": why,
                    "why_stopped_category": stop_cls.category if stop_cls else None,
                    "why_stopped_confidence": stop_cls.confidence if stop_cls else None,
                    "fetched_at_utc": _utc_now_iso(),
                }
                rows.append(row)
                progress.advance(task, 1)

        ndjson_path = outdir / f"{label}.ndjson"
        return write_ndjson(ndjson_path, rows)

    n_completed = ingest(["COMPLETED"], "completed")
    n_stopped = ingest(["TERMINATED", "WITHDRAWN"], "terminated_withdrawn")

    console.print(
        f"[bold]Wrote[/bold] completed={n_completed} rows, terminated_withdrawn={n_stopped} rows"
    )
    console.print(f"[dim]Raw JSON saved under {raw_dir.resolve()}[/dim]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

