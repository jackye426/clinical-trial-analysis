"""ClinicalTrials.gov API v2 client."""
from __future__ import annotations
import time
import urllib.parse
import urllib.request
import json
from typing import Optional

BASE_URL = "https://clinicaltrials.gov/api/v2"

# Fields we need — keeps response payload small
_FIELDS = ",".join([
    "NCTId",
    "BriefTitle",
    "OfficialTitle",
    "LeadSponsorName",
    "LeadSponsorClass",
    "OverallStatus",
    "StartDate",
    "CompletionDate",
    "Phase",
    "EnrollmentCount",
    "EnrollmentType",
    "StudyType",
    "EligibilityCriteria",
    "ParticipantFlowModule",
    "RecruitmentDetails",
    "PreAssignmentDetails",
])


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_study(nct_id: str) -> dict:
    """Fetch a single study by NCT ID. Returns raw API response dict."""
    url = f"{BASE_URL}/studies/{nct_id}"
    return _get(url)


def search_studies(
    query: str,
    indication: Optional[str] = None,
    phase: Optional[str] = None,
    status: str = "COMPLETED",
    has_results: bool = True,
    page_size: int = 20,
    next_page_token: Optional[str] = None,
) -> dict:
    """
    Search ClinicalTrials.gov and return raw response with studies + nextPageToken.

    Args:
        query:           Free-text search term (condition, drug, etc.)
        indication:      Filter by condition (maps to query.cond)
        phase:           e.g. "PHASE3"
        status:          e.g. "COMPLETED" (only completed trials have flow data)
        has_results:     If True, filter to studies with posted results
        page_size:       1–1000
        next_page_token: For pagination
    """
    params: dict[str, str] = {
        "pageSize": str(page_size),
        "fields": _FIELDS,
        "sort": "LastUpdatePostDate:desc",
    }

    if query:
        params["query.term"] = query
    if indication:
        params["query.cond"] = indication
    if phase:
        # CT.gov v2 phase filter uses query.term with AREA syntax
        existing = params.get("query.term", "")
        phase_term = f"AREA[Phase]{phase}"
        params["query.term"] = f"{existing} {phase_term}".strip()
    if status:
        params["filter.overallStatus"] = status
    if has_results:
        params["query.resultsFirst"] = "true"
    if next_page_token:
        params["pageToken"] = next_page_token

    url = f"{BASE_URL}/studies?" + urllib.parse.urlencode(params)
    return _get(url)


def fetch_batch(nct_ids: list[str], delay: float = 0.5) -> list[dict]:
    """Fetch multiple studies by NCT ID with a small delay between requests."""
    results = []
    for nct_id in nct_ids:
        results.append(fetch_study(nct_id))
        if delay:
            time.sleep(delay)
    return results
