"""REST API request and response contracts (frozen Phase 0 OpenAPI models)."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from .domain import (
    BadgeType,
    DecisionType,
    EmployeeRecord,
    ExceptionStatus,
    ProposalSource,
    PunchRecord,
    PunchType,
    Severity,
    ShiftRecord,
)
from .proposal import Proposal


class PunchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    punch_type: PunchType
    timestamp: str = Field(description="ISO-8601 local timestamp (e.g. 2026-11-04T17:02:00)")
    work_date: Optional[str] = Field(
        default=None,
        description="Optional shift anchor date YYYY-MM-DD; auto-resolved across overnight shifts when omitted",
    )
    note: Optional[str] = Field(default=None, max_length=500)


class TriggeredRuleDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    rule_name: str
    severity: Severity
    description: str
    evidence_punch_ids: list[str]
    evidence_summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class ValidatorCheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(description="V1 through V8")
    name: str
    passed: bool
    blocking: bool = Field(
        description="True for safety invariants V1-V6; False for routing checks V7-V8"
    )
    failure_code: Optional[str] = None
    details: str


class PayImpactPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hourly_rate: float
    regular_hours_before: float
    ot_hours_before: float
    regular_hours_after: float
    ot_hours_after: float
    regular_hours_delta: float
    ot_hours_delta: float
    total_hours_delta: float
    scheduled_net_hours: float
    projected_weekly_hours_after: float
    estimated_gross_pay_delta: float
    high_impact_threshold_hours: float
    requires_second_approver: bool
    explanation: str


class StoredProposalView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    proposal: Proposal
    source: ProposalSource
    model_name: str
    attempts: int
    retry_errors: list[str] = Field(default_factory=list)
    latency_ms: float
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    validator_checks: list[ValidatorCheckItem]
    all_blocking_passed: bool
    requires_second_approver: bool
    warning_banner: Optional[str] = None
    pay_impact: PayImpactPreview
    created_at: str


class ApprovalRecordView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: str
    exception_id: str
    actor_id: str
    actor_role: str
    decision: DecisionType
    approval_step: int = Field(description="1 for primary approval, 2 for second approval")
    comment: str
    created_at: str


class ExceptionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception_id: str
    employee_id: str
    employee_name: str
    department: str
    work_date: str
    rule_id: str
    rule_name: str
    severity: Severity
    status: ExceptionStatus
    payroll_cutoff_at: str
    evidence_summary: str
    evidence_punch_ids: list[str]
    badges: list[BadgeType] = Field(default_factory=list)
    requires_second_approver: bool = False
    first_approved_by: Optional[str] = None
    eligible_for_bulk_approve: bool = False
    proposal_action: Optional[str] = None
    proposal_confidence: Optional[float] = None
    pay_hours_delta: Optional[float] = None
    created_at: str
    updated_at: str


class ExceptionListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ExceptionSummary]
    total: int


class ExceptionDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception: ExceptionSummary
    employee: EmployeeRecord
    day_shifts: list[ShiftRecord]
    day_punches: list[PunchRecord]
    co_triggered_rules: list[TriggeredRuleDetail]
    week_worked_hours_to_date: float
    week_remaining_scheduled_hours: float
    current_proposal: Optional[StoredProposalView] = None
    approvals: list[ApprovalRecordView] = Field(default_factory=list)
    trace_id: str


class PunchIngestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    punch: PunchRecord
    detected_exceptions: list[ExceptionSummary]
    resolved_exception_ids: list[str] = Field(default_factory=list)
    trace_id: str


class ProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force_regenerate: bool = Field(default=False)
    demo_fault_mode: Optional[str] = Field(
        default=None,
        description="Optional demo-only fault injection (e.g. 'bad_proposal_fallback') to showcase validator rejection -> retry -> deterministic fallback live.",
    )


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: DecisionType
    comment: str = Field(default="", max_length=500)
    edited_proposal: Optional[Proposal] = Field(
        default=None,
        description="Required when decision == EDIT; re-verified through V1-V8 before applying",
    )


class DecisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception: ExceptionSummary
    applied_to_timecard: bool
    status_message: str
    approvals: list[ApprovalRecordView]
    trace_id: str


class BulkDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception_ids: list[str] = Field(min_length=1, max_length=50)
    comment: str = Field(
        default="Bulk manager approval of verified low-impact proposals",
        max_length=500,
    )


class BulkDecisionItemResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception_id: str
    approved: bool
    reason: str
    new_status: ExceptionStatus


class BulkDecisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: list[BulkDecisionItemResult]
    approved_count: int
    skipped_count: int
    trace_id: str


class AuditEntryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    ts: str
    trace_id: str
    actor: str
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


class AuditListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entries: list[AuditEntryView]
    total: int


class AuditVerifyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    checked_entries: int
    broken_at_id: Optional[int] = None
    expected_hash: Optional[str] = None
    actual_hash: Optional[str] = None
    message: str


class MetricsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llm_provider: str
    configured_model: str
    total_punches: int
    exceptions_total: int
    exceptions_by_status: dict[str, int]
    exceptions_by_severity: dict[str, int]
    proposals_total: int
    proposals_by_source: dict[str, int]
    validator_failures_by_code: dict[str, int]
    total_retries: int
    escaped_policy_violations: int
    approvals_total: int
    second_approvals_pending: int
    latency_ms_p50: float
    latency_ms_p95: float
    total_prompt_tokens: int
    total_completion_tokens: int
    audit_chain_length: int
    audit_chain_valid: bool
