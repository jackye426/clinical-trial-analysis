from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, field_validator, model_validator


# ── Enums / Literals ──────────────────────────────────────────────────────────

FailureNode = Literal[
    "interest_to_contacted",
    "contacted_to_screened",
    "screened_to_eligible",
    "eligible_to_consented",
    "consented_to_enrolled",
    "enrolled_to_completed",
    "unknown",
]

FailureType = Literal[
    "eligibility_mismatch",
    "compliance_failure",
    "burden_logistics",
    "medical_uncontrollable",
    "administrative",
    "unknown",
]

IntakeOwnership = Literal["centralized", "site_level", "hybrid", "unknown"]

RecruitmentModelOption = Literal[
    "self_referral_possible",
    "referral_required",
    "site_gated",
    "digital_first",
    "clinic_referred",
    "community_outreach",
    "unknown",
]

DropoutCategory = Literal[
    "lab_fail",
    "imaging_requirement_not_met",
    "diagnosis_not_confirmed",
    "biomarker_fail",
    "diary_noncompliance",
    "app_or_tech_failure",
    "consent_refusal",
    "burden_time",
    "travel_or_scheduling",
    "administrative_loss",
    "adverse_event",
    "disease_progression",
    "pregnancy_or_status_change",
    "lost_to_follow_up",
    "protocol_deviation",
    "other",
    "unknown",
]

ValueOpportunityCategory = Literal[
    "eligibility_filtering",
    "compliance_preparation",
    "burden_expectation_setting",
    "logistics_coordination",
    "low_or_no_value",
    "unknown",
]

ValueOpportunityStrength = Literal["high", "medium", "low", "unknown"]

VisitBurden = Literal["low", "medium", "high", "unknown"]
ComplianceBurden = Literal["low", "medium", "high", "unknown"]
TechRequirement = Literal["yes", "no", "unknown"]
ProcedureBurden = Literal["none", "low", "medium", "high", "unknown"]

FundingType = Literal["industry", "academic", "government", "mixed", "unknown"]
Phase = Literal["1", "2", "3", "4", "1/2", "2/3", "N/A", "unknown"]


# ── Sub-models ────────────────────────────────────────────────────────────────

class FunnelCounts(BaseModel):
    interest: Optional[int] = None
    contacted: Optional[int] = None
    screened: Optional[int] = None
    eligible: Optional[int] = None
    consented: Optional[int] = None
    enrolled: Optional[int] = None
    completed: Optional[int] = None


class PathwayFriction(BaseModel):
    requires_labs_pre_enrollment: Optional[bool] = None
    requires_imaging_pre_enrollment: Optional[bool] = None
    requires_run_in: Optional[bool] = None
    requires_in_person_visit_pre_eligibility: Optional[bool] = None
    requires_app_or_diary: Optional[bool] = None
    requires_diagnosis_confirmation: Optional[bool] = None
    requires_biomarker_or_central_testing: Optional[bool] = None


class BurdenProfile(BaseModel):
    visit_burden: Optional[VisitBurden] = None
    compliance_burden: Optional[ComplianceBurden] = None
    tech_requirement: Optional[TechRequirement] = None
    procedure_burden: Optional[ProcedureBurden] = None


class DropoutReason(BaseModel):
    stage: FailureNode
    category: DropoutCategory
    count: Optional[int] = None
    source_text: Optional[str] = None


class ValueOpportunity(BaseModel):
    category: Optional[ValueOpportunityCategory] = None
    strength: Optional[ValueOpportunityStrength] = None


# ── Derived metrics (auto-computed, not stored manually) ─────────────────────

class DerivedMetrics(BaseModel):
    screen_rate: Optional[float] = None
    eligibility_rate: Optional[float] = None
    consent_rate: Optional[float] = None
    enrollment_rate: Optional[float] = None
    completion_rate: Optional[float] = None
    enrollment_over_interest: Optional[float] = None
    completion_over_interest: Optional[float] = None
    pre_enrollment_loss_pct: Optional[float] = None
    total_attrition_pct: Optional[float] = None
    biggest_loss_stage: Optional[FailureNode] = None
    predictable_failure_flag: Optional[bool] = None
    pre_enrollment_failure_flag: Optional[bool] = None


# ── Top-level Trial ───────────────────────────────────────────────────────────

class Trial(BaseModel):
    # Metadata
    trial_id: str
    title: str
    sponsor: Optional[str] = None
    funding_type: Optional[FundingType] = None
    phase: Optional[Phase] = None
    indication: Optional[str] = None
    year: Optional[int] = None
    source_links: list[str] = []
    data_availability: Optional[str] = None

    # Funnel
    funnel_counts: FunnelCounts = FunnelCounts()

    # Core intelligence
    primary_failure_node: Optional[FailureNode] = None
    primary_failure_reason: Optional[str] = None
    failure_type: Optional[FailureType] = None
    predictable_upstream: Optional[bool] = None
    intake_ownership: Optional[IntakeOwnership] = None
    recruitment_model: list[RecruitmentModelOption] = []
    pathway_friction: PathwayFriction = PathwayFriction()
    burden_profile: BurdenProfile = BurdenProfile()
    dropout_reasons: list[DropoutReason] = []
    value_opportunity: ValueOpportunity = ValueOpportunity()

    # Derived (auto-computed on load/save)
    derived: DerivedMetrics = DerivedMetrics()

    @model_validator(mode="after")
    def compute_derived(self) -> Trial:
        f = self.funnel_counts
        d = DerivedMetrics()

        def rate(num, denom):
            if num is not None and denom and denom > 0:
                return round(num / denom, 4)
            return None

        d.screen_rate = rate(f.screened, f.interest)
        d.eligibility_rate = rate(f.eligible, f.screened)
        d.consent_rate = rate(f.consented, f.eligible)
        d.enrollment_rate = rate(f.enrolled, f.consented)
        d.completion_rate = rate(f.completed, f.enrolled)
        d.enrollment_over_interest = rate(f.enrolled, f.interest)
        d.completion_over_interest = rate(f.completed, f.interest)

        if f.interest and f.enrolled is not None:
            d.pre_enrollment_loss_pct = round(1 - (f.enrolled / f.interest), 4)
        if f.interest and f.completed is not None:
            d.total_attrition_pct = round(1 - (f.completed / f.interest), 4)

        # Biggest loss stage
        stages = [
            ("interest_to_contacted", f.interest, f.contacted),
            ("contacted_to_screened", f.contacted, f.screened),
            ("screened_to_eligible", f.screened, f.eligible),
            ("eligible_to_consented", f.eligible, f.consented),
            ("consented_to_enrolled", f.consented, f.enrolled),
            ("enrolled_to_completed", f.enrolled, f.completed),
        ]
        biggest_loss = None
        biggest_loss_count = -1
        for label, a, b in stages:
            if a is not None and b is not None:
                loss = a - b
                if loss > biggest_loss_count:
                    biggest_loss_count = loss
                    biggest_loss = label
        d.biggest_loss_stage = biggest_loss

        d.predictable_failure_flag = self.predictable_upstream
        pre_enrollment_nodes = {
            "interest_to_contacted",
            "contacted_to_screened",
            "screened_to_eligible",
            "eligible_to_consented",
            "consented_to_enrolled",
        }
        d.pre_enrollment_failure_flag = (
            self.primary_failure_node in pre_enrollment_nodes
            if self.primary_failure_node
            else None
        )

        self.derived = d
        return self
