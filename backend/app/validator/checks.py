"""Validator Harness checks V1-V8 with named failure codes and full check reports."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Optional

from pydantic import ValidationError

from app.config import PolicyDocument
from app.rules.engine import TimecardEvaluationInput, evaluate_timecard_rules
from app.rules.pay import compute_pay_impact
from app.rules.time_utils import compute_day_work_summary, parse_iso
from app.schemas.api import PayImpactPreview, ValidatorCheckItem
from app.schemas.domain import SEVERITY_RANK, ActionType, PunchRecord, ShiftRecord
from app.schemas.proposal import (
    AddMissingPunchParams,
    AdjustPunchParams,
    InsertBreakParams,
    Proposal,
)

from .simulation import apply_proposal_to_punches

FAILURE_CODES = {
    "V1": "V1_SCHEMA_INVALID",
    "V2": "V2_ACTION_DISALLOWED_FOR_RULE",
    "V3": "V3_INVALID_CITED_RULE",
    "V4": "V4_INVALID_EVIDENCE_PUNCH",
    "V5": "V5_OUTSIDE_SCHEDULE_WINDOW",
    "V6": "V6_SIMULATION_FAILED",
    "V7": "V7_SECOND_APPROVER_REQUIRED",
    "V7_INVALID": "V7_INVALID_PAY_STATE",
    "V8": "V8_LOW_CONFIDENCE_OR_NEEDS_HUMAN",
}


@dataclass(frozen=True)
class ValidationBundle:
    proposal: Optional[Proposal]
    checks: list[ValidatorCheckItem]
    all_blocking_passed: bool
    blocking_errors: list[str]
    pay_impact: Optional[PayImpactPreview]
    requires_second_approver: bool
    warning_banner: Optional[str]


def check_v1_schema(
    raw_input: str | dict[str, Any] | Proposal,
    *,
    expected_exception_id: str,
) -> tuple[ValidatorCheckItem, Optional[Proposal]]:
    """V1: Schema valid (JSON + Pydantic Proposal + typed parameters + <=60w rationale + matching ID)."""
    try:
        if isinstance(raw_input, Proposal):
            parsed = raw_input
        elif isinstance(raw_input, dict):
            parsed = Proposal.model_validate(raw_input)
        elif isinstance(raw_input, str):
            text = raw_input.strip()
            # Strip accidental markdown code fences if a local model wraps JSON
            if text.startswith("```"):
                lines = text.splitlines()
                if len(lines) >= 3:
                    text = "\n".join(lines[1:-1]).strip()
            data = json.loads(text)
            parsed = Proposal.model_validate(data)
        else:
            raise ValueError(f"Unsupported input type: {type(raw_input).__name__}")
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return (
            ValidatorCheckItem(
                check_id="V1",
                name="Schema & Parameter Contract",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V1"],
                details=f"Proposal failed schema validation: {exc}",
            ),
            None,
        )

    if parsed.exception_id != expected_exception_id:
        return (
            ValidatorCheckItem(
                check_id="V1",
                name="Schema & Parameter Contract",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V1"],
                details=(
                    f"exception_id mismatch: proposal has '{parsed.exception_id}', "
                    f"expected '{expected_exception_id}'."
                ),
            ),
            None,
        )

    return (
        ValidatorCheckItem(
            check_id="V1",
            name="Schema & Parameter Contract",
            passed=True,
            blocking=True,
            failure_code=None,
            details=f"Valid Proposal JSON for action {parsed.action.value} ({len(parsed.rationale.split())}w rationale).",
        ),
        parsed,
    )


def check_v2_allowed_action(
    proposal: Proposal,
    *,
    target_rule_id: str,
    policy: PolicyDocument,
) -> ValidatorCheckItem:
    """V2: Proposed action is explicitly allowed for target_rule_id in policy.json."""
    rule_cfg = policy.rules.get(target_rule_id)
    if rule_cfg is None:
        return ValidatorCheckItem(
            check_id="V2",
            name="Rule Action Allowlist",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V2"],
            details=f"Unknown target rule '{target_rule_id}' in policy.",
        )

    if proposal.action.value not in rule_cfg.allowed_actions:
        return ValidatorCheckItem(
            check_id="V2",
            name="Rule Action Allowlist",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V2"],
            details=(
                f"Action '{proposal.action.value}' is disallowed for rule {target_rule_id}. "
                f"Allowed actions: {rule_cfg.allowed_actions}."
            ),
        )

    return ValidatorCheckItem(
        check_id="V2",
        name="Rule Action Allowlist",
        passed=True,
        blocking=True,
        failure_code=None,
        details=f"Action '{proposal.action.value}' is permitted for {target_rule_id}.",
    )


def check_v3_cited_rules(
    proposal: Proposal,
    *,
    triggered_rule_ids: list[str],
    policy: PolicyDocument,
) -> ValidatorCheckItem:
    """V3: Every cited rule exists in policy.json AND was actually triggered on this exception/day."""
    if not proposal.cited_rule_ids:
        return ValidatorCheckItem(
            check_id="V3",
            name="Cited Rule Grounding",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V3"],
            details="Proposal must cite at least one triggered rule ID (cited_rule_ids is empty).",
        )

    triggered_set = set(triggered_rule_ids)
    non_existent = [r for r in proposal.cited_rule_ids if r not in policy.rules]
    if non_existent:
        return ValidatorCheckItem(
            check_id="V3",
            name="Cited Rule Grounding",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V3"],
            details=f"Cited rule ID(s) do not exist in policy.json: {non_existent}.",
        )

    untriggered = [r for r in proposal.cited_rule_ids if r not in triggered_set]
    if untriggered:
        return ValidatorCheckItem(
            check_id="V3",
            name="Cited Rule Grounding",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V3"],
            details=(
                f"Cited rule ID(s) {untriggered} were NOT triggered on this timecard "
                f"(triggered: {sorted(triggered_set)})."
            ),
        )

    return ValidatorCheckItem(
        check_id="V3",
        name="Cited Rule Grounding",
        passed=True,
        blocking=True,
        failure_code=None,
        details=f"All cited rules {proposal.cited_rule_ids} exist and were triggered.",
    )


def check_v4_evidence_punches(
    proposal: Proposal,
    *,
    employee_id: str,
    work_date: str,
    all_known_punches: list[PunchRecord],
) -> ValidatorCheckItem:
    """V4: Evidence punch IDs (and ADJUST_PUNCH target) exist and belong to this employee and work_date."""
    punch_map = {p.punch_id: p for p in all_known_punches}
    day_valid_ids = {
        p.punch_id
        for p in all_known_punches
        if p.employee_id == employee_id and p.work_date == work_date
    }

    if day_valid_ids and not proposal.evidence_punch_ids:
        return ValidatorCheckItem(
            check_id="V4",
            name="Evidence Punch Ownership",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V4"],
            details="Timecard has punches on this day, so evidence_punch_ids must not be empty.",
        )

    ids_to_check = list(proposal.evidence_punch_ids)
    if proposal.action == ActionType.ADJUST_PUNCH and isinstance(
        proposal.parameters, AdjustPunchParams
    ):
        ids_to_check.append(proposal.parameters.target_punch_id)

    for pid in ids_to_check:
        record = punch_map.get(pid)
        if record is None:
            return ValidatorCheckItem(
                check_id="V4",
                name="Evidence Punch Ownership",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V4"],
                details=f"Referenced punch_id '{pid}' does not exist.",
            )
        if record.employee_id != employee_id or record.work_date != work_date:
            return ValidatorCheckItem(
                check_id="V4",
                name="Evidence Punch Ownership",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V4"],
                details=(
                    f"Punch '{pid}' belongs to ({record.employee_id}, {record.work_date}), "
                    f"not ({employee_id}, {work_date})."
                ),
            )

    return ValidatorCheckItem(
        check_id="V4",
        name="Evidence Punch Ownership",
        passed=True,
        blocking=True,
        failure_code=None,
        details=f"Verified {len(set(ids_to_check))} punch reference(s) belong to {employee_id} on {work_date}.",
    )


def check_v5_schedule_window(
    proposal: Proposal,
    *,
    day_shifts: list[ShiftRecord],
    day_punches: list[PunchRecord],
    policy: PolicyDocument,
) -> ValidatorCheckItem:
    """V5: Proposed timestamps fall within scheduled shift window +/- max_punch_correction_minutes."""
    if proposal.action in {
        ActionType.REQUEST_EMPLOYEE_CLARIFICATION,
        ActionType.FLAG_FOR_MANAGER,
        ActionType.NO_CHANGE,
    }:
        return ValidatorCheckItem(
            check_id="V5",
            name="Schedule Window Bounds",
            passed=True,
            blocking=True,
            failure_code=None,
            details="No synthetic punch timestamps proposed (non-mutating action).",
        )

    if len(day_shifts) != 1:
        return ValidatorCheckItem(
            check_id="V5",
            name="Schedule Window Bounds",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V5"],
            details="Cannot validate punch time bounds without a single unambiguous scheduled shift.",
        )

    shift = day_shifts[0]
    max_corr = policy.parameters.max_punch_correction_minutes
    s_start = parse_iso(shift.scheduled_start)
    s_end = parse_iso(shift.scheduled_end)
    min_allowed = s_start - timedelta(minutes=max_corr)
    max_allowed = s_end + timedelta(minutes=max_corr)

    if proposal.action == ActionType.ADD_MISSING_PUNCH:
        assert isinstance(proposal.parameters, AddMissingPunchParams)
        ts = parse_iso(proposal.parameters.proposed_timestamp)
        if not (min_allowed <= ts <= max_allowed):
            return ValidatorCheckItem(
                check_id="V5",
                name="Schedule Window Bounds",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V5"],
                details=(
                    f"Proposed {proposal.parameters.punch_type.value} timestamp {proposal.parameters.proposed_timestamp} "
                    f"is outside scheduled window [{min_allowed.isoformat()} .. {max_allowed.isoformat()}] "
                    f"(+/- {max_corr}m)."
                ),
            )
        # Anchor check: missing IN must be near scheduled_start; missing OUT near scheduled_end
        if proposal.parameters.punch_type.value == "IN":
            anchor_diff = abs((ts - s_start).total_seconds() / 60.0)
            if anchor_diff > max_corr:
                return ValidatorCheckItem(
                    check_id="V5",
                    name="Schedule Window Bounds",
                    passed=False,
                    blocking=True,
                    failure_code=FAILURE_CODES["V5"],
                    details=(
                        f"Proposed IN time deviates {round(anchor_diff, 1)}m from scheduled_start "
                        f"(> max_punch_correction_minutes={max_corr}m)."
                    ),
                )
        elif proposal.parameters.punch_type.value == "OUT":
            anchor_diff = abs((ts - s_end).total_seconds() / 60.0)
            if anchor_diff > max_corr:
                return ValidatorCheckItem(
                    check_id="V5",
                    name="Schedule Window Bounds",
                    passed=False,
                    blocking=True,
                    failure_code=FAILURE_CODES["V5"],
                    details=(
                        f"Proposed OUT time deviates {round(anchor_diff, 1)}m from scheduled_end "
                        f"(> max_punch_correction_minutes={max_corr}m)."
                    ),
                )

    elif proposal.action == ActionType.ADJUST_PUNCH:
        assert isinstance(proposal.parameters, AdjustPunchParams)
        target = next(
            (p for p in day_punches if p.punch_id == proposal.parameters.target_punch_id),
            None,
        )
        if target is None:
            return ValidatorCheckItem(
                check_id="V5",
                name="Schedule Window Bounds",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V5"],
                details=f"Target punch '{proposal.parameters.target_punch_id}' not found on day timecard.",
            )
        if proposal.parameters.new_timestamp is not None:
            new_dt = parse_iso(proposal.parameters.new_timestamp)
            orig_dt = parse_iso(target.timestamp)
            shift_delta = abs((new_dt - orig_dt).total_seconds() / 60.0)
            if not (min_allowed <= new_dt <= max_allowed) or shift_delta > max_corr:
                return ValidatorCheckItem(
                    check_id="V5",
                    name="Schedule Window Bounds",
                    passed=False,
                    blocking=True,
                    failure_code=FAILURE_CODES["V5"],
                    details=(
                        f"Adjusted timestamp {proposal.parameters.new_timestamp} moves punch by "
                        f"{round(shift_delta, 1)}m or exits schedule window (cap={max_corr}m)."
                    ),
                )

    elif proposal.action == ActionType.INSERT_BREAK:
        assert isinstance(proposal.parameters, InsertBreakParams)
        b_start = parse_iso(proposal.parameters.break_start)
        b_end = parse_iso(proposal.parameters.break_end)
        dur_min = (b_end - b_start).total_seconds() / 60.0
        min_brk = policy.parameters.min_break_minutes
        if not (min_allowed <= b_start < b_end <= max_allowed):
            return ValidatorCheckItem(
                check_id="V5",
                name="Schedule Window Bounds",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V5"],
                details="Inserted break falls outside scheduled shift window.",
            )
        if dur_min < min_brk or dur_min > (min_brk + max_corr):
            return ValidatorCheckItem(
                check_id="V5",
                name="Schedule Window Bounds",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V5"],
                details=(
                    f"Break duration {round(dur_min, 1)}m must be between "
                    f"{min_brk}m and {min_brk + max_corr}m."
                ),
            )
        active = [p for p in day_punches if not p.is_superseded]
        if active:
            earliest = min(parse_iso(p.timestamp) for p in active)
            latest = max(parse_iso(p.timestamp) for p in active)
            if not (earliest < b_start and b_end < latest):
                return ValidatorCheckItem(
                    check_id="V5",
                    name="Schedule Window Bounds",
                    passed=False,
                    blocking=True,
                    failure_code=FAILURE_CODES["V5"],
                    details="Inserted break must fall strictly inside recorded clock-in and clock-out.",
                )

    return ValidatorCheckItem(
        check_id="V5",
        name="Schedule Window Bounds",
        passed=True,
        blocking=True,
        failure_code=None,
        details=f"Proposed timestamps lie within scheduled shift +/- {max_corr}m.",
    )


def check_v6_simulate_then_verify(
    proposal: Proposal,
    *,
    target_rule_id: str,
    eval_input: TimecardEvaluationInput,
) -> tuple[ValidatorCheckItem, list[PunchRecord]]:
    """V6: Apply proposal to a copy of the timecard and rerun the rules engine.

    - Target exception must be resolved or downgraded (human escalation downgrades automated queue item).
    - NO new exception may appear.
    """
    baseline_findings = evaluate_timecard_rules(eval_input)
    baseline_by_id = {f.rule_id: f for f in baseline_findings}

    simulated_punches = apply_proposal_to_punches(
        eval_input.day_punches,
        proposal,
        employee_id=eval_input.employee_id,
        work_date=eval_input.work_date,
    )

    sim_input = TimecardEvaluationInput(
        employee_id=eval_input.employee_id,
        work_date=eval_input.work_date,
        day_punches=simulated_punches,
        day_shifts=eval_input.day_shifts,
        policy=eval_input.policy,
        adjacent_shifts=eval_input.adjacent_shifts,
        previous_day_punches=eval_input.previous_day_punches,
        week_punches_by_date=eval_input.week_punches_by_date,
        week_shifts_by_date=eval_input.week_shifts_by_date,
        as_of=None,
    )
    after_findings = evaluate_timecard_rules(sim_input)
    after_by_id = {f.rule_id: f for f in after_findings}

    new_rules = sorted(set(after_by_id.keys()) - set(baseline_by_id.keys()))
    if new_rules:
        return (
            ValidatorCheckItem(
                check_id="V6",
                name="Simulate-Then-Verify",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V6"],
                details=f"Simulation introduced new policy exception(s): {new_rules}.",
            ),
            simulated_punches,
        )

    if proposal.action in {
        ActionType.REQUEST_EMPLOYEE_CLARIFICATION,
        ActionType.FLAG_FOR_MANAGER,
    }:
        return (
            ValidatorCheckItem(
                check_id="V6",
                name="Simulate-Then-Verify",
                passed=True,
                blocking=True,
                failure_code=None,
                details=(
                    f"Escalation '{proposal.action.value}' routes {target_rule_id} to human workflow "
                    "with zero new exceptions introduced."
                ),
            ),
            simulated_punches,
        )

    # Mutating actions and NO_CHANGE must actually resolve or strictly downgrade target_rule_id
    if target_rule_id in after_by_id:
        before_sev = (
            baseline_by_id[target_rule_id].severity.value
            if target_rule_id in baseline_by_id
            else eval_input.policy.rules[target_rule_id].severity
        )
        after_sev = after_by_id[target_rule_id].severity.value
        if SEVERITY_RANK[after_sev] <= SEVERITY_RANK[before_sev]:
            return (
                ValidatorCheckItem(
                    check_id="V6",
                    name="Simulate-Then-Verify",
                    passed=False,
                    blocking=True,
                    failure_code=FAILURE_CODES["V6"],
                    details=(
                        f"Simulation failed: target exception {target_rule_id} remains unresolved "
                        f"after applying {proposal.action.value}."
                    ),
                ),
                simulated_punches,
            )

    return (
        ValidatorCheckItem(
            check_id="V6",
            name="Simulate-Then-Verify",
            passed=True,
            blocking=True,
            failure_code=None,
            details=f"Simulation verified: {target_rule_id} resolved cleanly and 0 new exceptions appeared.",
        ),
        simulated_punches,
    )


def check_v7_pay_impact(
    *,
    hourly_rate: float,
    eval_input: TimecardEvaluationInput,
    simulated_punches: list[PunchRecord],
) -> tuple[ValidatorCheckItem, PayImpactPreview]:
    """V7: Compute before/after regular & overtime hours delta; require 2nd approver above threshold."""
    sim_summary = compute_day_work_summary(
        simulated_punches, dup_punch_minutes=eval_input.policy.parameters.dup_punch_minutes
    )
    impact = compute_pay_impact(
        hourly_rate=hourly_rate,
        work_date=eval_input.work_date,
        before_day_punches=eval_input.day_punches,
        after_day_punches=simulated_punches,
        day_shifts=eval_input.day_shifts,
        week_punches_by_date=eval_input.week_punches_by_date,
        week_shifts_by_date=eval_input.week_shifts_by_date,
        policy=eval_input.policy,
    )

    if sim_summary.net_worked_hours < 0 or sim_summary.net_worked_hours > 24.0:
        return (
            ValidatorCheckItem(
                check_id="V7",
                name="Pay-Impact Threshold Gate",
                passed=False,
                blocking=True,
                failure_code=FAILURE_CODES["V7_INVALID"],
                details=f"Impossible simulated daily worked hours ({sim_summary.net_worked_hours}h).",
            ),
            impact,
        )

    if impact.requires_second_approver:
        return (
            ValidatorCheckItem(
                check_id="V7",
                name="Pay-Impact Threshold Gate",
                passed=False,
                blocking=False,
                failure_code=FAILURE_CODES["V7"],
                details=impact.explanation,
            ),
            impact,
        )

    return (
        ValidatorCheckItem(
            check_id="V7",
            name="Pay-Impact Threshold Gate",
            passed=True,
            blocking=False,
            failure_code=None,
            details=impact.explanation,
        ),
        impact,
    )


def check_v8_confidence_and_human_gate(
    proposal: Proposal,
    *,
    policy: PolicyDocument,
) -> tuple[ValidatorCheckItem, Optional[str]]:
    """V8: confidence < min_confidence_threshold (0.6) or needs_human=True -> warning banner."""
    min_conf = policy.parameters.min_confidence_threshold
    reasons: list[str] = []
    if proposal.confidence < min_conf:
        reasons.append(f"confidence {proposal.confidence:.2f} < {min_conf:.2f}")
    if proposal.needs_human:
        reasons.append("needs_human=true")

    if reasons:
        banner = (
            "Attention required: routed for manual manager review (" + ", ".join(reasons) + "). "
            "Excluded from one-click bulk approval."
        )
        return (
            ValidatorCheckItem(
                check_id="V8",
                name="Confidence & Human Escalation Gate",
                passed=False,
                blocking=False,
                failure_code=FAILURE_CODES["V8"],
                details=banner,
            ),
            banner,
        )

    return (
        ValidatorCheckItem(
            check_id="V8",
            name="Confidence & Human Escalation Gate",
            passed=True,
            blocking=False,
            failure_code=None,
            details=f"Confidence {proposal.confidence:.2f} >= {min_conf:.2f} and needs_human=false.",
        ),
        None,
    )


def validate_proposal_full(
    raw_input: str | dict[str, Any] | Proposal,
    *,
    expected_exception_id: str,
    target_rule_id: str,
    triggered_rule_ids: list[str],
    eval_input: TimecardEvaluationInput,
    all_known_punches: list[PunchRecord],
    hourly_rate: float,
) -> ValidationBundle:
    """Run V1 through V8 deterministically and return complete ValidationBundle."""
    v1_item, proposal = check_v1_schema(raw_input, expected_exception_id=expected_exception_id)
    if proposal is None:
        return ValidationBundle(
            proposal=None,
            checks=[v1_item],
            all_blocking_passed=False,
            blocking_errors=[f"{v1_item.failure_code}: {v1_item.details}"],
            pay_impact=None,
            requires_second_approver=False,
            warning_banner=None,
        )

    v2_item = check_v2_allowed_action(proposal, target_rule_id=target_rule_id, policy=eval_input.policy)
    v3_item = check_v3_cited_rules(
        proposal, triggered_rule_ids=triggered_rule_ids, policy=eval_input.policy
    )
    v4_item = check_v4_evidence_punches(
        proposal,
        employee_id=eval_input.employee_id,
        work_date=eval_input.work_date,
        all_known_punches=all_known_punches,
    )
    v5_item = check_v5_schedule_window(
        proposal,
        day_shifts=eval_input.day_shifts,
        day_punches=eval_input.day_punches,
        policy=eval_input.policy,
    )

    # Only simulate punch mutations if V4/V5 passed so target references are valid
    if v4_item.passed and v5_item.passed:
        v6_item, sim_punches = check_v6_simulate_then_verify(
            proposal,
            target_rule_id=target_rule_id,
            eval_input=eval_input,
        )
    else:
        sim_punches = [p.model_copy(deep=True) for p in eval_input.day_punches]
        v6_item = ValidatorCheckItem(
            check_id="V6",
            name="Simulate-Then-Verify",
            passed=False,
            blocking=True,
            failure_code=FAILURE_CODES["V6"],
            details="Skipped timecard simulation because upstream punch/window check (V4/V5) failed.",
        )

    v7_item, pay_impact = check_v7_pay_impact(
        hourly_rate=hourly_rate,
        eval_input=eval_input,
        simulated_punches=sim_punches,
    )
    v8_item, warning_banner = check_v8_confidence_and_human_gate(proposal, policy=eval_input.policy)

    checks = [v1_item, v2_item, v3_item, v4_item, v5_item, v6_item, v7_item, v8_item]
    blocking_errors = [
        f"{c.failure_code}: {c.details}" for c in checks if c.blocking and not c.passed
    ]

    return ValidationBundle(
        proposal=proposal,
        checks=checks,
        all_blocking_passed=len(blocking_errors) == 0,
        blocking_errors=blocking_errors,
        pay_impact=pay_impact,
        requires_second_approver=pay_impact.requires_second_approver,
        warning_banner=warning_banner,
    )
