"""
Map a raw ClinicalTrials.gov API v2 response to our Trial schema.

CT.gov structure:
  response["protocolSection"]  — design, status, eligibility, sponsor
  response["resultsSection"]["participantFlowModule"]  — funnel counts, dropouts
"""
from __future__ import annotations
import re
from typing import Optional
from .schema import (
    Trial, FunnelCounts, PathwayFriction, BurdenProfile,
    DropoutReason, ValueOpportunity,
    DropoutCategory, FailureNode,
)


# ── Dropout reason text → our category ───────────────────────────────────────

_DROPOUT_PATTERNS: list[tuple[re.Pattern, DropoutCategory]] = [
    (re.compile(r"lab|blood|hba1c|glucose|creatinine|hemoglobin", re.I), "lab_fail"),
    (re.compile(r"imag|mri|ct scan|x-ray|ultrasound", re.I), "imaging_requirement_not_met"),
    (re.compile(r"diagnosis|diagnos|not meet.*criter|inclusion.*criter", re.I), "diagnosis_not_confirmed"),
    (re.compile(r"biomarker|genotyp|mutation|pcr|assay", re.I), "biomarker_fail"),
    (re.compile(r"diary|compliance|complian|non-compli|noncomplian|adherence", re.I), "diary_noncompliance"),
    (re.compile(r"app|device|technolog|software|digital", re.I), "app_or_tech_failure"),
    (re.compile(r"refus|declin|withdraw.*consent|consent.*withdraw|not.*wish", re.I), "consent_refusal"),
    (re.compile(r"time|burden|commit|schedul.*conflict|work.*conflict", re.I), "burden_time"),
    (re.compile(r"travel|transport|distance|location|schedul", re.I), "travel_or_scheduling"),
    (re.compile(r"admin|screen.*fail|protocol.*devia|eligib.*fail", re.I), "administrative_loss"),
    (re.compile(r"adverse|side effect|toxicit|tolerability", re.I), "adverse_event"),
    (re.compile(r"progression|worsen|deteriorat|disease.*progress", re.I), "disease_progression"),
    (re.compile(r"pregnan|maternal|birth|fertility|lactati", re.I), "pregnancy_or_status_change"),
    (re.compile(r"lost.*follow|lost to follow|ltfu|contact|unreachable", re.I), "lost_to_follow_up"),
    (re.compile(r"protocol.*deviat|deviat.*protocol|violation", re.I), "protocol_deviation"),
]

def _classify_dropout(text: str) -> DropoutCategory:
    for pattern, category in _DROPOUT_PATTERNS:
        if pattern.search(text):
            return category
    return "unknown"


# ── Sponsor class → funding type ─────────────────────────────────────────────

_SPONSOR_CLASS_MAP = {
    "INDUSTRY": "industry",
    "NIH": "government",
    "OTHER_GOV": "government",
    "NETWORK": "academic",
    "OTHER": "academic",
}

def _map_funding(sponsor_class: Optional[str]) -> Optional[str]:
    if not sponsor_class:
        return "unknown"
    return _SPONSOR_CLASS_MAP.get(sponsor_class.upper(), "unknown")


# ── Phase string normalisation ────────────────────────────────────────────────

def _map_phase(phases: list[str]) -> Optional[str]:
    if not phases:
        return "unknown"
    raw = phases[0].upper().replace("PHASE", "").strip()
    mapping = {"1": "1", "2": "2", "3": "3", "4": "4", "1/2": "1/2", "2/3": "2/3", "NA": "N/A"}
    return mapping.get(raw, "unknown")


# ── Sum milestone counts across all groups ───────────────────────────────────

def _sum_milestone(milestones: list[dict], milestone_type: str) -> Optional[int]:
    for m in milestones:
        if m.get("type", "").upper() == milestone_type.upper():
            total = 0
            for ach in m.get("achievements", []):
                val = ach.get("numSubjects") or ach.get("numEvents")
                if val is not None:
                    try:
                        total += int(val)
                    except (ValueError, TypeError):
                        pass
            return total if total > 0 else None
    return None


def _find_milestone_fuzzy(milestones: list[dict], keywords: list[str]) -> Optional[int]:
    """Find a milestone whose type contains any keyword (case-insensitive)."""
    for m in milestones:
        mtype = m.get("type", "").lower()
        if any(kw.lower() in mtype for kw in keywords):
            total = 0
            for ach in m.get("achievements", []):
                val = ach.get("numSubjects") or ach.get("numEvents")
                if val is not None:
                    try:
                        total += int(val)
                    except (ValueError, TypeError):
                        pass
            return total if total > 0 else None
    return None


# ── Extract dropout reasons from flow periods ─────────────────────────────────

def _extract_dropout_reasons(periods: list[dict]) -> list[DropoutReason]:
    reasons: list[DropoutReason] = []
    for period in periods:
        period_title = period.get("title", "").lower()
        # Map period title to a stage (rough heuristic)
        if any(k in period_title for k in ["screen", "eligib"]):
            stage: FailureNode = "screened_to_eligible"
        elif any(k in period_title for k in ["enroll", "randomiz", "overall"]):
            stage = "enrolled_to_completed"
        else:
            stage = "enrolled_to_completed"

        for dw in period.get("dropWithdraws", []):
            dw_type = dw.get("type", "")
            count = sum(
                int(r["numSubjects"])
                for r in dw.get("reasons", [])
                if r.get("numSubjects") is not None
                and str(r["numSubjects"]).strip().lstrip("-").isdigit()
            )
            reasons.append(DropoutReason(
                stage=stage,
                category=_classify_dropout(dw_type),
                count=count if count > 0 else None,
                source_text=dw_type,
            ))
    return reasons


# ── Pathway friction heuristics from eligibility text ────────────────────────

def _infer_friction(criteria_text: str) -> PathwayFriction:
    t = criteria_text.lower() if criteria_text else ""
    return PathwayFriction(
        requires_labs_pre_enrollment=bool(re.search(r"\blab\b|blood test|hba1c|creatinine|hemoglobin|eGFR", t)),
        requires_imaging_pre_enrollment=bool(re.search(r"\bmri\b|\bct\b|x-ray|ultrasound|imaging|scan", t)),
        requires_run_in=bool(re.search(r"run.?in|lead.?in|wash.?out|washout", t)),
        requires_in_person_visit_pre_eligibility=bool(re.search(r"visit|clinic|in.?person|on.?site", t)),
        requires_app_or_diary=bool(re.search(r"diary|app\b|mobile|ecoa|e-diary|electronic", t)),
        requires_diagnosis_confirmation=bool(re.search(r"confirmed diagnosis|diagnosis of|documented diagnosis", t)),
        requires_biomarker_or_central_testing=bool(re.search(r"biomarker|central lab|central testing|genotyp|mutation|pcr", t)),
    )


# ── Main mapping function ─────────────────────────────────────────────────────

def map_ctgov_to_trial(raw: dict) -> Trial:
    """Convert a raw CT.gov API v2 study dict to a Trial object."""
    proto = raw.get("protocolSection", {})
    results = raw.get("resultsSection", {})

    ident = proto.get("identificationModule", {})
    status_mod = proto.get("statusModule", {})
    design_mod = proto.get("designModule", {})
    sponsor_mod = proto.get("sponsorCollaboratorsModule", {})
    eligibility_mod = proto.get("eligibilityModule", {})
    flow_mod = results.get("participantFlowModule", {})

    nct_id = ident.get("nctId", "UNKNOWN")
    if not re.fullmatch(r"NCT[0-9]+", nct_id if isinstance(nct_id, str) else ""):
        raise ValueError(f"Invalid ClinicalTrials.gov nctId: {nct_id!r}")
    title = ident.get("briefTitle") or ident.get("officialTitle", "")

    # Sponsor / funding
    lead_sponsor = sponsor_mod.get("leadSponsor", {})
    sponsor_name = lead_sponsor.get("name")
    funding_type = _map_funding(lead_sponsor.get("class"))

    # Phase
    phase = _map_phase(design_mod.get("phases", []))

    # Year from completion date or start date
    year = None
    for date_field in ["primaryCompletionDateStruct", "completionDateStruct", "startDateStruct"]:
        date_str = status_mod.get(date_field, {}).get("date", "")
        if date_str:
            try:
                year = int(date_str[:4])
                break
            except ValueError:
                pass

    # Enrollment count (most reliable for enrolled stage)
    enrollment_info = design_mod.get("enrollmentInfo", {})
    enrollment_count = None
    if enrollment_info.get("type") == "ACTUAL":
        try:
            enrollment_count = int(enrollment_info["count"])
        except (KeyError, TypeError, ValueError):
            pass

    # ── Funnel counts from participantFlowModule ──────────────────────────────
    periods = flow_mod.get("periods", [])
    all_milestones: list[dict] = []
    for p in periods:
        all_milestones.extend(p.get("milestones", []))

    started = _sum_milestone(all_milestones, "STARTED")
    completed = _sum_milestone(all_milestones, "COMPLETED")

    # Screened — look for a "Screened" milestone, fall back to None
    screened = _find_milestone_fuzzy(all_milestones, ["screen"])

    # Eligible — may appear as "Met Inclusion Criteria", "Eligible", "Randomized"
    eligible = _find_milestone_fuzzy(all_milestones, ["eligible", "met inclusion", "randomized", "randomised"])

    # Consented — "Consented", "Signed Consent", or fall back to STARTED
    consented = _find_milestone_fuzzy(all_milestones, ["consent"])

    # enrolled = ACTUAL enrollment count is most reliable; STARTED is a proxy
    enrolled = enrollment_count or started

    funnel = FunnelCounts(
        interest=None,       # CT.gov never has this
        contacted=None,      # CT.gov never has this
        screened=screened,
        eligible=eligible,
        consented=consented,
        enrolled=enrolled,
        completed=completed,
    )

    # ── Dropout reasons ───────────────────────────────────────────────────────
    dropout_reasons = _extract_dropout_reasons(periods)

    # ── Pathway friction from eligibility criteria text ───────────────────────
    criteria_text = eligibility_mod.get("eligibilityCriteria", "")
    pathway_friction = _infer_friction(criteria_text)

    return Trial(
        trial_id=nct_id,
        title=title,
        sponsor=sponsor_name,
        funding_type=funding_type,
        phase=phase,
        indication=None,       # not reliably available in brief response; set manually or via conditions module
        year=year,
        source_links=[f"https://clinicaltrials.gov/study/{nct_id}"],
        data_availability="CT.gov results posted" if flow_mod else "protocol only — no results",
        funnel_counts=funnel,
        primary_failure_node=None,      # requires human/LLM classification
        primary_failure_reason=None,
        failure_type=None,
        predictable_upstream=None,
        intake_ownership=None,
        recruitment_model=[],
        pathway_friction=pathway_friction,
        burden_profile=BurdenProfile(),
        dropout_reasons=dropout_reasons,
        value_opportunity=ValueOpportunity(),
    )
