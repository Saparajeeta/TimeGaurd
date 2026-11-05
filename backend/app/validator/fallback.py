"""Deterministic Fallback Proposal Generator (source=FALLBACK).

Guarantees 0 escaped policy violations by validating any candidate deterministic edit through V1-V8
and falling back to FLAG_FOR_MANAGER whenever a synthetic punch edit would fail V5/V6.
"""

from __future__ import annotations

from app.rules.engine import TimecardEvaluationInput
from app.schemas.domain import ActionType, PunchRecord, PunchType
from app.schemas.proposal import (
    AddMissingPunchParams,
    AdjustPunchParams,
    FlagForManagerParams,
    Proposal,
)

from .checks import ValidationBundle, validate_proposal_full


def build_deterministic_fallback(
    *,
    exception_id: str,
    target_rule_id: str,
    triggered_rule_ids: list[str],
    eval_input: TimecardEvaluationInput,
    all_known_punches: list[PunchRecord],
    hourly_rate: float,
) -> ValidationBundle:
    """Construct a verified deterministic fallback proposal for `target_rule_id`."""
    active_punches = [p for p in eval_input.day_punches if not p.is_superseded]
    evidence_ids = [p.punch_id for p in active_punches[:2]]
    candidates: list[Proposal] = []

    if target_rule_id == "R-MISSED-OUT" and len(eval_input.day_shifts) == 1 and active_punches:
        shift = eval_input.day_shifts[0]
        candidates.append(
            Proposal(
                exception_id=exception_id,
                action=ActionType.ADD_MISSING_PUNCH,
                parameters=AddMissingPunchParams(
                    punch_type=PunchType.OUT,
                    proposed_timestamp=shift.scheduled_end,
                ),
                rationale=(
                    f"Deterministic fallback: proposing scheduled shift end ({shift.scheduled_end}) "
                    "for missing OUT punch; requires human approval."
                ),
                cited_rule_ids=[target_rule_id],
                evidence_punch_ids=[active_punches[-1].punch_id],
                confidence=0.65,
                needs_human=True,
            )
        )

    elif target_rule_id == "R-MISSED-IN" and len(eval_input.day_shifts) == 1 and active_punches:
        shift = eval_input.day_shifts[0]
        candidates.append(
            Proposal(
                exception_id=exception_id,
                action=ActionType.ADD_MISSING_PUNCH,
                parameters=AddMissingPunchParams(
                    punch_type=PunchType.IN,
                    proposed_timestamp=shift.scheduled_start,
                ),
                rationale=(
                    f"Deterministic fallback: proposing scheduled shift start ({shift.scheduled_start}) "
                    "for missing IN punch; requires human approval."
                ),
                cited_rule_ids=[target_rule_id],
                evidence_punch_ids=[active_punches[0].punch_id],
                confidence=0.65,
                needs_human=True,
            )
        )

    elif target_rule_id == "R-DUP-PUNCH" and len(active_punches) >= 2:
        for i in range(1, len(active_punches)):
            if active_punches[i].punch_type == active_punches[i - 1].punch_type:
                dup = active_punches[i]
                candidates.append(
                    Proposal(
                        exception_id=exception_id,
                        action=ActionType.ADJUST_PUNCH,
                        parameters=AdjustPunchParams(
                            target_punch_id=dup.punch_id,
                            mark_duplicate_superseded=True,
                        ),
                        rationale=(
                            f"Deterministic fallback: marking duplicate {dup.punch_type.value} punch "
                            f"{dup.punch_id} superseded; requires human approval."
                        ),
                        cited_rule_ids=[target_rule_id],
                        evidence_punch_ids=[active_punches[i - 1].punch_id, dup.punch_id],
                        confidence=0.70,
                        needs_human=True,
                    )
                )
                break

    # Safe terminal escalation fallback (always V1-V6 valid for every rule in policy.json)
    candidates.append(
        Proposal(
            exception_id=exception_id,
            action=ActionType.FLAG_FOR_MANAGER,
            parameters=FlagForManagerParams(
                escalation_reason=(
                    f"Automated proposer did not converge cleanly for {target_rule_id}; "
                    "routed via deterministic fallback."
                ),
                recommended_review_focus="Inspect schedule, punch timeline, and verify hours with employee.",
            ),
            rationale=(
                f"Deterministic fallback escalation for {target_rule_id}: requires direct manager "
                "inspection before payroll cutoff."
            ),
            cited_rule_ids=[target_rule_id],
            evidence_punch_ids=evidence_ids,
            confidence=0.50,
            needs_human=True,
        )
    )

    for candidate in candidates:
        bundle = validate_proposal_full(
            candidate,
            expected_exception_id=exception_id,
            target_rule_id=target_rule_id,
            triggered_rule_ids=triggered_rule_ids,
            eval_input=eval_input,
            all_known_punches=all_known_punches,
            hourly_rate=hourly_rate,
        )
        if bundle.all_blocking_passed:
            return bundle

    raise RuntimeError(f"Unreachable: FLAG_FOR_MANAGER fallback failed validation for {target_rule_id}")
